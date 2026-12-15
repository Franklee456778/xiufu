"""工序、素材（0.5）：命令（加改删挪、撤销、引用检查）、合成设置、自带四道工序的效果、试验工序、带步骤的样张。
现做测试视频：原片 = testsrc2；补丁 = 原片在替换区里改过（涂一块红、一块绿、整体加一点低频偏色）。跑：uv run pytest -q"""
import os, subprocess

import numpy as np
import pytest

from xiufu.compose import frames, 任务
from xiufu.project import Project, ProjectError

W, H, N = 320, 180, 24
R = [80, 40, 240, 150]          # 替换区
RED = (100, 60, 140, 100)       # 补丁里涂红（「头」：要盖回原片）
GREEN = (180, 60, 210, 90)      # 补丁里涂绿（「补丁自己的话筒」：要抹掉）


def _enc(path, gen):
    p = subprocess.Popen(['ffmpeg', '-v', 'error', '-y', '-f', 'rawvideo', '-pix_fmt', 'rgb48le', '-s', f'{W}x{H}', '-r', '24', '-i', '-',
                          '-vf', 'scale=out_color_matrix=bt709:out_range=tv', '-c:v', 'libx264', '-qp', '0', '-pix_fmt', 'yuv444p',
                          '-color_primaries', 'bt709', '-color_trc', 'bt709', '-colorspace', 'bt709', path], stdin=subprocess.PIPE)
    for f in gen: p.stdin.write((np.clip(f, 0, 1) * 65535 + 0.5).astype(np.uint16).tobytes())
    p.stdin.close(); assert p.wait() == 0


@pytest.fixture(scope='module')
def media(tmp_path_factory):
    d = tmp_path_factory.mktemp('ops') / '第15镜'; d.mkdir()
    src = str(d / 'src.mp4')
    subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i', f'testsrc2=size={W}x{H}:rate=24', '-frames:v', str(N),
                    '-c:v', 'libx264', '-qp', '0', '-pix_fmt', 'yuv444p', src], check=True)
    orig = str(d / 'ZB_20260105_15镜.mp4')
    O = list(frames(src, W, H))
    _enc(orig, O)
    O = list(frames(orig, W, H))
    yy, xx = np.mgrid[:H, :W]
    low = (0.03 * np.cos((xx - 160) / 90) * np.cos((yy - 95) / 70)).astype(np.float32)[..., None]   # 低频偏色，最多约 7.6 色阶

    def patch_frames():
        for f in O:
            f = f.copy(); x0, y0, x1, y1 = R
            f[y0:y1, x0:x1] += low[y0:y1, x0:x1]
            f[RED[1]:RED[3], RED[0]:RED[2]] = (1, 0, 0)
            f[GREEN[1]:GREEN[3], GREEN[0]:GREEN[2]] = (0, 1, 0)
            yield f
    patch = str(d.parent / '补丁.mp4'); _enc(patch, patch_frames())
    return d, orig, patch, O


def _project(media, tmp_path):
    d, orig, patch, _ = media
    P = Project.create(str(tmp_path / '修复工程'), orig, shot='15镜')
    P.apply('patch_import', {'files': [patch], 'starts': [0]})
    P.apply('param_set', {'path': '补丁.0.变换', 'value': {'缩放': 1.0, '旋转': 0.0, 'tx': 0.0, 'ty': 0.0}})
    P.apply('param_set', {'path': '补丁.0.替换区', 'value': [R]})
    P.apply('param_set', {'path': '补丁.0.调色', 'value': {'方式': '无'}})
    P.apply('param_set', {'path': '工作区', 'value': [0, 0, W, H]})
    m = np.zeros((N, 2, 80, 140), np.uint8)               # 遮罩素材：裁切 [80,40,140,80]；对象 0 = 红块，1 = 绿块
    m[:, 0, RED[1] - 40:RED[3] - 40, RED[0] - 80:RED[2] - 80] = 255
    m[:, 1, GREEN[1] - 40:GREEN[3] - 40, GREEN[0] - 80:GREEN[2] - 80] = 255
    np.save(str(tmp_path / 'm.npy'), m)
    return P


