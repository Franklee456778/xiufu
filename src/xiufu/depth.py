"""深度估计（提升画质素材用）：Depth-Anything-V2-Small，软件里锁死。

许可：只用 depth-anything/Depth-Anything-V2-Small-hf（Apache-2.0）。同系列 Base / Large / Giant 是 CC-BY-NC-4.0，不能商用——
这里只认 Small 的仓库名 + 快照号 + 权重 sha256，三样对不上就不跑（本机 HF 缓存里也有 Base，绝不加载）。

环境：torch 很大，不装进引擎自己的 .venv（引擎钉死 numpy / opencv 给逐字节回归用，分发版也不背 torch）。
单独的深度环境默认在 ~/.cache/xiufu_depth/venv（环境变量 XIUFU_DEPTH 可改），版本照 11-25 第4场02镜实际跑的 uv 环境原样钉死
（depth_env.txt，Python 3.12）；`xiufu depth setup` 一条命令建好。子进程跑 depth_runner.py，像 SAM 一样。
实测（11-27）：旧脚本 gen_small_depth_02.py 在这个环境里重跑，和 11-25 的成品 552 帧逐位相同。

流程：引擎解码（工具同一套解码）→ RGB 字节管道喂给 depth_runner → 按模型输出尺寸存 float32（缓存/深度/<指纹>.npy，几百 MB）
→ 引擎按 torch bicubic（align_corners=False，A=-0.75）的公式放大到原片尺寸（upsample）。改模糊、羽化、归一化都不用重跑深度。
"""
import hashlib, json, os, subprocess, sys

import numpy as np

from . import plat

MODEL_ID = 'depth-anything/Depth-Anything-V2-Small-hf'      # Apache-2.0；Base/Large/Giant 是 CC-BY-NC，不许用
REVISION = '5426e4f0f36572d16453bbda7a8389317b1bef99'
WEIGHT_SHA256 = '3152477ce0d8d6978d76b995120de97cb5b928701fd0f817769f59e249a16b70'
LICENSE = 'Apache-2.0'
PYTHON = '3.12.10'
ENV_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'depth_env.txt')


class DepthError(Exception): pass


def home():
    if os.environ.get('XIUFU_DEPTH'): return os.environ['XIUFU_DEPTH']
    if plat.IS_WIN:              # Windows：和 SAM 2 共用显卡环境（gpuenv.py）
        from . import gpuenv
        return gpuenv.home()
    return os.path.expanduser('~/.cache/xiufu_depth')


def hf_home():
    if os.environ.get('HF_HUB_CACHE'): return os.environ['HF_HUB_CACHE']
    if plat.IS_WIN and not os.environ.get('HF_HOME'):      # Windows：模型也放进安装目录（卸载时一起删）
        from . import gpuenv
        return os.path.join(gpuenv.home(), 'huggingface', 'hub')
    return os.path.join(os.environ.get('HF_HOME') or os.path.expanduser('~/.cache/huggingface'), 'hub')


def model_dir():
    return os.path.join(hf_home(), 'models--' + MODEL_ID.replace('/', '--'), 'snapshots', REVISION)


def status():
    if os.environ.get('XIUFU_DEPTH_RUNNER'):      # 测试用：假的深度程序（同样的输入输出），用引擎自己的 Python 跑
        return {'可用': True, 'python': sys.executable, '模型': MODEL_ID, '快照': REVISION, '许可': LICENSE, '模型目录': model_dir(),
                '问题': None, '说明': f'测试：用 {os.environ["XIUFU_DEPTH_RUNNER"]}'}
    py = plat.venv_python(os.path.join(home(), 'venv'))
    md = model_dir()
    have_model = all(os.path.exists(os.path.join(md, f)) for f in ('config.json', 'preprocessor_config.json', 'model.safetensors'))
    probs = []
    if not os.path.exists(py): probs.append(f'没有深度环境（{py}）：运行 xiufu depth setup')
    if not have_model: probs.append(f'本机没有 {MODEL_ID} 的快照 {REVISION[:8]}：运行 xiufu depth setup（会从 Hugging Face 下载，约 100 MB）')
    return {'可用': not probs, 'python': py, '模型': MODEL_ID, '快照': REVISION, '许可': LICENSE, '模型目录': md,
            '问题': '；'.join(probs) or None,
            '说明': '只认 Depth-Anything-V2-Small（Apache-2.0）；Base/Large/Giant 是 CC-BY-NC，软件里锁死不用'}


def setup(say=print):
    """建深度环境（uv，先离线用缓存，不行再联网）并把锁定的模型快照拉到本机。Windows：装共用的显卡环境（gpuenv.setup）。"""
    if plat.IS_WIN and not os.environ.get('XIUFU_DEPTH'):
        from . import gpuenv
        try: gpuenv.setup(say=say)
        except gpuenv.GpuEnvError as e: raise DepthError(str(e))
        st = status()
        if not st['可用']: raise DepthError(st['问题'])
        return st
    uv = plat.find_uv()
    if not uv: raise DepthError('要 uv 建环境：' + plat.uv_hint())
    venv = os.path.join(home(), 'venv'); py = plat.venv_python(venv)
    if not os.path.exists(py):
        say(f'建环境 {venv}（Python {PYTHON}）')
        subprocess.run([uv, 'venv', '-q', '--python', PYTHON, venv], check=True)
    say('装依赖（depth_env.txt，版本钉死）')
    r = subprocess.run([uv, 'pip', 'install', '-q', '--offline', '--python', py, '-r', ENV_FILE], capture_output=True, text=True)
    if r.returncode:
        say('缓存里不全，联网装')
        subprocess.run([uv, 'pip', 'install', '-q', '--python', py, '-r', ENV_FILE], check=True)
    if not status()['可用']:
        say(f'下载 {MODEL_ID}@{REVISION[:8]}')
        code = ('from huggingface_hub import snapshot_download as s; '
                f's({MODEL_ID!r}, revision={REVISION!r}, allow_patterns=["config.json","preprocessor_config.json","model.safetensors"])')
        subprocess.run([py, '-I', '-c', code], check=True)
    st = status()
    if not st['可用']: raise DepthError(st['问题'])
    return st


