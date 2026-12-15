# 视频修复工具 · 连接 Claude（由「连接Claude.bat」调用）：先装了本工具、后装 Claude Desktop / Claude Code 时用
$ErrorActionPreference = 'Continue'
try { [Console]::OutputEncoding = [Text.Encoding]::UTF8 } catch {}
$env:PYTHONUTF8 = '1'
$entry = Join-Path $env:LOCALAPPDATA '视频修复工具\bin\xiufu.exe'
if (-not (Test-Path $entry)) { Write-Host '还没装视频修复工具：先双击「安装.bat」' -ForegroundColor Red; exit 1 }
& $entry connect all 2>&1 | ForEach-Object { Write-Host "   $_" }
& $entry connect claude_desktop 2>&1 | ForEach-Object { Write-Host "   $_" }
Write-Host ''
Write-Host '连好了。Claude Desktop 开着的话：右下角托盘里彻底退出它，再打开；Claude Code 新开一个会话就能用' -ForegroundColor Green
