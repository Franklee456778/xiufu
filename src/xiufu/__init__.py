__version__ = "0.7.4"
API = 9   # 引擎服务接口版本：Mac 程序启动时核对


def _calc_code_hash():
    import hashlib, os
    h = hashlib.sha256()
    d = os.path.dirname(os.path.abspath(__file__))
    for fn in sorted(os.listdir(d)):
        if fn.endswith('.py'):
            h.update(fn.encode('utf-8'))
            try:
                with open(os.path.join(d, fn), 'rb') as f:
                    h.update(f.read())
            except OSError:
                pass
    return h.hexdigest()[:12]


CODE_HASH = _calc_code_hash()

from .tools import ensure_path as _ensure_path
_ensure_path()        # 从 Mac 程序、MCP 启动时 PATH 里没有 Homebrew 的目录：补上，好找到 ffmpeg
