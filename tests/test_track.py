"""颜色块跟踪的单元测试：现做一段视频，带纹理的圆盘按已知轨迹（有小数像素）在有纹理的背景上移动，跟出来的位置和真值比。"""
import math, os, subprocess

import numpy as np, cv2
import pytest

from xiufu import boxes, track
from xiufu.project import Project, ProjectError

N, W, H = 120, 1280, 720


def truth(i):
    return 420 + 220 * math.sin(2 * math.pi * i / N), 300 + 0.6 * i


def _make(path):
    rng = np.random.default_rng(7)
    bg = cv2.GaussianBlur(rng.integers(40, 200, (H, W), np.uint8), (0, 0), 3)
    bg = cv2.cvtColor(bg, cv2.COLOR_GRAY2BGR)
    tex = cv2.GaussianBlur(rng.integers(0, 255, (161, 161, 3), np.uint8), (0, 0), 1.5)   # 圆盘的花纹
    yy, xx = np.mgrid[:161, :161]
    disc = ((xx - 80) ** 2 + (yy - 80) ** 2) <= 70 ** 2
    p = subprocess.Popen(['ffmpeg', '-v', 'error', '-y', '-f', 'rawvideo', '-pix_fmt', 'bgr24', '-s', f'{W}x{H}', '-r', '24', '-i', '-',
                          '-c:v', 'libx264', '-crf', '16', '-preset', 'ultrafast', '-pix_fmt', 'yuv420p', path], stdin=subprocess.PIPE)
    for i in range(N):
        cx, cy = truth(i)
        M = np.float32([[1, 0, cx - 80], [0, 1, cy - 80]])              # 小数像素平移
        layer = cv2.warpAffine(tex, M, (W, H), flags=cv2.INTER_CUBIC)
        mask = cv2.warpAffine(disc.astype(np.float32), M, (W, H), flags=cv2.INTER_LINEAR)[..., None]
        p.stdin.write((bg * (1 - mask) + layer * mask).astype(np.uint8).tobytes())
    p.stdin.close(); p.wait()
    return path


@pytest.fixture(scope='module')
def clip(tmp_path_factory):
    d = tmp_path_factory.mktemp('第42镜')
    return _make(str(d / '圆盘.mp4'))


def test_simplify():
    fr = np.arange(100, dtype=float)
    xy = np.stack([fr * 2, np.where(fr < 50, 0, (fr - 50) * 3)], 1)     # 折线：第 50 帧拐弯
    assert track.simplify(fr, xy) == [0, 50, 99]


def test_track_follows_known_path(tmp_path, clip):
    P = Project.create(str(tmp_path / '修复工程'), clip)
    P.apply('box_add', {'orient': '横', 'rect': [0, 0, 1280]})
    cx, cy = truth(60)
    b = P.apply('block_add', {'box': 1, 'color': '绿', 'rect': [cx - 50, cy - 40, 100, 80]})['颜色块']
    a = track.job_args(P, b, 60, [cx + 10, cy + 5])                     # 点在圆盘上、偏离圆心一点
    r = track.run(a, say=lambda s: None)
    xy = np.array(r['轨迹'])
    err = [math.dist(xy[i], (truth(i)[0] + 10, truth(i)[1] + 5)) for i in range(N)]
    assert max(err) < 1.0, (max(err), int(np.argmax(err)))             # 每一帧都在 1 像素以内（含小数像素运动）
    assert r['跟踪']['可疑'] == [] and r['跟踪']['范围'] == [0, N - 1]
    assert 5 <= len(r['关键帧']) <= 40                                   # 轨迹简化成少量关键帧
    # 写进工程：颜色块的每帧位置 = 轨迹 + 原来的相对位置（误差 ≤ 简化容差 + 跟踪误差）
    P.apply('track_apply', {'block': b, 'keys': r['关键帧'], 'info': r['跟踪']})
    c = P.get('导出框')[0]['颜色块'][0]
    for i in (0, 30, 60, 90, 119):
        x, y, w, h = boxes.block_rect(c, i)
        assert abs(x - (truth(i)[0] - 50)) < 2.6 and abs(y - (truth(i)[1] - 40)) < 2.6 and (w, h) == (100, 80)
    assert c['跟踪']['偏移'] == [60.0, 45.0]
    P.apply('undo')                                                       # 跟踪是一步，可以撤销
    assert P.get('导出框')[0]['颜色块'][0]['关键帧'][0]['帧'] is None


