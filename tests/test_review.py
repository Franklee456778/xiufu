"""审片（review.py）：现做已知答案的片子——原片是往右平移的纹理，「补丁」是另一张纹理跟着同样平移，按替换区 α 叠上去：
第 20 帧换成第二段补丁（硬切）；新版在一个框里第 30–41 帧亮度来回 ±3（抖动）、替换区左边一条整段 +6（接缝整段）、第 45 帧替换区外改一块（越界）；
旧版没有抖动和左边那条，越界在第 50 帧。量法必须正好找到这些，干净的对照一条都不报。跑：uv run pytest -q tests/test_review.py"""
import json, os, shutil, subprocess

import numpy as np, cv2
import pytest

from xiufu import review
from xiufu.project import Project

W, H, N = 320, 240, 60
REG = (100, 60, 220, 180)          # 替换区（核心）
OBJ = (114, 84, 150, 156)          # 补丁真正换掉的东西，跟着画面一起平移（接缝附近补丁和原片一样，就像实际把接缝压在两边一致的地方）
BOX = (130, 90, 190, 150)          # 抖动的框
LEAK_NEW, LEAK_OLD = (45, (20, 20, 52, 52)), (50, (260, 196, 292, 228))


def _enc(path, frames):
    p = subprocess.Popen(['ffmpeg', '-v', 'error', '-y', '-f', 'rawvideo', '-pix_fmt', 'rgb48le', '-s', f'{W}x{H}', '-r', '24', '-i', '-',
                          '-vf', 'scale=out_color_matrix=bt709:out_range=tv', '-c:v', 'libx264', '-qp', '0', '-pix_fmt', 'yuv420p10le',
                          '-color_primaries', 'bt709', '-color_trc', 'bt709', '-colorspace', 'bt709', path], stdin=subprocess.PIPE)
    for f in frames: p.stdin.write((np.clip(f, 0, 1) * 65535 + 0.5).astype(np.uint16).tobytes())
    p.stdin.close(); assert p.wait() == 0


def _tex(seed):
    rng = np.random.default_rng(seed)
    t = cv2.GaussianBlur(rng.normal(0, 1, (H, W + N * 2)).astype(np.float32), (0, 0), 2.5)     # 墙面、衣服那样的弱纹理
    return np.clip(0.45 + 0.04 * t / t.std(), 0, 1)


def _alpha():
    m = np.zeros((H, W), np.uint8); x0, y0, x1, y1 = REG; m[y0:y1, x0:x1] = 1
    d = cv2.distanceTransform(1 - m, cv2.DIST_L2, 5)
    return np.clip(1 - d / 6, 0, 1).astype(np.float32)


def _obj(n):
    m = np.zeros((H, W), np.float32); x0, y0, x1, y1 = OBJ; m[y0:y1, x0 + n:x1 + n] = 1
    return cv2.GaussianBlur(m, (0, 0), 2)[..., None]


@pytest.fixture(scope='module')
def clips(tmp_path_factory):
    d = tmp_path_factory.mktemp('rv') / '第09镜'; d.mkdir()
    A = _alpha()[..., None]
    o, p1, p2 = _tex(1), _tex(2), _tex(3)
    orig, new, old, clean = [], [], [], []
    for n in range(N):
        sl = slice(N - n, N - n + W)                         # 每帧往右平移 1 像素
        Ob = _obj(n)
        oc = np.repeat(o[:, sl, None], 3, 2)
        pc = Ob * np.repeat((p1 if n < 20 else p2)[:, sl, None], 3, 2) + (1 - Ob) * oc
        base = A * pc + (1 - A) * oc
        orig.append(oc); clean.append(A * (Ob * np.repeat(p1[:, sl, None], 3, 2) + (1 - Ob) * oc) + (1 - A) * oc)
        nv, ov = base.copy(), base.copy()
        if 30 <= n <= 41: nv[BOX[1]:BOX[3], BOX[0]:BOX[2]] += (3 if n % 2 else -3) / 255
        nv[REG[1]:REG[3], REG[0]:REG[0] + 12] += 6 / 255
        for v, (f, (x0, y0, x1, y1)) in ((nv, LEAK_NEW), (ov, LEAK_OLD)):
            if n == f: v[y0:y1, x0:x1] += 12 / 255
        new.append(nv); old.append(ov)
    paths = {k: str(d / f'ZB_20260105_09镜{k}.mp4') for k in ('原片', '新版', '旧版', '干净')}
    for k, fr in zip(paths, (orig, new, old, clean)): _enc(paths[k], fr)
    return d, paths


def _geo(paths, boxes=None):
    return review.Geo.from_alpha(_alpha(), (0, 0, W, H), (W, H), boxes or {}, [], '标准', None, [{'帧': 19, '原因': '第1段结束'}, {'帧': 20, '原因': '第2段开始'}])


def _events(paths, geo, name, boxes=()):
    C, BL, n = review.measure({'原片': paths['原片']}, geo, {'原片': paths['原片'], name: paths[name]}, ['原片', name], N, say=lambda s: None)
    assert n == N
    ev = review.detect(C[name], C['原片'], C['原片'], geo, N)
    for s in review.blockevents(BL[f'{name}对原片'], geo, ['外']): ev.append(dict(种类='越界改动', 区域='替换区外', **s, 峰=s['帧'][0]))
    return review.merge(ev, boxes), ev


def test_clean_control(clips):
    _, paths = clips
    rep, _ = _events(paths, _geo(paths), '干净')
    assert rep == [], rep