def _render(P, trace=False, out=None):
    T = 任务(P.compose_cfg(), say=lambda s: None)
    if trace:
        T.trace = {}
        return T.run('test', want=[5], out=out)
    T.prepare()
    return [T.compose(oc, n)[0] for n, (_, oc) in enumerate(T.orig_frames()) if n < N]


def test_commands(media, tmp_path):
    P = _project(media, tmp_path)
    cfg0 = P.compose_cfg()
    assert not {'工序', '素材', '工程'} & set(cfg0) and P.data['格式'] == 2      # 没有工序：合成设置和以前一样
    with pytest.raises(ProjectError, match='没有这种工序'): P.apply('op_add', {'kind': '不存在'})
    with pytest.raises(ProjectError, match='没有这些参数'): P.apply('op_add', {'kind': '抹掉', 'params': {'乱写': 1}})
    with pytest.raises(ProjectError, match='没有叫'): P.apply('op_add', {'kind': '抹掉', 'params': {'遮罩': ['块#0']}})
    with pytest.raises(ProjectError, match='对不上'):
        P.apply('asset_add', {'name': '块', 'file': str(tmp_path / 'm.npy'), 'crop': [80, 40, 100, 80], 'objects': ['红', '绿']})
    r = P.apply('asset_add', {'name': '块', 'file': str(tmp_path / 'm.npy'), 'crop': [80, 40, 140, 80], 'objects': ['红', '绿']})
    assert r['帧数'] == N and P.data['格式'] == 3
    with pytest.raises(ProjectError, match='没有对象'): P.apply('op_add', {'kind': '抹掉', 'params': {'遮罩': ['块#蓝']}})
    a = P.apply('op_add', {'kind': '抹掉', 'params': {'遮罩': ['块#绿']}, 'note': '测试'})['工序']
    b = P.apply('op_add', {'kind': '盖回原片', 'params': {'遮罩': ['块#0'], '外扩': 2}})['工序']
    c = P.apply('op_add', {'kind': '分区羽化', 'params': {'羽化': [[0, 4], [180, 20]]}, 'index': 0})['工序']
    assert [o['编号'] for o in P.data['工序']] == [c, a, b]
    P.apply('op_set', {'op': b, 'params': {'外扩': None, '羽化': 2.0}})
    assert P.data['工序'][2]['参数'] == {'遮罩': ['块#0'], '羽化': 2.0}
    P.apply('op_move', {'op': c, 'index': 2})
    assert [o['编号'] for o in P.data['工序']] == [a, b, c]
    P.apply('op_set', {'op': a, 'enabled': False})
    cfg = P.compose_cfg()
    assert [o['编号'] for o in cfg['工序']] == [b, c] and os.path.isabs(cfg['素材'][0]['文件']) and cfg['工程'] == P.dir
    with pytest.raises(ProjectError, match='还在用'): P.apply('asset_remove', {'name': '块'})
    P.apply('op_remove', {'op': c})
    P.apply('undo', {})
    assert [o['编号'] for o in P.data['工序']] == [a, b, c]
    with pytest.raises(ProjectError, match='软件维护'): P.apply('param_set', {'path': '工序', 'value': []})
    P.apply('param_set', {'path': '补丁.0.停用', 'value': True})
    assert P.compose_cfg()['补丁'] == []                         # 有工序：补丁可以都停用（只用工序改原片）


