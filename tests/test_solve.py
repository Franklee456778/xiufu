"""M2 一键求解：现做原片（镜头慢慢平移的纹理背景上，一块带花纹的圆盘在走）→ 画导出框和跟着走的颜色块 → 导出 Flow 两段 →
模拟平台生成（颜色块里画别的、整体轻微缩放旋转平移、720p、第 1 段丢开头 1 帧、末尾多给几帧）→ 导入 → 一键求解 → 渲样张。
已知几何、老办法测量两条路都走。跑：uv run pytest -q"""
import math, os, subprocess

import numpy as np, cv2
import pytest

from xiufu import boxes
from xiufu.compose import frames

N, W, H = 270, 1280, 720


def disc_xy(i):
    return 560 + 0.5 * i, 330 + 0.2 * i


def _original(path):
    rng = np.random.default_rng(3)
    wav = path[:-4] + '.wav'                                          # 音轨：噪声，响度随机起伏（老办法测量要靠它定初值）
    env = np.repeat(rng.random(N * 4) ** 3, 48000 // 96)
    a = (rng.normal(0, 0.3, env.size) * env).clip(-1, 1)
    subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'f64le', '-ar', '48000', '-ac', '1', '-i', '-', wav], input=a.tobytes(), check=True)
    bg = cv2.GaussianBlur(rng.random((H, W + N)).astype(np.float32), (0, 0), 3)
    bg = cv2.cvtColor(np.clip((bg - bg.mean()) / bg.std() * 40 + 128, 0, 255).astype(np.uint8), cv2.COLOR_GRAY2BGR)   # 模糊后拉开对比度
    tex = cv2.GaussianBlur(rng.integers(0, 255, (121, 121, 3), np.uint8), (0, 0), 1.5)
    yy, xx = np.mgrid[:121, :121]; disc = (((xx - 60) ** 2 + (yy - 60) ** 2) <= 55 ** 2).astype(np.float32)
    p = subprocess.Popen(['ffmpeg', '-v', 'error', '-y', '-f', 'rawvideo', '-pix_fmt', 'bgr24', '-s', f'{W}x{H}', '-r', '24', '-i', '-', '-i', wav,
                          '-c:v', 'libx264', '-crf', '14', '-preset', 'ultrafast', '-pix_fmt', 'yuv420p', '-c:a', 'aac', '-b:a', '320k',
                          path], stdin=subprocess.PIPE)
    for i in range(N):
        cx, cy = disc_xy(i)
        M = np.float32([[1, 0, cx - 60], [0, 1, cy - 60]])
        lay = cv2.warpAffine(tex, M, (W, H), flags=cv2.INTER_CUBIC); m = cv2.warpAffine(disc, M, (W, H))[..., None]
        fr = bg[:, i:i + W] * (1 - m) + lay * m                     # 镜头每帧平移 1 像素
        fr[50 + 2 * i:90 + 2 * i, 770:830] = tex[:40, :60]           # 颜色块外另有东西在动（和镜头平移分得开）
        p.stdin.write(fr.astype(np.uint8).tobytes())
    p.stdin.close(); p.wait()
    return path


def _fake_patch(export_file, rec, seg, out, drop, extra, sc, rot, dx, dy):
    """平台：颜色块里画了新东西（换成另一种花纹），整体相似变换，调色加噪，720p，丢开头几帧、末尾多给几帧。返回 补丁像素→导出像素 的真值。"""
    OW, OH = rec['输出尺寸']
    A = cv2.getRotationMatrix2D((OW / 2, OH / 2), rot, sc); A[0, 2] += dx; A[1, 2] += dy
    rng = np.random.default_rng(5); new = cv2.GaussianBlur(rng.random((OH, OW, 3)).astype(np.float32), (0, 0), 4)
    p = subprocess.Popen(['ffmpeg', '-v', 'error', '-y', '-f', 'rawvideo', '-pix_fmt', 'bgr24', '-s', '720x1280', '-r', '24', '-i', '-',
                          '-ss', f'{drop / 24:.6f}', '-i', export_file, '-map', '0:v', '-map', '1:a',      # 音频跟着画面一起丢开头
                          '-c:v', 'libx264', '-crf', '14', '-preset', 'ultrafast', '-pix_fmt', 'yuv420p', '-c:a', 'aac', out],
                         stdin=subprocess.PIPE)
    last = None
    for k, f in enumerate(frames(export_file, OW, OH)):
        if k < drop: continue
        n = seg['起帧'] + k
        for c in rec['颜色块']:
            r = boxes.painted(boxes.block_rect(c, n), rec['框'], rec['方向'])
            if r: f[r[1]:r[3], r[0]:r[2]] = new[r[1]:r[3], r[0]:r[2]]
        f = cv2.warpAffine(f, A, (OW, OH), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REFLECT)
        f = np.clip(f * 1.01 + 0.005 + rng.normal(0, 0.006, f.shape), 0, 1)
        last = (cv2.resize(f, (720, 1280), interpolation=cv2.INTER_AREA)[..., ::-1] * 255).astype(np.uint8)
        p.stdin.write(last.tobytes())
    for _ in range(extra): p.stdin.write(last.tobytes())
    p.stdin.close(); p.wait()
    s = OW / 720
    S = np.array([[s, 0, 0.5 * (s - 1)], [0, s, 0.5 * (s - 1)], [0, 0, 1]])
    return np.linalg.inv(np.vstack([A, [0, 0, 1]])) @ S          # 补丁(720)像素 → 导出像素