def test_track_args_checked(tmp_path, clip):
    P = Project.create(str(tmp_path / '修复工程'), clip)
    P.apply('box_add', {'orient': '竖', 'rect': [0, 0, 225]})               # 框在左边（225×400）
    b = P.apply('block_add', {'box': 1, 'color': '红', 'rect': [10, 10, 50, 50]})['颜色块']
    with pytest.raises(ValueError): track.job_args(P, b, 500, [20, 20])            # 帧号超出
    with pytest.raises(ValueError): track.job_args(P, b, 10, [1200, 600])          # 离导出框太远
    with pytest.raises(ProjectError): track.job_args(P, 99, 10, [20, 20])           # 没有这块


def test_luma_blocks_match_raw_decode(tmp_path, clip):
    """/frame/luma：解码器原样亮度按块求平均（10 位码值）。Mac 程序拿它和系统解码比，同一帧必须完全相同。"""
    from xiufu.frames import luma_blocks
    P = Project.create(str(tmp_path / '修复工程'), clip)
    r = luma_blocks(P, [5, 77])
    assert (r['w'], r['h'], r['f']) == (160, 90, 8)
    for x in r['frames']:
        b = subprocess.run(['ffmpeg', '-v', 'error', '-i', clip, '-vf', f"select=eq(n\\,{x['n']})", '-frames:v', '1',
                            '-f', 'rawvideo', '-pix_fmt', 'yuv420p', '-'], capture_output=True).stdout
        y = np.frombuffer(b[:W * H], np.uint8).reshape(H, W).astype(np.float32) * 4
        want = y.reshape(90, 8, 160, 8).mean(axis=(1, 3))
        import base64
        got = np.frombuffer(base64.b64decode(x['y']), np.float32).reshape(90, 160)
        assert np.abs(got - want).max() < 1e-3


def test_track_via_engine_job(tmp_path, clip):
    from fastapi.testclient import TestClient
    from xiufu import server
    server.E = server.Engine()
    with TestClient(server.app) as c:
        pdir = c.post('/project/create', json={'original': clip, 'dir': str(tmp_path / '修复工程')}).json()['工程']
        cmd = lambda name, args, src='Peter': c.post('/cmd', json={'dir': pdir, 'cmd': name, 'args': args, 'source': src}).json()
        cmd('box_add', {'orient': '横', 'rect': [0, 0, 1280]})
        cx, cy = truth(30)
        b = cmd('block_add', {'box': 1, 'color': '黑', 'rect': [cx - 40, cy - 40, 80, 80]})['颜色块']
        bad = c.post('/job', json={'dir': pdir, 'type': 'track', 'args': {'block': b, 'frame': 30, 'point': [5000, 5]}})
        assert bad.status_code == 400 and '画面外' in bad.json()['detail']
        j = c.post('/job', json={'dir': pdir, 'type': 'track', 'source': 'Claude', 'args': {'block': b, 'frame': 30, 'point': [cx, cy]}}).json()
        while j['state'] in ('queued', 'running'):
            j = c.get(f"/job/{j['id']}/wait", params={'timeout': 10}).json()
        assert j['state'] == 'done', j
        blk = c.get('/project/get', params={'dir': pdir, 'path': '导出框.0.颜色块.0'}).json()['value']
        assert blk['跟踪']['帧'] == 30 and len(blk['关键帧']) > 3
        x, y, w, h = boxes.block_rect(blk, 100)
        assert abs(x + 40 - truth(100)[0]) < 2.6 and abs(y + 40 - truth(100)[1]) < 2.6
        hist = c.get('/project/history', params={'dir': pdir}).json()
        assert hist[-1]['命令'] == 'track_apply' and hist[-1]['来源'] == 'Claude'
        cmd('block_set', {'block': b, 'rect': [10, 10, 20, 20]})               # 改成整段固定：跟踪信息去掉
        assert '跟踪' not in c.get('/project/get', params={'dir': pdir, 'path': '导出框.0.颜色块.0'}).json()['value']
    for P in server.E.projects.values(): P.close()