def cache_key(orig, a, b, matrix):
    st = os.stat(orig)
    s = json.dumps([os.path.abspath(orig), st.st_size, int(st.st_mtime), a, b, matrix, REVISION, 'v1'])
    return hashlib.sha1(s.encode()).hexdigest()[:16]


def infer(frames_u8, W, H, N, out, jdir, progress=None, say=print, batch=8, haar=None, haar_out=None, do_depth=True):
    """frames_u8：逐帧 RGB uint8（H, W, 3）的迭代器，正好 N 帧。结果存 out（.npy，(N, h, w) float32，模型输出尺寸）。
    haar = 旧 tracks.json 配置：顺带在深度环境里做 Haar 人头检测（OpenCV 4.13；引擎的 OpenCV 5 没有），结果存 haar_out。do_depth=False：只做 Haar。"""
    st = status()
    if not os.path.exists(st['python']): raise DepthError(st['问题'])
    if do_depth and not st['可用']: raise DepthError(st['问题'])
    os.makedirs(os.path.dirname(out), exist_ok=True); os.makedirs(jdir, exist_ok=True)
    jf = os.path.join(jdir, 'depth_job.json')
    with open(jf, 'w', encoding='utf-8') as f:
        json.dump({'深度': do_depth, '模型目录': st['模型目录'], '权重sha256': WEIGHT_SHA256, '宽': W, '高': H, '帧数': N, '批': batch,
                   '输出': out, 'haar': haar, 'haar输出': haar_out}, f, ensure_ascii=False)
    runner = os.environ.get('XIUFU_DEPTH_RUNNER') or os.path.join(os.path.dirname(os.path.abspath(__file__)), 'depth_runner.py')
    say((f'深度：{MODEL_ID}（{LICENSE}），' if do_depth else '') + ('Haar 人头，' if haar else '') + f'{N} 帧 {W}×{H}')
    env = dict(os.environ, HF_HUB_OFFLINE='1', TRANSFORMERS_OFFLINE='1')
    p = subprocess.Popen([st['python'], '-I', runner, jf], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                         text=False, bufsize=0, env=env)
    import threading
    tail, shape = [], [None]

    def reader():
        for raw in p.stdout:
            line = raw.decode('utf-8', 'replace').rstrip()
            if line.startswith('@progress '):
                q = json.loads(line[10:])
                if progress: progress(q['done'], q['total'])
            elif line.startswith('@shape '): shape[0] = json.loads(line[7:])
            elif line.strip(): tail.append(line); del tail[:-30]
    t = threading.Thread(target=reader, daemon=True); t.start()
    k = 0
    try:
        for im in frames_u8:
            if k >= N: break
            p.stdin.write(np.ascontiguousarray(im, np.uint8).tobytes()); k += 1
        p.stdin.close()
    except BrokenPipeError:
        pass
    p.wait(); t.join()
    if p.returncode or (do_depth and shape[0] is None):
        raise DepthError('深度推理出错：\n' + '\n'.join(tail[-15:]))
    if k != N: raise DepthError(f'只送了 {k} 帧，要 {N} 帧')
    return out


# ---------- 放大（torch bicubic 的公式，align_corners=False，A=-0.75，边界下标夹住） ----------
def _cubic_matrix(n_in, n_out):
    """一维放大矩阵 (n_out, n_in)。数值照 torch CPU/MPS 的做法：比例取 float32，下标用乘加（FMA）算完再舍入成 float32，
    权重全程 float32——和 torch 的权重差 < 1e-6（只用 float64 算会差到 1e-4，放大后的深度最多差 0.0005）。"""
    f = np.float32
    A, one = f(-0.75), f(1)
    scale = np.float64(f(n_in / n_out))
    M = np.zeros((n_out, n_in), np.float64)
    for i in range(n_out):
        real = f(scale * (i + 0.5) - 0.5)
        i0 = int(np.floor(real)); t = f(real - f(i0))
        x1, x2, x3 = t + one, one - t, f(2) - t
        w = (((A * x1 - f(5) * A) * x1 + f(8) * A) * x1 - f(4) * A,
             ((A + f(2)) * t - (A + f(3))) * t * t + one,
             ((A + f(2)) * x2 - (A + f(3))) * x2 * x2 + one,
             ((A * x3 - f(5) * A) * x3 + f(8) * A) * x3 - f(4) * A)
        for k in range(4):
            M[i, min(max(i0 - 1 + k, 0), n_in - 1)] += w[k]
    return M


class Upsampler:
    def __init__(self, h, w, H, W):
        self.Wy = _cubic_matrix(h, H).astype(np.float32)
        self.WxT = _cubic_matrix(w, W).T.astype(np.float32).copy()

    def __call__(self, d):
        return (self.Wy @ np.asarray(d, np.float32)) @ self.WxT
