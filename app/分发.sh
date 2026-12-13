#!/bin/bash
# 做给团队用的「自带引擎」版：视频修复工具.app 里带 Python（uv 管理的独立版 python-build-standalone，PSF 许可）
# 和 uv.lock 钉死版本的库；别的 Mac（Apple 芯片、macOS 15 以上）解压就能用，不用装 Python、不依赖移动硬盘。
# ffmpeg 不打包（GPL）：软件启动时检查，没有就替用户用 Homebrew 装。没有签名：装机说明里教解除隔离。
# 用法：bash app/分发.sh [输出目录]（默认 03-工具/视频修复工具/分发/，不进 git）
#   → 视频修复工具.app、视频修复工具_版本.zip（发给别人的就是它）、装机说明.md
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
cat > "$E/xiufu" <<'SH'
#!/bin/sh
# 视频修复工具引擎（用包里自带的 Python）：xiufu serve / mcp / 命令行
export PYTHONDONTWRITEBYTECODE=1
exec "$(cd "$(dirname "$0")" && pwd)/python/bin/python3" -m xiufu.cli "$@"
SH
chmod +x "$E/xiufu"
# 先编好 .pyc（运行时不往包里写东西；用内容哈希判新旧，解压改了时间也不重编）
"$E/python/bin/python3" -m compileall -q -j0 --invalidation-mode unchecked-hash "$E/python/lib" >/dev/null 2>&1 || true
find "$E/python" -name '*.a' -delete                 # 静态库运行用不到
rm -rf "$E/python/include" "$E/python/share"

# 默认不随包分发带 libx265（GPL）的 ffmpeg，避免对外分发时的 GPL 传染风险；
# 仅在纯团队内部离线装机、明确设 BUNDLE_FFMPEG=1 时，才将本机 ffmpeg/ffprobe 拷入 Contents/Resources/bin
if [ "${BUNDLE_FFMPEG:-0}" = "1" ]; then
  FF="$(command -v ffmpeg || true)"; FP="$(command -v ffprobe || true)"
  [ -x "$FF" ] && [ -x "$FP" ] || { echo "BUNDLE_FFMPEG=1 但本机找不到 ffmpeg/ffprobe"; exit 1; }
  mkdir -p "$APP/Contents/Resources/bin"
  cp -L "$FF" "$APP/Contents/Resources/bin/ffmpeg"
  cp -L "$FP" "$APP/Contents/Resources/bin/ffprobe"
  chmod 755 "$APP/Contents/Resources/bin/ffmpeg" "$APP/Contents/Resources/bin/ffprobe"
fi

codesign --force --deep -s - "$APP" >/dev/null 2>&1
rm -f "$OUT"/视频修复工具_*.zip
ditto -c -k --sequesterRsrc --keepParent "$APP" "$OUT/视频修复工具_$VER.zip"
cp 装机说明.md "$OUT/装机说明.md"
echo "已生成 $OUT：$(du -sh "$APP" | cut -f1) 的 app，$(du -sh "$OUT/视频修复工具_$VER.zip" | cut -f1) 的 zip"
