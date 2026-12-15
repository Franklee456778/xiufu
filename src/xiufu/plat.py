"""Mac / Windows 不一样的地方都收在这（Windows 版第 1 期，2026-12-15）。

- 路径：Mac 照旧 ~/Library/Application Support/视频修复工具、~/Library/Caches/视频修复工具、/tmp；
  Windows 全放 %LOCALAPPDATA%\\视频修复工具（缓存在它下面的 Caches）
- 文件锁：Mac 照旧 fcntl.flock 锁整个文件；Windows 用 msvcrt 锁文件 1 MB 处的 1 个字节（Windows 的锁是强制的，
  锁在文件开头的话别的进程连锁文件里写的进程号都读不了）
- 进程：Mac 的写法（os.kill、ps、lsof）留在原处不动，Windows 走这里的 psutil（BSD-3，只在 Windows 上装）。
  注意 Windows 上 os.kill(pid, 0) 不是「问问还活着没」，是直接把进程结束掉，所以 Windows 一律不用 os.kill
- 后台进程：Mac 照旧 start_new_session；Windows 新进程组 + 不弹黑窗口（引擎再开的 ffmpeg 也跟着不弹）
- 编码器：Mac 的苹果硬件编码器 Windows 没有，见 preview_venc() / proxy 里的说明
- 图片读写：Windows 上 OpenCV 不认中文路径，一律走 imread() / imwrite()
Mac 上这里返回的东西和以前写死在各处的逐字相同，不改变 Mac 的行为和输出。
"""
import os, subprocess, sys, tempfile, time

IS_WIN = sys.platform == 'win32'
APP = '视频修复工具'


# ---------- 路径 ----------
def _local_appdata():
    return os.environ.get('LOCALAPPDATA') or os.path.join(os.path.expanduser('~'), 'AppData', 'Local')


def state_dir():
    """引擎运行状态（engine.json、engine.log、server.lock、bin/、trusted_ops.json）。"""
    if IS_WIN: return os.path.join(_local_appdata(), APP)
    return os.path.expanduser('~/Library/Application Support/' + APP)


def cache_dir():
    """可以随时删的缓存（编好的检测程序等）。"""
    if IS_WIN: return os.path.join(_local_appdata(), APP, 'Caches')
    return os.path.expanduser('~/Library/Caches/' + APP)


def tmp_dir():
    return tempfile.gettempdir() if IS_WIN else '/tmp'


# ---------- 图片读写 ----------
# OpenCV 在 Windows 上按本机代码页解释路径，路径里有中文（%LOCALAPPDATA%\视频修复工具、「修复工程」、证据图名）就读不到、
# 也写不出（imwrite 只返回 False 不报错）。Windows 改成 Python 读写字节 + cv2.imdecode / imencode；Mac 原样调 cv2。
def imread(path, flags=None):
    import cv2
    if not IS_WIN:
        return cv2.imread(path) if flags is None else cv2.imread(path, flags)
    import numpy as np
    try:
        data = np.fromfile(path, np.uint8)
    except OSError:
        return None
    if data.size == 0: return None
    return cv2.imdecode(data, cv2.IMREAD_COLOR if flags is None else flags)


def imwrite(path, img, params=None):
    import cv2
    if not IS_WIN:
        return cv2.imwrite(path, img) if params is None else cv2.imwrite(path, img, params)
    ok, buf = cv2.imencode(os.path.splitext(path)[1], img, [] if params is None else params)
    if ok: buf.tofile(path)
    return bool(ok)


def venv_python(venv):
    """虚拟环境里的 python：Mac venv/bin/python，Windows venv\\Scripts\\python.exe。"""
    return os.path.join(venv, 'Scripts', 'python.exe') if IS_WIN else os.path.join(venv, 'bin', 'python')


def exe_name(name):
    return name + '.exe' if IS_WIN else name


# ---------- uv（建找脸、显卡、深度环境用） ----------
def find_uv():
    """PATH 里的 → ~/.local/bin（uv 官方安装脚本放的地方）→ 安装包放的 %LOCALAPPDATA%\\视频修复工具\\bin。找不到返回 None。"""
    import shutil
    for p in (shutil.which('uv'), os.path.expanduser('~/.local/bin/' + exe_name('uv')), os.path.join(state_dir(), 'bin', exe_name('uv'))):
        if p and os.path.exists(p): return p
    return None


def uv_hint():
    return ('重新运行安装包里的「安装.bat」（会装好 uv）' if IS_WIN
            else '终端运行 curl -LsSf https://astral.sh/uv/install.sh | sh')


def uv_env():
    """Windows：uv 下载的 Python 和缓存都放进 %LOCALAPPDATA%\\视频修复工具（卸载时整个删掉就干净）；Mac 照旧（None = 继承）。"""
    if not IS_WIN: return None
    return {**os.environ, 'UV_PYTHON_INSTALL_DIR': os.path.join(state_dir(), 'python'), 'UV_CACHE_DIR': os.path.join(state_dir(), 'uv-cache'),
            'UV_LINK_MODE': 'copy', 'PYTHONUTF8': '1'}


# ---------- 文件锁 ----------
_WIN_LOCK_AT = 1 << 20


