#!/bin/bash
# 只用 Command Line Tools 编出「视频修复工具.app」（没有 Xcode）。用法：bash 打包.sh [输出.app 路径 程序标识]
# 默认生成在 03-工具/视频修复工具/视频修复工具.app（不进 git）；引擎位置写进 Info.plist 的 XiufuEnginePath
# 开发测试用另一个路径和标识（如 com.peter.xiufu.dev），和用户正在用的那份互不干扰（共用同一个引擎）
set -e
set -o pipefail
cd "$(dirname "$0")"
ROOT="$(cd .. && pwd)"
# 程序里不留本机源码路径（报错信息里的文件名只到 app/ 下面）
SWFLAGS=(-Xswiftc -file-prefix-map -Xswiftc "$ROOT/=")
swift build -c release "${SWFLAGS[@]}" 2>&1 | { grep -Ev "^\[|^Building|^Compiling|^Write" || true; }
BIN="$(swift build -c release "${SWFLAGS[@]}" --show-bin-path)/XiufuApp"
[ -x "$BIN" ] || { echo "编译失败"; exit 1; }
APP="${1:-$ROOT/视频修复工具.app}"; BID="${2:-com.peter.xiufu}"
rm -rf "$APP"; mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
cp "$BIN" "$APP/Contents/MacOS/XiufuApp"
[ -f "$ROOT/app/AppIcon.icns" ] && cp "$ROOT/app/AppIcon.icns" "$APP/Contents/Resources/AppIcon.icns"
VER=$(grep '__version__' "$ROOT/src/xiufu/__init__.py" | cut -d'"' -f2)
cat > "$APP/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>CFBundleName</key><string>视频修复工具</string>
  <key>CFBundleDisplayName</key><string>视频修复工具</string>
  <key>CFBundleIdentifier</key><string>$BID</string>
  <key>CFBundleExecutable</key><string>XiufuApp</string>
  <key>CFBundleIconFile</key><string>AppIcon</string>
  <key>CFBundleIconName</key><string>AppIcon</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleShortVersionString</key><string>$VER</string>
  <key>CFBundleVersion</key><string>$VER</string>
  <key>LSMinimumSystemVersion</key><string>15.0</string>
  <key>NSHighResolutionCapable</key><true/>
  <key>NSPrincipalClass</key><string>NSApplication</string>
  <key>XiufuEnginePath</key><string>$ROOT/.venv/bin/xiufu</string>
  <key>CFBundleDocumentTypes</key><array>
    <dict><key>CFBundleTypeName</key><string>视频</string><key>CFBundleTypeRole</key><string>Viewer</string>
      <key>LSHandlerRank</key><string>Alternate</string>
      <key>LSItemContentTypes</key><array><string>public.movie</string><string>public.audio</string><string>public.folder</string></array></dict>
  </array>
</dict></plist>
PLIST
codesign --force -s - "$APP" >/dev/null 2>&1
echo "已生成 $APP"