@pytest.fixture(scope='module')
def material(tmp_path_factory):
    """一次做好：原片、工程、导出 Flow 两段、两段模拟补丁（各带真值）。"""
    from fastapi.testclient import TestClient
    from xiufu import server
    d = tmp_path_factory.mktemp('第33镜')
    orig = _original(str(d / '原片.mp4'))
    server.E = server.Engine()
    with TestClient(server.app) as c:
        pdir = c.post('/project/create', json={'original': orig, 'dir': str(d / '修复工程')}).json()['工程']
        cmd = lambda n, a: c.post('/cmd', json={'dir': pdir, 'cmd': n, 'args': a, 'source': 'Peter'}).json()
        cmd('param_set', {'path': '导出设置.预设', 'value': 'ultrafast'})
        cmd('box_add', {'orient': '竖', 'rect': [430, 0, 405]})
        b = cmd('block_add', {'box': 1, 'color': '黑', 'rect': [disc_xy(0)[0] - 60, disc_xy(0)[1] - 60, 120, 120], 'frame': 0})['颜色块']
        cmd('key_set', {'block': b, 'frame': N - 1, 'rect': [disc_xy(N - 1)[0] - 60, disc_xy(N - 1)[1] - 60, 120, 120]})
        # 固定按 10 秒分段（0–239、192–269）：下面的起点 192、重叠 192–239 都按这个算；v0.7.1 起 Flow 默认 ≤8 秒，不写会变成 0–191、144–269
        j = c.post('/job', json={'dir': pdir, 'type': 'export', 'args': {'box': 1, 'platform': 'Flow', 'max_sec': 10}}).json()
        while j['state'] in ('queued', 'running'): j = c.get(f"/job/{j['id']}/wait", params={'timeout': 30}).json()
        assert j['state'] == 'done', j.get('error')
        rec = c.get('/project/get', params={'dir': pdir, 'path': '导出档案.0'}).json()['value']
    for P in server.E.projects.values(): P.close()
    fakes, truth, hand = [], [], []
    for seg, drop, extra, tf in ((rec['段'][0], 1, 20, (1.010, 0.12, 4, -3)), (rec['段'][1], 0, 15, (1.006, -0.08, -2, 3))):
        out = str(d / f'平台生成_{seg["段"]}.mp4')
        truth.append((drop, _fake_patch(os.path.join(pdir, seg['文件']), rec, seg, out, drop, extra, *tf)))
        fakes.append(out)
        out = str(d / f'手工_{seg["段"]}.mp4')                       # 老办法做的：没有平台多给的帧
        _fake_patch(os.path.join(pdir, seg['文件']), rec, seg, out, drop, 0, *tf)
        hand.append(out)
    return dict(orig=orig, pdir=pdir, rec=rec, fakes=fakes, truth=truth, hand=hand, dir=d)


def _solve(c, pdir, files):
    cmd = lambda n, a: c.post('/cmd', json={'dir': pdir, 'cmd': n, 'args': a, 'source': 'Peter'}).json()
    r = cmd('patch_import', {'files': files})
    j = c.post('/job', json={'dir': pdir, 'type': 'solve', 'args': {'patch': r['补丁']}, 'source': 'Claude'}).json()
    while j['state'] in ('queued', 'running'): j = c.get(f"/job/{j['id']}/wait", params={'timeout': 30}).json()
    assert j['state'] == 'done', j.get('error')
    return c.get('/project/get', params={'dir': pdir, 'path': f'补丁.{r["补丁"]}'}).json()['value']


