"""手画遮罩：笔画几何（粗细、圆头、擦、像素中心）、命令和撤销重做、导出涂色像素（形状、外扩、1 像素抗锯齿、颜色值）、
跟踪（假 SAM：按已知轨迹平移提示遮罩，走真的引擎任务、sam.py 抽帧和登记）、修正帧重跟、界面取形状、导出画面预览。跑：uv run pytest -q"""
import os, stat, subprocess, sys

import numpy as np
import pytest
import cv2

from xiufu import export, handmask as hm, maskpaint
from xiufu.compose import frames
from xiufu.project import Project, ProjectError

W, H, N = 320, 180, 24
DX = 2          # 假 SAM：遮罩每帧往右挪 2 像素


@pytest.fixture(scope='module')
def orig(tmp_path_factory):
    d = tmp_path_factory.mktemp('hand') / '第15镜'; d.mkdir()
    f = str(d / 'ZB_20260105_15镜.mp4')
    subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i', f'testsrc2=size={W}x{H}:rate=24', '-frames:v', str(N),
                    '-c:v', 'libx264', '-qp', '0', '-pix_fmt', 'yuv444p', '-color_primaries', 'bt709', '-color_trc', 'bt709',
                    '-colorspace', 'bt709', f], check=True)
    return f


def _proj(tmp_path, orig):
    P = Project.create(str(tmp_path / '修复工程'), orig, shot='15镜')
    P.apply('box_add', {'orient': '横', 'rect': [0, 0, 320]})
    return P


def _stroke(pts, r=10, erase=False):
    return {'粗': r, '擦': erase, '点': pts}


# ---------- 几何 ----------
def test_base_pasted_into_bigger_crop(tmp_path):
    """修正帧的底按它自己的裁切贴进扩大后的裁切。"""
    A = np.zeros((3, 1, 40, 60), np.uint8); A[1, 0, 5:10, 7:12] = 200       # 裁切 [100,50,60,40] 里 (107..112, 55..60)
    np.save(str(tmp_path / 'b.npy'), A)
    m = hm.base_mask({'文件': str(tmp_path / 'b.npy'), '帧': 1, '裁切': [100, 50, 60, 40]}, [80, 40, 120, 80], str)
    ys, xs = np.nonzero(m)
    assert m.shape == (80, 120) and (xs.min(), xs.max(), ys.min(), ys.max()) == (27, 31, 15, 19) and m.max() == 255


def test_draw_geometry():
    crop = [100, 50, 60, 40]
    m = hm.draw(np.zeros((40, 60), np.uint8), [hm.norm_stroke(_stroke([[120, 70]], r=10))], crop)
    ys, xs = np.nonzero(m)
    # 点在像素边缘 (120, 70) 上（裁切坐标 20, 20），直径 10：像素中心 15.5–24.5 在圆里 → 第 15–24 列
    assert (xs.min(), xs.max(), ys.min(), ys.max()) == (15, 24, 15, 24)
    assert m[20, 20] == 255 and m[20, 26] == 0
    m2 = hm.draw(np.zeros((40, 60), np.uint8), [hm.norm_stroke(_stroke([[105, 60], [155, 60]], r=6)),     # 横线，圆头
                                                hm.norm_stroke(_stroke([[130, 60]], r=8, erase=True))], crop)
    assert m2[10, 2] == 255 and m2[10, 1] == 0 and m2[10, 57] == 255 and m2[10, 58] == 0   # 圆头：x 102–158（裁切 2–58）
    assert m2[10, 26] == 0 and m2[10, 33] == 0 and m2[10, 25] == 255 and m2[10, 34] == 255  # 中间擦掉一个直径 8 的圆
    assert m2[7, 10] == 255 and m2[12, 10] == 255 and m2[6, 10] == 0 and m2[13, 10] == 0     # 线宽 6：y 57–63（第 7–12 行）
    with pytest.raises(ValueError, match='粗细'): hm.norm_stroke({'粗': 0, '点': [[1, 1]]})
    with pytest.raises(ValueError, match='一个点'): hm.norm_stroke({'粗': 4, '点': []})
    with pytest.raises(ValueError, match='不认识'): hm.norm_stroke({'粗': 4, '点': [[1, 1]], '颜色': '红'})
    assert hm.crop_for([0, 0, 320, 180], W, H) == [0, 0, 320, 180]
    assert hm.grow_crop([60, 20, 160, 120], [hm.norm_stroke(_stroke([[120, 70]]))], W, H) == [60, 20, 160, 120]     # 没画到外面（含 32 余量）：不变
    assert hm.grow_crop([100, 50, 60, 40], [hm.norm_stroke(_stroke([[20, 70]], r=10))], W, H) == [0, 32, 160, 74]  # 画到左边：扩大到笔刷半径 + 32
    assert hm.crop_for([1200, 0, 1215, 2160], 3840, 2160) == [1070, 0, 1474, 2160]   # 外扩 6% = 129


