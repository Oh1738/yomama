<#
.SYNOPSIS
  Removes the Oi Vey watcher task from Windows Task Scheduler. Your data and alerts stay.
#>
[CmdletBinding()]
param([string]$TaskName = "OiVeyWatcher")
$ErrorActionPreference = "Stop"
if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) {
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
    Write-Host "Removed '$TaskName'. Nothing else was touched (data\oivey.db and data\watcher.log stay)."
} else {
    Write-Host "No task named '$TaskName' - nothing to remove."
}
