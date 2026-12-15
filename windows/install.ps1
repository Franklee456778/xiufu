# 视频修复工具 · Windows 一键安装（由「安装.bat」调用；Windows 10/11 x64，自带的 PowerShell 5.1 就能跑）
# 可以重复运行：装好的跳过，下载断了接着下；升级新版本也是再双击一次「安装.bat」。
# 装到 %LOCALAPPDATA%\视频修复工具（不用管理员权限），里面：
#   app\      引擎代码和它的 Python 环境        bin\      xiufu.exe（给智能体连的固定入口）、uv.exe、ffmpeg.exe、ffprobe.exe
#   face\     找脸环境（MediaPipe）               gpu\      显卡环境（SAM 2 + 转深度，CUDA 版 torch）
#   python\   uv 下载的 Python                    uv-cache\ 下载缓存（可删）
# 要下载的东西全部来自官方地址，下完核对 sha256：uv（Astral，MIT/Apache-2.0）、ffmpeg（gyan.dev 编译版，GPL）、
# Python（python-build-standalone）、PyPI 上的依赖、PyTorch 官方源、SAM 2（Meta，Apache-2.0）、MediaPipe 模型（Google，Apache-2.0）、
# Depth-Anything-V2-Small（Hugging Face，Apache-2.0）。
param(
    [switch]$NoGpu,        # 不装显卡环境（SAM 2 手画遮罩跟踪、转深度）
    [switch]$CpuGpu,       # 没有 NVIDIA 显卡也装（CPU 版，很慢）
    [switch]$NoConnect     # 不自动连接 Claude Desktop / Claude Code
)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'          # 5.1 的下载进度条会让下载慢几十倍
try { [Console]::OutputEncoding = [Text.Encoding]::UTF8 } catch {}
# 加上 TLS 1.2（5.1 默认可能没开），不覆盖系统已开的 TLS 1.3
[Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
$env:PYTHONUTF8 = '1'

$Pkg = Split-Path -Parent $PSScriptRoot
$Root = Join-Path $env:LOCALAPPDATA '视频修复工具'
$Bin = Join-Path $Root 'bin'
$App = Join-Path $Root 'app'
$Dl = Join-Path $Root 'downloads'
foreach ($d in @($Root, $Bin, $Dl)) { New-Item -ItemType Directory -Force -Path $d | Out-Null }
$Log = Join-Path $Root '安装日志.txt'
try { Start-Transcript -Path $Log -Append | Out-Null } catch {}
$env:UV_PYTHON_INSTALL_DIR = Join-Path $Root 'python'      # 和引擎里 plat.uv_env() 一致
$env:UV_CACHE_DIR = Join-Path $Root 'uv-cache'
$env:UV_LINK_MODE = 'copy'
$env:Path = "$Bin;$env:Path"

# ---- 钉死的版本 ----
$UvVer = '0.11.8'
$UvZip = 'uv-x86_64-pc-windows-msvc.zip'
$UvSha = 'c84629a56e0706b69a47ea35862208af827cb6fbfa1d0ca763c52c67594637e8'
$FfVer = '9.1'
$FfZip = "ffmpeg-$FfVer-essentials_build.zip"
$FfSha = 'b9bbbb3acece000cbeec994f856649354e52c773807841e78908374b24d658fd'

function Say($m) { Write-Host ''; Write-Host "== $m" -ForegroundColor Cyan }
function Ok($m) { Write-Host "   $m" -ForegroundColor Green }
function Note($m) { Write-Host "   $m" }
function Warn($m) { Write-Host "   $m" -ForegroundColor Yellow }
function Fail($m) {
    Write-Host ''
    Write-Host "没装好：$m" -ForegroundColor Red
    Write-Host "安装日志在：$Log（发给帮你装的人看）"
    try { Stop-Transcript | Out-Null } catch {}
    exit 1
}

# 跑外部程序，输出逐行显示（也进安装日志）；返回退出码。5.1 里外部程序写 stderr 会被当成错误，这里临时放宽
function Run([string]$exe, [string[]]$a) {
    $old = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
    try { & $exe @a 2>&1 | ForEach-Object { Write-Host "   $_" } } finally { $ErrorActionPreference = $old }
    return $LASTEXITCODE
}

# 只要外部程序的标准输出（一个字符串）；出错时返回空，不让脚本停
function Cap([string]$exe, [string[]]$a) {
    $old = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
    try { $o = & $exe @a 2>$null } catch { $o = @() } finally { $ErrorActionPreference = $old }
    return (@($o) -join "`n")
}

# 跑外部程序，不显示输出，只要退出码
function Quiet([string]$exe, [string[]]$a) {
    $old = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
    try { & $exe @a 2>&1 | Out-Null } catch {} finally { $ErrorActionPreference = $old }
    return $LASTEXITCODE
}

function Sha([string]$p) { return (Get-FileHash -Algorithm SHA256 -Path $p).Hash.ToLower() }

function Get-File([string[]]$urls, [string]$dst, [string]$sha) {
    if ((Test-Path $dst) -and ((Sha $dst) -eq $sha)) { return }
    foreach ($u in $urls) {
        try {
            Note "下载 $u"
            Invoke-WebRequest -Uri $u -OutFile "$dst.part" -UseBasicParsing -UserAgent 'xiufu-installer'
            if ((Sha "$dst.part") -ne $sha) { Remove-Item -Force "$dst.part"; Warn '下载下来的文件校验不对，换下一个地址'; continue }
            Move-Item -Force "$dst.part" $dst
            return
        } catch { Warn "下载失败：$($_.Exception.Message)" }
    }
    Fail "下载不下来：$(Split-Path -Leaf $dst)。检查网络（要能上 GitHub），再双击「安装.bat」"
}

function Unzip([string]$zip, [string]$to) {
    if (Test-Path $to) { Remove-Item -Recurse -Force $to }
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    [IO.Compression.ZipFile]::ExtractToDirectory($zip, $to)
}

Write-Host '视频修复工具 · Windows 安装' -ForegroundColor White
$ver = (Get-Content -Raw -Encoding UTF8 (Join-Path $Pkg 'setup\VERSION.txt')).Trim()
Note "版本 $ver　装到 $Root"

# ---- 1. 检查电脑 ----
Say '检查电脑'
if (-not [Environment]::Is64BitOperatingSystem) { Fail '要 64 位 Windows' }
$os = [Environment]::OSVersion.Version
if ($os.Major -lt 10 -or $os.Build -lt 17763) { Fail "要 Windows 10（1809 以后）或 Windows 11，这台是 $os" }
Ok "Windows $($os.Major).$($os.Minor) build $($os.Build)"
$drive = (Get-Item $env:LOCALAPPDATA).PSDrive
$freeGB = [math]::Round($drive.Free / 1GB, 1)
if ($freeGB -lt 15) { Warn "$($drive.Name): 盘只剩 $freeGB GB；全部装完约要 12 GB（显卡环境占大头）" } else { Ok "$($drive.Name): 盘剩 $freeGB GB" }
$smi = ''
$c = Get-Command nvidia-smi -ErrorAction SilentlyContinue
if ($c) { $smi = $c.Path } elseif (Test-Path "$env:SystemRoot\System32\nvidia-smi.exe") { $smi = "$env:SystemRoot\System32\nvidia-smi.exe" }
$hasNv = $false
if ($smi) {
    $q = Cap $smi @('--query-gpu=name,memory.total,driver_version', '--format=csv,noheader')
    if ($q) { $hasNv = $true; Ok "显卡：$(($q -split "`n")[0])" }
}
if (-not $hasNv) { Warn '没找到 NVIDIA 显卡（或驱动）：SAM 2 手画遮罩跟踪、转深度默认不装' }

# ---- 2. 停掉正在跑的旧引擎（升级时文件被占着会装不上） ----
$entry = Join-Path $Bin 'xiufu.exe'
if (Test-Path $entry) {
    Say '停掉正在运行的旧引擎'
    Quiet $entry @('engine', 'stop') | Out-Null
}

# ---- 3. 引擎代码 ----
Say '复制引擎代码'
New-Item -ItemType Directory -Force -Path $App | Out-Null
$rc = Run 'robocopy' @((Join-Path $Pkg 'setup\app'), $App, '/MIR', '/XD', '.venv', '/NFL', '/NDL', '/NJH', '/NJS', '/NP')
if ($rc -ge 8) { Fail "复制失败（robocopy 返回 $rc）" }
Ok $App

# ---- 4. uv ----
Say "uv $UvVer（装 Python 和依赖用）"
$uv = Join-Path $Bin 'uv.exe'
$have = ''
if (Test-Path $uv) { $have = Cap $uv @('--version') }
if ($have -notlike "uv $UvVer*") {
    $z = Join-Path $Dl $UvZip
    Get-File @("https://github.com/astral-sh/uv/releases/download/$UvVer/$UvZip") $z $UvSha
    $t = Join-Path $Dl 'uv'
    Unzip $z $t
    $exe = Get-ChildItem -Path $t -Recurse -Filter 'uv.exe' | Select-Object -First 1
    if (-not $exe) { Fail 'uv 压缩包里没有 uv.exe' }
    Copy-Item -Force $exe.FullName $uv
}
Ok (Cap $uv @('--version'))

# ---- 5. ffmpeg ----
Say "ffmpeg $FfVer（gyan.dev 编译版，带 H.265 10 位编码器）"
$ff = Join-Path $Bin 'ffmpeg.exe'
$have = ''
if (Test-Path $ff) { $have = (Cap $ff @('-hide_banner', '-version')) }
if ($have -notlike "ffmpeg version $FfVer*") {
    $z = Join-Path $Dl $FfZip
    Get-File @("https://www.gyan.dev/ffmpeg/builds/packages/$FfZip", "https://github.com/GyanD/codexffmpeg/releases/download/$FfVer/$FfZip") $z $FfSha
    $t = Join-Path $Dl 'ffmpeg'
    Unzip $z $t
    foreach ($n in @('ffmpeg.exe', 'ffprobe.exe')) {
        $exe = Get-ChildItem -Path $t -Recurse -Filter $n | Select-Object -First 1
        if (-not $exe) { Fail "ffmpeg 压缩包里没有 $n" }
        Copy-Item -Force $exe.FullName (Join-Path $Bin $n)
    }
    Remove-Item -Recurse -Force $t
}
$enc = Cap $ff @('-hide_banner', '-encoders')
if ($enc -notmatch 'libx265') { Fail 'ffmpeg 里没有 libx265（出片要 H.265 10 位）' }
$line = ((Cap $ff @('-hide_banner', '-version')) -split "`n")[0]
Ok $line
if ($hasNv -and $enc -match 'hevc_nvenc') { Ok '能用 NVIDIA 硬件编码（出「预览」档时用）' }

# ---- 6. 引擎的 Python 环境 ----
Say '装引擎（Python 3.14 + 依赖，版本照 uv.lock 钉死）'
Push-Location $App
try { $rc = Run $uv @('sync', '--frozen', '--no-dev') } finally { Pop-Location }
if ($rc -ne 0) { Fail '装引擎依赖失败（看上面的出错信息；多半是网络）' }
$src = Join-Path $App '.venv\Scripts\xiufu.exe'
if (-not (Test-Path $src)) { Fail "没生成 $src" }
Copy-Item -Force $src $entry
if ((Quiet $entry @('--help')) -ne 0) { Fail "$entry 运行不了" }
Ok $entry

# ---- 7. 找脸环境 ----
Say '找脸环境（MediaPipe，人脸涂绿和转深度的人头模糊要用，约 150 MB）'
if ((Run $entry @('face-env', 'setup')) -ne 0) { Fail '找脸环境没装好（看上面的出错信息）' }

# ---- 8. 显卡环境 ----
$doGpu = (-not $NoGpu) -and ($hasNv -or $CpuGpu)
if ($doGpu) {
    Say '显卡环境（SAM 2 手画遮罩跟踪 + 转深度；要下载约 4.5 GB，看网速要十几分钟到一小时）'
    if ((Run $entry @('gpu-env', 'setup')) -ne 0) {
        Warn '显卡环境没装好。别的功能照常能用；网络好了再双击「安装.bat」会接着装'
        $gpuFail = $true
    }
} else {
    Say '显卡环境：跳过'
    if ($NoGpu) { Note '（你加了 -NoGpu）' } else { Note '没有 NVIDIA 显卡。真要用 CPU 慢慢跑：在这个文件夹里运行 安装.bat -CpuGpu' }
}

# ---- 9. 试开引擎 ----
Say '试着开一次引擎'
if ((Run $entry @('engine', 'restart')) -ne 0) { Fail '引擎开不起来（日志在 %LOCALAPPDATA%\视频修复工具\engine.log）' }
Quiet $entry @('engine', 'stop') | Out-Null
Ok '引擎能开'

# ---- 10. 加进 PATH（命令行里直接打 xiufu） ----
$userPath = [Environment]::GetEnvironmentVariable('Path', 'User')
if (-not $userPath) { $userPath = '' }
if (($userPath -split ';') -notcontains $Bin) {
    [Environment]::SetEnvironmentVariable('Path', ($userPath.TrimEnd(';') + ';' + $Bin).TrimStart(';'), 'User')
    Ok "已把 $Bin 加进 PATH（新开的命令行窗口里可以直接用 xiufu）"
}

# ---- 10b. 桌面和开始菜单的「视频修复工具」图标：双击打开操作界面（网页版，Edge 独立窗口） ----
try {
    $ws = New-Object -ComObject WScript.Shell
    foreach ($dir in @([Environment]::GetFolderPath('Desktop'), (Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs'))) {
        $lnk = $ws.CreateShortcut((Join-Path $dir '视频修复工具.lnk'))
        $lnk.TargetPath = $entry; $lnk.Arguments = 'ui'; $lnk.WorkingDirectory = $Root
        $lnk.WindowStyle = 7          # 最小化：命令行小窗不挡人，打开界面后自己关
        $lnk.Description = '视频修复工具（打开操作界面）'
        $lnk.Save()
    }
    Ok '桌面和开始菜单里有了「视频修复工具」图标'
} catch { Warn "建图标没成功（$($_.Exception.Message)）：可以在命令行里运行 xiufu ui 打开界面" }

# ---- 11. 连接智能体（MCP） ----
if (-not $NoConnect) {
    Say '连接 Claude（MCP）'
    Quiet $entry @('connect', 'all') | Out-Null
    if ((Quiet $entry @('connect', 'claude_desktop')) -ne 0) { Warn '写 Claude Desktop 配置没成功：装好 Claude Desktop 后双击「连接Claude.bat」' }
    Ok '已写进 Claude Desktop 的配置。Claude Desktop 开着的话：右下角托盘里彻底退出它，再打开'
    Note '用 Claude Code 的话，新开一个会话就能用'
}

Set-Content -Encoding UTF8 -Path (Join-Path $Root '已安装版本.txt') -Value $ver
Write-Host ''
if ($gpuFail) { Write-Host '装好了，但显卡环境还差一步（见上面黄色的字）' -ForegroundColor Yellow }
else { Write-Host '全部装好了' -ForegroundColor Green }
Write-Host '怎么用：看安装包里的「使用说明.txt」'
try { Stop-Transcript | Out-Null } catch {}
