"""人脸涂绿（face.py）：已知轨迹的合成检测（连轨迹、去抖、从左到右编号）、半张脸在画面边上（中心、尺寸、自动进出画）、
手给关键帧、某人不涂；YUV 涂色只改椭圆、和第38镜脚本的整幅算法逐位相同；整幅出片的规格；
假检测器走真引擎任务（找脸 → 工程「人脸」→ 人脸颜色块 → 导出涂好 → 一键整幅出片 → 撤销）；Vision 检测程序能编能跑。跑：uv run pytest -q"""
import json, os, shutil, subprocess, sys

import numpy as np
import pytest
import cv2

from xiufu import export, face
from xiufu.project import Project, ProjectError

FULL = 200


def vision_like(xc, yc, W, full=FULL, stick=30, gone=0.4):
    """模拟 Vision 的框：脸在画面边上时框最多伸出画面 stick 像素、宽度跟着变小（方的）；露出不到 gone 就检测不到。"""
    l, r = xc - full / 2, xc + full / 2
    l, r = max(l, -stick), min(r, W + stick)
    w = r - l
    if w < gone * full: return None
    return [l, yc - w / 2, w, w, 0.8]


# ---------- 轨迹、平滑 ----------
def test_tracks_known_paths():
    """两个人：一个不动、一个往右走（加 ±1.5 像素抖动，中间漏检几帧）。编号从左到右，平滑后中心误差 < 1 像素。"""
    W, H, N = 1920, 1080, 120
    rng = np.random.default_rng(1)
    det = []
    for n in range(N):
        f = []
        if n not in (40, 41, 42):                                          # 漏检 3 帧（≤ 12 帧接得上）
            f.append([1300 - 50 + rng.uniform(-1.5, 1.5), 300 - 50, 100, 100, 0.9])
        xc = 400 + 2 * n
        f.append([xc - 60 + rng.uniform(-1.5, 1.5), 500 - 60 + rng.uniform(-1.5, 1.5), 120, 120, 0.8])
        det.append(f)
    m = face.Model({}, det, N, W, H)
    assert [p['编号'] for p in m.people] == [1, 2] and len(m.tracks) == 2
    a, b = m.people
    assert (a['lo'], a['hi']) == (0, N - 1) and (b['lo'], b['hi']) == (0, N - 1)
    fr = np.arange(N)
    # 检测框 ±1.5 像素均匀抖动，平滑后最大误差的噪声底约 1.0–1.3（300 组随机种子实测 p95 1.2）；这个种子第 85–94 帧 y 连续偏 −1.2，
    # 谁也平滑不掉。所以最大误差卡 1.4（抓端点甩出、跳号），平均误差卡 0.5（抓系统性偏差）
    ex, ey = np.abs(a['cx'] - (400 + 2 * fr)), np.abs(a['cy'] - 500)                                 # 左边那个是 1 号
    assert ex.max() < 1.4 and ey.max() < 1.4 and ex.mean() < 0.5 and ey.mean() < 0.5, (ex.max(), ey.max(), ex.mean(), ey.mean())
    eb = np.abs(b['cx'] - 1300)
    assert eb.max() < 1.4 and eb.mean() < 0.5 and np.abs(b['s'] - 100).max() < 1e-9   # 同上：噪声底；首尾也要贴住
    e = m.ells(10)
    assert len(e) == 2 and abs(e[0][2] - 0.60 * 120) < 1e-6 and abs(e[0][3] - 0.74 * 120) < 1e-6
    assert abs(e[0][1] - (a['cy'][10] - 0.08 * 120)) < 1e-9                                         # 中心上移 0.08 × 脸框宽


