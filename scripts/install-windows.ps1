<#
.SYNOPSIS
  Install, update or remove cockpit2mqtt on Windows (no admin rights needed).

.EXAMPLE
  # From a downloaded copy of the repository:
  powershell -ExecutionPolicy Bypass -File scripts\install-windows.ps1

  # Also turn on the game's telemetry service in user.cfg:
  powershell -ExecutionPolicy Bypass -File scripts\install-windows.ps1 -EnableTelemetry

  # Remove the program (the config file is kept):
  powershell -ExecutionPolicy Bypass -File scripts\install-windows.ps1 -Uninstall
#>
param(
    # Folder with pyproject.toml, a .zip/.whl, or a URL. Default: this repository.
    [string]$Source = "",
    # Add the telemetry lines to the game's user.cfg (with a new random passphrase).
    [switch]$EnableTelemetry,
    # Also let the bridge trigger game actions (Home Assistant buttons and switches).
    [switch]$EnableActions,
    # Path to the game's user.cfg. Default: the LIVE folder of the usual install path.
    [string]$UserCfg = "",
    [switch]$NoAutostart,
    [switch]$Uninstall
)

$ErrorActionPreference = "Stop"
$App = "cockpit2mqtt"
$AppHome = Join-Path $env:LOCALAPPDATA $App
$Venv = Join-Path $AppHome "venv"
$ConfigDir = Join-Path $env:APPDATA $App
$Config = Join-Path $ConfigDir "config.toml"
$Shortcut = Join-Path ([Environment]::GetFolderPath("Startup")) "$App.lnk"
$RepoRoot = Split-Path -Parent $PSScriptRoot
$DefaultUrl = "https://github.com/toluen-kodekrets/cockpit2mqtt/archive/refs/heads/main.zip"

function Stop-Bridge {
    Get-CimInstance Win32_Process -Filter "Name='pythonw.exe' OR Name='python.exe'" |
        Where-Object { $_.CommandLine -match "cockpit2mqtt" -and $_.ProcessId -ne $PID } |
        ForEach-Object {
            Write-Host "Stopping running bridge (PID $($_.ProcessId))"
            Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue
        }
}

function Find-Python {
    # Each candidate: "exe|extra args". A fresh winget install is not on PATH
    # until you open a new terminal, so also look in the usual install folders.
    $cands = New-Object System.Collections.Generic.List[string]
    $cands.Add("py|-3"); $cands.Add("python"); $cands.Add("python3")
    Get-ChildItem "$env:LOCALAPPDATA\Programs\Python\Python3*\python.exe", "$env:ProgramFiles\Python3*\python.exe" -ErrorAction SilentlyContinue |
        Sort-Object FullName -Descending | ForEach-Object { $cands.Add($_.FullName) }
    foreach ($c in $cands) {
        $parts = $c.Split("|")
        $exe = Get-Command $parts[0] -ErrorAction SilentlyContinue | Select-Object -First 1
        if (-not $exe) { continue }
        if ($exe.Source -like "*\WindowsApps\*") { continue }  # Microsoft Store stub
        $extra = @($parts | Select-Object -Skip 1)
        $args_ = $extra + @("-c", "import sys; print('%d.%d' % sys.version_info[:2])")
        try { $ver = & $exe.Source @args_ 2>$null } catch { continue }
        if ($ver -and [version]$ver -ge [version]"3.11") {
            return ,(@($exe.Source) + $extra)
        }
    }
    return $null
}

function Find-UserCfg {
    if ($UserCfg) { return $UserCfg }
    foreach ($p in @(
        "C:\Program Files\Roberts Space Industries\StarCitizen\LIVE\user.cfg",
        "D:\Roberts Space Industries\StarCitizen\LIVE\user.cfg",
        "D:\Program Files\Roberts Space Industries\StarCitizen\LIVE\user.cfg")) {
        if (Test-Path (Split-Path -Parent $p)) { return $p }
    }
    return $null
}

