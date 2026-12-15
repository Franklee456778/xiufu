"""Windows 显卡环境：SAM 2 手画遮罩跟踪 + 转深度共用一个（Windows 打包，2026-12-15）。

Mac 上两个环境照旧分开、手搭（~/.cache/choir_sam2、~/.cache/xiufu_depth），这里只管 Windows：
- 一个环境装两样，省一份 torch（CUDA 版约 3 GB）。放在 %LOCALAPPDATA%\\视频修复工具\\gpu（环境变量 XIUFU_GPU 可改）：
    venv\\                     Python 3.12 + torch CUDA 版 + gpu_env_win.txt（版本钉死）
    sam2\\                     SAM 2 源码（按提交号下，和 Mac 上用的同一版）；sam2\\checkpoints\\ 放模型
  sam.py / depth.py 在 Windows 上默认都指到这里（XIUFU_SAM2 / XIUFU_DEPTH 照样能改）
- torch 版本按显卡和驱动挑（nvidia-smi）：RTX 50 系（算力 12.x）、或驱动支持 CUDA 13 的 → cu130；其余 → cu126；
  没有 NVIDIA 显卡 → CPU 版（能用，很慢）
- SAM 2 不 pip 装（要编 CUDA 扩展，Windows 上常编不过）：下源码解开，用 .pth 把它加进 Python 路径（和 Mac 上 pip -e 一样），
  不编扩展只少一个补洞的后处理，SAM 2 自己会跳过
许可：torch BSD-3；SAM 2 代码和 SAM 2.1 模型 Apache-2.0；Depth-Anything-V2-Small Apache-2.0；其余见 gpu_env_win.txt 开头。
"""
import hashlib, json, os, re, shutil, subprocess, sys, urllib.request, zipfile

from . import plat

PYTHON = '3.12.10'
TORCH, TORCHVISION = '2.14.1', '0.29.1'
TORCH_INDEX = 'https://download.pytorch.org/whl/'
ENV_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'gpu_env_win.txt')
SAM2_COMMIT = '2b90b9f5ceec907a1c18123530e92e794ad901a4'        # Mac 上 ~/.cache/choir_sam2/sam2 用的同一个提交（2024-12-15）
SAM2_ZIP = f'https://github.com/facebookresearch/sam2/archive/{SAM2_COMMIT}.zip'
# 源码包内容指纹：包里每个文件（按路径排序）「路径\0sha256\n」连起来再算 sha256。GitHub 每次现打的 zip 压缩字节不保证一样，
# 所以不核对 zip 本身，核对解出来的内容。值是用 Mac 上这个提交的 git 仓库算的（569 个文件，含 4 个软链接，软链接的内容 = 指向的路径）
SAM2_CONTENT_SHA256 = '609420a828723815ffe856dbff43fb654515375ead2d32202a74d55a4eb3a7af'
_CKPT = 'https://dl.fbaipublicfiles.com/segment_anything_2/092824/'
# SAM 2.1 模型：名字（sam.MODELS 的键）→ (文件, sha256, 字节数)；sha256 是 Mac 上正在用的那几个文件量的
SAM2_MODELS = {
    '大': ('sam2.1_hiera_large.pt', '2647878d5dfa5098f2f8649825738a9345572bae2d4350a2468587ece47dd318', 898083611),
    '中': ('sam2.1_hiera_base_plus.pt', 'a2345aede8715ab1d5d31b4a509fb160c5a4af1970f199d9054ccfb746c004c5', 323606802),
    '小': ('sam2.1_hiera_small.pt', '6d1aa6f30de5c92224f8172114de081d104bbd23dd9dc5c58996f0cad5dc4d38', 184416285),
}
LICENSE = 'torch BSD-3；SAM 2 代码与 SAM 2.1 模型 Apache-2.0；Depth-Anything-V2-Small Apache-2.0'


class GpuEnvError(Exception): pass


def home():
    return os.environ.get('XIUFU_GPU') or os.path.join(plat.state_dir(), 'gpu')


def python():
    return plat.venv_python(os.path.join(home(), 'venv'))


# ---------- 显卡 ----------
def _smi():
    p = shutil.which('nvidia-smi')
    if p: return p
    p = os.path.join(os.environ.get('SystemRoot', r'C:\Windows'), 'System32', 'nvidia-smi.exe')
    return p if os.path.exists(p) else None