# ---------- 命令、撤销重做 ----------
def test_commands_undo_redo(tmp_path, orig):
    P = _proj(tmp_path, orig)
    with pytest.raises(ProjectError, match='第一笔不能是擦'): P.apply('stroke_add', {'frame': 0, 'box': 1, 'stroke': _stroke([[50, 50]], erase=True)})
    with pytest.raises(ProjectError, match='box'): P.apply('stroke_add', {'frame': 0, 'stroke': _stroke([[50, 50]])})
    r = P.apply('stroke_add', {'frame': 5, 'box': 1, 'color': '绿', 'stroke': _stroke([[100, 80], [140, 90]], r=20)})
    b = r['颜色块']; assert r['新建'] and r['提示帧'] == [5]
    c = P.data['导出框'][0]['颜色块'][0]
    assert c['颜色'] == '绿' and c['遮罩']['引用'] == [] and c['遮罩']['外扩'] == 4 and P.data['格式'] == 4
    # 外接框 = 画的范围（x 90–150, y 70–100）加外扩 4 + 羽化余量 3 + 1
    assert c['关键帧'] == [{'帧': None, '框': [82, 62, 76, 46]}]
    P.apply('stroke_add', {'frame': 5, 'block': b, 'stroke': _stroke([[100, 80]], r=8, erase=True)})
    assert len(P.data['导出框'][0]['颜色块'][0]['手画']['提示帧']['5']['笔画']) == 2
    r = P.apply('stroke_add', {'frame': 12, 'block': b, 'stroke': _stroke([[200, 100]], r=10)})    # 没跟踪时在别的帧画：先抄一份第 5 帧的
    e12 = P.data['导出框'][0]['颜色块'][0]['手画']['提示帧']['12']
    assert r['提示帧'] == [5, 12] and len(e12['笔画']) == 3 and e12['底'] is None
    # 先改小导出框再在框外画（用户 10-20：画到框外松手颜色就没了）：裁切跟着扩大，形状还在，有提醒
    P2 = Project.create(str(tmp_path / '修复工程2'), orig, shot='15镜')
    P2.apply('box_add', {'orient': '横', 'rect': [160, 90, 144]})
    r2 = P2.apply('stroke_add', {'frame': 0, 'box': 1, 'color': '绿', 'stroke': _stroke([[30, 30], [60, 40]], r=12)})
    c2 = P2.data['导出框'][0]['颜色块'][0]
    assert '外面' in r2['提醒'] and c2['手画']['裁切'][0] == 0 and c2['关键帧'][0]['框'][2] > 30
    assert hm.prompt_mask(c2['手画'], 0, P2.path).sum() > 0
    with pytest.raises(ProjectError, match='关键帧'): P.apply('key_set', {'block': b, 'frame': 3, 'rect': [0, 0, 5, 5]})
    with pytest.raises(ProjectError, match='不用 rect'): P.apply('block_set', {'block': b, 'rect': [0, 0, 5, 5]})
    P.apply('block_set', {'block': b, 'mask': {'外扩': 0}})
    c = P.data['导出框'][0]['颜色块'][0]
    assert c['遮罩']['外扩'] == 0 and c['关键帧'][0]['框'][0] == 86
    with pytest.raises(ProjectError, match='外扩'): P.apply('block_set', {'block': b, 'mask': {'外扩': 100}})
    rb = P.apply('block_add', {'box': 1, 'color': '红', 'rect': [0, 0, 10, 10]})['颜色块']
    with pytest.raises(ProjectError, match='不是手画'): P.apply('stroke_add', {'frame': 0, 'block': rb, 'stroke': _stroke([[5, 5]])})
    with pytest.raises(ProjectError, match='涂法'): P.apply('block_set', {'block': rb, 'mask': {'外扩': 1}})
    P.apply('stroke_clear', {'block': b, 'frame': 12})
    assert list(P.data['导出框'][0]['颜色块'][0]['手画']['提示帧']) == ['5']
    with pytest.raises(ProjectError, match='最后一个'): P.apply('stroke_clear', {'block': b, 'frame': 5})
    # 撤销：一步一步回去（清掉 → 有第 12 帧；再撤销外扩、矩形块 …）
    P.apply('undo'); assert list(P.data['导出框'][0]['颜色块'][0]['手画']['提示帧']) == ['5', '12']
    P.apply('undo'); P.apply('undo')                      # 矩形块、外扩
    assert P.data['导出框'][0]['颜色块'][0]['遮罩']['外扩'] == 4 and len(P.data['导出框'][0]['颜色块']) == 1
    P.apply('undo'); assert list(P.data['导出框'][0]['颜色块'][0]['手画']['提示帧']) == ['5']
    P.apply('undo'); assert len(P.data['导出框'][0]['颜色块'][0]['手画']['提示帧']['5']['笔画']) == 1
    P.apply('redo'); assert len(P.data['导出框'][0]['颜色块'][0]['手画']['提示帧']['5']['笔画']) == 2
    P.apply('undo'); P.apply('undo'); assert P.data['导出框'][0]['颜色块'] == []
    st = P.status()['导出框'][0]['颜色块']; assert st == []
    P.apply('redo'); assert P.status()['导出框'][0]['颜色块'][0]['手画'] == {'提示帧': [5], '跟踪': False}
    hist = P.history(3); assert hist[-1]['命令'] == 'redo'


