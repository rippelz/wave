# Install wave on Windows 10/11 (Edge WebView2 + mpv + yt-dlp).
# Run from a cloned repo:  .\install.ps1
# Or standalone one-liner: irm https://raw.githubusercontent.com/rippelz/wave/main/install.ps1 | iex
param(
    [string]$InstallDir = "",
    [switch]$NoDesktop,
    [switch]$Launch
)

$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"

function Write-Step($msg) { Write-Host "==> $msg" -ForegroundColor Cyan }
function Write-Ok($msg)   { Write-Host "  [ok] $msg" -ForegroundColor Green }
function Write-Warn($msg) { Write-Host "  [!] $msg" -ForegroundColor Yellow }

function Refresh-EnvPath {
    $machine = [Environment]::GetEnvironmentVariable("Path", "Machine")
    $user    = [Environment]::GetEnvironmentVariable("Path", "User")
    $wingetLinks = Join-Path $env:LOCALAPPDATA "Microsoft\WinGet\Links"
    $parts = @($user, $machine, $wingetLinks) | Where-Object { $_ }
    $env:Path = ($parts -join ";")
}

function Find-Exe($name, $extraPaths = @()) {
    $cmd = Get-Command $name -ErrorAction SilentlyContinue | Where-Object {
        $_.Source -and ($_.Source -notlike "*\WindowsApps\*") -and (Test-Path $_.Source)
    } | Select-Object -First 1
    if ($cmd) { return $cmd.Source }

    foreach ($p in $extraPaths) {
        if ($p -and (Test-Path $p)) { return $p }
    }
    $wgLinks = Join-Path $env:LOCALAPPDATA "Microsoft\WinGet\Links\$name.exe"
    if (Test-Path $wgLinks) { return $wgLinks }
    $wgPkgs = Join-Path $env:LOCALAPPDATA "Microsoft\WinGet\Packages"
    if (Test-Path $wgPkgs) {
        $hit = Get-ChildItem -Path $wgPkgs -Filter "$name.exe" -Recurse -Depth 4 -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($hit) { return $hit.FullName }
    }
    return $null
}

function Find-Python {
    # Prefer real Python 3.10+ (skip WindowsApps Store alias stub)
    $cands = @()
    $cmd = Get-Command python -ErrorAction SilentlyContinue
    if ($cmd -and $cmd.Source -and ($cmd.Source -notlike "*\WindowsApps\*")) {
        $cands += $cmd.Source
    }
    $pyLauncher = Get-Command py -ErrorAction SilentlyContinue
    if ($pyLauncher) {
        try {
            $exe = (& py -3 -c "import sys; print(sys.executable)" 2>$null).Trim()
            if ($exe -and (Test-Path $exe)) { $cands += $exe }
        } catch {}
    }
    $pyRoot = Join-Path $env:LOCALAPPDATA "Programs\Python"
    if (Test-Path $pyRoot) {
        Get-ChildItem -Path $pyRoot -Directory -Filter "Python3*" -ErrorAction SilentlyContinue |
            Sort-Object Name -Descending | ForEach-Object {
                $p = Join-Path $_.FullName "python.exe"
                if (Test-Path $p) { $cands += $p }
            }
    }
    foreach ($p in ($cands | Select-Object -Unique)) {
        try {
            $ok = (& $p -c "import sys; print(int(sys.version_info >= (3, 10)))" 2>$null).Trim()
            if ($ok -eq "1") { return $p }
        } catch {}
    }
    return $null
}

function Install-WingetPkg($id, $label) {
    $wg = Get-Command winget -ErrorAction SilentlyContinue
    if (-not $wg) {
        throw "winget is required to install $label automatically. Install $label manually and re-run install.ps1."
    }
    Write-Step "Installing $label ($id) via winget..."
    & winget install --id $id -e --source winget --accept-package-agreements --accept-source-agreements --disable-interactivity
    if ($LASTEXITCODE -ne 0 -and $LASTEXITCODE -ne -1978335189) { # -1978335189 = already installed / no upgrade
        Write-Warn "winget returned exit code $LASTEXITCODE for $id (continuing to verify binary)"
    }
    Refresh-EnvPath
}

function Test-WebView2 {
    $guid = "{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"
    foreach ($reg in @(
        "HKLM:\SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\$guid",
        "HKLM:\SOFTWARE\Microsoft\EdgeUpdate\Clients\$guid",
        "HKCU:\SOFTWARE\Microsoft\EdgeUpdate\Clients\$guid"
    )) {
        $v = (Get-ItemProperty $reg -ErrorAction SilentlyContinue).pv
        if ($v -and $v -ne "0.0.0.0") { return $v }
    }
    return $null
}

Refresh-EnvPath

