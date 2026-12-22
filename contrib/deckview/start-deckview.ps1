# Starts deckview with a copy of the StarDeck plugin, on the live game, for a Home Assistant iframe.
# Put deckview.exe and a copy of the plugin bundle (with a generated manifest.json) in $dir.
param([string]$HostIp = '127.0.0.1', [int]$Port = 8642, [string]$Profile = 'StarDeck Plus XL')
$dir = Join-Path $env:LOCALAPPDATA 'cockpit2mqtt\deckview'
$bundle = Join-Path $dir 'com.cloudimperiumgames.stardeck.sdPlugin'
Get-Process deckview -ErrorAction SilentlyContinue | Stop-Process -Force
$a = @('--bundle', "`"$bundle`"", '--host', $HostIp, '--port', $Port,
       '--profile', "`"$Profile`"", '--demo', 'off', '--log', 'warn',
       '--edits', "`"$dir\edits.json`"")
Start-Process -FilePath (Join-Path $dir 'deckview.exe') -ArgumentList $a -WindowStyle Hidden `
  -WorkingDirectory $dir -RedirectStandardOutput (Join-Path $dir 'deckview.log') `
  -RedirectStandardError (Join-Path $dir 'deckview.err.log')
