#!/bin/bash
# 改了引擎核心（compose.py / project.py / settings_import.py）后跑这个：
# 第16、18镜的旧设置单 → 新工程 → 新引擎出整条，送进编码器的每帧 rgb48 和基准 md5 比；第18镜成片和交付片逐字节比。
# 第21镜（成片接缝修整，YUV 增量）：每帧送编码器的 yuv420p10le 和 V8 原型的 md5 比（要先有参考片差缓存，没有就跳过）。
# 基准 = 2026-10-17 旧脚本（各镜 工具/补丁合成.py）原样重跑记下的每帧 md5（从 01-项目/打补丁/_tools/patchkit/复现核对 拷来）
# 用法：XIUFU_REF_PROJ=项目文件夹 [XIUFU_S21=第21镜文件夹] [XIUFU_PY=别的python] bash 核对.sh [临时目录]（默认新建；约 4–5 分钟，16 镜还会两遍压 80M）
set -e
R="$(cd "$(dirname "$0")" && pwd)"; PY="${XIUFU_PY:-$R/../../.venv/bin/python}"   # XIUFU_PY：用别的 Python 核对（如分发版包里自带的）
P="${XIUFU_REF_PROJ:?先设环境变量 XIUFU_REF_PROJ = 第16、18镜所在的项目文件夹}"
T="${1:-$(mktemp -d)}"; mkdir -p "$T"
for s in 16 18; do
  rm -rf "$T/第${s}镜工程"
  PATH="$R:$PATH" HASH_OUT="$T/第${s}镜.md5" "$PY" "$R/run_shot.py" "$P/第${s}镜/工具/设置单.py" "$T/第${s}镜工程" \
    "$T/第${s}镜.$([ $s = 16 ] && echo mov || echo mp4)" > "$T/第${s}镜.log" 2>&1 || { echo "第${s}镜 运行失败（日志 $T/第${s}镜.log）"; continue; }
  if cmp -s "$R/第${s}镜_基准.md5" "$T/第${s}镜.md5"; then echo "第${s}镜 ✓ $(wc -l < "$T/第${s}镜.md5" | tr -d ' ') 帧全同"; else echo "第${s}镜 ✗ 和基准不同（日志 $T/第${s}镜.log）"; fi
done
m=$(ffmpeg -v error -i "$T/第18镜.mp4" -map 0:v -c copy -f md5 - | cut -d= -f2)
[ "$m" = 0c918d750499fdc7e3e2b134b1115d54 ] && echo "第18镜成片 ✓ 视频数据和交付片逐字节相同" || echo "第18镜成片 ✗ $m（交付片 0c918d750499fdc7e3e2b134b1115d54）"
"$PY" "$R/第21镜.py" "$T" 2>&1 | tail -1
