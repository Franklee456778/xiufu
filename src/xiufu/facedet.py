"""Windows 找脸 / 五官点（Windows 版第 1 期，2026-12-15，用户定用 MediaPipe）。

Mac 照旧用系统自带的 Vision（face.py 的 Swift 小程序），结果逐位不变；Windows 没有 Vision，换成 Google MediaPipe：
- 找脸：BlazeFace 全距离模型（full-range，远处小脸也找得到），整幅 + 重叠分块，和 Vision 程序同一套合并
- 五官（转深度 人头模糊的睁眼度、侧脸方向）：Face Landmarker，在每张找到的脸周围裁一块再找点
- 输入输出和 Vision 程序完全一样（stdin 逐帧 BGRA，stdout 每帧一行 JSON），face.detect 照常调用
许可：mediapipe 代码 Apache-2.0；两个模型的官方说明（model card）写 Apache-2.0；环境里其余的包都是 BSD / MIT / Apache / MPL（只调用不改）。

环境：mediapipe 会装它自己的 opencv-contrib，和引擎钉死的 opencv（逐字节回归用）冲突，所以像转深度一样单独建一个环境，
子进程跑 detectors/mp_face.py（不导入 xiufu）。`xiufu face-env setup` 一条命令建好（uv 建环境 + 下载两个模型并核对 sha256）。
环境放在 %LOCALAPPDATA%\\视频修复工具\\face（Mac 上 ~/.cache/xiufu_face，只给开发对比用）；环境变量 XIUFU_FACE 可改。
"""
import hashlib, os, subprocess, sys, urllib.request

from . import plat

PYTHON = '3.14'
ENV_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'face_env.txt')
SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'detectors', 'mp_face.py')
LICENSE = 'mediapipe Apache-2.0；BlazeFace 全距离、Face Landmarker 模型 Apache-2.0'
# 模型：文件名 → (下载地址, sha256)。换模型要先查许可，再改这里
MODELS = {
    'blaze_face_full_range.tflite': (
        'https://huggingface.co/litert-community/MediaPipe-FaceDetector-BlazeFace-Full-Range/resolve/main/blaze_face_full_range.tflite',
        '3698b18f063835bc609069ef052228fbe86d9c9a6dc8dcb7c7c2d69aed2b181b'),
    'face_landmarker.task': (
        'https://storage.googleapis.com/mediapipe-models/face_landmarker/face_landmarker/float16/latest/face_landmarker.task',
        '64184e229b263107bc2b804c6625db1341ff2bb731874b0bcc2fe6544e0bc9ff'),
}


class FaceEnvError(Exception): pass


def home():
    if os.environ.get('XIUFU_FACE'): return os.environ['XIUFU_FACE']
    return os.path.join(plat.state_dir(), 'face') if plat.IS_WIN else os.path.expanduser('~/.cache/xiufu_face')


def model_dir():
    return os.path.join(home(), 'models')


def _sha256(p):
    h = hashlib.sha256()
    with open(p, 'rb') as f:
        for b in iter(lambda: f.read(1 << 20), b''): h.update(b)
    return h.hexdigest()


def _model_ok(name):
    p = os.path.join(model_dir(), name)
    if not os.path.exists(p): return False
    want = MODELS[name][1]
    return want is None or _sha256(p) == want


def status():
    py = plat.venv_python(os.path.join(home(), 'venv'))
    probs = []
    if not os.path.exists(py): probs.append(f'没有找脸环境（{py}）：运行 xiufu face-env setup')
    miss = [n for n in MODELS if not _model_ok(n)]
    if miss: probs.append(f'缺模型或模型不对：{"、".join(miss)}：运行 xiufu face-env setup（会联网下载，约 5 MB）')
    return {'可用': not probs, 'python': py, '模型目录': model_dir(), '许可': LICENSE, '问题': '；'.join(probs) or None}


def setup(say=print):
    """建找脸环境（uv，先离线用缓存，不行再联网）并下载两个模型，核对 sha256。"""
    import shutil
    uv = shutil.which('uv') or os.path.expanduser('~/.local/bin/' + plat.exe_name('uv'))
    if not os.path.exists(uv):
        raise FaceEnvError('要 uv 建环境：' + ('PowerShell 运行 powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"'
                                             if plat.IS_WIN else '终端运行 curl -LsSf https://astral.sh/uv/install.sh | sh'))
    venv = os.path.join(home(), 'venv'); py = plat.venv_python(venv)
    if not os.path.exists(py):
        say(f'建环境 {venv}（Python {PYTHON}）')
        subprocess.run([uv, 'venv', '-q', '--python', PYTHON, venv], check=True)
    say('装依赖（face_env.txt，版本钉死）')
    r = subprocess.run([uv, 'pip', 'install', '-q', '--offline', '--python', py, '-r', ENV_FILE], capture_output=True, text=True)
    if r.returncode:
        say('缓存里不全，联网装')
        subprocess.run([uv, 'pip', 'install', '-q', '--python', py, '-r', ENV_FILE], check=True)
    os.makedirs(model_dir(), exist_ok=True)
    for name, (url, want) in MODELS.items():
        if _model_ok(name): continue
        say(f'下载模型 {name}')
        dst = os.path.join(model_dir(), name)
        urllib.request.urlretrieve(url, dst + '.tmp')
        got = _sha256(dst + '.tmp')
        if want and got != want:
            os.remove(dst + '.tmp')
            raise FaceEnvError(f'{name} 下载下来的 sha256 不对（{got[:12]}…），没用它')
        os.replace(dst + '.tmp', dst)
    st = status()
    if not st['可用']: raise FaceEnvError(st['问题'])
    say('找脸环境好了')
    return st


def command(mode):
    """face.detect 用的检测程序命令（后面接 宽 高）。mode = 'face'（只要框）或 'eyes'（框 + 睁眼度 + 偏转）。"""
    st = status()
    if not st['可用']:
        from .face import FaceError
        raise FaceError(f'Windows 找脸要 MediaPipe 环境：{st["问题"]}')
    return [st['python'], '-I', SCRIPT, mode, model_dir()]