def test_known_defects(clips):
    _, paths = clips
    geo = _geo(paths, {'闪': list(BOX)})
    rep, ev = _events(paths, geo, '新版', ('闪',))
    kinds = {(e['种类'], e['区域']) for e in rep}
    cut = [e for e in rep if e['种类'] == '跳变' and e['峰'] == 20]
    assert cut and cut[0]['倍数'] >= 2, rep                                  # 第 20 帧硬切
    fl = [e for e in rep if e['种类'] == '抖动' and e['区域'] == '闪']
    assert fl and 28 <= fl[0]['帧'][0] and fl[0]['帧'][1] <= 43, rep         # 框里第 30–41 帧来回闪
    seam = [e for e in rep if e['种类'] == '接缝整段']
    assert seam and all(e['框'][0] < REG[0] + 16 for e in seam) and all(e['中位Y'] > 1.5 for e in seam) and max(e['中位Y'] for e in seam) > 4, seam   # 只有左边那几段，偏亮
    assert not [e for e in rep if e['种类'] == '接缝']                         # 整段偏差不重复报成「一时冒出来」
    leak = [e for e in rep if e['种类'] == '越界改动']
    assert len(leak) == 1 and leak[0]['帧'] == [45, 45] and leak[0]['最大差'] > 8, leak
    assert ('动作对不上', '替换区') not in kinds


def test_three_way_and_change_map(clips):
    _, paths = clips
    geo = _geo(paths, {'闪': list(BOX)})
    vids = {'原片': paths['原片'], '旧版': paths['旧版'], '新版': paths['新版']}
    C, BL, _ = review.measure({'原片': paths['原片']}, geo, vids, list(vids), N, say=lambda s: None)
    def rep(k):
        ev = review.detect(C[k], C['原片'], C['原片'], geo, N)
        for s in review.blockevents(BL[f'{k}对原片'], geo, ['外']): ev.append(dict(种类='越界改动', 区域='替换区外', **s, 峰=s['帧'][0]))
        return review.merge(ev, ('闪',))
    t = review.three_way(rep('旧版'), rep('新版'))
    new = {e['种类'] for e in t['新出现']}
    assert {'抖动', '接缝整段', '越界改动'} <= new, t['新出现']
    assert [e['帧'] for e in t['消失'] if e['种类'] == '越界改动'] == [[50, 50]], t['消失']
    assert any(e['种类'] == '跳变' and e['峰'] == 20 for e in t['两版都有'])
    cm = BL['新版对旧版']
    out = review.blockevents(cm, geo, ['外'])
    assert sorted(tuple(e['帧']) for e in out) == [(45, 45), (50, 50)], out              # 替换区外只有两处越界改动
    inside = review.blockevents(cm, geo, ['替换区'])
    fr = {n for e in inside for n in range(e['帧'][0], e['帧'][1] + 1)}
    assert fr == set(range(N)) and all(e['框'][0] < REG[0] + 24 or BOX[0] - 8 <= e['框'][0] for e in inside)   # 左边那条每帧都改了 + 闪的框


def test_run_get_and_frame_layer(clips, tmp_path, monkeypatch):
    d, paths = clips
    monkeypatch.setattr(review, 'geometry', lambda cfg, boxes=None: _geo(paths, boxes))
    proj = tmp_path / '修复工程'
    P = Project.create(str(proj), paths['原片'], source='测试')
    out = str(proj / '审片' / 'ZB_新版_test')
    a = {'cfg': {'原片': paths['原片'], '帧数': N}, 'video': paths['新版'], 'old': paths['旧版'], 'cfg_old': None, 'old_note': '测试',
         'out': out, 'dir': str(proj), 'boxes': {'闪': list(BOX)}, 'frames': None}
    ov = review.run(a, say=lambda s: None)
    assert ov['摘要']['结论'] == '有新出现' and ov['三分类']['新出现']
    assert ov['改动图']['替换区外']['段数'] == 2
    assert {m['帧'] for m in ov['必查帧']} == {19, 20} and next(m for m in ov['必查帧'] if m['帧'] == 20)['倍数'] >= 2
    assert len(ov['可疑']) <= review.TOP + 1 and ov['九宫格']['帧'] == [15, 30, 45]
    json.dumps(ov, ensure_ascii=False)                       # 能原样给 MCP
    for f in ('接触表', '接触表_新出现', '接缝热力图', '九宫格_30'): assert os.path.exists(os.path.join(out, f + '.png'))
    assert len(os.listdir(os.path.join(out, '九宫格'))) == 27
    g = review.get(str(proj), 'ZB_新版_test', '曲线', [19, 20, 21])
    assert g['帧'] == [19, 20, 21] and g['这版']['纹理残差'][1] > 2 * g['原片']['纹理残差'][1]
    sm = review.get(str(proj), 'ZB_新版_test', '接缝')['接缝']
    assert max(r['整段中位Y'] for r in sm) > 3
    assert review.get(str(proj), 'ZB_新版_test', '三分类')['三分类']['消失']
    with pytest.raises(ValueError): review.get(str(proj), '没有这次', '总览')
    from xiufu.frames import frame_png
    png = frame_png(Project(str(proj), lock=False), 'qc', 0, name='ZB_新版_test/接触表', max_side=800)
    im = cv2.imdecode(np.frombuffer(png, np.uint8), cv2.IMREAD_COLOR)
    assert max(im.shape[:2]) == 800
    with pytest.raises(ValueError): frame_png(Project(str(proj), lock=False), 'qc', 0, name='ZB_新版_test/没有')
