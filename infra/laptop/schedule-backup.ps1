# Registers the daily backup as a Windows scheduled task (Phase 6 slice 3,
# #150). The OWNER runs this once, in their own PowerShell (no admin needed):
#
#   powershell -ExecutionPolicy Bypass -File infra\laptop\schedule-backup.ps1
#
# What it creates: one task, "Jarvis backup", for the current user only. It
# runs `wsl.exe bash <repo>/infra/laptop/backup-cycle.sh` every day at 03:00.
# If the laptop was asleep or off at 03:00, it runs as soon as it can
# ("StartWhenAvailable"). It runs only while you are signed in (no stored
# password). Remove it with:
#   Unregister-ScheduledTask -TaskName "Jarvis backup" -Confirm:$false
#
# It changes nothing else: no firewall rule, no service, no admin rights.
param(
  [string]$Time = "03:00",
  [string]$Distro = "",
  [string]$TaskName = "Jarvis backup"
)
$ErrorActionPreference = "Stop"

$repo = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
# The task runs this checkout every night: it must be the permanent one, on
# a drive letter WSL can map, with no apostrophe (it would break the quoting).
if ($repo -like "*\.claude\worktrees\*") {
  throw "Run this from your main checkout, not a temporary worktree: $repo"
}
if ($repo -notmatch '^[A-Za-z]:\\' -or $repo.Contains("'")) {
  throw "The repo must be on a local drive letter, with no apostrophe in its path: $repo"
}
# The repo as WSL sees it, e.g. D:\Projects\Jarvis -> /mnt/d/Projects/Jarvis.
$drive = $repo.Substring(0, 1).ToLower()
$wslRepo = "/mnt/$drive" + ($repo.Substring(2) -replace '\\', '/')
$script = "$wslRepo/infra/laptop/backup-cycle.sh"

$wslArgs = @()
if ($Distro) { $wslArgs += @("-d", $Distro) }
$wslArgs += @("bash", "-lc", "`"bash '$script'`"")

$action = New-ScheduledTaskAction -Execute "wsl.exe" -Argument ($wslArgs -join " ")
$trigger = New-ScheduledTaskTrigger -Daily -At $Time
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable `
  -ExecutionTimeLimit (New-TimeSpan -Hours 1) -MultipleInstances IgnoreNew
$principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive

Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger `
  -Settings $settings -Principal $principal -Force | Out-Null
Write-Output "Registered '$TaskName': daily at $Time, runs $script in WSL."
Write-Output "Run it now to check: Start-ScheduledTask -TaskName '$TaskName'"