def gpu_info():
    """{'显卡', '显存MB', '算力', '驱动', '驱动CUDA'}；没有 NVIDIA 显卡 / 驱动时返回 None。"""
    smi = _smi()
    if not smi: return None
    try:
        head = subprocess.run([smi], capture_output=True, text=True, timeout=30).stdout
        q = subprocess.run([smi, '--query-gpu=name,memory.total,compute_cap,driver_version', '--format=csv,noheader,nounits'],
                           capture_output=True, text=True, timeout=30).stdout.strip().splitlines()
    except Exception:
        return None
    if not q: return None
    f = [x.strip() for x in q[0].split(',')]
    m = re.search(r'CUDA Version:\s*([\d.]+)', head)
    num = lambda x: float(x) if re.fullmatch(r'[\d.]+', x or '') else None
    return {'显卡': f[0], '显存MB': num(f[1]) if len(f) > 1 else None, '算力': num(f[2]) if len(f) > 2 else None,
            '驱动': f[3] if len(f) > 3 else None, '驱动CUDA': num(m.group(1)) if m else None}


def torch_variant(info=None):
    """挑 torch 的版本：返回 (标签, 说明)。标签 cu130 / cu126 / cpu；驱动太旧装不了显卡版时抛 GpuEnvError。"""
    info = gpu_info() if info is None else info
    if not info: return 'cpu', '没找到 NVIDIA 显卡：装 CPU 版（SAM 2、转深度能用，但很慢）'
    cc, drv = info['算力'], info['驱动CUDA']
    name = info['显卡']
    if cc is not None and cc < 5.0:
        return 'cpu', f'{name} 太老（算力 {cc}），PyTorch 不支持：装 CPU 版'
    if cc is not None and cc >= 12.0:          # RTX 50 系：只有 CUDA 12.8 以后的版本认得
        if drv is not None and drv < 13.0:
            raise GpuEnvError(f'{name} 要更新显卡驱动（现在的驱动只到 CUDA {drv}，要 13.0 以上）：到 NVIDIA 官网装最新的 Game Ready 或 Studio 驱动，再运行安装')
        return 'cu130', f'{name}（算力 {cc}）：装 CUDA 13.0 版'
    if drv is not None and drv >= 13.0 and (cc is None or cc >= 7.5):
        return 'cu130', f'{name}：装 CUDA 13.0 版'
    if drv is not None and drv < 12.6:
        raise GpuEnvError(f'{name} 的驱动太旧（只到 CUDA {drv}，要 12.6 以上）：到 NVIDIA 官网装最新驱动，再运行安装')
    return 'cu126', f'{name}：装 CUDA 12.6 版'


# ---------- 状态 ----------
def _sha256(p, say=None):
    h = hashlib.sha256()
    with open(p, 'rb') as f:
        for b in iter(lambda: f.read(1 << 22), b''): h.update(b)
    return h.hexdigest()


def sam2_dir():
    return os.path.join(home(), 'sam2')


def status(check_hash=False):
    py = python()
    probs = []
    if not os.path.exists(py): probs.append(f'没有显卡环境（{py}）：运行 xiufu gpu-env setup')
    if not os.path.exists(os.path.join(sam2_dir(), 'sam2', 'build_sam.py')): probs.append('没有 SAM 2 代码：运行 xiufu gpu-env setup')
    have = {}
    for k, (fn, sha, size) in SAM2_MODELS.items():
        p = os.path.join(sam2_dir(), 'checkpoints', fn)
        if os.path.exists(p) and os.path.getsize(p) == size and (not check_hash or _sha256(p) == sha): have[k] = p
    if not have: probs.append('没有 SAM 2.1 模型：运行 xiufu gpu-env setup')
    st = {'可用': not probs, 'python': py, '位置': home(), 'SAM2模型': sorted(have), '许可': LICENSE, '问题': '；'.join(probs) or None}
    mk = os.path.join(home(), 'torch.json')
    if os.path.exists(mk):
        try: st['torch'] = json.load(open(mk, encoding='utf-8'))
        except Exception: pass
    return st


