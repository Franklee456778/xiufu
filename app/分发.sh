#!/bin/bash
# 做给团队用的「自带引擎」版：视频修复工具.app 里带 Python（uv 管理的独立版 python-build-standalone，PSF 许可）
# 和 uv.lock 钉死版本的库；别的 Mac（Apple 芯片、macOS 15 以上）解压就能用，不用装 Python、不依赖移动硬盘。
# ffmpeg 默认不打包（GPL）：软件启动时检查，没有就替用户用 Homebrew 装。没有签名：装机说明里教解除隔离。
# 找脸的 Swift 小程序先编好放进包里（最低 macOS 15），对方不用装 Xcode 命令行工具。
# 用法：bash app/分发.sh [输出目录]（默认 03-工具/视频修复工具/分发/，不进 git）
#   → 视频修复工具.app、视频修复工具_版本.zip（发给别人的就是它）、装机说明.md
#   FFMPEG_DIR=文件夹：把里面的静态版 ffmpeg、ffprobe 打进 Contents/Resources/bin（完整包.sh 用；Homebrew 的依赖它自己的库，不能拷）
#   NO_ZIP=1：只出 .app（完整包.sh 用）
set -e
cd "$(dirname "$0")"
ROOT="$(cd .. && pwd)"
OUT="${1:-$ROOT/分发}"; mkdir -p "$OUT"
PYVER=3.14.4                     # 能下载到的 3.14；算数值的是钉死的 numpy / opencv，用第16、18镜逐字节核对过
APP="$OUT/视频修复工具.app"
VER=$(grep '__version__' "$ROOT/src/xiufu/__init__.py" | cut -d'"' -f2)

bash 打包.sh "$APP" com.peter.xiufu | tail -1
/usr/libexec/PlistBuddy -c "Delete :XiufuEnginePath" "$APP/Contents/Info.plist"     # 分发版只用包里的引擎

E="$APP/Contents/Resources/engine"; rm -rf "$E"; mkdir -p "$E"
uv python install -q "$PYVER"
PY=$(uv python find --managed-python "$PYVER"); PR="$(cd "$(dirname "$PY")/.." && pwd)"
cp -R "$PR" "$E/python"
rm -f "$E"/python/lib/python3.*/EXTERNALLY-MANAGED
REQ="$(mktemp)"
(cd "$ROOT" && uv export --frozen --no-dev --no-emit-project --no-hashes -q -o "$REQ")
uv pip install -q --python "$E/python/bin/python3" -r "$REQ"
uv pip install -q --python "$E/python/bin/python3" --no-deps --reinstall-package xiufu "$ROOT"
rm -f "$REQ"
rm -f "$E"/python/lib/python3.*/site-packages/xiufu-*.dist-info/direct_url.json     # 里面记着本机源码路径
python3 完整包/去本机路径.py "$E/python"
cat > "$E/xiufu" <<'SH'
#!/bin/sh
# 视频修复工具引擎（用包里自带的 Python）：xiufu serve / mcp / 命令行
export PYTHONDONTWRITEBYTECODE=1
exec "$(cd "$(dirname "$0")" && pwd)/python/bin/python3" -m xiufu.cli "$@"
SH
chmod +x "$E/xiufu"
# 先编好 .pyc（运行时不往包里写东西；用内容哈希判新旧，解压改了时间也不重编）
"$E/python/bin/python3" -m compileall -q -j0 --invalidation-mode unchecked-hash -s "$E" -p /xiufu-engine "$E/python/lib" >/dev/null 2>&1 || true   # .pyc 里不留本机路径
find "$E/python" -name '*.a' -delete                 # 静态库运行用不到
rm -rf "$E/python/include" "$E/python/share"

# 找脸 / 眼睛的 Swift 小程序：按引擎里的源码编好（文件名带源码指纹，引擎 face.detector 先找这里），最低 macOS 15
HL="$APP/Contents/Resources/helpers"; mkdir -p "$HL"
SW="$(mktemp -d)"
"$E/python/bin/python3" -I - "$SW" <<'PY'
import hashlib, os, sys
from xiufu import face, upscale
for name, src in [('face_detect', face.SWIFT), ('face_eyes', upscale.SWIFT_EYES)]:
    h = hashlib.sha256(src.encode()).hexdigest()[:12]
    open(os.path.join(sys.argv[1], f'{name}_{h}.swift'), 'w', encoding='utf-8').write(src)
PY
(cd "$SW" && for f in *.swift; do swiftc -O -target arm64-apple-macos15.0 "$f" -o "$HL/${f%.swift}" || { echo "编 $f 失败"; exit 1; }; done)
rm -rf "$SW"

# 默认不随包分发带 libx265（GPL）的 ffmpeg；FFMPEG_DIR 给了才打进去（完整包：静态版，附 GPL 说明）
if [ -n "$FFMPEG_DIR" ]; then
  mkdir -p "$APP/Contents/Resources/bin"
  for n in ffmpeg ffprobe; do
    [ -x "$FFMPEG_DIR/$n" ] || { echo "FFMPEG_DIR 里没有 $n"; exit 1; }
    if otool -L "$FFMPEG_DIR/$n" | tail -n +2 | grep -v -E '^\s*(/usr/lib/|/System/)' | grep -q .; then
      echo "$n 依赖系统以外的库（不是静态版），别的 Mac 上跑不了"; exit 1; fi
    cp "$FFMPEG_DIR/$n" "$APP/Contents/Resources/bin/$n"; chmod 755 "$APP/Contents/Resources/bin/$n"
  done
  "$APP/Contents/Resources/bin/ffmpeg" -hide_banner -encoders | grep -q ' libx265 ' || { echo "这个 ffmpeg 没有 libx265"; exit 1; }
fi

# 许可文本随程序走（12-15）：包里有 GPLv3 的程序和库（静态版 ffmpeg；opencv 轮子自带的 ffmpeg 库也是 GPL 编译的），
# 也有 Apache-2.0 的（SAM 2、Depth-Anything-V2-Small、transformers、OpenSSL 等），两份全文 + 第三方清单都要随包给
L="$APP/Contents/Resources/许可证"; mkdir -p "$L"
cp 完整包/许可证/GPL-3.0.txt 完整包/许可证/Apache-2.0.txt 完整包/第三方许可.txt "$L/"
strip -S -x "$APP/Contents/MacOS/XiufuApp"          # 去掉调试符号（里面记着每个源文件在本机的位置）
codesign --force --deep -s - "$APP" >/dev/null 2>&1
if [ "${NO_ZIP:-0}" = "1" ]; then echo "已生成 $APP（$(du -sh "$APP" | cut -f1)）"; exit 0; fi
rm -f "$OUT"/视频修复工具_*.zip
ditto -c -k --sequesterRsrc --keepParent "$APP" "$OUT/视频修复工具_$VER.zip"
cp 装机说明.md "$OUT/装机说明.md"
echo "已生成 $OUT：$(du -sh "$APP" | cut -f1) 的 app，$(du -sh "$OUT/视频修复工具_$VER.zip" | cut -f1) 的 zip"
