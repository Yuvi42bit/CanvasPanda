# CanvasPanda installer for Windows. Run this in PowerShell:
#
#   powershell -ExecutionPolicy Bypass -c "irm https://raw.githubusercontent.com/Yuvi42bit/CanvasPanda/main/install.ps1 | iex"
#
# What it does (no admin rights needed, everything is per user):
#   1. Installs uv (https://docs.astral.sh/uv/), a small tool that manages Python apps,
#      if it isn't there yet.
#   2. Installs CanvasPanda from GitHub and puts the canvaspanda command on your PATH. If you
#      have no Python 3.11 or newer, uv downloads a private copy just for CanvasPanda.
#   3. Starts CanvasPanda, which asks for your Canvas token and which AI to use.
# Run it again any time to update.
#
# Options, set before running:
#   CANVASPANDA_SOURCE    what to install instead of the main branch, e.g. a .zip URL
#   CANVASPANDA_NO_START  set to 1 to install without starting it

# Not "Stop": in Windows PowerShell 5.1 that turns anything uv prints to stderr into a fatal
# error. Each step checks $LASTEXITCODE (or uses -ErrorAction Stop) instead.
$ErrorActionPreference = "Continue"

function Say($text) { Write-Host "==> $text" -ForegroundColor White }
# throw, not exit: pasted straight into an open PowerShell window, exit would close it.
function Fail($text) { throw $text }

function Add-ToSessionPath($dir) {
    $sep = [IO.Path]::PathSeparator
    if ($dir -and (Test-Path $dir) -and (($env:PATH -split $sep) -notcontains $dir)) {
        $env:PATH = "$dir$sep$env:PATH"
    }
}

function Install-CanvasPanda {
    if ($env:OS -ne "Windows_NT") { Fail "this installer is for Windows. See the README for Mac and Linux." }
    $source = "https://github.com/Yuvi42bit/CanvasPanda/archive/refs/heads/main.zip"
    if ($env:CANVASPANDA_SOURCE) { $source = $env:CANVASPANDA_SOURCE }

    # Older Windows PowerShell may default to old TLS versions that downloads refuse.
    try {
        [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
    } catch { }

    # 1. uv
    if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
        Say "Installing uv (manages Python for CanvasPanda)..."
        try {
            Invoke-RestMethod https://astral.sh/uv/install.ps1 -ErrorAction Stop | Invoke-Expression
        } catch {
            Fail "couldn't install uv ($($_.Exception.Message)). Check your internet connection."
        }
        Add-ToSessionPath (Join-Path $env:USERPROFILE ".local\bin")
        if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
            Fail "uv was installed but can't be found. Open a new PowerShell window and run this again."
        }
    }

    # 2. CanvasPanda
    Say "Installing CanvasPanda..."
    & uv tool install --force --reinstall --refresh --python ">=3.11" $source
    if ($LASTEXITCODE -ne 0) { Fail "see the message above. If CanvasPanda is open, close it and try again." }

    # Start it through Python instead of an unsigned .exe (see canvaspanda/updater.py).
    $python = Join-Path ((& uv tool dir) | Out-String).Trim() "canvaspanda\Scripts\python.exe"
    & $python -I -m canvaspanda install-launcher
    if ($LASTEXITCODE -ne 0) { Fail "couldn't set up the canvaspanda command (see above)." }

    & uv tool update-shell 2>$null | Out-Null   # PATH for new windows
    Add-ToSessionPath ((& uv tool dir --bin) | Out-String).Trim()   # ...and for this one

    Write-Host ""
    Write-Host "CanvasPanda is installed. From now on, open a new terminal and type:  canvaspanda" -ForegroundColor Green
    Write-Host "  canvaspanda update   get the newest version"
    Write-Host ""

    # 3. Start it
    if ($env:CANVASPANDA_NO_START -ne "1") { & $python -I -m canvaspanda }
}

try {
    Install-CanvasPanda
} catch {
    Write-Host "CanvasPanda install failed: $($_.Exception.Message)" -ForegroundColor Red
}