function Get-ProfileAttr([string]$cfg, [string]$name) {
    $xml = Join-Path (Split-Path -Parent $cfg) "user\client\0\Profiles\default\attributes.xml"
    if (-not (Test-Path $xml)) { return "" }
    $m = Select-String -Path $xml -Pattern "<Attr name=`"$name`" value=`"([^`"]*)`"" | Select-Object -First 1
    if ($m) { return $m.Matches[0].Groups[1].Value }
    return ""
}

function Enable-Telemetry {
    $cfg = Find-UserCfg
    if (-not $cfg) { Write-Warning "Did not find the game's LIVE folder. Use -UserCfg <path>."; return }
    $text = ""
    if (Test-Path $cfg) { $text = [IO.File]::ReadAllText($cfg) }
    # Settings made in the game options are saved in the profile. Keep them: a new
    # passphrase in user.cfg would lock out other tools (for example StarDeck).
    $profEnabled = (Get-ProfileAttr $cfg "GameTelemetryEnabled") -eq "1"
    $profPass = (Get-ProfileAttr $cfg "GameTelemetryPassphrase") -ne ""
    $profActions = (Get-ProfileAttr $cfg "GameTelemetryTriggerActions") -eq "1"
    $lines = New-Object System.Collections.Generic.List[string]
    if (-not $profEnabled -and $text -notmatch "(?im)^\s*server\.game\.telemetry\.enabled") {
        $lines.Add("server.game.telemetry.enabled = 1")
    }
    if (-not $profPass -and $text -notmatch "(?im)^\s*server\.game\.telemetry\.passphrase\s*=?\s*\S") {
        $chars = [char[]]"ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789"
        $rng = [Security.Cryptography.RandomNumberGenerator]::Create()
        $bytes = New-Object byte[] 32
        $rng.GetBytes($bytes)
        $pass = -join ($bytes | ForEach-Object { $chars[$_ % $chars.Length] })
        $lines.Add("server.game.telemetry.passphrase = $pass")
    }
    if ($EnableActions -and -not $profActions -and $text -notmatch "(?im)^\s*server\.game\.telemetry\.trigger\.actions\.enabled") {
        $lines.Add("server.game.telemetry.trigger.actions.enabled = 1")
    }
    if ($lines.Count -eq 0) { Write-Host "Telemetry is already set up in the game (profile or user.cfg)."; return }
    $prefix = ""
    if ($text.Length -gt 0 -and -not $text.EndsWith("`n")) { $prefix = "`r`n" }
    if (Test-Path $cfg) { Copy-Item $cfg "$cfg.bak-$App" -Force }
    [IO.File]::AppendAllText($cfg, $prefix + ($lines -join "`r`n") + "`r`n")
    Write-Host "Added $($lines.Count) telemetry line(s) to $cfg (backup: $cfg.bak-$App)."
    Write-Host "Restart the game if it is running."
}

if ($Uninstall) {
    Stop-Bridge
    if (Test-Path $Shortcut) { Remove-Item $Shortcut -Force }
    if (Test-Path $Venv) { Remove-Item $Venv -Recurse -Force }
    Write-Host "Removed $App. Your config is still in $ConfigDir."
    Write-Host "To also remove the device from Home Assistant, run --remove before uninstalling."
    exit 0
}

$py = Find-Python
if (-not $py) {
    Write-Host "Python 3.11 or newer was not found. Install it with:"
    Write-Host "  winget install -e --id Python.Python.3.13 --scope user"
    exit 1
}

if (-not $Source) {
    if (Test-Path (Join-Path $RepoRoot "pyproject.toml")) { $Source = $RepoRoot } else { $Source = $DefaultUrl }
}

function Invoke-Native([string]$Exe, [string[]]$Arguments, [string]$What) {
    # Native tools write warnings to stderr; that must not stop the script.
    $old = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    & $Exe @Arguments 2>&1 | ForEach-Object { "$_" } | Where-Object { $_ -match "error|ERROR" } | Write-Host
    $code = $LASTEXITCODE
    $ErrorActionPreference = $old
    if ($code -ne 0) { throw "$What failed (exit code $code)" }
}

Stop-Bridge
New-Item -ItemType Directory -Force -Path $AppHome | Out-Null
$vpy = Join-Path $Venv "Scripts\python.exe"
$vpyw = Join-Path $Venv "Scripts\pythonw.exe"
if (-not (Test-Path $vpy)) {
    Write-Host "Creating virtual environment in $Venv"
    Invoke-Native $py[0] (@($py | Select-Object -Skip 1) + @("-m", "venv", $Venv)) "Creating the venv"
}
$pip = @("-m", "pip", "install", "--disable-pip-version-check", "-q")
Invoke-Native $vpy ($pip + @("--upgrade", "pip")) "Updating pip"
Write-Host "Installing $App from $Source"
Invoke-Native $vpy ($pip + @("--upgrade", "--force-reinstall", "--no-deps", $Source)) "Installing $App"
Invoke-Native $vpy ($pip + @($Source)) "Installing the dependencies"

if (-not (Test-Path $Config)) {
    & $vpy -m cockpit2mqtt --init | Out-Null
    Write-Host "Wrote $Config - set your MQTT broker there."
}

if ($EnableTelemetry) { Enable-Telemetry }

if (-not $NoAutostart) {
    $ws = New-Object -ComObject WScript.Shell
    $lnk = $ws.CreateShortcut($Shortcut)
    $lnk.TargetPath = $vpyw
    $lnk.Arguments = "-m cockpit2mqtt"
    $lnk.WorkingDirectory = $AppHome
    $lnk.Description = "cockpit2mqtt - game telemetry to Home Assistant"
    $lnk.Save()
    Write-Host "Autostart: $Shortcut"
    Start-Process -FilePath $vpyw -ArgumentList "-m", "cockpit2mqtt" -WorkingDirectory $AppHome -WindowStyle Hidden
    Write-Host "Started the bridge in the background. Log: $AppHome\cockpit2mqtt.log"
}

Write-Host ""
Write-Host "Test the setup with:  & '$vpy' -m cockpit2mqtt --check"
