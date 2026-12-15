"""提升画质（upscale.py / depth.py / platforms.py）和补丁时间（patch_range）：
平台规格表（分段、Seedance 平台时长取整、别名）；模糊档换算；深度放大保常数和直线；合成和旧脚本 gen_small_depth_02.py 的公式逐位相同；
假深度程序 + 假人脸关键点走真引擎任务（人头模糊 / 全帧深度 / 范围 / 超 30 秒分段 / 记录 / 撤销）；补丁范围、整体挪帧、撤销。
真模型的复现验收（4场02镜）见 README「提升画质」。跑：uv run pytest -q tests/test_upscale.py"""
import json, math, os, subprocess

import numpy as np
import pytest
import cv2

from xiufu import depth, platforms, upscale


# ---------- 平台规格表 ----------
def test_platform_table():
    sp = platforms.seg_plan
    assert sp(0, 553, '24/1', 'H3') == [[0, 553]]
    assert sp(0, 360, '24/1', 'Flow') == [[0, 192], [144, 336], [288, 360]]
    assert sp(0, 768, '24/1', 'Seedance2.5') == [[0, 768]]                          # 默认整条
    assert sp(0, 336, '24/1', 'SD2.5', cuts='6') == [[0, 144], [144, 336]]          # 14s 填 6s → 6s + 8s
    assert sp(0, 336, '24/1', 'Flow', cuts='6') == [[0, 192], [144, 336]]           # Flow 自动留 2s 重叠
    ps = platforms.platform_seconds
    assert ps(552, '24/1', 'SD2.5') == 23 and ps(634, '24/1', 'SD2.5') == 27 and ps(553, '24/1', 'SD2.5') == 24   # 23.0→23、26.4→27
    assert ps(552, '24/1', 'Flow') == 23.0
    with pytest.raises(ValueError): platforms.name_of('Kling')
    from xiufu import boxes
    assert boxes.seg_plan(0, 553, '24/1', 'Flow') == sp(0, 553, '24/1', 'Flow') and 'Seedance2.5' in boxes.PLATFORMS


# ---------- 模糊档、设置 ----------
def test_sigma_levels():
    assert upscale.sigma_of(7, 768) == pytest.approx(5.0)
    assert upscale.sigma_of(7, 1080) == pytest.approx(7.03125)
    assert upscale.sigma_of(0, 720) == 0
    s, der = upscale.check(upscale.merged({'模糊档': 7}), 1280, 720, 552)
    assert der['模糊σ'] == pytest.approx(5 * 720 / 768, abs=1e-4) and der['羽化σ'] == pytest.approx(12 * 720 / 768, abs=1e-4)
    s, der = upscale.check(upscale.merged({'模糊σ': 5.0, '羽化σ': 12, '范围': [10, 99]}), 1280, 720, 552)
    assert der['模糊σ'] == 5 and der['羽化σ'] == 12 and (der['入点'], der['出点'], der['帧数']) == (10, 99, 90) and '7.5' in der['档位说明']
    for bad in ({'模糊档': 11}, {'路线': '乱写'}, {'范围': [5, 600]}, {'没这项': 1}, {'平台': 'Kling'}):
        with pytest.raises((upscale.UpscaleError, ValueError)): upscale.check(upscale.merged(bad), 1280, 720, 552)
    m = upscale.merged({'深度': {'高分位': 90}}, {'深度': {'平滑': 0}})
    assert m['深度'] == {'低分位': 2.0, '高分位': 90, '平滑': 0, '上限': 1.13}