# ---------- 导出涂色 ----------
def test_export_paint_pixels(tmp_path, orig):
    """没跟踪：每帧涂画的形状；补洞、外扩 4、约 1 像素抗锯齿、纯色；形状外原样。"""
    P = _proj(tmp_path, orig)
    b = P.apply('stroke_add', {'frame': 0, 'box': 1, 'color': '红', 'stroke': _stroke([[100, 90], [160, 90]], r=20)})['颜色块']
    P.apply('stroke_add', {'frame': 0, 'block': b, 'stroke': _stroke([[130, 90]], r=6, erase=True)})      # 中间擦个洞：补洞会补上
    a = export.job_args(P, 1, 'H3')
    assert any('还没跟踪' in w for w in a['警告'])
    O = list(frames(orig, W, H))
    s = 6                                                   # 320 → 1920
    for n, img, al in export.painted_frames(a, say=lambda s: None):
        A = al[b]
        assert np.abs(img[int(90 * s), int(130 * s)] - [1, 0, 0]).max() < 1e-6          # 洞补上了
        assert np.abs(img[int(90 * s), int(89 * s)] - [1, 0, 0]).max() < 1e-4           # 左头 x 90 往外扩 4 → 86 起（离边 3 像素起是纯色）
        assert A[int(90 * s), int(82 * s)] == 0                                         # 再往外 4 像素一点不涂
        up = cv2.resize(O[n], (1920, 1080), interpolation=cv2.INTER_CUBIC)
        assert np.abs(img[:300] - up[:300]).max() < 1e-6                                 # 远处 = 原片放大
        row = A[int(90 * s), :int(100 * s)]
        soft = np.nonzero((row > 0.1) & (row < 0.9))[0]
        assert 1 <= len(soft) <= 2 * s                                                 # 抗锯齿（羽化 σ 0.7，同衣服涂绿）：10–90% 在原片 2 像素内
        if n == 2: break
    # 和直接按规则算的一样（画 → maskpaint.alpha → to_export）
    c = P.data['导出框'][0]['颜色块'][0]
    m = hm.prompt_mask(c['手画'], 0, P.path)
    ref = maskpaint.to_export(maskpaint.alpha([(m[None, None], 0)], 0, c['遮罩']), c['手画']['裁切'], [0, 0, 320, 180], (1920, 1080))
    assert np.abs(A - ref).max() < 1e-6