def lock(f, block=False):
    """给 open(…, 'a+') 打开的文件加排他锁；被别的进程锁着、又不等时抛 BlockingIOError（和 fcntl 一样）。"""
    if not IS_WIN:
        import fcntl
        fcntl.flock(f, fcntl.LOCK_EX if block else fcntl.LOCK_EX | fcntl.LOCK_NB)
        return
    import msvcrt
    f.flush()
    fd = f.fileno()
    while True:
        old = os.lseek(fd, 0, os.SEEK_CUR)
        os.lseek(fd, _WIN_LOCK_AT, os.SEEK_SET)
        try:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            return
        except OSError:
            if not block: raise BlockingIOError('文件被别的进程锁着')
        finally:
            os.lseek(fd, old, os.SEEK_SET)
        time.sleep(0.1)


def unlock(f):
    if not IS_WIN:
        import fcntl
        fcntl.flock(f, fcntl.LOCK_UN)
        return
    import msvcrt
    f.flush()
    fd = f.fileno()
    old = os.lseek(fd, 0, os.SEEK_CUR)
    os.lseek(fd, _WIN_LOCK_AT, os.SEEK_SET)
    try: msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
    except OSError: pass
    finally: os.lseek(fd, old, os.SEEK_SET)


# ---------- 进程（Windows 用；Mac 的写法留在各处原样） ----------
def win_alive(pid):
    import psutil
    try:
        return psutil.Process(int(pid)).status() != psutil.STATUS_ZOMBIE
    except (psutil.NoSuchProcess, psutil.AccessDenied, ValueError):
        return False


def win_cmdline(pid):
    import psutil
    try:
        return ' '.join(psutil.Process(int(pid)).cmdline())
    except (psutil.Error, ValueError, OSError):
        return ''


def win_processes(with_exe=False):
    """[(进程号, 命令行), ...]：看得到的全部进程；with_exe=True 时是 (进程号, 程序文件名, 命令行)。"""
    import psutil
    out = []
    for p in psutil.process_iter(['pid', 'cmdline', 'name']):
        try:
            cmd = ' '.join(p.info['cmdline'] or [])
            out.append((p.info['pid'], p.info['name'] or '', cmd) if with_exe else (p.info['pid'], cmd))
        except (psutil.Error, TypeError): pass
    return out


def win_end(pid, force=False):
    """结束进程（Windows 上「请退出」和「强杀」都是 TerminateProcess，force 只为和 Mac 的两步对应）。"""
    import psutil
    try:
        p = psutil.Process(int(pid))
        p.kill() if force else p.terminate()
    except (psutil.Error, ValueError, OSError):
        pass


def detached_popen(cmd, **kw):
    """开一个和当前进程脱钩的后台进程（引擎）。Mac：新会话；Windows：新进程组、不弹窗口，能脱离父进程的作业对象就脱离
    （Claude 等程序退出时会连带结束作业里的进程）。"""
    if not IS_WIN:
        return subprocess.Popen(cmd, start_new_session=True, **kw)
    base = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
    try:
        return subprocess.Popen(cmd, creationflags=base | subprocess.CREATE_BREAKAWAY_FROM_JOB, **kw)
    except OSError:
        return subprocess.Popen(cmd, creationflags=base, **kw)


# ---------- 编码器 ----------
_nvenc = None


def _nvenc_ok():
    """这台机器的 ffmpeg 能不能真用 NVIDIA 硬件 HEVC 10 位（列表里有不算数，没 N 卡时一用就报错）：试编 8 帧，结果缓存。"""
    global _nvenc
    if _nvenc is None:
        try:
            r = subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'testsrc2=s=256x144:r=24:d=0.34',
                                '-c:v', 'hevc_nvenc', '-profile:v', 'main10', '-pix_fmt', 'p010le', '-f', 'null', '-'],
                               capture_output=True, timeout=30)
            _nvenc = r.returncode == 0
        except (OSError, subprocess.SubprocessError):
            _nvenc = False
    return _nvenc


def preview_venc():
    """「预览」档（给人整段播一遍看，不是交付）的视频编码参数。
    Mac：苹果硬件 HEVC 10 位 q95（照旧）；Windows：有 N 卡用 NVENC HEVC 10 位（近无损档），没有就 libx265 10 位 ultrafast crf 10。"""
    if not IS_WIN:
        return ['-c:v', 'hevc_videotoolbox', '-profile:v', 'main10', '-pix_fmt', 'p010le', '-q:v', '95', '-tag:v', 'hvc1']
    if _nvenc_ok():
        return ['-c:v', 'hevc_nvenc', '-profile:v', 'main10', '-pix_fmt', 'p010le', '-preset', 'p5', '-rc', 'constqp', '-qp', '12',
                '-tag:v', 'hvc1']
    return ['-c:v', 'libx265', '-preset', 'ultrafast', '-crf', '10', '-pix_fmt', 'yuv420p10le', '-tag:v', 'hvc1',
            '-x265-params', 'log-level=error']


def torch_device(torch):
    """SAM 2 / 深度用的设备：Mac 有 Metal 用 mps（照旧），有 NVIDIA 用 cuda，都没有用 cpu。"""
    if torch.backends.mps.is_available(): return 'mps'
    if torch.cuda.is_available(): return 'cuda'
    return 'cpu'