# ---------- 深度放大、合成公式 ----------
def test_upsampler_constant_and_reference():
    """放大：常数不变；和逐点按 torch bicubic 定义（A=−0.75、半像素对齐、边界下标夹住）算的结果一致。
    （和真 torch MPS 的对照 11-27 实测最大差 9e-6，见 README。）"""
    U = depth.Upsampler(9, 16, 180, 320)
    assert np.abs(U(np.full((9, 16), 3.25, np.float32)) - 3.25).max() < 1e-5
    rng = np.random.default_rng(0); x = rng.random((9, 16)).astype(np.float64)

    def w(t, A=-0.75):
        t = abs(t)
        return ((A + 2) * t - (A + 3)) * t * t + 1 if t <= 1 else ((A * t - 5 * A) * t + 8 * A) * t - 4 * A if t < 2 else 0.0

    def ref(i, j):
        ry, rx = (i + 0.5) * 9 / 180 - 0.5, (j + 0.5) * 16 / 320 - 0.5
        y0, x0 = int(np.floor(ry)), int(np.floor(rx))
        return sum(w(ry - (y0 + a)) * w(rx - (x0 + b)) * x[min(max(y0 + a, 0), 8), min(max(x0 + b, 0), 15)]
                   for a in range(-1, 3) for b in range(-1, 3))
    out = U(x.astype(np.float32))
    for i, j in [(0, 0), (5, 7), (90, 160), (179, 319), (37, 301), (120, 3)]:
        assert abs(out[i, j] - ref(i, j)) < 1e-5


def test_composite_matches_old_script():
    """和 gen_small_depth_02.py 的公式逐位相同（float64 的 lo/hi、截成整数、椭圆取整、羽化、σ 模糊）。"""
    rng = np.random.default_rng(3)
    H, W = 90, 160
    rgb = rng.integers(0, 256, (H, W, 3), np.uint8)
    d = rng.random((H, W)).astype(np.float32) * 5
    lo, hi = np.float64(0.37), np.float64(4.1)
    old_du = (np.clip((d - lo) / max(hi - lo, 1e-6), 0.0, 1.13) / 1.13 * 255.0).astype(np.uint8)
    du = upscale.depth_u8(d, lo, hi, 1.13)
    assert (du == old_du).all()
    tr = [np.array([[60.4, 40.6, 20.5, 25.2]])]
    m = np.zeros((H, W), np.float32)
    cv2.ellipse(m, (60, 41), (20, 25), 0, 0, 360, 1.0, -1)
    m = cv2.GaussianBlur(m, (0, 0), sigmaX=12.0, sigmaY=12.0)
    assert (upscale.head_mask(tr, 0, W, H, 12.0) == m).all()
    bl = cv2.GaussianBlur(rgb, (0, 0), sigmaX=5.0, sigmaY=5.0)
    old = (bl.astype(np.float32) * m[:, :, None] + cv2.cvtColor(old_du, cv2.COLOR_GRAY2BGR).astype(np.float32) * (1.0 - m[:, :, None])).astype(np.uint8)
    assert (upscale.composite(rgb, du, m, 5.0) == old).all()
    assert (upscale.composite(rgb, du, None, 5.0) == np.repeat(du[:, :, None], 3, 2)).all()


def test_false_faces_dropped():
    f = [[10, 10, 50, 50, 1, 0.25, 0.3, 0.0], [100, 200, 30, 30, 1, 1.6, 2.1, 0.0], [5, 5, 20, 20, 0.3, 0.2, 0.2, 0.0]]
    assert upscale.real(f) == [f[0]]


# ---------- 引擎：假深度 + 假关键点走真任务 ----------
FAKE_DEPTH = r'''import json, sys, numpy as np
a = json.load(open(sys.argv[1], encoding='utf-8'))
W, H, N = a['宽'], a['高'], a['帧数']
for i in range(N):
    if len(sys.stdin.buffer.read(W * H * 3)) < W * H * 3: sys.exit('帧不够')
if a.get('深度', True):
    d = np.tile(np.linspace(0, 10, 16, dtype=np.float32), (9, 1))
    out = np.stack([d + i * 0.001 for i in range(N)])
    np.save(a['输出'], out)
print('@progress ' + json.dumps({'done': N, 'total': N}), flush=True)
print('@shape ' + json.dumps([N, 9, 16] if a.get('深度', True) else None), flush=True)
'''
FAKE_EYES = r'''import json, sys
W, H = int(sys.argv[1]), int(sys.argv[2])
while True:
    if len(sys.stdin.buffer.read(W * H * 4)) < W * H * 4: break
    print(json.dumps([[130, 50, 40, 40, 1.0, 0.3, 0.3, 0.0], [10, 140, 30, 30, 1.0, 2.0, 2.0, 0.0]]), flush=True)
'''