# ---------- 跟踪（假 SAM） ----------
FAKE = r'''
import json, sys, numpy as np, cv2
a = json.load(open(sys.argv[1], encoding='utf-8'))
import os
n = len([f for f in os.listdir(a['帧']) if f.endswith('.jpg')])
pr = {p['frame']: cv2.imread(p['mask'], cv2.IMREAD_GRAYSCALE) > 0 for p in a['提示']}
assert a['双向'] and not a['第二遍帧']
h, w = next(iter(pr.values())).shape
res = np.zeros((n, 1, h, w), np.uint8)
for i in range(n):
    k = max([k for k in pr if k <= i], default=min(pr))
    res[i, 0] = np.roll(pr[k], {dx} * (i - k), axis=1) * 200       # SAM 出的「软概率」
    if i % 6 == 5:      # 和真 SAM 2 一样：tqdm 的进度条（不换行）粘在 @progress 前面
        sys.stdout.write(f'propagate in video:  40%|####  | {i}/{n} [00:01<00:02]' + '@progress ' + json.dumps({'done': i, 'total': n}) + '\n'); sys.stdout.flush()
np.save(a['第一遍'], res)
'''


def fake_sam_python(home, runner, monkeypatch):
    """冒充 SAM 2 环境的 python：引擎这样调 python -I sam_runner.py 任务.json，冒充的只把第 3 个参数交给 runner。
    Mac / Linux：venv/bin/python 写成 sh 脚本；Windows 不能拿脚本冒充 python.exe，写成 .cmd 并用 XIUFU_SAM2_PYTHON 指过去。"""
    if sys.platform == 'win32':
        py = home / 'fake_python.cmd'
        py.write_text(f'@"{sys.executable}" "{runner}" %3\r\n', encoding='utf-8')
        monkeypatch.setenv('XIUFU_SAM2_PYTHON', str(py))
        return
    (home / 'venv' / 'bin').mkdir(parents=True, exist_ok=True)
    py = home / 'venv' / 'bin' / 'python'
    py.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{runner}" "$3"\n')
    py.chmod(py.stat().st_mode | stat.S_IEXEC)


@pytest.fixture
def fake_sam(tmp_path, monkeypatch):
    home = tmp_path / 'sam2'
    (home / 'sam2' / 'checkpoints').mkdir(parents=True)
    (home / 'sam2' / 'checkpoints' / 'sam2.1_hiera_large.pt').write_text('假的')
    runner = home / 'fake_runner.py'; runner.write_text(FAKE.replace('{dx}', str(DX)), encoding='utf-8')
    fake_sam_python(home, runner, monkeypatch)
    monkeypatch.setenv('XIUFU_SAM2', str(home))
    return home


def _centroid_x(al):
    ys, xs = np.nonzero(al > 0.5)
    return xs.mean()


