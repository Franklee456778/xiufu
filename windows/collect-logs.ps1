# 视频修复工具 · 导出日志（由「导出日志.bat」调用）：出问题时把这个压缩包发给帮你装的人。
# 里面有：安装日志、引擎日志、各环境的状态、显卡和系统版本。会带上这台电脑的用户名和文件路径（日志里本来就有），不带视频。
$ErrorActionPreference = 'Continue'
try { [Console]::OutputEncoding = [Text.Encoding]::UTF8 } catch {}
$env:PYTHONUTF8 = '1'
$Root = Join-Path $env:LOCALAPPDATA '视频修复工具'
$entry = Join-Path $Root 'bin\xiufu.exe'
$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$tmp = Join-Path ([IO.Path]::GetTempPath()) "xiufu-logs-$stamp"
New-Item -ItemType Directory -Force -Path $tmp | Out-Null

function Save([string]$name, [scriptblock]$cmd) {
    try { & $cmd 2>&1 | Out-File -Encoding UTF8 (Join-Path $tmp $name) } catch { "出错：$($_.Exception.Message)" | Out-File -Encoding UTF8 (Join-Path $tmp $name) }
}

foreach ($f in @('安装日志.txt', 'engine.log', '已安装版本.txt', 'engine.json')) {
    $p = Join-Path $Root $f
    if (Test-Path $p) {
        if ($f -eq 'engine.json') {     # 里面有连接引擎用的口令，去掉
            (Get-Content -Raw -Encoding UTF8 $p) -replace '"token"\s*:\s*"[^"]*"', '"token": "***"' | Out-File -Encoding UTF8 (Join-Path $tmp $f)
        } else { Copy-Item $p $tmp }
    }
}
Save '系统.txt' { [Environment]::OSVersion; $PSVersionTable.PSVersion; Get-CimInstance Win32_VideoController | Select-Object Name, DriverVersion, AdapterRAM | Format-List }
Save '显卡.txt' { nvidia-smi }
if (Test-Path $entry) {
    Save '引擎.txt' { & $entry engine status }
    Save '找脸环境.txt' { & $entry face-env status }
    Save '显卡环境.txt' { & $entry gpu-env status }
    Save '深度环境.txt' { & $entry depth status }
    Save '连接.txt' { & $entry connect --show }
    Save 'ffmpeg.txt' { & (Join-Path $Root 'bin\ffmpeg.exe') -hide_banner -version }
}
$desk = [Environment]::GetFolderPath('Desktop')
if (-not $desk -or -not (Test-Path $desk)) { $desk = $Root }     # 取不到桌面就放安装文件夹里
$out = Join-Path $desk "视频修复工具日志_$stamp.zip"
Compress-Archive -Path (Join-Path $tmp '*') -DestinationPath $out -Force
Remove-Item -Recurse -Force $tmp
Write-Host "日志包存好了：$out" -ForegroundColor Green
