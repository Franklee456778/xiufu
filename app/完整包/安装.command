#!/bin/bash
# 视频修复工具 · Mac 完整包一键安装（双击运行；第一次被拦就在访达里右键这个文件 → 打开 → 打开）
# 做的事：程序装进「应用程序」；SAM 2 环境、转深度环境和模型放到 ~/.cache；连好 Claude 等智能体；最后打开程序。
# 不用联网、不用管理员密码。原来已有的 SAM 2 / 转深度环境不删，改名留着（文件夹名后面加「.旧-时间」）。
set -u
DIR="$(cd "$(dirname "$0")" && pwd)"
STAMP=$(date +%Y%m%d-%H%M%S)
LOG="$HOME/Library/Logs/视频修复工具安装_$STAMP.txt"
mkdir -p "$HOME/Library/Logs"
exec > >(tee -a "$LOG") 2>&1

say()  { printf '\n\033[1;36m== %s\033[0m\n' "$1"; }
ok()   { printf '   \033[32m%s\033[0m\n' "$1"; }
note() { printf '   %s\n' "$1"; }
warn() { printf '   \033[33m%s\033[0m\n' "$1"; }
fail() {
  printf '\n\033[31m没装好：%s\033[0m\n' "$1"
  echo "安装记录在：$LOG（发给帮你装的人看）"
  echo; read -r -p "按回车关闭这个窗口" _; exit 1
}

echo "视频修复工具 · Mac 完整包安装"
[ -d "$DIR/视频修复工具.app" ] && [ -d "$DIR/环境" ] || fail "找不到「视频修复工具.app」或「环境」文件夹：先把整个压缩包解压，再双击解压出来的「安装.command」"

say "检查电脑"
[ "$(sysctl -n hw.optional.arm64 2>/dev/null)" = "1" ] || fail "要 Apple 芯片（M1 及以后）的 Mac"
MAJOR=$(sw_vers -productVersion | cut -d. -f1)
[ "$MAJOR" -ge 15 ] || fail "要 macOS 15 或更新，这台是 $(sw_vers -productVersion)"
ok "macOS $(sw_vers -productVersion)，Apple 芯片"
FREE=$(df -g "$HOME" | awk 'NR==2 {print $4}')
if [ "${FREE:-0}" -lt 8 ]; then warn "系统盘只剩 ${FREE} GB；装完约占 4 GB，修复工程另算"; else ok "系统盘剩 ${FREE} GB"; fi

say "解除下载隔离（这个文件夹里的东西）"
xattr -dr com.apple.quarantine "$DIR" 2>/dev/null
ok "好了"

say "停掉正在运行的视频修复工具"
osascript -e 'tell application id "com.peter.xiufu" to quit' >/dev/null 2>&1
ENTRY="$HOME/Library/Application Support/视频修复工具/bin/xiufu"
[ -x "$ENTRY" ] && "$ENTRY" engine stop >/dev/null 2>&1
sleep 1
ok "好了"

say "装程序"
DEST="${XIUFU_APPS:-/Applications}"          # XIUFU_APPS：测试时装到别处
[ -w "$DEST" ] || { DEST="$HOME/Applications"; mkdir -p "$DEST"; warn "「应用程序」文件夹没有写权限，装到你自己的 $DEST"; }
APP="$DEST/视频修复工具.app"
rm -rf "$APP" || fail "删不掉旧的 $APP（是不是还开着？）"
ditto "$DIR/视频修复工具.app" "$APP" || fail "复制程序失败"
xattr -dr com.apple.quarantine "$APP" 2>/dev/null
ok "$APP"

say "装 SAM 2 环境（手画遮罩跟踪，大中小三个模型）和转深度环境"
mkdir -p "$HOME/.cache/huggingface/hub"
for name in choir_sam2 xiufu_depth; do
  dst="$HOME/.cache/$name"
  if [ -e "$dst" ]; then mv "$dst" "$dst.旧-$STAMP" && warn "原来的 $dst 改名留着：$dst.旧-$STAMP（确认新的好用后可以删）"; fi
  ditto "$DIR/环境/$name" "$dst" || fail "复制 $name 失败（看看系统盘空间）"
  ok "$dst"
done
for m in "$DIR"/环境/huggingface/models--*; do
  ditto "$m" "$HOME/.cache/huggingface/hub/$(basename "$m")" || fail "复制深度模型失败"
done
ok "深度模型：~/.cache/huggingface/hub"

say "写固定入口（智能体都连它；程序挪位置、升级以后不用重连）"
ENG="$APP/Contents/Resources/engine/xiufu"
mkdir -p "$(dirname "$ENTRY")"
Q="'$(printf '%s' "$ENG" | sed "s/'/'\\\\''/g")'"     # 单引号包路径（和程序自己写的一样）：路径里有 $( ) 也不会被当命令
printf '#!/bin/sh\n# 视频修复工具的固定入口（程序启动时自动写；指向程序包里的引擎）\nexec %s "$@"\n' "$Q" > "$ENTRY"
chmod 755 "$ENTRY"
ok "$ENTRY"

say "自检"
"$APP/Contents/Resources/engine/python/bin/python3" -I - <<'PY' || fail "自检没通过（看上面的出错信息）"
import sys
from xiufu import depth, face, sam, tools
tools.ensure_path()
bad = 0
def show(name, ok, more=''):
    global bad
    print(f"   {'好' if ok else '不行'}　{name}{('：' + more) if more else ''}")
    bad += not ok
f = tools.ffmpeg_status(refresh=True)
show('ffmpeg（H.265 10 位）', f['可用'], f['版本'] or f['问题'] or '')
s = sam.status()
show('SAM 2', s['可用'], '、'.join(s['模型']) if s['可用'] else s['问题'])
d = depth.status()
show('转深度', d['可用'], d['模型'] if d['可用'] else d['问题'])
try:
    exe = face.detector()
    show('找脸（macOS Vision）', '/Contents/Resources/helpers/' in exe, '用程序里编好的' if '/Contents/Resources/helpers/' in exe else exe)
except Exception as e:
    show('找脸（macOS Vision）', False, str(e))
sys.exit(1 if bad else 0)
PY
for name in choir_sam2 xiufu_depth; do
  "$HOME/.cache/$name/venv/bin/python3" -I -c "import torch; print('   好　' + '$name' + ' 的 torch ' + torch.__version__ + '，Metal 加速：' + ('有' if torch.backends.mps.is_available() else '没有（会慢）'))" \
    || fail "$name 环境跑不起来"
done

say "连接智能体（MCP）"
"$ENTRY" connect all 2>&1 | sed 's/^/   /' | head -20
note "原来的配置文件都先备份成 *.bak-xiufu-时间"
note "Claude Desktop 开着的话：菜单栏里彻底退出它再打开；Claude Code / Codex 新开一个窗口就能用"

say "全部装好了"
note "安装记录：$LOG"
note "这个解压出来的文件夹可以删掉了（压缩包留着，以后重装用）"
[ -n "${XIUFU_NO_OPEN:-}" ] || open "$APP"
echo; read -r -p "按回车关闭这个窗口" _
