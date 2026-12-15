"""外部工具（ffmpeg / ffprobe）：找得到、能不能用。

引擎处处直接调 `ffmpeg`、`ffprobe`（按 PATH 找）。从 Mac 程序、MCP 启动时 PATH 往往只有系统目录，
Homebrew 装的在 /opt/homebrew/bin（Apple 芯片）或 /usr/local/bin（Intel），所以导入本包时把这两个目录**追加**到 PATH 末尾
（不往前插：回归核对靠 PATH 前面的 ffmpeg 包装取每帧 md5）。
出片要 H.265 10 位（libx265），检查时一并看编码器在不在。ffmpeg 是用户自己从 Homebrew 装的，软件不分发它。
"""
import os, shutil, subprocess, sys

from . import plat

EXTRA_DIRS = () if plat.IS_WIN else ('/opt/homebrew/bin', '/usr/local/bin')     # Windows：ffmpeg 由 PATH 或安装包自带（以后打包时定）
INSTALL_HINT = ('装带 libx265 的完整版 ffmpeg（如 gyan.dev 的 full 版），把它的 bin 文件夹加进 PATH' if plat.IS_WIN
                else '打开视频修复工具会提示安装，或在终端运行 brew install ffmpeg')


def ensure_path():
    parts = os.environ.get('PATH', '/usr/bin:/bin:/usr/sbin:/sbin').split(os.pathsep)
    bundled = os.path.abspath(os.path.join(os.path.dirname(sys.executable), '..', '..', '..', 'bin'))
    extra = ([bundled] if os.path.isdir(bundled) else []) + list(EXTRA_DIRS)
    os.environ['PATH'] = os.pathsep.join(parts + [d for d in extra if d not in parts])


_cache = None


def ffmpeg_status(refresh=False):
    """{'可用', 'ffmpeg', 'ffprobe', '版本', 'libx265', '问题', 'brew'}；结果缓存，refresh=True 重查（刚装完时）。"""
    global _cache
    if _cache is not None and not refresh: return _cache
    ff, fp, brew = shutil.which('ffmpeg'), shutil.which('ffprobe'), shutil.which('brew')
    st = {'ffmpeg': ff, 'ffprobe': fp, 'brew': brew, '版本': None, 'libx265': False, '可用': False, '问题': None}
    if not ff or not fp:
        st['问题'] = '没有 ffmpeg' if not ff else '没有 ffprobe'
    else:
        try:
            v = subprocess.run([ff, '-hide_banner', '-version'], capture_output=True, text=True, timeout=20).stdout.split('\n')[0]
            enc = subprocess.run([ff, '-hide_banner', '-encoders'], capture_output=True, text=True, timeout=20).stdout
            st['版本'] = v.replace('ffmpeg version ', '').split(' Copyright')[0].strip()
            st['libx265'] = ' libx265 ' in enc
            st['可用'] = st['libx265']
            if not st['libx265']: st['问题'] = '这个 ffmpeg 没有 libx265（出片要 H.265 10 位）'
        except (OSError, subprocess.SubprocessError) as e:
            st['问题'] = f'ffmpeg 运行不了：{e}'
    _cache = st
    return st