def test_keep_erase_feather(media, tmp_path):
    _, _, _, O = media
    P = _project(media, tmp_path)
    P.apply('asset_add', {'name': '块', 'file': str(tmp_path / 'm.npy'), 'crop': [80, 40, 140, 80], 'objects': ['红', '绿']})
    base = _render(P)
    x0, y0, x1, y1 = RED
    assert base[5][y0 + 3:y1 - 3, x0 + 3:x1 - 3, 1].max() < 0.05           # 没工序：补丁的红块在
    P.apply('op_add', {'kind': '抹掉', 'params': {'遮罩': ['块#绿'], '外扩': 2}})
    P.apply('op_add', {'kind': '盖回原片', 'params': {'遮罩': ['块#红'], '软边限制': None, '外扩': 2, '羽化': 1.0}})
    out = _render(P)
    for n in (0, 5, 23):
        assert np.abs(out[n][y0 + 4:y1 - 4, x0 + 4:x1 - 4] - O[n][y0 + 4:y1 - 4, x0 + 4:x1 - 4]).max() < 1e-6   # 红块里 = 原片
        gx0, gy0, gx1, gy1 = GREEN
        g = out[n][gy0 + 3:gy1 - 3, gx0 + 3:gx1 - 3]
        assert (g[..., 1] - g[..., 0]).mean() < 0.5                             # 绿块抹掉了（不再是纯绿）
    assert np.abs(out[5][:, :70] - base[5][:, :70]).max() < 1e-6               # 遮罩、替换区外不动
    # 分区羽化：上面窄、下面宽
    T0 = 任务(P.compose_cfg(), say=lambda s: None)
    P.apply('op_add', {'kind': '分区羽化', 'params': {'羽化': [[40, 2], [150, 30]]}, 'index': 0})
    T1 = 任务(P.compose_cfg(), say=lambda s: None)
    a0, a1 = T0.patches[0].alpha[..., 0], T1.patches[0].alpha[..., 0]
    assert a1[30, 160] < 0.05 and a1[165, 160] > 0.3 and a0[165, 160] < 0.05   # 上边羽化 2：离替换区 10px 已是 0；下边羽化 30：15px 外还有


def test_lowfreq(media, tmp_path):
    _, _, _, O = media
    P = _project(media, tmp_path)
    P.apply('asset_add', {'name': '块', 'file': str(tmp_path / 'm.npy'), 'crop': [80, 40, 140, 80], 'objects': ['红', '绿']})
    P.apply('param_set', {'path': '补丁.0.替换区', 'value': [[80, 40, 240, 150]]})
    x0, y0, x1, y1 = 150, 105, 230, 145          # 看的地方：替换区里、红绿块外
    err = lambda out: np.mean([np.abs(out[n][y0:y1, x0:x1] - O[n][y0:y1, x0:x1]).mean() for n in range(N)]) * 255
    before = err(_render(P))
    P.apply('op_add', {'kind': '低频校正', 'params': {'方法': '多帧', '取样行': [None, None], '作用行': None, '红绿差小于': None,
                                                     '原片亮度大于': None, '尺度': [2, 5], '缩小': 4}})
    after = err(_render(P))
    assert before > 3 and after < before * 0.4, (before, after)


def test_experimental_op_and_steps(media, tmp_path, monkeypatch):
    from xiufu import ops
    monkeypatch.setenv('XIUFU_TRUST_FILE', str(tmp_path / 'trusted_ops.json'))
    P = _project(media, tmp_path)
    os.makedirs(P.path('工序'))
    with open(P.path('工序/加亮.py'), 'w') as f:
        f.write('from xiufu.ops import Op\n\n'
                'class 工序(Op):\n    阶段 = "补丁"\n    说明 = "测试：补丁整体加亮"\n    参数说明 = {"量": (0.1, "加多少")}\n\n'
                '    def 补丁(self, P, oc, p, n):\n        self.evidence(量=p * 0 + self.p["量"])\n        return p + self.p["量"]\n')
    base = _render(P)
    r_add = P.apply('op_add', {'kind': '工程:加亮', 'params': {'量': 0.2}})
    assert r_add['已信任'] is False and any('未确认信任' in s for s in P.problems())
    ops.trust_file(P.path('工序/加亮.py'), r_add['sha256'])
    cfg = P.compose_cfg()
    assert len(cfg['工序'][0]['代码']['sha256']) == 64
    out = _render(P)
    assert abs(float((out[5][60:130, 100:220] - base[5][60:130, 100:220]).mean()) - 0.2) < 1e-4
    # 带步骤的样张：合成后阶段的工序每道一张
    P.apply('asset_add', {'name': '块', 'file': str(tmp_path / 'm.npy'), 'crop': [80, 40, 140, 80], 'objects': ['红', '绿']})
    no = P.apply('op_add', {'kind': '盖回原片', 'params': {'遮罩': ['块#红']}})['工序']
    d = str(tmp_path / '样张')
    _render(P, trace=True, out=d)
    assert os.path.exists(f'{d}/f005_步{no}.png') and os.path.exists(f'{d}/f005_证据{no}_盖回范围.png')


