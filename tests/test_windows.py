"""Windows 版第 1 期（12-15）：Mac / Windows 不一样的地方（plat.py、找脸检测器、抠像开关、代理）。
在 Mac 上跑：Mac 的路径、编码器和以前逐字相同；Windows 的路径和拦截在 Mac 上模拟（把 plat.IS_WIN 临时改成真）。
在 Windows 上跑（GitHub Actions 的 windows-latest）：文件锁（msvcrt）、进程管理（psutil）、代理编码真的跑一遍。跑：uv run pytest -q"""
import json, os, subprocess, sys, time

import numpy as np
import pytest

from xiufu import connect, face, facedet, keying, plat, proxy
from xiufu.project import ProjectError

WIN = sys.platform == 'win32'


@pytest.mark.skipif(sys.platform != 'darwin', reason='核对 Mac 上的路径和以前写死的一样')
def test_mac_paths_unchanged():
    from xiufu import client, ops
    lib = os.path.expanduser('~/Library')
    assert plat.state_dir() == os.path.join(lib, 'Application Support', '视频修复工具') == client.STATE_DIR
    assert plat.cache_dir() == os.path.join(lib, 'Caches', '视频修复工具') == face.CACHE
    assert plat.tmp_dir() == '/tmp' and plat.venv_python('/a/venv') == '/a/venv/bin/python'
    assert connect.ENTRY == os.path.join(lib, 'Application Support', '视频修复工具', 'bin', 'xiufu')
    assert proxy.FILE == os.path.join('缓存', '代理.mov')
    assert plat.preview_venc() == ['-c:v', 'hevc_videotoolbox', '-profile:v', 'main10', '-pix_fmt', 'p010le', '-q:v', '95', '-tag:v', 'hvc1']
    assert connect.claude_desktop_config() == os.path.join(lib, 'Application Support', 'Claude', 'claude_desktop_config.json')
    if not os.environ.get('XIUFU_TRUST_FILE'):
        assert ops._trust_path() == os.path.join(lib, 'Application Support', '视频修复工具', 'trusted_ops.json')


def test_windows_paths(monkeypatch, tmp_path):
    monkeypatch.setattr(plat, 'IS_WIN', True)
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path / 'Local')); monkeypatch.setenv('APPDATA', str(tmp_path / 'Roaming'))
    assert plat.state_dir() == os.path.join(str(tmp_path / 'Local'), '视频修复工具')
    assert plat.cache_dir() == os.path.join(str(tmp_path / 'Local'), '视频修复工具', 'Caches')
    assert plat.venv_python('v') == os.path.join('v', 'Scripts', 'python.exe') and plat.exe_name('uv') == 'uv.exe'
    assert connect.claude_desktop_config() == os.path.join(str(tmp_path / 'Roaming'), 'Claude', 'claude_desktop_config.json')
    monkeypatch.delenv('XIUFU_FACE', raising=False)
    assert facedet.home() == os.path.join(str(tmp_path / 'Local'), '视频修复工具', 'face')


def test_file_lock(tmp_path):
    """同一个锁文件：第二个句柄锁不上（BlockingIOError），锁文件里写的进程号别的句柄照样读得到（Windows 的锁是强制的，所以锁在 1 MB 处）；放开后能锁。"""
    p = tmp_path / '.lock'
    a = open(p, 'a+', encoding='utf-8'); plat.lock(a)
    a.seek(0); a.truncate(); a.write('12345'); a.flush()
    b = open(p, 'a+', encoding='utf-8')
    with pytest.raises(BlockingIOError):
        plat.lock(b)
    with open(p, encoding='utf-8') as c: assert c.read().strip() == '12345'
    plat.unlock(a); a.close()
    plat.lock(b); plat.unlock(b); b.close()


def test_project_lock_and_reopen(tmp_path):
    """工程锁：开着的工程别的句柄打不开；关掉以后能再开（Windows 上走 msvcrt）。"""
    from xiufu.project import LockedError, Project
    from test_export import _video
    orig = _video(str(tmp_path / '原片.mp4'), '64x64', 4)
    P = Project.create(str(tmp_path / '修复工程'), orig, shot='15镜')
    with pytest.raises(LockedError):
        Project(P.dir)
    P.close()
    Q = Project(P.dir); Q.close()


