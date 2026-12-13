__version__ = "0.6.0"
API = 6   # 引擎服务接口版本：Mac 程序启动时核对（2：导出框、颜色块、导出、代理；3：跟踪点、/frame/luma 核对直接播原片；4：一键求解、/project/samples；5：工序、素材、遮罩跟踪；6：预览、替换区修改、审核）

from .tools import ensure_path as _ensure_path
_ensure_path()        # 从 Mac 程序、MCP 启动时 PATH 里没有 Homebrew 的目录：补上，好找到 ffmpeg