def test_version_skip(media, tmp_path):
    P = _project(media, tmp_path)
    r = P.apply('version_add', {'file': '成片/x_V8.mp4', 'V': 8})
    assert r['V'] == 8 and P.data['计数']['成片'] == 8
    assert P.apply('version_add', {'file': '成片/x_V9.mp4'})['V'] == 9


def test_recolor_without_patch(media, tmp_path):
    """换色：没有补丁、只用工序改原片；半分辨率遮罩（倍数 2）；给目标颜色自动量系数。"""
    _, orig, _, O = media
    P = Project.create(str(tmp_path / '修复工程'), orig, shot='15镜')
    P.apply('param_set', {'path': '工作区', 'value': [0, 0, W, H]})
    m = np.zeros((N, 2, 40, 70), np.uint8)                 # 裁切 [80,40,140,80]，倍数 2
    m[:, 0, 10:30, 10:60] = 255                            # 「衣服」：原片 [100,60,200,100]
    m[:, 1, 15:25, 30:40] = 255                            # 挡在前面的「贝斯」：原片 [140,70,160,90]
    np.save(str(tmp_path / 'h.npy'), m)
    with pytest.raises(ProjectError, match='对不上'):
        P.apply('asset_add', {'name': '人', 'file': str(tmp_path / 'h.npy'), 'crop': [80, 40, 140, 80], 'objects': ['衣服', '贝斯']})
    P.apply('asset_add', {'name': '人', 'file': str(tmp_path / 'h.npy'), 'crop': [80, 40, 140, 80], 'objects': ['衣服', '贝斯'], 'scale': 2})
    assert P.problems() == ['还没有导入补丁']
    P.apply('op_add', {'kind': '换色', 'params': {'对象': [{'遮罩': '人#衣服', '目标': [40, 160, 60], '扣掉': ['人#贝斯']}],
                                                  '去碎块': 10, '高光压缩': None}})
    assert P.problems() == []
    from xiufu.ops.recolor import lin
    T = 任务(P.compose_cfg(), say=lambda s: None); T.prepare()
    G = T.ops[0].G[0]
    pick = [0, 4, 8, 12, 15, 19, 23]                                                  # 取样帧数 7
    import cv2
    op = T.ops[0]
    hard = lambda n: np.pad(cv2.resize(cv2.erode(op.hard(n, 0), np.ones((5, 5), np.uint8)), (140, 80), interpolation=cv2.INTER_NEAREST),
                            ((40, H - 120), (80, W - 220))) > 0
    src = np.median(np.concatenate([lin(O[n][hard(n)]) for n in pick]), 0)
    assert np.allclose(G, lin(np.float32([40, 160, 60]) / 255) / src, rtol=1e-4)     # 系数 = 目标 / 视频里衣服的中位
    out = [T.compose(oc, n)[0] for n, (_, oc) in enumerate(T.orig_frames()) if n < N]
    inside = np.zeros((H, W), bool); inside[72:88, 112:126] = True; inside[72:88, 174:188] = True     # 离遮罩边、贝斯 ≥ 10 像素
    assert np.allclose(lin(out[5][inside]), np.clip(lin(O[5][inside]) * G, 0, 1), atol=1e-4, rtol=1e-4)   # 衣服里 = 原片 × 系数（线性光）
    tol = 2e-3                                   # 裁切框里都过一遍 线性光→sRGB，float32 来回有约 1e-3 的误差（原脚本一样）
    assert np.abs(out[5][72:88, 144:156] - O[5][72:88, 144:156]).max() < tol           # 挡在前面的不动
    assert np.abs(out[5][:, :70] - O[5][:, :70]).max() < 1e-6 and np.abs(out[5][125:] - O[5][125:]).max() < 1e-6   # 裁切框外一点不动