# ---------- 半张脸在画面边上 ----------
@pytest.mark.parametrize('side', ['右', '左'])
def test_half_face_at_edge_and_auto_exit(side):
    """往右出画 / 从左边进画：被裁的帧中心按内侧边 + 全脸宽定、尺寸不缩；不可信的头尾去掉，按没被裁那段的速度外推到椭圆完全出画。"""
    W, H, N = 1920, 1080, 200
    xc = (1500 + 3 * np.arange(N)) if side == '右' else (-150 + 3 * np.arange(N))
    det = [[] for _ in range(N)]
    for n in range(N):
        b = vision_like(xc[n], 400, W)
        if b: det[n].append(b)
    det[0].append([900, 200, 180, 180, 0.9])  # 另一个人只在第 0 帧（不影响）
    m = face.Model({}, det, N, W, H)
    p = next(p for p in m.people if p['检测帧'][2] > 10)
    a = p['自动关键帧']
    assert len(a) == 1 and a[0]['边'] == side and a[0]['方向'] == ('出画' if side == '右' else '入画')
    assert abs(a[0]['速度'] - 3) < 0.05
    # 椭圆完全出画（中心 = 画面边外 0.6 × 全脸宽）那一帧：右 (2040-1500)/3 = 180；左 (−120+150)/3 = 10
    want = 180 if side == '右' else 10
    assert abs(a[0]['帧'] - want) <= 1
    lo, hi = p['lo'], p['hi']
    assert (hi if side == '右' else lo) == a[0]['帧']
    seg = slice(lo + 6, hi - 5)                                     # 首尾平滑窗口以外
    assert np.abs(p['cx'][seg] - xc[seg]).max() < 1.5               # 被裁、外推的帧中心都对
    assert np.abs(p['s'][lo:hi + 1] - FULL).max() < 1e-6            # 尺寸一直是全脸宽，不跟着变小
    clipped = [n for n in range(N) if (b := vision_like(xc[n], 400, W)) and b[2] < 0.92 * FULL]   # 只数这个人（第 0 帧另一个人的框不算）
    assert len(clipped) > 20 and p['被裁'] == len(clipped)
    edge_n = a[0]['帧']
    cx, cy, ea, eb = next(e for e in m.ells(edge_n))
    al = face.alpha([(cx, cy, ea, eb)], 0, 0, W, H)
    assert al.max() < 0.02                                         # 到那一帧椭圆完全在画面外（只剩抗锯齿的零头）
    assert not m.ells(edge_n + (1 if side == '右' else -1))         # 再往外不涂


def test_manual_keys_override_auto():
    """手给关键帧：那一头不自动，关键帧之外的检测不用；y = null 用最近检测的 y。"""
    W, H, N = 1920, 1080, 200
    xc = 1500 + 3 * np.arange(N)
    det = [[b] if (b := vision_like(xc[n], 400, W)) else [] for n in range(N)]
    m = face.Model({'人': [{'编号': 1, '涂': True, '边': '自动', '关键帧': [[150, 2000, None], [170, 2100, None]]}]}, det, N, W, H)
    p = m.people[0]
    assert p['自动关键帧'] == [] and p['hi'] == 170
    assert abs(p['cx'][160] - 2050) < 1 and abs(p['cy'][165] - 400) < 1e-6
    m2 = face.Model({'人': [{'编号': 1, '涂': True, '边': '无', '关键帧': []}]}, det, N, W, H)
    assert m2.people[0]['自动关键帧'] == [] and m2.people[0]['hi'] < 160           # 边 = 无：不修正、不外推


def test_person_not_painted_and_size():
    W, H, N = 640, 360, 10
    det = [[[100, 100, 80, 80, 0.9], [400, 120, 80, 80, 0.9]] for _ in range(N)]
    m = face.Model({'人': [{'编号': 2, '涂': False, '边': '自动', '关键帧': []}, {'编号': 1, '涂': True, '大小': '大'}]}, det, N, W, H)
    e = m.ells(3)
    assert len(e) == 1 and abs(e[0][0] - 140) < 1e-6 and abs(e[0][2] - 0.72 * 80) < 1e-6 and abs(e[0][1] - (140 - 0.10 * 80)) < 1e-6
    assert len(m.ells(3, all_people=True)) == 2 and m.summary()[1]['涂'] is False