def test_track_correct_and_display(tmp_path, orig, fake_sam):
    from fastapi.testclient import TestClient
    from xiufu import server
    from xiufu.frames import block_alpha_png, frame_png
    server.E = server.Engine()
    with TestClient(server.app) as cl:
        pdir = cl.post('/project/create', json={'original': orig, 'dir': str(tmp_path / '修复工程'), 'shot': '15镜'}).json()['工程']
        cmd = lambda name, args, src='Peter': cl.post('/cmd', json={'dir': pdir, 'cmd': name, 'args': args, 'source': src}).json()

        def job(args, src='Peter'):
            j = cl.post('/job', json={'dir': pdir, 'type': 'hand', 'source': src, 'args': args}).json()
            while j['state'] in ('queued', 'running'): j = cl.get(f"/job/{j['id']}/wait", params={'timeout': 10}).json()
            return j
        cmd('box_add', {'orient': '横', 'rect': [0, 0, 320]})
        b = cmd('stroke_add', {'frame': 4, 'box': 1, 'color': '绿', 'stroke': _stroke([[80, 60], [80, 120]], r=16)})['颜色块']
        j = job({'block': b}, 'Claude')
        assert j['state'] == 'done', j.get('error')
        P = server.E.open(pdir)
        c = P.data['导出框'][0]['颜色块'][0]
        assert c['遮罩']['引用'] == [f'手画{b}#遮罩'] and c['手画']['跟踪']['素材'] == f'手画{b}' and not hm.stale(c)
        rec = next(a for a in P.data['素材'] if a['名字'] == f'手画{b}')
        assert rec['裁切'] == [0, 0, 320, 180] and rec['帧数'] == N
        M = np.load(P.path(rec['文件']))
        drawn = hm.prompt_mask(c['手画'], 4, P.path)
        assert (M[4, 0] == drawn).all()                                    # 提示帧 = 画的形状（不是 SAM 的低分辨率版）
        assert (M[10, 0] > 127).sum() == (drawn > 0).sum() and np.nonzero(M[10, 0])[1].min() == np.nonzero(drawn)[1].min() + 6 * DX
        assert (M[0, 0] > 127).any()                                       # 往前也传了
        hist = cl.get('/project/history', params={'dir': pdir}).json()
        assert hist[-1]['命令'] == 'hand_track_apply' and hist[-1]['来源'] == 'Claude'
        # 导出跟着形状走：每帧往右 DX 像素（导出放大 6 倍）
        a = export.job_args(P, 1, 'H3')
        assert not any('手画' in w for w in a['警告'])
        cx = {n: _centroid_x(al[b]) for n, _, al in export.painted_frames(a, say=lambda s: None) if n in (4, 5, 12)}
        assert abs(cx[5] - cx[4] - 6 * DX) < 0.5 and abs(cx[12] - cx[4] - 6 * 8 * DX) < 0.5
        # 修正帧：第 12 帧在跟踪结果上把胳膊中间擦断 → 底 = 那次跟踪的文件；旧了 → 警告；界面上这一帧显示新形状
        x12 = np.nonzero(M[12, 0])[1]; xm = (x12.min() + x12.max()) / 2 + 0.5
        r = cmd('stroke_add', {'frame': 12, 'block': b, 'stroke': _stroke([[xm - 20, 90], [xm + 20, 90]], r=40, erase=True)})
        assert r['提示帧'] == [4, 12] and r['跟踪旧了'] and P.data['导出框'][0]['颜色块'][0]['手画']['旧了']
        e12 = P.data['导出框'][0]['颜色块'][0]['手画']['提示帧']['12']
        assert e12['底'] == {'文件': rec['文件'], '帧': 12, '裁切': [0, 0, 320, 180]}
        assert any('改过笔画' in w for w in export.job_args(P, 1, 'H3')['警告'])
        png, crop = block_alpha_png(P, b, 12)
        shown = cv2.imdecode(np.frombuffer(png, np.uint8), cv2.IMREAD_GRAYSCALE)
        assert shown.shape == (180, 320) and crop == [0, 0, 320, 180] and shown[90, int(xm)] == 0   # 新形状：中间擦断了（外扩后也连不上）
        old = cv2.imdecode(np.frombuffer(block_alpha_png(P, b, 13)[0], np.uint8), cv2.IMREAD_GRAYSCALE)
        assert old[90, int(xm) + DX] == 255                                 # 别的帧还是跟踪结果
        r = cl.get('/block/mask', params={'dir': pdir, 'block': b, 'n': 12})
        assert r.status_code == 200 and r.headers['X-Crop'] == '0,0,320,180'
        assert frame_png(P, 'paint', 12, max_side=400)[:4] == b'\x89PNG'
        # 重跟：两个提示帧都给 SAM；第 12 帧起按修过的形状
        j = job({'block': b}); assert j['state'] == 'done', j
        c = P.data['导出框'][0]['颜色块'][0]
        M2 = np.load(P.path(next(a for a in P.data['素材'] if a['名字'] == f'手画{b}')['文件']))
        assert not hm.stale(c) and M2[13, 0, 90, int(xm) + DX] == 0 and M2[11, 0, 90, int(xm) - DX] > 0
        assert (M[12] == np.load(P.path(rec['文件']))[12]).all()         # 第一次的文件还在（修正帧的底）
        # 撤销重跟 → 回到第一次跟踪 + 修正帧（旧了）
        cmd('undo', {})
        c = P.data['导出框'][0]['颜色块'][0]
        assert hm.stale(c) and next(a for a in P.data['素材'] if a['名字'] == f'手画{b}')['文件'] == rec['文件']
        bad = cl.post('/job', json={'dir': pdir, 'type': 'hand', 'args': {'block': 99}})
        assert bad.status_code == 400
    for P in server.E.projects.values(): P.close()