def test_mask_block_export(media, tmp_path):
    """按遮罩涂的颜色块：导出画面里遮罩形状涂成纯色（补洞、外扩），档案逐帧记外接框；不能打关键帧。"""
    from xiufu import export
    _, orig, _, O = media
    P = Project.create(str(tmp_path / '修复工程'), orig, shot='15镜')
    m = np.zeros((N, 1, 80, 140), np.uint8)
    for n in range(N): m[n, 0, 20:60, 10 + n:60 + n] = 255; m[n, 0, 35:40, 30 + n:35 + n] = 0     # 一块往右走的「衣服」，中间有个洞
    np.save(str(tmp_path / 'c.npy'), m)
    P.apply('asset_add', {'name': '衣服', 'file': str(tmp_path / 'c.npy'), 'crop': [80, 40, 140, 80], 'objects': ['衣']})
    P.apply('box_add', {'orient': '横', 'rect': [0, 0, 320]})
    with pytest.raises(ProjectError, match='引用'): P.apply('block_add', {'box': 1, 'color': '绿', 'mask': {}})
    r = P.apply('block_add', {'box': 1, 'color': '绿', 'mask': {'引用': ['衣服#衣'], '外扩': 2, '羽化': 0}})
    assert r['外接框'] == [87, 57, 79, 46]
    with pytest.raises(ProjectError, match='关键帧'): P.apply('key_set', {'block': r['颜色块'], 'frame': 3, 'rect': [0, 0, 5, 5]})
    a = export.job_args(P, 1, 'H3')
    log = {r['颜色块']: []}
    for n, img, al in export.painted_frames(a, log, say=lambda s: None):
        s = 1920 / 320                                       # 导出 1920×1080，放大 6 倍
        cy, cx = int((40 + 37) * s), int((80 + 32 + n) * s)  # 洞的中间：补洞后也涂
        assert np.abs(img[cy, cx] - [0, 1, 0]).max() < 1e-6
        import cv2
        up = cv2.resize(O[n], (1920, 1080), interpolation=cv2.INTER_CUBIC)
        assert np.abs(img[:200, :400] - up[:200, :400]).max() < 1e-6        # 远处 = 原片放大，不动
    assert log[r['颜色块']][0]['框'] is not None and len(log[r['颜色块']]) > 1   # 逐帧外接框在变


def test_audio_from_video(media, tmp_path):
    """换音频时给视频：只把音轨原样提出来存进 工程/音频/，画面不要。"""
    import subprocess
    _, orig, _, _ = media
    P = Project.create(str(tmp_path / '修复工程'), orig, shot='15镜')
    v = str(tmp_path / '带声音的视频.mp4')
    subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i', 'testsrc2=size=160x90:rate=24', '-f', 'lavfi', '-i',
                    'sine=frequency=440:sample_rate=48000', '-t', '1', '-c:v', 'libx264', '-c:a', 'aac', v], check=True)
    r = P.apply('audio_set', {'file': v, 'start': 0.5})
    f = r['从视频提取']
    assert f.startswith(P.path('音频')) and f.endswith('.m4a') and P.data['音频'] == f and P.data['音频起点'] == 0.5
    from xiufu.media import audio_streams, has_video
    assert audio_streams(f) and not has_video(f)
    w = str(tmp_path / '纯音频.wav')
    subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i', 'sine=frequency=440:sample_rate=48000', '-t', '1', w], check=True)
    assert 'from' not in P.apply('audio_set', {'file': w}) and P.data['音频'] == w     # 本来就是音频：直接用