def test_solve_known_geometry(material):
    from fastapi.testclient import TestClient
    from xiufu import server
    m = material; rec = m['rec']
    server.E = server.Engine()
    with TestClient(server.app) as c:
        p = _solve(c, m['pdir'], m['fakes'][::-1])                     # 故意倒着导入：认补丁按导出段号排回来
        rep = p['自动']
        assert rep['对齐方式'] == '已知几何' and p['来源导出']['编号'] == rec['编号'] and p['来源导出']['段对应'] == '画面'
        assert not any(s['时间差分不出'] for s in p['来源导出']['段'])
        assert [s['起帧'] for s in rec['段']] == [0, 192]
        assert [s['起点'] for s in p['段']] == [1, 192]                 # 第 1 段丢了开头 1 帧
        t = rec['变换']; T = np.array([[t['缩放'], 0, t['tx']], [0, t['缩放'], t['ty']], [0, 0, 1]])
        for s, (drop, Ape) in zip(p['段'], m['truth']):
            v = s['变换']; a = math.radians(v['旋转']); c_, s_ = v['缩放'] * math.cos(a), v['缩放'] * math.sin(a)
            got = np.array([[c_, -s_, v['tx']], [s_, c_, v['ty']], [0, 0, 1]])
            pts = np.array([[x, y, 1] for x in (60, 360, 660) for y in (100, 640, 1180)]).T
            err = np.linalg.norm((got @ pts - (T @ Ape) @ pts)[:2], axis=0)
            assert err.max() < 0.3, err.max()                           # 原片像素
        assert p['范围'] == [rec['入点'], rec['出点']]
        cov = np.zeros((H, W), bool)
        for r in p['替换区']: cov[int(r[1]):int(math.ceil(r[3])), int(r[0]):int(math.ceil(r[2]))] = True
        x0, y0, x1, y1 = p['核心区'][0]
        assert cov[int(math.ceil(y0)):int(y1), int(math.ceil(x0)):int(x1)].all()     # 替换区包住颜色块走过的范围
        lo, hi = p['交叉淡化']['自动找'][0]
        assert 192 < lo and hi <= 239 - 6                             # 只在导出真实重叠里找（Flow 多给的帧不用）
        assert rep['接缝可见度'] < 3 and rep['调色'] == '只偏移'
        hist = c.get('/project/history', params={'dir': m['pdir']}).json()
        assert hist[-1]['命令'] == 'solve_apply' and hist[-1]['来源'] == 'Claude'
        # 样张能渲：第 100 帧颜色块里应该换成了补丁的新内容，框外和原片一样
        j = c.post('/job', json={'dir': m['pdir'], 'type': 'samples', 'args': {'frames': [100]}}).json()
        while j['state'] in ('queued', 'running'): j = c.get(f"/job/{j['id']}/wait", params={'timeout': 30}).json()
        assert j['state'] == 'done', j.get('error')
        sm = c.get('/project/samples', params={'dir': m['pdir']}).json()             # 界面叠样张层用
        assert sm['帧'] == [100] and sm['设置没变'] and sm['工作区'] == j['result']['work']
        c.post('/cmd', json={'dir': m['pdir'], 'cmd': 'undo', 'args': {}})          # 一键求解是一步，可以撤销
        p2 = c.get('/project/get', params={'dir': m['pdir'], 'path': '补丁.0'}).json()['value']
        assert '自动' not in p2 and p2['段'][0]['起点'] is None
        assert c.get('/project/samples', params={'dir': m['pdir']}).json()['设置没变'] is False
    for P in server.E.projects.values(): P.close()


def test_assign_segments():
    """各段对到导出的哪段：画面分得出就按画面；分不出（固定机位，各段一样像）按导入顺序。"""
    from xiufu.recognize import assign
    inf = float('inf')
    assert assign([[9.0, 2.0], [2.1, 9.0]], 2) == ([1, 0], '画面')
    assert assign([[2.0, 2.02], [2.01, 2.0]], 2) == ([0, 1], '导入顺序（画面分不出）')
    assert assign([[2.0, 2.0], [inf, 2.0]], 2) == ([0, 1], '画面')        # 短的那段只可能是第 2 段
    assert assign([[3.0, 2.0, 2.5]], 3) == ([1], '画面')


def test_solve_legacy_measure(material, tmp_path):
    """工程里没有导出档案（老办法做的补丁）：走测量。"""
    from fastapi.testclient import TestClient
    from xiufu import server
    m = material
    server.E = server.Engine()
    with TestClient(server.app) as c:
        pdir = c.post('/project/create', json={'original': m['orig'], 'dir': str(tmp_path / '修复工程'), 'shot': '33镜'}).json()['工程']
        p = _solve(c, pdir, m['hand'])
        rep = p['自动']
        assert rep['对齐方式'] == '测量' and rep['核心区来自'].startswith('差值图')
        assert abs(p['段'][0]['起点'] - 1) <= 1 and abs(p['段'][1]['起点'] - 192) <= 1
        assert p['替换区'] and rep['接缝可见度'] is not None
    for P in server.E.projects.values(): P.close()


def test_pick_fades():
    """补丁只覆盖原片一段时，结尾（开头）在补丁和原片最像的 8 帧里渐变，不硬切；覆盖整条就不设。"""
    from xiufu.auto import pick_fades
    ok = np.ones((40, 40), bool)
    ns = list(range(0, 100))
    err = {n: 5.0 for n in ns}
    for n in range(60, 68): err[n] = 1.0              # 第 60–67 帧补丁和原片最像
    for n in range(75, 80): err[n] = 12.0             # 片尾跑偏
    D16 = np.stack([np.full((40, 40), err[n], np.float16) for n in ns])
    an = {'ok': ok, 'ns': ns, 'D16': D16}
    f = pick_fades(an, [[5, 5, 35, 35]], [0, 79], 300)
    assert f['淡出']['帧'] == [60, 68] and f['淡入'] is None
    assert pick_fades(an, [[5, 5, 35, 35]], [0, 299], 300) == {'淡出': None, '淡入': None}
    f = pick_fades(an, [[5, 5, 35, 35]], [50, 99], 300)
    assert f['淡入']['帧'] == [60, 68]
