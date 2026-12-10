<#
.SYNOPSIS
  Registers the Oi Vey watcher in Windows Task Scheduler.

.DESCRIPTION
  Runs `pythonw -m oivey.watcher` every 5 minutes while you are logged in. pythonw = no console
  window popping up. Each run exits immediately when no market is open, so nights and weekends
  cost nothing. Log file: data\watcher.log. The watcher never trades.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File scripts\install-watcher.ps1
  powershell -ExecutionPolicy Bypass -File scripts\install-watcher.ps1 -EveryMinutes 10
#>
[CmdletBinding()]
param(
    [ValidateRange(1, 60)][int]$EveryMinutes = 5,
    [string]$TaskName = "OiVeyWatcher"
)
$ErrorActionPreference = "Stop"

$root = Split-Path -Parent $PSScriptRoot          # the oi-vey-my-shekels folder
$pythonw = Join-Path $root ".venv\Scripts\pythonw.exe"
$python = Join-Path $root ".venv\Scripts\python.exe"
if (-not (Test-Path $pythonw)) {
    throw "Can't find $pythonw. Create the venv first (README: python -m venv .venv; .venv\Scripts\pip install -e .)"
}
if (-not (Test-Path (Join-Path $root ".env"))) {
    Write-Warning "No .env file - alerts are only stored locally until you add TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID."
}

$action = New-ScheduledTaskAction -Execute $pythonw -Argument "-m oivey.watcher" -WorkingDirectory $root
# Start a minute from now and repeat forever (no -RepetitionDuration = indefinitely on Windows 10/11).
$trigger = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) `
    -RepetitionInterval (New-TimeSpan -Minutes $EveryMinutes)
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Minutes 10)
$principal = New-ScheduledTaskPrincipal -UserId ([Security.Principal.WindowsIdentity]::GetCurrent().Name) `
    -LogonType Interactive -RunLevel Limited

Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings `
    -Principal $principal -Force `
    -Description "Oi Vey My Shekels watcher: alerts on your stocks during TASE/US market hours. Never trades." | Out-Null

$task = Get-ScheduledTask -TaskName $TaskName
$rep = $task.Triggers[0].Repetition
Write-Host "Installed '$TaskName': every $EveryMinutes min (repeat interval $($rep.Interval), duration '$($rep.Duration)' - empty means forever)."
Write-Host "Running from: $root"
Write-Host ""
Write-Host "Next steps:"
Write-Host "  1. Test Telegram now:   & '$python' -m oivey.watcher --test-alert"
Write-Host "  2. See what it watches: & '$python' -m oivey.watcher --status"
Write-Host "  3. Log:                 $(Join-Path $root 'data\watcher.log')"
Write-Host "Remove it with: powershell -ExecutionPolicy Bypass -File scripts\uninstall-watcher.ps1"
