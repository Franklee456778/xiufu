#!/bin/bash
# 做 Mac「完整包」（12-15）：App（自带引擎 + 静态版 ffmpeg + 编好的找脸小程序）+ SAM 2 环境（大中小三个模型）+ 转深度环境（含模型）+ 一键安装。
# 对方的 Mac（Apple 芯片、macOS 15 以上）不用联网、不用装 Homebrew、不用装 Xcode 命令行工具。抠绿幕要的 Fusion Studio 是商业软件，不能打包。
# 用法：FFMPEG_DIR=放 ffmpeg、ffprobe 的文件夹 bash app/完整包.sh [输出目录]（默认 分发/，不进 git）
#   ffmpeg：ffmpeg.martin-riedl.de 的苹果芯片静态版（GPLv3，签过名；分发.sh 会核对它不依赖 Homebrew、带 libx265）
#   SAM 2：本机 ~/.cache/choir_sam2/sam2 的源码（核对提交号、没有改动）和模型（核对官方 sha256）；依赖照 完整包/sam2_env.txt
#   转深度：依赖照 src/xiufu/depth_env.txt；模型取本机 Hugging Face 缓存（核对 sha256）
# 出：输出目录/视频修复工具-Mac-完整版-版本/ 和同名 .zip（约 3.5 GB）
set -e
set -o pipefail
cd "$(dirname "$0")"
ROOT="$(cd .. && pwd)"
OUT="${1:-$ROOT/分发}"; mkdir -p "$OUT"
[ -n "$FFMPEG_DIR" ] || { echo "要先给 FFMPEG_DIR（静态版 ffmpeg、ffprobe 所在的文件夹）"; exit 1; }
VER=$(grep '__version__' "$ROOT/src/xiufu/__init__.py" | cut -d'"' -f2)
PKG="$OUT/视频修复工具-Mac-完整版-$VER"
PYQ="$ROOT/.venv/bin/python"          # 只用来读引擎里的常量（版本号、sha256）
q() { (cd "$ROOT" && "$PYQ" -c "import sys; sys.path.insert(0, 'src'); $1"); }
SAM_PY=3.11.16
DEPTH_PY=$(q "from xiufu import depth; print(depth.PYTHON)")
rm -rf "$PKG" "$PKG.zip"; mkdir -p "$PKG/环境"

echo "== App（自带引擎、ffmpeg、找脸小程序）"
FFMPEG_DIR="$FFMPEG_DIR" NO_ZIP=1 bash 分发.sh "$PKG" | tail -1

standalone() {   # 独立版 Python（python-build-standalone，PSF 许可）拷一份到 $2
  local py; py=$(uv python find --managed-python "$1" 2>/dev/null) || { uv python install -q "$1" && py=$(uv python find --managed-python "$1"); }
  [ -n "$py" ] || { echo "找不到也下载不到 Python $1"; exit 1; }
  cp -R "$(cd "$(dirname "$py")/.." && pwd -P)" "$2"
  rm -f "$2"/lib/python3.*/EXTERNALLY-MANAGED
}

echo "== SAM 2 环境（Python $SAM_PY）"
E="$PKG/环境/choir_sam2"; mkdir -p "$E"
standalone "$SAM_PY" "$E/venv"
uv pip install -q --python "$E/venv/bin/python3" -r 完整包/sam2_env.txt
SRC="$HOME/.cache/choir_sam2/sam2"
COMMIT=$(q "from xiufu import gpuenv; print(gpuenv.SAM2_COMMIT)")
[ "$(git -C "$SRC" rev-parse HEAD)" = "$COMMIT" ] || { echo "本机 SAM 2 源码不是 $COMMIT"; exit 1; }
[ -z "$(git -C "$SRC" status --porcelain --untracked-files=no)" ] || { echo "本机 SAM 2 源码改过"; exit 1; }
rsync -a --exclude .git --exclude 'checkpoints/*.pt' --exclude __pycache__ --exclude /demo --exclude /notebooks "$SRC/" "$E/sam2/"     # 不带官方演示网页和教程（示例视频、照片、字体）：运行用不到，也省得为这些素材另查版权
q "
import hashlib, os, shutil
from xiufu import gpuenv
for k, (f, sha, size) in gpuenv.SAM2_MODELS.items():
    p = os.path.join('$SRC', 'checkpoints', f)
    h = hashlib.sha256()
    with open(p, 'rb') as fh:
        for b in iter(lambda: fh.read(1 << 24), b''): h.update(b)
    assert h.hexdigest() == sha and os.path.getsize(p) == size, f'{f} 和官方的不一样'
    shutil.copy2(p, os.path.join('$E', 'sam2', 'checkpoints', f)); print('   模型', k, f, '核对过')
"
echo "../../../../sam2" > "$E/venv/lib/python3.11/site-packages/xiufu_sam2.pth"     # 相对路径：装到哪都找得到源码

echo "== 转深度环境（Python $DEPTH_PY）"
D="$PKG/环境/xiufu_depth"; mkdir -p "$D"
standalone "$DEPTH_PY" "$D/venv"
uv pip install -q --python "$D/venv/bin/python3" -r "$ROOT/src/xiufu/depth_env.txt"
MID=$(q "from xiufu import depth; print('models--' + depth.MODEL_ID.replace('/', '--'))")
MD=$(q "from xiufu import depth; print(depth.model_dir())")
[ "$(shasum -a 256 "$MD/model.safetensors" | cut -c1-64)" = "$(q "from xiufu import depth; print(depth.WEIGHT_SHA256)")" ] || { echo "深度模型和锁定的不一样"; exit 1; }
mkdir -p "$PKG/环境/huggingface"
cp -R "$HOME/.cache/huggingface/hub/$MID" "$PKG/环境/huggingface/$MID"
rm -rf "$PKG/环境/huggingface/$MID/.no_exist"

python3 完整包/去本机路径.py "$E/venv" "$D/venv"
for p in "$E/venv/bin/python3" "$D/venv/bin/python3"; do       # .pyc 里不留本机路径
  "$p" -m compileall -q -j0 --invalidation-mode unchecked-hash -s "$PKG" -p /xiufu "$(dirname "$p")/../lib" >/dev/null 2>&1 || true
done
find "$PKG/环境" -name '*.a' -delete

echo "== 安装程序、说明"
cp 完整包/安装.command "$PKG/安装.command"; chmod +x "$PKG/安装.command"
cp 完整包/装机说明.md 完整包/第三方许可.txt "$PKG/"
cp -R 完整包/许可证 "$PKG/许可证"                 # GPLv3、Apache-2.0 全文（第三方许可.txt 里说明哪些组件用哪份）
for f in LICENSE LICENSE_cctorch; do [ -f "$E/sam2/$f" ] || { echo "SAM 2 源码里缺 $f"; exit 1; }; done

echo "== 查隐私（包里不能有本机路径、用户名）"
VOL="$(cd "$ROOT" && pwd -P | awk -F/ '$2=="Volumes"{print "|"$3}')"     # 仓库所在的移动硬盘名（现取，不写死）
if grep -r -l -a -E "$(whoami)$VOL|$(scutil --get LocalHostName)" "$PKG" 2>/dev/null | head -5 | grep .; then
  echo "上面这些文件里有本机路径或用户名，没打包"; exit 1; fi

echo "== 压缩"
(cd "$OUT" && ditto -c -k --keepParent "$(basename "$PKG")" "$(basename "$PKG").zip")
echo "已生成 $PKG.zip（$(du -sh "$PKG.zip" | cut -f1)，解压后 $(du -sh "$PKG" | cut -f1)）"
