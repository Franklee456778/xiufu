#!/bin/bash
# 在 Mac 上做 Windows 安装包：bash windows/打包.sh  →  分发/视频修复工具-Windows-版本号.zip（分发/ 不进 git）
# 包里只有引擎源码 + 安装脚本 + 说明，几百 KB；Python、ffmpeg、torch、模型都由「安装.bat」在对方电脑上从官方地址下载。
# Windows 自带的 PowerShell 5.1 读没有 BOM 的脚本会按系统编码（中文系统 GBK）读，中文全乱，所以 .ps1 / .txt 一律加 UTF-8 BOM；.bat 用 CRLF。
set -e
set -o pipefail
cd "$(dirname "$0")/.."
ROOT="$(pwd)"
VER=$(grep '__version__' src/xiufu/__init__.py | cut -d'"' -f2)
NAME="视频修复工具-Windows-$VER"
OUT="$ROOT/分发/$NAME"
rm -rf "$OUT" "$OUT.zip"
mkdir -p "$OUT/setup/app"

bom() {      # 复制并保证 UTF-8 BOM；第三个参数 crlf = 换成 CRLF
    local src="$1" dst="$2"
    if [ "$(head -c 3 "$src" | od -An -tx1 | tr -d ' ')" = "efbbbf" ]; then cp "$src" "$dst"; else { printf '\xef\xbb\xbf'; cat "$src"; } > "$dst"; fi
    if [ "$3" = crlf ]; then perl -pi -e 's/\r?\n/\r\n/' "$dst"; fi
}

# 引擎：只要 src/xiufu、pyproject.toml、uv.lock（不带测试、文档、Mac 界面）
rsync -a --exclude '__pycache__' --exclude '*.pyc' --exclude '.DS_Store' src "$OUT/setup/app/"
cp pyproject.toml uv.lock "$OUT/setup/app/"
for f in install uninstall collect-logs connect; do bom "windows/$f.ps1" "$OUT/setup/$f.ps1"; done
printf '%s' "$VER" > "$OUT/setup/VERSION.txt"
cp windows/bat/*.bat "$OUT/"
bom windows/使用说明.txt "$OUT/使用说明.txt" crlf
bom windows/第三方许可.txt "$OUT/第三方许可.txt" crlf

# 隐私：包里不许有本机路径、用户名、电脑名、邮箱、账号。用户名、电脑名、邮箱打包时现取（不写死在脚本里：脚本本身也不能带个人信息）
ME="$(whoami)|$(scutil --get LocalHostName 2>/dev/null || hostname -s)$(pwd -P | awk -F/ '$2=="Volumes"{print "|"$3}')"     # 再加仓库所在的移动硬盘名
EM="$(git config user.email 2>/dev/null || true)"; [ -n "$EM" ] && ME="$ME|$(printf '%s' "$EM" | sed 's/[.[\*^$+?(){}|]/\\&/g')"
if grep -rIl -i -E "/Volumes/|/Users/|@gmail|\.local/share/claude|$ME" "$OUT"; then
    echo "包里有本机路径或个人信息（上面列的文件），没打包"; exit 1
fi
# .bat 里只能有英文（cmd 按系统编码读 .bat，中文会乱）
if LC_ALL=C grep -l '[^ -~[:space:]]' "$OUT"/*.bat; then echo ".bat 里有非英文字符（上面列的文件）"; exit 1; fi
# 自检：.ps1 必须带 BOM、.bat 必须 CRLF
for f in "$OUT"/setup/*.ps1; do [ "$(head -c 3 "$f" | od -An -tx1 | tr -d ' ')" = "efbbbf" ] || { echo "$f 没有 BOM"; exit 1; }; done
for f in "$OUT"/*.bat; do grep -q $'\r$' "$f" || { echo "$f 不是 CRLF"; exit 1; }; done

# 用 Python 的 zipfile 打包：中文文件名会打上 UTF-8 标记（Mac 的 zip 命令不打，Windows 解压出来文件名是乱码）
python3 - "$ROOT/分发" "$NAME" <<'PY'
import os, sys, zipfile
base, name = sys.argv[1], sys.argv[2]
with zipfile.ZipFile(os.path.join(base, name + '.zip'), 'w', zipfile.ZIP_DEFLATED, compresslevel=9) as z:
    for d, _, fs in sorted(os.walk(os.path.join(base, name))):
        for f in sorted(fs):
            p = os.path.join(d, f)
            z.write(p, os.path.relpath(p, base))
    bad = [i.filename for i in z.infolist() if any(ord(c) > 127 for c in i.filename) and not i.flag_bits & 0x800]
assert not bad, bad
PY
echo "已生成 $ROOT/分发/$NAME.zip（$(du -h "$ROOT/分发/$NAME.zip" | cut -f1)）"