def test_highlight_ring_dark_hair_guard_and_escape_hatch(media, tmp_path):
    """1) 高亮窄跨度外圈拟合增益+偏移时，斜率范围与跨度护栏防止暗部黑发偏色；
    2) 纯数据逃生舱：外部软 Alpha 替换区遮罩 (.npy) 与 DTW 逐帧帧映射直通合成与单帧预览。"""
    from xiufu import auto
    _, orig, patch, O = media
    # 1. 验证 auto.pick_color_mode 在高亮窄跨度背景（0.72~0.78）+ 核心区黑发（0.04）时回退或锁紧斜率
    om = np.full((H, W), 0.75, np.float32)
    om += np.linspace(-0.02, 0.02, W, dtype=np.float32)[None, :]
    core = np.zeros((H, W), bool); core[50:120, 100:200] = True
    om[core] = 0.04
    an = {'gain': 1.04, 'om': om, 'ok': np.ones((H, W), bool)}
    c_mode, note = auto.pick_color_mode(an, core, [[90, 40, 210, 130]], {'外圈': [10, 28]}, 6, 0, 0)
    assert c_mode['方式'] == '只偏移' and note and '跨度' in note
    an2 = {'gain': 1.12, 'om': om, 'ok': np.ones((H, W), bool)}
    c_mode2, _ = auto.pick_color_mode(an2, core, [[90, 40, 210, 130]], {'外圈': [10, 28]}, 6, 0, 0)
    assert c_mode2['方式'] == '增益+偏移' and '斜率范围' in c_mode2

    # 2. 验证外部软 Alpha 替换区遮罩 + DTW 帧映射（无需试验工序、无需矩形替换区）
    P = Project.create(str(tmp_path / '逃生舱工程'), orig, shot='15镜')
    P.apply('patch_import', {'files': [patch], 'starts': [0]})
    P.apply('param_set', {'path': '补丁.0.变换', 'value': {'缩放': 1.0, '旋转': 0.0, 'tx': 0.0, 'ty': 0.0}})
    P.apply('param_set', {'path': '工作区', 'value': [0, 0, W, H]})
    soft = np.zeros((N, 1, 80, 140), np.uint8)
    soft[:, 0, 20:60, 20:60] = 255
    np.save(str(tmp_path / 'soft.npy'), soft)
    P.apply('asset_add', {'name': '外部软遮罩', 'file': str(tmp_path / 'soft.npy'), 'crop': [80, 40, 140, 80], 'objects': ['主头']})
    P.apply('param_set', {'path': '补丁.0.替换区遮罩', 'value': '外部软遮罩#主头'})
    P.apply('param_set', {'path': '补丁.0.调色', 'value': {'方式': '增益+偏移', '斜率范围': [0.97, 1.03], '最小跨度': 0.16}})
    fmap = [min(N - 1, max(0, i // 2)) for i in range(N)]
    P.apply('param_set', {'path': '补丁.0.段.0.帧映射', 'value': fmap})
    assert P.problems() == []
    T = 任务(P.compose_cfg(), say=lambda s: None); T.prepare()
    fr10 = T.compose(O[10], 10)[0]
    fr10_one = T.compose_one(10)
    assert np.abs(fr10 - fr10_one).max() < 1e-5
    # 软遮罩内（[100..140, 60..100]，落在 RED 区）换成补丁红块，软遮罩外（GREEN 区 [180..210, 60..90]）保留原片！
    assert fr10[80, 120, 0] > 0.9 and fr10[80, 120, 1] < 0.1
    assert np.abs(fr10[75, 195] - O[10][75, 195]).max() < 1e-5