def test_track_model_choice(tmp_path, orig, fake_sam):
    """手画遮罩的跟踪模型（用户 10-21 定 大 = large、中 = base_plus、小 = small）：block_set model 记在手画里，
    跟踪任务用对应的权重和配置；没装的、不认识的拒绝。"""
    P = _proj(tmp_path, orig)
    b = P.apply('stroke_add', {'frame': 5, 'box': 1, 'color': '绿', 'stroke': _stroke([[100, 80], [140, 90]], r=20)})['颜色块']
    a = hm.job_args(P, b, 'j0')
    assert a['模型名'] == '大' and a['模型文件'].endswith('sam2.1_hiera_large.pt') and a['配置'].endswith('sam2.1_hiera_l.yaml')
    P.apply('block_set', {'block': b, 'model': '中'})
    assert P.data['导出框'][0]['颜色块'][0]['手画']['模型'] == '中'
    with pytest.raises(ProjectError, match='没装 SAM 2.1 中模型'): hm.job_args(P, b, 'j1')
    (fake_sam / 'sam2' / 'checkpoints' / 'sam2.1_hiera_base_plus.pt').write_text('假的')
    a = hm.job_args(P, b, 'j2')
    assert a['模型名'] == '中' and a['模型文件'].endswith('sam2.1_hiera_base_plus.pt') and a['配置'].endswith('sam2.1_hiera_b+.yaml')
    P.apply('block_set', {'block': b, 'model': '小'})
    (fake_sam / 'sam2' / 'checkpoints' / 'sam2.1_hiera_small.pt').write_text('假的')
    assert hm.job_args(P, b, 'j3')['配置'].endswith('sam2.1_hiera_s.yaml')
    with pytest.raises(ProjectError, match='模型只能是'): P.apply('block_set', {'block': b, 'model': '微'})
    P.apply('undo'); P.apply('undo')                                          # 拒绝的那次没进撤销栈：撤两步就回到没选模型
    assert '模型' not in P.data['导出框'][0]['颜色块'][0]['手画']


def test_progress_with_tqdm_prefix(tmp_path, orig, fake_sam):
    """SAM 2 的 tqdm 进度条粘在 @progress 前面时也要读出进度（用户 10-21：跟踪时进度条一直 0%）。"""
    from xiufu import sam
    P = _proj(tmp_path, orig)
    b = P.apply('stroke_add', {'frame': 5, 'box': 1, 'color': '绿', 'stroke': _stroke([[100, 80], [140, 90]], r=20)})['颜色块']
    a = hm.job_args(P, b, 'jp')
    got = []
    sam.run(a, progress=lambda d, t: got.append((d, t)), say=lambda s: None)
    n = N
    mids = [d for d, t in got if n < d < 4 * n]          # 抽帧之后、跟完之前的进度（以前全被当成日志行吞掉）
    assert mids and all(t == 4 * n for _, t in got)