def test_detached_process_and_end():
    """后台进程：和当前进程脱钩地开（Windows 新进程组、不弹窗口），能认出活着、能结束。"""
    p = plat.detached_popen([sys.executable, '-c', 'import time; time.sleep(30)  # xiufu-test-marker'],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
    try:
        assert p.poll() is None
        if WIN:
            assert plat.win_alive(p.pid) and 'xiufu-test-marker' in plat.win_cmdline(p.pid)
            assert any(pid == p.pid for pid, _ in plat.win_processes())
            plat.win_end(p.pid, force=True)
            p.wait(10)
            assert not plat.win_alive(p.pid)
    finally:
        if p.poll() is None: p.kill(); p.wait()


@pytest.mark.skipif(not WIN, reason='psutil 只在 Windows 上装')
def test_client_cleanup_uses_psutil(monkeypatch):
    from xiufu import client
    p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)', 'xiufu.server'])     # 命令行里带 xiufu.server = 像个旧引擎
    try:
        monkeypatch.setattr(client, '_state', lambda: None)
        killed = client.cleanup_orphan_servers()
        assert p.pid in killed
        p.wait(10)
    finally:
        if p.poll() is None: p.kill(); p.wait()


def test_keying_blocked_on_windows(monkeypatch):
    monkeypatch.setattr(plat, 'IS_WIN', True)
    st = keying.status()
    assert st['可用'] is False and 'Windows' in st['问题']
    with pytest.raises(ProjectError, match='Windows'):
        keying.require()
    with pytest.raises(ProjectError, match='Windows'):
        keying.job_args(None, '抠像1', {}, 'j1')


def test_face_backend_needs_env(monkeypatch, tmp_path):
    """Windows（或 Mac 上 XIUFU_FACE_BACKEND=mediapipe）找脸走 MediaPipe：没装环境时说清楚怎么装。"""
    monkeypatch.delenv('XIUFU_FACE_DETECTOR', raising=False)
    monkeypatch.setenv('XIUFU_FACE_BACKEND', 'mediapipe'); monkeypatch.setenv('XIUFU_FACE', str(tmp_path / '空'))
    assert face.use_mediapipe()
    with pytest.raises(face.FaceError, match='face-env setup'):
        face.detector()
    st = facedet.status()
    assert not st['可用'] and 'face-env setup' in st['问题']


def _mp_ready():
    try: return facedet.status()['可用']
    except Exception: return False


@pytest.mark.skipif(not _mp_ready(), reason='没有 MediaPipe 找脸环境（xiufu face-env setup；Windows 的 Actions 里会装）')
@pytest.mark.parametrize('mode,extra', [('face', 0), ('eyes', 3)])
def test_mediapipe_detector_runs(tmp_path, mode, extra):
    """真 MediaPipe：能跑、每帧一行（测试图里没有脸）；和 Vision 程序同样的输入输出。"""
    from test_export import _video
    v = _video(str(tmp_path / '无脸.mp4'), '640x360', 6)
    res = face.detect(v, 640, 360, 6, say=lambda *a: None, exe=facedet.command(mode), extra=extra)
    assert len(res) == 6 and all(f == [] for f in res)


@pytest.mark.skipif(not WIN, reason='Windows 上的代理文件名')
def test_windows_proxy_name():
    assert proxy.FILE.endswith('代理.mp4')