# 1. Resolve app directory (in-place if run from a cloned repo, else clone into %LOCALAPPDATA%\wave\app)
$scriptDir = if ($PSScriptRoot) { $PSScriptRoot } else { "" }
if ($InstallDir) {
    $here = $InstallDir
} elseif ($scriptDir -and (Test-Path (Join-Path $scriptDir "wave.py"))) {
    $here = $scriptDir
} else {
    $here = Join-Path $env:LOCALAPPDATA "wave\app"
}

if (-not (Test-Path (Join-Path $here "wave.py"))) {
    $git = Find-Exe "git" @("C:\Program Files\Git\cmd\git.exe")
    if (-not $git) {
        Install-WingetPkg "Git.Git" "Git"
        $git = Find-Exe "git" @("C:\Program Files\Git\cmd\git.exe")
        if (-not $git) { throw "Git installation failed. Reopen PowerShell and re-run install.ps1." }
    }
    Write-Step "Downloading wave into $here..."
    New-Item -ItemType Directory -Force -Path (Split-Path -Parent $here) | Out-Null
    & $git clone --depth 1 "https://github.com/rippelz/wave.git" $here
    if ($LASTEXITCODE -ne 0) { throw "git clone failed." }
} else {
    Write-Ok "Using wave directory: $here"
    if (Test-Path (Join-Path $here ".git")) {
        $git = Find-Exe "git" @("C:\Program Files\Git\cmd\git.exe")
        if ($git) {
            $dirty = (& $git -C $here status --porcelain -uno 2>$null)
            if (-not $dirty) {
                Write-Step "Checking for latest wave updates..."
                & $git -C $here pull --ff-only --quiet 2>$null
                if ($LASTEXITCODE -eq 0) { Write-Ok "wave is up to date" }
            }
        }
    }
}

# 2. Python 3.10+
$python = Find-Python
if (-not $python) {
    Install-WingetPkg "Python.Python.3.13" "Python 3.13"
    $python = Find-Python
    if (-not $python) { throw "Python 3.10+ not found after install. Reopen PowerShell and re-run install.ps1." }
}
Write-Ok "Python: $python"

# 3. Microsoft Edge WebView2 Runtime (already pre-installed on Windows 11)
$wv2 = Test-WebView2
if (-not $wv2) {
    Install-WingetPkg "Microsoft.EdgeWebView2Runtime" "Edge WebView2 Runtime"
    $wv2 = Test-WebView2
}
if ($wv2) { Write-Ok "Edge WebView2 Runtime: $wv2" } else { Write-Warn "Edge WebView2 Runtime not detected in registry." }

# 4. mpv (audio playback engine)
$mpvPaths = @(
    "C:\Program Files\MPV Player\mpv.exe",
    "C:\Program Files (x86)\MPV Player\mpv.exe",
    "C:\Program Files\mpv\mpv.exe",
    (Join-Path $env:LOCALAPPDATA "Programs\MPV Player\mpv.exe"),
    (Join-Path $env:LOCALAPPDATA "Programs\mpv\mpv.exe"),
    "C:\mpv\mpv.exe"
)
$mpv = Find-Exe "mpv" $mpvPaths
if (-not $mpv) {
    Install-WingetPkg "shinchiro.mpv" "mpv"
    $mpv = Find-Exe "mpv" $mpvPaths
    if (-not $mpv) { throw "mpv.exe was not found after install. Reopen PowerShell and re-run install.ps1." }
}
Write-Ok "mpv: $mpv"

# 5. ffmpeg (downloads, cover tagging, mixer export)
$ffPaths = @("C:\Program Files\ffmpeg\bin\ffmpeg.exe", "C:\ffmpeg\bin\ffmpeg.exe")
$ffmpeg = Find-Exe "ffmpeg" $ffPaths
if (-not $ffmpeg) {
    Install-WingetPkg "Gyan.FFmpeg.Essentials" "FFmpeg"
    $ffmpeg = Find-Exe "ffmpeg" $ffPaths
}
if ($ffmpeg) { Write-Ok "ffmpeg: $ffmpeg" } else { Write-Warn "ffmpeg not found (playback works; downloads & mixer export need ffmpeg)." }

# 6. JS runtime (deno or node) for YouTube signed-in challenges
$denoPaths = @((Join-Path $env:USERPROFILE ".deno\bin\deno.exe"), (Join-Path $env:LOCALAPPDATA "Programs\deno\deno.exe"))
$js = Find-Exe "deno" $denoPaths
if (-not $js) { $js = Find-Exe "node" @("C:\Program Files\nodejs\node.exe") }
if (-not $js) {
    Install-WingetPkg "DenoLand.Deno" "Deno JS runtime"
    $js = Find-Exe "deno" $denoPaths
}
if ($js) { Write-Ok "JS runtime: $js" } else { Write-Warn "No JS runtime (deno/node) found; signed-in YouTube streams may need one." }

