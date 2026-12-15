# 视频修复工具 · Windows 卸载（由「卸载.bat」调用）
# 删掉 %LOCALAPPDATA%\视频修复工具 整个文件夹（引擎、Python、找脸和显卡环境、模型、下载缓存），去掉 PATH 里加的那一项，
# 去掉 Claude Desktop / Claude Code 等配置里的 xiufu 连接（先备份）。不动你的视频和「修复工程」文件夹（它们在视频旁边）。
$ErrorActionPreference = 'Stop'
try { [Console]::OutputEncoding = [Text.Encoding]::UTF8 } catch {}
$env:PYTHONUTF8 = '1'
$Root = Join-Path $env:LOCALAPPDATA '视频修复工具'
$Bin = Join-Path $Root 'bin'
$entry = Join-Path $Bin 'xiufu.exe'

function Quiet([string]$exe, [string[]]$a) {
    $old = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
    try { & $exe @a 2>&1 | Out-Null } catch {} finally { $ErrorActionPreference = $old }
    return $LASTEXITCODE
}

if (-not (Test-Path $Root)) { Write-Host '没装过（找不到 %LOCALAPPDATA%\视频修复工具）'; exit 0 }
$size = [math]::Round(((Get-ChildItem -Recurse -Force -File $Root -ErrorAction SilentlyContinue | Measure-Object -Sum Length).Sum) / 1GB, 1)
Write-Host "要删掉 $Root（约 $size GB），并去掉 Claude 等软件里的 xiufu 连接。" -ForegroundColor Yellow
Write-Host '你的视频和「修复工程」文件夹不会动。'
$ans = Read-Host '确定卸载就输入 Y 回车'
if ($ans -ne 'Y' -and $ans -ne 'y') { Write-Host '没卸载'; exit 0 }

if (Test-Path $entry) {
    Write-Host '停引擎、去掉智能体连接'
    Quiet $entry @('engine', 'stop') | Out-Null
    $old = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
    try { & $entry connect --remove 2>&1 | ForEach-Object { Write-Host "   $_" } } finally { $ErrorActionPreference = $old }
}
Get-Process -ErrorAction SilentlyContinue | Where-Object { $_.Path -and $_.Path.StartsWith($Root, [StringComparison]::OrdinalIgnoreCase) } |
    ForEach-Object { try { Stop-Process -Id $_.Id -Force } catch {} }
Start-Sleep -Seconds 1

$userPath = [Environment]::GetEnvironmentVariable('Path', 'User')
if ($userPath -and (($userPath -split ';') -contains $Bin)) {
    [Environment]::SetEnvironmentVariable('Path', ((($userPath -split ';') | Where-Object { $_ -and $_ -ne $Bin }) -join ';'), 'User')
    Write-Host '已从 PATH 去掉'
}
foreach ($dir in @([Environment]::GetFolderPath('Desktop'), (Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs'))) {
    $lnk = Join-Path $dir '视频修复工具.lnk'
    if (Test-Path $lnk) { Remove-Item -Force $lnk; Write-Host '已删掉图标：' $lnk }
}
$why = ''
try { Remove-Item -Recurse -Force $Root } catch {
    $why = $_.Exception.Message
    # 5.1 的 Remove-Item 遇到很深的文件夹（显卡环境里的 torch）偶尔删不干净，再用 rd 删一次
    $old = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
    try { cmd /c rd /s /q "$Root" 2>&1 | Out-Null } finally { $ErrorActionPreference = $old }
}
if (Test-Path $Root) {
    Write-Host "有文件删不掉（可能还有程序在用）：重启电脑后再运行一次「卸载.bat」。$why" -ForegroundColor Red
    exit 1
}
Write-Host '卸载好了' -ForegroundColor Green