# ---------- 安装 ----------
def _download(url, dst, sha=None, size=None, say=print):
    if os.path.exists(dst) and (size is None or os.path.getsize(dst) == size) and (sha is None or _sha256(dst) == sha): return
    tmp = dst + '.part'
    say(f'下载 {os.path.basename(dst)}' + (f'（{size / 1e6:.0f} MB）' if size else ''))
    req = urllib.request.Request(url, headers={'User-Agent': 'xiufu-installer'})
    with urllib.request.urlopen(req, timeout=60) as r, open(tmp, 'wb') as f:
        total = int(r.headers.get('Content-Length') or 0) or size or 0
        got, last = 0, -1
        while True:
            b = r.read(1 << 20)
            if not b: break
            f.write(b); got += len(b)
            if total:
                pc = int(got * 10 / total)
                if pc != last: say(f'  {pc * 10}%'); last = pc
    if size is not None and os.path.getsize(tmp) != size:
        os.remove(tmp); raise GpuEnvError(f'{os.path.basename(dst)} 没下完整（网络断了？），再运行一次安装会接着下')
    if sha is not None and _sha256(tmp) != sha:
        os.remove(tmp); raise GpuEnvError(f'{os.path.basename(dst)} 下载下来的 sha256 不对，没用它')
    os.replace(tmp, dst)


def _uv(args, say, check=True):
    uv = plat.find_uv()
    if not uv: raise GpuEnvError('要 uv 建环境：' + plat.uv_hint())
    r = subprocess.run([uv, *args], env=plat.uv_env(), capture_output=True, text=True)
    if check and r.returncode:
        raise GpuEnvError('uv ' + ' '.join(args[:2]) + ' 失败：' + (r.stderr or r.stdout).strip()[-1500:])
    return r


def _site_packages(py):
    out = subprocess.run([py, '-I', '-c', 'import sysconfig; print(sysconfig.get_paths()["purelib"])'], capture_output=True, text=True, check=True)
    return out.stdout.strip()


def sam2_zip_digest(zf, prefix):
    """源码包内容指纹（见 SAM2_CONTENT_SHA256）。目录项不算；所有文件都要在 prefix/ 下面。"""
    rows = []
    for info in zf.infolist():
        if info.is_dir(): continue
        if not info.filename.startswith(prefix + '/'): raise GpuEnvError(f'SAM 2 源码包里有不该有的文件：{info.filename}')
        rows.append((info.filename[len(prefix) + 1:], hashlib.sha256(zf.read(info)).hexdigest()))
    rows.sort()
    return hashlib.sha256(''.join(f'{p}\0{h}\n' for p, h in rows).encode()).hexdigest()


def _install_sam2_source(say):
    mark = os.path.join(sam2_dir(), 'COMMIT')
    if os.path.exists(os.path.join(sam2_dir(), 'sam2', 'build_sam.py')) and os.path.exists(mark) and \
            open(mark, encoding='utf-8').read().strip() == SAM2_COMMIT:
        return
    z = os.path.join(home(), f'sam2-{SAM2_COMMIT[:12]}.zip')
    _download(SAM2_ZIP, z, say=say)
    tmp = os.path.join(home(), 'sam2-unzip')
    shutil.rmtree(tmp, ignore_errors=True)
    with zipfile.ZipFile(z) as zf:
        top = {n.split('/', 1)[0] for n in zf.namelist()}
        if top != {f'sam2-{SAM2_COMMIT}'}: raise GpuEnvError(f'SAM 2 源码包内容不对（{sorted(top)[:3]}）')
        if sam2_zip_digest(zf, f'sam2-{SAM2_COMMIT}') != SAM2_CONTENT_SHA256:      # 下载被篡改 / 不是这个提交：不用
            zf.close(); os.remove(z)
            raise GpuEnvError('SAM 2 源码包和锁定的提交内容对不上（下载被改过或不完整），没用它；再运行一次安装会重新下载')
        zf.extractall(tmp)
    src = os.path.join(tmp, f'sam2-{SAM2_COMMIT}')
    if not os.path.exists(os.path.join(src, 'sam2', 'build_sam.py')): raise GpuEnvError('SAM 2 源码包里没有 sam2/build_sam.py')
    keep = os.path.join(sam2_dir(), 'checkpoints')
    if os.path.isdir(keep):          # 已下好的模型留着
        os.makedirs(os.path.join(src, 'checkpoints'), exist_ok=True)
        for fn in os.listdir(keep):
            if fn.endswith('.pt'): os.replace(os.path.join(keep, fn), os.path.join(src, 'checkpoints', fn))
    shutil.rmtree(sam2_dir(), ignore_errors=True)
    os.replace(src, sam2_dir())
    shutil.rmtree(tmp, ignore_errors=True)
    with open(os.path.join(sam2_dir(), 'COMMIT'), 'w', encoding='utf-8') as f: f.write(SAM2_COMMIT + '\n')
    os.remove(z)