# 7. Create venv and install lightweight Python dependencies
$venvDir = Join-Path $here ".venv"
$venvPy  = Join-Path $venvDir "Scripts\python.exe"
$venvPyw = Join-Path $venvDir "Scripts\pythonw.exe"
if (-not (Test-Path $venvPy)) {
    Write-Step "Creating Python virtual environment..."
    & $python -m venv $venvDir
    if ($LASTEXITCODE -ne 0) { throw "Failed to create venv." }
}

Write-Step "Installing wave Python dependencies..."
& $venvPy -m pip install --quiet --upgrade pip
& $venvPy -m pip install --quiet --upgrade -r (Join-Path $here "requirements.txt") -r (Join-Path $here "requirements-win.txt")
if ($LASTEXITCODE -ne 0) { throw "pip install failed." }
Write-Ok "Python dependencies installed (ytmusicapi, pywebview, yt-dlp)"

# 8. CLI shim (%LOCALAPPDATA%\wave\bin\wave.cmd) + User PATH
$binDir = Join-Path $env:LOCALAPPDATA "wave\bin"
New-Item -ItemType Directory -Force -Path $binDir | Out-Null
$cmdPath = Join-Path $binDir "wave.cmd"
$cmdBody = @"
@echo off
setlocal
set "WAVE_PY=$venvPy"
set "WAVE_PYW=$venvPyw"
set "WAVE_APP=$here\wave.py"
echo %* | findstr /I /C:"--browser" /C:"--dev" /C:"--help" >nul
if %errorlevel%==0 (
  "%WAVE_PY%" "%WAVE_APP%" %*
) else (
  start "" "%WAVE_PYW%" "%WAVE_APP%" %*
)
"@
Set-Content -Path $cmdPath -Value $cmdBody -Encoding ASCII

$userPath = [Environment]::GetEnvironmentVariable("Path", "User")
if (-not $userPath) { $userPath = "" }
$pathItems = $userPath -split ";" | Where-Object { $_ }
if ($pathItems -notcontains $binDir) {
    $newPath = ($pathItems + $binDir) -join ";"
    [Environment]::SetEnvironmentVariable("Path", $newPath, "User")
    $env:Path = "$binDir;$env:Path"
    Write-Ok "Added $binDir to User PATH"
}

# 9. Start Menu & Desktop shortcuts (uses pythonw.exe so no console window flashes)
$wsh = New-Object -ComObject WScript.Shell
$icoPath = Join-Path $here "icon.ico"
$startMenu = Join-Path $env:APPDATA "Microsoft\Windows\Start Menu\Programs\wave.lnk"
$sc = $wsh.CreateShortcut($startMenu)
$sc.TargetPath = $venvPyw
$sc.Arguments = "`"$(Join-Path $here 'wave.py')`""
$sc.WorkingDirectory = $here
$sc.Description = "Light YouTube Music player"
if (Test-Path $icoPath) { $sc.IconLocation = $icoPath }
$sc.Save()
Write-Ok "Start Menu shortcut: $startMenu"

if (-not $NoDesktop) {
    $desktop = [Environment]::GetFolderPath("Desktop")
    if ($desktop -and (Test-Path $desktop)) {
        $deskLnk = Join-Path $desktop "wave.lnk"
        $dsc = $wsh.CreateShortcut($deskLnk)
        $dsc.TargetPath = $venvPyw
        $dsc.Arguments = "`"$(Join-Path $here 'wave.py')`""
        $dsc.WorkingDirectory = $here
        $dsc.Description = "Light YouTube Music player"
        if (Test-Path $icoPath) { $dsc.IconLocation = $icoPath }
        $dsc.Save()
        Write-Ok "Desktop shortcut: $deskLnk"
    }
}

# 10. Quick self-check
Write-Step "Running self-check..."
& $venvPy -c "import sys; sys.path.insert(0, r'$here'); import webview, ytmusicapi, yt_dlp, wave, auth, discord_rpc; print('OK:', wave.MPV, '|', wave.YTDLP, '|', wave.FFMPEG, '| js:', wave._JS_PAIR)"
if ($LASTEXITCODE -ne 0) { throw "Self-check failed." }

Write-Host ""
Write-Host "wave installed! Launch it from the Start Menu, Desktop shortcut, or run 'wave'." -ForegroundColor Green

if ($Launch) {
    Start-Process -FilePath $venvPyw -ArgumentList "`"$(Join-Path $here 'wave.py')`"" -WorkingDirectory $here
}