def test_hand_points_and_anchor_tether(tmp_path, orig, fake_sam):
    """手动选跟踪点（正点 + 排除点）与光流锚点防跑飞栓绳：自动砍掉飞去旁人身上的孤岛与背景暴涨渗漏。"""
    P = _proj(tmp_path, orig)
    r = P.apply('hand_point_add', {'frame': 0, 'box': 1, 'color': '绿', 'point': [90, 80]})
    b = r['颜色块']
    assert r['新建'] and r['正点数'] == 1
    P.apply('hand_point_add', {'frame': 0, 'block': b, 'point': [140, 80], 'neg': True})
    a = hm.job_args(P, b, 'jpt')
    assert a['提示'][0]['pos'] == [[90.0, 80.0]] and a['提示'][0]['neg'] == [[140.0, 80.0]]

    # 构造 4 帧灰度纹理图 + 带飞散孤岛的遮罩 M，验证锚点防跑飞栓绳只保留锚点所在连通域
    fdir = tmp_path / 'fdir'; fdir.mkdir()
    for i in range(4):
        im = np.full((120, 200), 40, np.uint8)
        cv2.rectangle(im, (40 + i * 4, 40), (70 + i * 4, 70), 210, -1)
        cv2.circle(im, (55 + i * 4, 55), 6, 90, -1)
        cv2.imwrite(str(fdir / f'{i:05d}.jpg'), im)
    M = np.zeros((4, 1, 120, 200), np.uint8)
    for i in range(4):
        M[i, 0, 40:70, 40 + i * 4:70 + i * 4] = 255       # 真实目标（跟锚点走）
        if i >= 1:
            M[i, 0, 10:35, 150:190] = 255                  # 跑飞到旁人身上的孤岛
    fixed = hm._apply_anchor_tether(M, str(fdir), [[0, [55.0, 55.0]]], [], [0], say=lambda s: None)
    assert fixed == 3
    for i in range(1, 4):
        assert M[i, 0, 55, 55 + i * 4] > 127              # 目标保留
        assert M[i, 0, 20, 170] == 0                       # 飞散孤岛被彻底砍除


def test_exclusion_point_first_without_green(tmp_path, orig, fake_sam):
    """按住 ⇧ 点排除点不需要先有绿点：新建遮罩可以先点红点；只有红点时跟踪会提示再点绿点，补上绿点后正常出提示。"""
    from xiufu.project import ProjectError
    P = _proj(tmp_path, orig)
    r = P.apply('hand_point_add', {'frame': 0, 'box': 1, 'color': '绿', 'point': [140, 80], 'neg': True})
    b = r['颜色块']
    assert r['新建'] and r['正点数'] == 0 and r['排除点数'] == 1
    with pytest.raises(ProjectError, match='绿色跟踪点'):
        hm.job_args(P, b, 'jneg')
    P.apply('hand_point_add', {'frame': 0, 'block': b, 'point': [90, 80]})
    a = hm.job_args(P, b, 'jneg2')
    assert a['提示'][0]['pos'] == [[90.0, 80.0]] and a['提示'][0]['neg'] == [[140.0, 80.0]]
    # 另一帧只点红点：不单独当提示帧，只当排除锚点
    P.apply('hand_point_add', {'frame': 5, 'block': b, 'point': [30, 30], 'neg': True})
    a = hm.job_args(P, b, 'jneg3')
    assert [p['frame'] for p in a['提示']] == [0]
    assert [5, [30.0 - a['裁切'][0], 30.0 - a['裁切'][1]]] in a['负锚点']