@pytest.fixture
def fakes(tmp_path, monkeypatch):
    dr = tmp_path / 'fake_depth.py'; dr.write_text(FAKE_DEPTH)
    ey = tmp_path / 'fake_eyes.py'; ey.write_text(FAKE_EYES)
    monkeypatch.setenv('XIUFU_DEPTH_RUNNER', str(dr)); monkeypatch.setenv('XIUFU_EYES_DETECTOR', str(ey))


def _clip(path, secs, size='320x180'):
    subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i', f'testsrc2=size={size}:rate=24', '-f', 'lavfi',
                    '-i', 'sine=frequency=440:sample_rate=48000', '-t', str(secs), '-c:v', 'libx264', '-qp', '0', '-pix_fmt', 'yuv420p',
                    '-color_primaries', 'bt709', '-color_trc', 'bt709', '-colorspace', 'bt709', '-c:a', 'aac', '-shortest', path], check=True)
    return path


def _yuv(path, W, H):
    raw = subprocess.run(['ffmpeg', '-v', 'error', '-i', path, '-map', '0:v:0', '-f', 'rawvideo', '-pix_fmt', 'yuv420p', '-'],
                         capture_output=True, check=True).stdout
    a = np.frombuffer(raw, np.uint8).reshape(-1, W * H * 3 // 2)
    return a[:, :W * H].reshape(-1, H, W), a[:, W * H:W * H * 5 // 4].reshape(-1, H // 2, W // 2)


def test_engine_upscale(tmp_path, fakes):
    from fastapi.testclient import TestClient
    from xiufu import server
    d = tmp_path / '第02镜'; d.mkdir()
    orig = _clip(str(d / 'src.mp4'), 1)
    server.E = server.Engine()
    with TestClient(server.app) as cl:
        pdir = cl.post('/project/create', json={'original': orig, 'dir': str(tmp_path / '修复工程'), 'shot': '02镜'}).json()['工程']
        cmd = lambda name, args: cl.post('/cmd', json={'dir': pdir, 'cmd': name, 'args': args, 'source': 'Claude'}).json()

        def job(args):
            j = cl.post('/job', json={'dir': pdir, 'type': 'upscale', 'source': 'Claude', 'args': args}).json()
            assert 'id' in j, j
            while j['state'] in ('queued', 'running'): j = cl.get(f"/job/{j['id']}/wait", params={'timeout': 10}).json()
            assert j['state'] == 'done', j.get('error')
            return j['result']
        assert cl.get('/platforms').json()['平台'][2]['平台'] == 'Seedance2.5'
        pl = cl.get('/upscale/plan', params={'dir': pdir}).json()
        assert pl['派生']['模糊σ'] == pytest.approx(5 * 180 / 768, abs=1e-3) and pl['段'][0]['平台时长'] == 1 and pl['音频直拷']
        # 人头模糊（Vision）：整条，音频直拷
        r = job({'params': {'模糊σ': 3.0, '羽化σ': 2.0}})
        f = r['文件'][0]
        assert os.path.basename(f).endswith('_02镜01_深度模糊.mp4') and os.path.exists(f) and os.path.exists(r['验收图'])
        rep = r['报告']
        assert rep['人头']['来源'] == 'Vision' and rep['人头']['Vision 找到的脸'] == 24 and rep['人头']['漏脸帧数'] == 0   # 手上的误检不算
        assert rep['段'][0]['平台时长'] == 1 and rep['音频'] == '原片音轨直拷'
        Y, U = _yuv(f, 320, 180)
        assert len(Y) == 24
        assert abs(int(U[5, 70, 10]) - 128) <= 1 and abs(int(U[5, 10, 150]) - 128) <= 1             # 头外：灰度（色度 128）
        Yo, Uo = _yuv(orig, 320, 180)
        assert abs(int(U[5, 35, 75]) - int(cv2.GaussianBlur(Uo[5], (0, 0), 1.5)[35, 75])) <= 6       # 头中心：原片模糊（有颜色）
        a1 = subprocess.run(['ffmpeg', '-v', 'error', '-i', f, '-map', '0:a', '-c', 'copy', '-f', 'data', '-'], capture_output=True).stdout
        a0 = subprocess.run(['ffmpeg', '-v', 'error', '-i', orig, '-map', '0:a', '-c', 'copy', '-f', 'data', '-'], capture_output=True).stdout
        assert a1 == a0
        g = cl.get('/upscale/get', params={'dir': pdir}).json()
        assert g['记录'][0]['编号'] == 1 and g['最新报告']['人头']['漏脸帧数'] == 0
        # 存设置（可撤销）+ 范围 + 全帧深度：音频截取重编
        s = cmd('upscale_set', {'params': {'路线': '全帧深度', '范围': [5, 20]}})
        assert s['派生']['帧数'] == 16
        r = job({})
        Y, U = _yuv(r['文件'][0], 320, 180)
        assert len(Y) == 16 and np.abs(U.astype(int) - 128).max() <= 1 and r['报告']['音频'].startswith('截取')
        assert os.path.basename(r['文件'][0]).endswith('_02镜02_深度视频.mp4')
        cmd('undo', {})
        P = server.E.open(pdir)
        assert '提升画质' not in P.data or not P.data['提升画质'].get('设置') and len(P.data['提升画质记录']) == 2   # 记录不随撤销回退
        assert len(P.data['提升画质记录']) == 2
        assert 'error' in cmd('upscale_set', {'params': {'模糊档': 12}}) or cl.post('/cmd', json={'dir': pdir, 'cmd': 'upscale_set',
                                                                                         'args': {'params': {'模糊档': 12}}, 'source': 'Claude'}).status_code == 400


def test_whole_head_mask_unit():
    """整头遮罩：不给 extra 时 head_mask 和以前同一个公式（逐位）；只留最大一块、按裁切贴回、外扩；和椭圆取并集再羽化。"""
    W, H = 200, 120
    tr = [np.array([[60.0, 50.0, 20.0, 25.0]])]
    m0 = np.zeros((H, W), np.float32); cv2.ellipse(m0, (60, 50), (20, 25), 0, 0, 360, 1.0, -1)
    assert np.array_equal(upscale.head_mask(tr, 0, W, H, 3.0), cv2.GaussianBlur(m0, (0, 0), sigmaX=3.0, sigmaY=3.0))
    arr = np.zeros((2, 1, 40, 50), np.uint8)
    arr[0, 0, 10:30, 20:40] = 200; arr[0, 0, 0:2, 0:2] = 9          # 一大块 + 角上碎点
    wh = {'对象': 0, '裁切': [120, 30, 50, 40], '外扩': 3}
    ex, core = upscale.whole_head(wh, arr, 0, W, H)
    assert core.sum() == 400 and core[40:60, 140:160].all() and not core[30:32, 120:122].any()      # 碎点去掉
    assert ex[37, 150] == 1 and ex[36, 150] == 0 and ex.sum() > core.sum()                          # 外扩 3
    assert upscale.whole_head(wh, arr, 1, W, H) == (None, None)                                     # 空帧
    m = upscale.head_mask(tr, 0, W, H, 3.0, ex)
    assert m[50, 150] > 0.99 and m[50, 60] > 0.99 and m[100, 100] < 0.01


def test_engine_upscale_whole_head(tmp_path, fakes):
    """人头.整头 = SAM 整头遮罩素材：椭圆外、整头里的地方变成原片模糊；报告有整头覆盖；素材不存在报错。"""
    from fastapi.testclient import TestClient
    from xiufu import server
    d = tmp_path / '第03镜'; d.mkdir()
    orig = _clip(str(d / 'src.mp4'), 1)
    server.E = server.Engine()
    with TestClient(server.app) as cl:
        pdir = cl.post('/project/create', json={'original': orig, 'dir': str(tmp_path / '修复工程'), 'shot': '03镜'}).json()['工程']
        cmd = lambda name, args: cl.post('/cmd', json={'dir': pdir, 'cmd': name, 'args': args, 'source': 'Claude'})

        def job(args):
            j = cl.post('/job', json={'dir': pdir, 'type': 'upscale', 'source': 'Claude', 'args': args}).json()
            if 'id' not in j: return j
            while j['state'] in ('queued', 'running'): j = cl.get(f"/job/{j['id']}/wait", params={'timeout': 10}).json()
            return j
        arr = np.zeros((24, 1, 60, 80), np.uint8); arr[:, 0, 20:50, 20:60] = 255          # 原片 x 220–260、y 60–90：椭圆（x 106–194）外面
        np.save(tmp_path / 'head.npy', arr)
        r = cmd('asset_add', {'name': '人头含头发', 'file': str(tmp_path / 'head.npy'), 'crop': [200, 40, 80, 60], 'objects': ['头']})
        assert r.status_code == 200, r.text
        base = {'模糊σ': 3.0, '羽化σ': 2.0}
        j0 = job({'params': base}); assert j0['state'] == 'done', j0.get('error')
        j1 = job({'params': {**base, '人头': {'来源': 'Vision', '整头': '人头含头发#头', '外扩': 0}}}); assert j1['state'] == 'done', j1.get('error')
        _, U0 = _yuv(j0['result']['文件'][0], 320, 180)
        _, U1 = _yuv(j1['result']['文件'][0], 320, 180)
        _, Uo = _yuv(orig, 320, 180)
        assert abs(int(U0[5, 37, 120]) - 128) <= 1                                                   # 以前：整头那块是深度灰
        assert abs(int(U1[5, 37, 120]) - int(cv2.GaussianBlur(Uo[5], (0, 0), 1.5)[37, 120])) <= 6    # 现在：原片模糊
        assert np.abs(U0[:, :, :40].astype(int) - U1[:, :, :40]).max() <= 2                          # 远处不变（有损编码，差 ≤ 2）
        w = j1['result']['报告']['人头']['整头']
        assert w['素材'] == '人头含头发' and w['空帧数'] == 0 and w['整头被盖住比例最低'] > 0.9 and w['比椭圆多盖的像素每帧中位'] > 800
        bad = job({'params': {**base, '人头': {'来源': 'Vision', '整头': '没这个'}}})
        assert '没有叫「没这个」' in json.dumps(bad, ensure_ascii=False)


def test_engine_upscale_long_splits(tmp_path, fakes):
    """手动切分时间点 + 严格验证转深度命名结尾为「深度视频」与「深度模糊」，并验证画笔手涂模糊保护区。"""
    from fastapi.testclient import TestClient
    from xiufu import server
    d = tmp_path / '第03镜'; d.mkdir()
    orig = _clip(str(d / 'src.mp4'), 14, '64x36')
    server.E = server.Engine()
    with TestClient(server.app) as cl:
        pdir = cl.post('/project/create', json={'original': orig, 'dir': str(tmp_path / '修复工程'), 'shot': '03镜'}).json()['工程']
        j = cl.post('/job', json={'dir': pdir, 'type': 'upscale', 'source': 'Claude',
                                  'args': {'params': {'路线': '全帧深度', '切分点': '6'}}}).json()
        while j['state'] in ('queued', 'running'): j = cl.get(f"/job/{j['id']}/wait", params={'timeout': 30}).json()
        assert j['state'] == 'done', j.get('error')
        fs = j['result']['文件']
        assert [os.path.splitext(os.path.basename(f))[0][-4:] for f in fs] == ['深度视频', '深度视频']
        assert [os.path.basename(f).endswith('_1_深度视频.mp4') for f in fs] == [True, False]
        assert [len(_yuv(f, 64, 36)[0]) for f in fs] == [144, 192]   # 14s 填 6s → 第 1 段 6s (144 帧)、第 2 段 8s (192 帧)
        assert [s['平台时长'] for s in j['result']['报告']['段']] == [6, 8]

        # 画笔手涂模糊区 + 人头模糊路线 → 文件名结尾严格为「深度模糊」
        r_st = cl.post('/cmd', json={'dir': pdir, 'cmd': 'upscale_stroke_add',
                                     'args': {'stroke': {'粗': 12, '擦': False, '点': [[10, 10], [30, 20]]}}, 'source': 'Peter'})
        assert r_st.status_code == 200 and r_st.json()['笔数'] == 1
        j2 = cl.post('/job', json={'dir': pdir, 'type': 'upscale', 'source': 'Peter',
                                   'args': {'params': {'路线': '人头模糊', '范围': [0, 23]}}}).json()
        while j2['state'] in ('queued', 'running'): j2 = cl.get(f"/job/{j2['id']}/wait", params={'timeout': 30}).json()
        assert j2['state'] == 'done', j2.get('error')
        f_blur = j2['result']['文件'][0]
        assert os.path.splitext(os.path.basename(f_blur))[0].endswith('深度模糊')


# ---------- 补丁时间 ----------
def test_patch_range(tmp_path):
    from xiufu.project import Project, ProjectError
    from xiufu.server import Engine
    d = tmp_path / '第04镜'; d.mkdir()
    orig = _clip(str(d / 'src.mp4'), 2)
    patch = _clip(str(tmp_path / 'p.mp4'), 1)
    E = Engine()
    from xiufu import server
    server.E = E
    from fastapi.testclient import TestClient
    with TestClient(server.app) as cl:
        pdir = cl.post('/project/create', json={'original': orig, 'dir': str(tmp_path / '修复工程'), 'shot': '04镜'}).json()['工程']
        P = E.open(pdir)
        E.cmd(pdir, 'patch_import', {'files': [patch], 'starts': [10]}, 'Peter')
        r = E.cmd(pdir, 'patch_range', {'patch': 0, 'range': [12, 30]}, 'Peter')
        assert r['范围'] == [12, 30] and r['起点'] == [10]
        r = E.cmd(pdir, 'patch_range', {'patch': 0, 'shift': -4}, 'Peter')
        assert r['范围'] == [8, 26] and r['起点'] == [6]
        assert P.status()['补丁'][0]['范围'] == [8, 26]
        with pytest.raises(ProjectError): E.cmd(pdir, 'patch_range', {'patch': 0, 'range': [40, 60]}, 'Peter')
        E.cmd(pdir, 'undo', {}, 'Peter')
        assert P.data['补丁'][0]['范围'] == [12, 30] and P.data['补丁'][0]['段'][0]['起点'] == 10
        r = E.cmd(pdir, 'patch_range', {'patch': 0, 'clear': True}, 'Peter')
        assert r['范围'] is None


def test_upscale_blur_stroke_tracking(tmp_path):
    """转深度手涂模糊选区逐帧跟踪：画一个移动方块，在第 0 帧手涂后跑 upscale_blur_track，验证遮罩跟着方块移动，并可取 /upscale/blur_mask 预览。"""
    from fastapi.testclient import TestClient
    from xiufu import server
    d = tmp_path / '第05镜'; d.mkdir()
    orig = str(d / 'moving.mp4')
    W, H, N = 160, 96, 16
    p = subprocess.Popen(['ffmpeg', '-v', 'error', '-y', '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-s', f'{W}x{H}', '-r', '24',
                          '-i', '-', '-c:v', 'libx264', '-qp', '0', '-pix_fmt', 'yuv420p', orig], stdin=subprocess.PIPE)
    for n in range(N):
        img = np.full((H, W, 3), 30, np.uint8)
        # 带内部棋盘纹理的移动块，每帧向右移动 3 像素
        x0 = 20 + n * 3
        y0 = 24
        block = img[y0:y0 + 36, x0:x0 + 36]
        block[:] = 210
        block[::6, :] = 60
        block[:, ::6] = 80
        p.stdin.write(img.tobytes())
    p.stdin.close()
    assert p.wait() == 0

    server.E = server.Engine()
    with TestClient(server.app) as cl:
        pdir = cl.post('/project/create', json={'original': orig, 'dir': str(tmp_path / '修复工程'), 'shot': '05镜'}).json()['工程']
        r = cl.post('/cmd', json={'dir': pdir, 'cmd': 'upscale_stroke_add',
                                  'args': {'frame': 0, 'stroke': {'粗': 26, '擦': False, '点': [[38, 42]]}}, 'source': 'Peter'})
        assert r.status_code == 200 and r.json()['笔数'] == 1
        j = cl.post('/job', json={'dir': pdir, 'type': 'upscale_blur_track', 'source': 'Peter', 'args': {'model': '光流'}}).json()
        while j['state'] in ('queued', 'running'):
            j = cl.get(f"/job/{j['id']}/wait", params={'timeout': 20}).json()
        assert j['state'] == 'done', j.get('error')
        # 核对第 0 帧与第 12 帧的跟踪遮罩重心确实向右移动了
        r0 = cl.get('/upscale/blur_mask', params={'dir': pdir, 'n': 0})
        r12 = cl.get('/upscale/blur_mask', params={'dir': pdir, 'n': 12})
        assert r0.status_code == 200 and r12.status_code == 200 and 'x-crop' in r12.headers
        m0 = cv2.imdecode(np.frombuffer(r0.content, np.uint8), cv2.IMREAD_GRAYSCALE)
        m12 = cv2.imdecode(np.frombuffer(r12.content, np.uint8), cv2.IMREAD_GRAYSCALE)
        cx0 = float(np.nonzero(m0 >= 128)[1].mean())
        cx12 = float(np.nonzero(m12 >= 128)[1].mean())
        assert cx12 - cx0 >= 22.0, f'期望向右移动约 36px，实际仅移动 {cx12 - cx0:.1f}px'
        # 清空时一并清掉跟踪缓存记录
        rc = cl.post('/cmd', json={'dir': pdir, 'cmd': 'upscale_stroke_clear', 'args': {}, 'source': 'Peter'})
        assert rc.status_code == 200
        P = server.E.open(pdir)
        assert not (P.data.get('提升画质') or {}).get('设置', {}).get('模糊跟踪')
    for P in server.E.projects.values(): P.close()


def _textured_clip(path, W, H, N, motion):
    """带纹理的椭圆物体在带纹理的背景上运动（motion(n) -> (cx, cy, 角度, 缩放)），返回每帧物体上手涂那一块的真实位置。"""
    rng = np.random.default_rng(7)
    def tex(h, w, seed, s):
        t = np.random.default_rng(seed).random((h // s + 2, w // s + 2)).astype(np.float32)
        return np.clip(cv2.GaussianBlur(cv2.resize(t, (w, h), interpolation=cv2.INTER_CUBIC), (0, 0), 1.2) * 255, 0, 255).astype(np.uint8)
    bg = cv2.merge([tex(H, W, 2, 6), tex(H, W, 3, 6), tex(H, W, 4, 6)])
    obj = cv2.merge([tex(200, 200, 5, 4), tex(200, 200, 6, 4) // 2, tex(200, 200, 7, 4)])
    om = np.zeros((200, 200), np.uint8); cv2.ellipse(om, (100, 100), (95, 75), 0, 0, 360, 255, -1)
    pm = np.zeros((200, 200), np.uint8); cv2.ellipse(pm, (75, 80), (28, 18), 0, 0, 360, 255, -1); cv2.circle(pm, (130, 125), 15, 255, -1)
    p = subprocess.Popen(['ffmpeg', '-v', 'error', '-y', '-f', 'rawvideo', '-pix_fmt', 'bgr24', '-s', f'{W}x{H}', '-r', '24', '-i', '-',
                          '-c:v', 'libx264', '-crf', '14', '-pix_fmt', 'yuv420p', path], stdin=subprocess.PIPE)
    gts = []
    for n in range(N):
        cx, cy, ang, sc = motion(n)
        M = cv2.getRotationMatrix2D((100, 100), ang, sc); M[0, 2] += cx - 100; M[1, 2] += cy - 100
        f = bg.copy(); m = cv2.warpAffine(om, M, (W, H)) > 127; f[m] = cv2.warpAffine(obj, M, (W, H))[m]
        f = np.clip(f.astype(np.int16) + rng.normal(0, 3, f.shape).astype(np.int16), 0, 255).astype(np.uint8)
        p.stdin.write(f.tobytes()); gts.append(cv2.warpAffine(pm, M, (W, H)) > 127)
    p.stdin.close(); assert p.wait() == 0
    return gts


def _strokes_of(mask, frame):
    ys, xs = np.nonzero(cv2.erode(mask.astype(np.uint8), np.ones((5, 5), np.uint8)))
    return [{'粗': 10.0, '擦': False, '点': [[float(x), float(y)] for x, y in zip(xs[::23], ys[::23])], '帧': frame}]


def _ious(r, gts, W, H):
    arr = np.load(r['文件']); x, y, w, h = r['裁切']; out = []
    for n, g in enumerate(gts):
        m = np.zeros((H, W), bool); m[y:y + h, x:x + w] = arr[n, 0] > 127
        out.append((m & g).sum() / max((m | g).sum(), 1))
    return np.array(out)


@pytest.mark.parametrize('kind', ['平移旋转缩放', '中间帧涂往两头跟'])
def test_blur_track_follows_painted_shape(tmp_path, kind):
    """转深度手涂区跟踪：物体边走边转边缩放，手涂物体上两小块（不是整个物体），全段每帧都要贴着手涂的那两块走，不漂。"""
    W, H, N = 640, 360, 72
    f = str(tmp_path / 'm.mp4')
    gts = _textured_clip(f, W, H, N, lambda n: (150 + 4.5 * n, 180 + 30 * math.sin(n / 12), 0.4 * n, 0.85 + 0.004 * n))
    kf = 0 if kind == '平移旋转缩放' else N // 2
    r = upscale.track_blur({'原片': f, '宽': W, '高': H, '帧数': N, '色彩': upscale.color_of(f), '笔画': _strokes_of(gts[kf], kf),
                            '输出': str(tmp_path / 't.npy'), '入点': 0}, say=lambda s: None)
    iou = _ious(r, gts, W, H)
    assert r['方法'] == upscale.BLUR_TRACK_METHOD and r['提示帧'] == [kf]
    assert iou[kf] > 0.6                         # 涂的那帧本身（测试里用稀疏笔点模拟手涂，边缘不齐）
    assert iou.min() > iou[kf] - 0.08, f'跟丢了：最差帧 {int(iou.argmin())} IoU {iou.min():.2f}（涂的那帧 {iou[kf]:.2f}）'


def test_blur_track_correction_on_later_frame(tmp_path):
    """后面某帧补涂/擦 = 在跟过去的形状上修正：第 0 帧涂一块，第 40 帧把它擦掉、改涂另一处，40 帧以后跟的是新涂的那处。"""
    W, H, N = 640, 360, 60
    f = str(tmp_path / 'm.mp4')
    gts = _textured_clip(f, W, H, N, lambda n: (150 + 5 * n, 180, 0, 1.0))
    st = _strokes_of(gts[0], 0)
    st.append({'粗': 400.0, '擦': True, '点': [[float(x), float(y)] for x in range(0, W, 80) for y in range(0, H, 80)], '帧': 40})
    other = np.zeros((H, W), bool); cx = 150 + 5 * 40; other[160:200, cx - 90:cx - 60] = True      # 物体左边缘的一条
    st += _strokes_of(other, 40)
    r = upscale.track_blur({'原片': f, '宽': W, '高': H, '帧数': N, '色彩': upscale.color_of(f), '笔画': st,
                            '输出': str(tmp_path / 't.npy'), '入点': 0}, say=lambda s: None)
    assert r['提示帧'] == [0, 40]
    arr = np.load(r['文件']); x, y, w, h = r['裁切']
    def mask(n):
        m = np.zeros((H, W), bool); m[y:y + h, x:x + w] = arr[n, 0] > 127; return m
    assert (mask(5) & gts[5]).sum() / max(gts[5].sum(), 1) > 0.7          # 前段跟第 0 帧涂的
    m55 = mask(55); exp = np.roll(other, 75, axis=1)                         # 新涂的一条跟着物体右移 15 帧 × 5px
    assert (m55 & exp).sum() / max((m55 | exp).sum(), 1) > 0.6
    assert (m55 & gts[55]).sum() < 0.1 * gts[55].sum()                       # 擦掉的那块不再出现


def test_old_blur_track_marked_stale():
    """老算法（光流跟踪 / SAM）跟出来的结果算过期：界面提示重跟，出片时不会拿来用。"""
    s = upscale.merged({'路线': '人头模糊', '模糊笔画': [{'粗': 10, '擦': False, '点': [[5, 5]], '帧': 0}]})
    fp = upscale.blur_strokes_hash(upscale.check(dict(s), 64, 64, 10)[0]['模糊笔画'])
    s['模糊跟踪'] = {'文件': 'x.npy', '裁切': [0, 0, 8, 8], '指纹': fp, '方法': '光流跟踪'}
    assert upscale.check(dict(s), 64, 64, 10)[1]['模糊已跟踪'] is False
    s['模糊跟踪']['方法'] = upscale.BLUR_TRACK_METHOD
    assert upscale.check(dict(s), 64, 64, 10)[1]['模糊已跟踪'] is True