@pytest.mark.parametrize('info,want', [
    (None, 'cpu'),
    ({'显卡': 'RTX 5090', '算力': 12.0, '驱动CUDA': 13.1}, 'cu130'),
    ({'显卡': 'RTX 4090', '算力': 8.9, '驱动CUDA': 13.0}, 'cu130'),
    ({'显卡': 'RTX 4070', '算力': 8.9, '驱动CUDA': 12.8}, 'cu126'),
    ({'显卡': 'GTX 1080', '算力': 6.1, '驱动CUDA': 13.0}, 'cu126'),
    ({'显卡': 'GTX 680', '算力': 3.0, '驱动CUDA': 11.0}, 'cpu'),
    ({'显卡': 'RTX 5070', '算力': 12.0, '驱动CUDA': 12.8}, '要更新显卡驱动'),
    ({'显卡': 'RTX 3060', '算力': 8.6, '驱动CUDA': 12.4}, '驱动太旧'),
])
def test_gpu_torch_variant(monkeypatch, info, want):
    """按显卡和驱动挑 torch：RTX 50 系只有 CUDA 13 的版本认得；驱动不够新的说清楚怎么办。"""
    from xiufu import gpuenv
    if info is None: monkeypatch.setattr(gpuenv, 'gpu_info', lambda: None)
    if want.startswith('cu') or want == 'cpu':
        assert gpuenv.torch_variant(info)[0] == want
    else:
        with pytest.raises(gpuenv.GpuEnvError, match=want):
            gpuenv.torch_variant(info)


def test_windows_gpu_env_shared(monkeypatch, tmp_path):
    """Windows：SAM 2、转深度都指到同一个显卡环境，深度模型也在里面；没装时提示运行 xiufu gpu-env setup。"""
    from xiufu import depth, gpuenv, sam
    monkeypatch.setattr(plat, 'IS_WIN', True)
    for k in ('XIUFU_SAM2', 'XIUFU_DEPTH', 'XIUFU_GPU', 'HF_HUB_CACHE', 'HF_HOME', 'XIUFU_SAM2_PYTHON'): monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path))
    g = os.path.join(str(tmp_path), '视频修复工具', 'gpu')
    assert gpuenv.home() == sam.sam_home() == depth.home() == g
    assert depth.hf_home() == os.path.join(g, 'huggingface', 'hub')
    st = gpuenv.status()
    assert not st['可用'] and 'gpu-env setup' in st['问题']
    assert 'gpu-env setup' in sam.status()['问题']


def test_imread_imwrite_chinese_path(tmp_path, monkeypatch):
    """Windows 上 OpenCV 不认中文路径，plat.imread / imwrite 改走 imdecode / imencode：存出来的文件和读回来的像素要和 Mac 直接调 cv2 一模一样。"""
    import cv2
    import numpy as np
    from xiufu import plat
    d = tmp_path / '修复工程' / '证据'
    d.mkdir(parents=True)
    rng = np.random.default_rng(0)
    cases = [('f001_步1.png', rng.integers(0, 65535, (20, 30, 3), dtype=np.uint16), None, cv2.IMREAD_UNCHANGED),
             ('九宫格_3.jpg', rng.integers(0, 255, (20, 30, 3), dtype=np.uint8), [cv2.IMWRITE_JPEG_QUALITY, 88], None),
             ('提示_遮罩.png', rng.integers(0, 255, (20, 30), dtype=np.uint8), None, cv2.IMREAD_GRAYSCALE)]
    for name, im, params, flags in cases:
        ext = os.path.splitext(name)[1]
        ref = cv2.imencode(ext, im, params or [])[1].tobytes()                 # 和路径无关的标准答案
        ref_px = cv2.imdecode(np.frombuffer(ref, np.uint8), cv2.IMREAD_COLOR if flags is None else flags)
        win = str(d / f'win_{name}')
        monkeypatch.setattr(plat, 'IS_WIN', True)
        assert plat.imwrite(win, im, params) and open(win, 'rb').read() == ref
        assert np.array_equal(plat.imread(win, flags), ref_px)
        if not WIN:                                                            # Mac：照旧直接调 cv2，结果一样
            mac = str(d / f'mac_{name}')
            monkeypatch.setattr(plat, 'IS_WIN', False)
            assert plat.imwrite(mac, im, params) and open(mac, 'rb').read() == ref
            got = plat.imread(mac, flags)
            assert got.dtype == ref_px.dtype and np.array_equal(got, ref_px)
    monkeypatch.setattr(plat, 'IS_WIN', True)
    assert plat.imread(str(d / '没有这个.png')) is None