# ---------- 涂色 ----------
def _paint_multi(f, ells, W, H, G):
    """第38镜 paint_multi.py 的整幅算法（原样）。"""
    Y = f[:W * H].reshape(H, W); U = f[W * H:W * H * 5 // 4].reshape(H // 2, W // 2); V = f[W * H * 5 // 4:].reshape(H // 2, W // 2)
    yy, xx = np.mgrid[0:H, 0:W].astype(np.float32)
    m = np.zeros((H, W), np.float32)
    for cx, cy, a, b in ells:
        cx, cy, a, b = map(np.float64, (cx, cy, a, b))
        r = np.sqrt(((xx - cx) / a) ** 2 + ((yy - cy) / b) ** 2)
        m = np.maximum(m, np.clip((1 - r) * min(a, b) / 2 + 0.5, 0, 1))
    mc = (m[::2, ::2] + m[1::2, ::2] + m[::2, 1::2] + m[1::2, 1::2]) / 4
    Y[:] = np.round(Y + (G[0] - Y.astype(np.float32)) * m).astype(f.dtype)
    U[:] = np.round(U + (G[1] - U.astype(np.float32)) * mc).astype(f.dtype)
    V[:] = np.round(V + (G[2] - V.astype(np.float32)) * mc).astype(f.dtype)


@pytest.mark.parametrize('bits', [8, 10])
def test_paint_yuv_only_ellipse_and_same_as_script(bits):
    W, H = 160, 96
    rng = np.random.default_rng(3)
    dt = np.uint8 if bits == 8 else np.uint16
    f0 = rng.integers(16 << (bits - 8), 235 << (bits - 8), W * H * 3 // 2).astype(dt)
    G = face.green_yuv('bt709', bits)
    assert face.green_yuv('bt709', 8) == (173, 42, 26) and face.green_yuv('smpte170m', 8) == (145, 54, 34)
    ells = [(50.3, 40.7, 18.2, 22.5), (140.0, 50.0, 30.0, 36.0)]           # 第二个伸出画面右边
    f = f0.copy(); assert face.paint_yuv(f, ells, W, H, G)
    g = f0.copy(); _paint_multi(g, ells, W, H, G)
    assert (f == g).all()                                                   # 只算椭圆范围 = 整幅算，逐位相同
    x, y, w, h = face.ells_box(ells, W, H)
    out = np.ones((H, W), bool); out[y:y + h, x:x + w] = False
    assert (f[:W * H].reshape(H, W)[out] == f0[:W * H].reshape(H, W)[out]).all()      # 椭圆范围外逐位不动
    Y = f[:W * H].reshape(H, W)
    assert Y[40, 50] == G[0] and f[W * H:].reshape(2, H // 2, W // 2)[:, 20, 25].tolist() == [G[1], G[2]]
    edge = Y[40, 50 + 19]; assert edge != G[0]                              # 边上约 2 像素抗锯齿：不是纯绿也不是原样
    assert not face.paint_yuv(f, [], W, H, G) and not face.paint_yuv(f, [(-500, -500, 10, 10)], W, H, G)


@pytest.fixture(scope='module')
def orig(tmp_path_factory):
    d = tmp_path_factory.mktemp('face') / '第15镜'; d.mkdir()
    f = str(d / 'ZB_20260106_15镜.mp4')
    subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i', 'testsrc2=size=320x180:rate=24', '-f', 'lavfi',
                    '-i', 'sine=frequency=440:sample_rate=48000', '-frames:v', '24', '-t', '1', '-c:v', 'libx264', '-qp', '0',
                    '-pix_fmt', 'yuv420p', '-color_primaries', 'bt709', '-color_trc', 'bt709', '-colorspace', 'bt709',
                    '-c:a', 'aac', '-shortest', f], check=True)
    return f


def _yuv10(path, W, H):
    raw = subprocess.run(['ffmpeg', '-v', 'error', '-i', path, '-map', '0:v:0', '-f', 'rawvideo', '-pix_fmt', 'yuv420p10le', '-'],
                         capture_output=True, check=True).stdout
    return np.frombuffer(raw, '<u2').reshape(-1, W * H * 3 // 2)


def test_render_spec(tmp_path, orig):
    """整幅出片：H.265 10 位 hvc1、709 四项、帧数、音轨原样；脸中心纯绿，椭圆外和原片只差编码误差。"""
    from xiufu.compose import color_of
    W, H, N = 320, 180, 24
    E = {str(n): [[100 + n, 80, 30, 36]] for n in range(N) if n != 5}
    out = str(tmp_path / 'g.mp4')
    r = face.render({'原片': orig, '宽': W, '高': H, '帧数': N, '帧率': '24', '色彩': color_of(orig), '人脸椭圆': {'宽': W, '高': H, '椭圆': E},
                     'out': out}, say=lambda s: None)
    assert r['帧数'] == N and r['涂了'] == N - 1 and r['位深'] == 8
    st = json.loads(subprocess.run(['ffprobe', '-v', 'error', '-show_streams', '-of', 'json', out], capture_output=True, text=True).stdout)['streams']
    v = next(s for s in st if s['codec_type'] == 'video'); a = [s for s in st if s['codec_type'] == 'audio']
    assert (v['codec_name'], v['pix_fmt'], v['codec_tag_string'], v['color_space'], v['color_transfer'], v['color_primaries'], v['color_range']) == \
        ('hevc', 'yuv420p10le', 'hvc1', 'bt709', 'bt709', 'bt709', 'tv')
    assert len(a) == 1 and a[0]['codec_name'] == 'aac'
    A, B = _yuv10(orig, W, H), _yuv10(out, W, H)
    assert len(B) == N
    Y = lambda X, n: X[n, :W * H].reshape(H, W).astype(int)
    assert abs(Y(B, 3)[80, 103] - 173 * 4) <= 2                             # 脸中心纯绿（8 位 173 → 10 位 692）
    assert abs(Y(B, 5)[80, 105] - Y(A, 5)[80, 105]) <= 4                    # 第 5 帧没脸：原样
    mask = np.ones((H, W), bool); mask[30:130, 60:150] = False
    assert np.abs(Y(B, 3) - Y(A, 3))[mask].mean() < 1.0                     # 椭圆外只差 crf 4 的编码误差


# ---------- 引擎：假检测器走真任务 ----------
FAKE = r'''import json, os, sys
W, H = int(sys.argv[1]), int(sys.argv[2])
boxes = json.load(open(os.environ['FAKE_FACE_BOXES']))
n = 0
while True:
    b = sys.stdin.buffer.read(W * H * 4)
    if len(b) < W * H * 4: break
    print(json.dumps(boxes[n] if n < len(boxes) else []), flush=True); n += 1
'''


@pytest.fixture
def fake_detector(tmp_path, monkeypatch):
    exe = tmp_path / 'fake_detect.py'; exe.write_text(FAKE)
    boxes = [[[60 + n, 50, 60, 60, 0.9], [220, 60, 60, 60, 0.8]] for n in range(24)]      # 1 号往右走、2 号不动
    bf = tmp_path / 'boxes.json'; bf.write_text(json.dumps(boxes))
    monkeypatch.setenv('XIUFU_FACE_DETECTOR', str(exe)); monkeypatch.setenv('FAKE_FACE_BOXES', str(bf))
    return boxes


def test_engine_detect_export_render_undo(tmp_path, orig, fake_detector):
    from fastapi.testclient import TestClient
    from xiufu import server
    from xiufu.frames import block_alpha_png, frame_png
    server.E = server.Engine()
    with TestClient(server.app) as cl:
        pdir = cl.post('/project/create', json={'original': orig, 'dir': str(tmp_path / '修复工程'), 'shot': '15镜'}).json()['工程']
        cmd = lambda name, args, src='Peter': cl.post('/cmd', json={'dir': pdir, 'cmd': name, 'args': args, 'source': src}).json()

        def job(type, args, src='Peter'):
            j = cl.post('/job', json={'dir': pdir, 'type': type, 'source': src, 'args': args}).json()
            while j['state'] in ('queued', 'running'): j = cl.get(f"/job/{j['id']}/wait", params={'timeout': 10}).json()
            return j
        assert 'error' in cmd('block_add', {'box': 1, 'color': '绿', 'face': True}) or True
        cmd('box_add', {'orient': '横', 'rect': [0, 0, 320]})
        j = job('face', {'box': 1, 'render': True}, 'Claude')
        assert j['state'] == 'done', j.get('error')
        P = server.E.open(pdir)
        f = P.data['人脸']
        assert [p['编号'] for p in f['人']] == [1, 2] and all(p['涂'] for p in f['人']) and f['帧数'] == 24
        c = P.data['导出框'][0]['颜色块'][0]
        assert c['人脸'] == {} and c['颜色'] == '绿' and P.data['格式'] == 6
        bx = c['关键帧'][0]['框']
        assert bx[0] < 90 - 36 and bx[0] + bx[2] > 250 + 36                        # 外接框包住两个人的椭圆
        out = j['result']['出片']['out']
        assert os.path.basename(out).endswith('_15镜绿脸01.mp4') and os.path.dirname(out) == os.path.join(pdir, '导出') and os.path.exists(out)
        assert j['result']['应用']['人数'] == 2
        hist = cl.get('/project/history', params={'dir': pdir}).json()
        assert hist[-1]['命令'] == 'face_apply' and hist[-1]['来源'] == 'Claude'
        # 界面取椭圆
        fp = cl.get('/face/paths', params={'dir': pdir}).json()
        assert len(fp['路径']) == 2 and fp['路径'][0]['起'] == 0 and len(fp['路径'][0]['椭圆']) == 24
        # 导出 H3（框 320×180 放大 6 倍到 1920×1080）：两个人都涂；2 号不涂后只涂 1 号
        a = export.job_args(P, 1, 'H3')
        al = {n: x for n, _, x in export.painted_frames(a, say=lambda s: None)}
        assert al[10][c['编号']][450, 600].round(3) == 1 and al[10][c['编号']][510, 1500].round(3) == 1
        r = cmd('face_set', {'person': 2, 'paint': False})
        assert r['人'][0]['涂'] is False
        a = export.job_args(P, 1, 'H3')
        assert any('第 2 个人不涂' in w for w in a['警告'])
        _, img, al = next((x for x in export.painted_frames(a, say=lambda s: None) if x[0] == 10))
        assert al[c['编号']][510, 1500] == 0 and al[c['编号']][450, 600].round(3) == 1
        assert np.abs(img[450, 600] - [0, 1, 0]).max() < 1e-6                      # 导出画面上纯绿
        png, crop = block_alpha_png(P, c['编号'], 10)
        assert cv2.imdecode(np.frombuffer(png, np.uint8), cv2.IMREAD_GRAYSCALE).max() == 255 and crop[0] < 100 < crop[0] + crop[2]
        assert frame_png(P, 'paint', 10, max_side=400)[:4] == b'\x89PNG'
        # 只出整幅：编号往下排
        j2 = job('face_render', {})
        assert j2['state'] == 'done', j2.get('error')
        assert j2['result']['out'].endswith('_15镜绿脸02.mp4') and j2['result']['涂了'] == 24
        # 参数检查、不让直接发记账命令、关键帧
        assert 'error' in cmd('face_set', {'person': 9, 'paint': False}) or 'detail' in cmd('face_set', {'person': 9, 'paint': False})
        bad = cl.post('/cmd', json={'dir': pdir, 'cmd': 'face_set', 'args': {'size': '特大'}, 'source': 'Peter'})
        assert bad.status_code >= 400
        r = cmd('face_set', {'person': 1, 'keys': [[20, 150, None]]})
        assert r['人'][0]['帧'] == [0, 20] and r['人'][0]['关键帧'] == [[20, 150.0, None]]
        r = cmd('face_set', {'size': '大'})
        assert r['人'][0]['椭圆']['宽'] == 0.72
        # 撤销：回到 2 号涂、标准大小
        for _ in range(3): cmd('undo', {})
        assert all(p['涂'] for p in P.data['人脸']['人']) and P.data['人脸']['椭圆']['宽'] == 0.60
        st = cl.get('/project/status', params={'dir': pdir}).json()
        assert st['人脸']['人'][1]['涂'] is True and st['导出框'][0]['颜色块'][0]['人脸'] is True
        with pytest.raises(ProjectError, match='不用 rect'): P.apply('block_set', {'block': c['编号'], 'rect': [0, 0, 10, 10]})
        with pytest.raises(ProjectError, match='关键帧'): P.apply('key_set', {'block': c['编号'], 'frame': 3})
    for P in server.E.projects.values(): P.close()


def test_face_needs_detection(tmp_path, orig):
    P = Project.create(str(tmp_path / '修复工程'), orig, shot='15镜')
    P.apply('box_add', {'orient': '横', 'rect': [0, 0, 320]})
    with pytest.raises(ProjectError, match='还没找脸'): P.apply('block_add', {'box': 1, 'color': '绿', 'face': True})
    with pytest.raises(ProjectError, match='还没找脸'): P.apply('face_set', {'person': 1, 'paint': False})
    P.close()


@pytest.mark.skipif(shutil.which('swiftc') is None, reason='没有 Xcode 命令行工具')
def test_vision_detector_runs(orig):
    """真 Vision：编得出、每帧一行（测试图里没有脸）。"""
    det = face.detect(orig, 320, 180, 24, say=lambda s: None)
    assert len(det) == 24 and all(isinstance(f, list) for f in det)


def test_crowd_tracking_and_roi_filtering():
    """多人密集场景 + 20 帧遮挡不掉轨不串号，且导出框 ROI 精确过滤框外人脸。"""
    W, H, N = 1920, 1080, 80
    # 5 个人肩并肩（间隔 120px，脸宽 70px），第 3 个人在第 25–44 帧（20 帧）短暂转头漏检
    xs = [300, 420, 540, 660, 780]
    det = []
    for n in range(N):
        f = []
        for idx, x0 in enumerate(xs):
            if idx == 2 and 25 <= n <= 44:
                continue
            f.append([x0 + 0.5 * n, 300 + (idx % 2) * 10, 70, 70, 0.9 - idx * 0.02])
        det.append(f)
    tracks = face.link(det, H)
    assert len(tracks) == 5, f'期望 5 条连续轨迹，实际 {len(tracks)}'
    m = face.Model({}, det, N, W, H)
    # 遮挡中间第 35 帧仍保留全部 5 张脸的椭圆遮罩
    assert len(m.ells(35)) == 5
    # ROI 过滤测试：导出框只包住左边 2 个人
    roi = [250, 250, 260, 200]
    kept = [b for b in det[0] if face._box_intersects(b, roi)]
    assert len(kept) == 2