def setup(say=print, models=('大', '中', '小'), depth_model=True):
    """建显卡环境：torch（按显卡挑 CUDA 版）+ 依赖 + SAM 2 源码和模型 + 深度模型。可重复运行：装好的跳过，断了接着下。"""
    if not plat.IS_WIN and not os.environ.get('XIUFU_GPU'):
        raise GpuEnvError('Mac 上不用这个：SAM 2 和转深度各有自己的环境（xiufu depth setup）')
    os.makedirs(home(), exist_ok=True)
    tag, why = torch_variant()
    say(why)
    venv = os.path.join(home(), 'venv'); py = python()
    if not os.path.exists(py):
        say(f'建环境（Python {PYTHON}）')
        _uv(['venv', '-q', '--python', PYTHON, venv], say)
    mk = os.path.join(home(), 'torch.json')
    cur = json.load(open(mk, encoding='utf-8')) if os.path.exists(mk) else {}
    if cur.get('版本') != f'{TORCH}+{tag}':
        say(f'装 torch {TORCH}（{tag}，约 {"2.5 GB" if tag != "cpu" else "200 MB"}，要等一会）')
        _uv(['pip', 'install', '-q', '--python', py, '--index-url', TORCH_INDEX + tag, '--reinstall-package', 'torch', '--reinstall-package', 'torchvision',
             f'torch=={TORCH}+{tag}', f'torchvision=={TORCHVISION}+{tag}'], say)
        with open(mk, 'w', encoding='utf-8') as f: json.dump({'版本': f'{TORCH}+{tag}', '说明': why}, f, ensure_ascii=False)
    say('装其余依赖（gpu_env_win.txt，版本钉死）')
    _uv(['pip', 'install', '-q', '--python', py, '-r', ENV_FILE], say)
    say('SAM 2 代码')
    _install_sam2_source(say)
    with open(os.path.join(_site_packages(py), 'xiufu_sam2.pth'), 'w', encoding='utf-8') as f: f.write(sam2_dir() + '\n')
    os.makedirs(os.path.join(sam2_dir(), 'checkpoints'), exist_ok=True)
    for k in models:
        fn, sha, size = SAM2_MODELS[k]
        _download(_CKPT + fn, os.path.join(sam2_dir(), 'checkpoints', fn), sha, size, say)
    if depth_model:
        from . import depth
        if not os.path.exists(os.path.join(depth.model_dir(), 'model.safetensors')):
            say(f'下载深度模型 {depth.MODEL_ID}（约 100 MB）')
            code = ('from huggingface_hub import snapshot_download as s; '
                    f's({depth.MODEL_ID!r}, revision={depth.REVISION!r}, allow_patterns=["config.json","preprocessor_config.json","model.safetensors"])')
            subprocess.run([py, '-I', '-c', code], check=True, env={**os.environ, 'PYTHONUTF8': '1', 'HF_HUB_CACHE': depth.hf_home()})
        got = _sha256(os.path.join(depth.model_dir(), 'model.safetensors'))
        if got != depth.WEIGHT_SHA256: raise GpuEnvError(f'深度模型 sha256 不对（{got[:12]}…）')
    say('自检：torch 能不能用显卡、SAM 2 能不能导入')
    chk = subprocess.run([py, '-I', '-c', 'import torch, sam2, transformers; print(torch.__version__, torch.cuda.is_available(), '
                                         'torch.cuda.get_device_name(0) if torch.cuda.is_available() else "")'],
                         capture_output=True, text=True, env={**os.environ, 'PYTHONUTF8': '1'})
    if chk.returncode: raise GpuEnvError('装好了但导入出错：' + (chk.stderr or chk.stdout).strip()[-1500:])
    v, cuda_ok, dev = (chk.stdout.strip().split(' ', 2) + ['', ''])[:3]
    if tag != 'cpu' and cuda_ok != 'True':
        raise GpuEnvError(f'torch {v} 装好了，但用不了显卡（torch.cuda.is_available() = False）：多半是驱动太旧，到 NVIDIA 官网更新驱动后再运行安装')
    st = status()
    st['自检'] = {'torch': v, '显卡可用': cuda_ok == 'True', '显卡': dev}
    if not st['可用']: raise GpuEnvError(st['问题'])
    say('显卡环境好了' + (f'（{dev}）' if dev else '（CPU）'))
    return st
