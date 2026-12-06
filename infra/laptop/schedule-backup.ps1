# Registers the daily backup as a Windows scheduled task (Phase 6 slice 3,
# #150). The OWNER runs this once, from the MAIN checkout, in their own
# PowerShell (no admin needed):
#
#   powershell -ExecutionPolicy Bypass -File infra\laptop\schedule-backup.ps1
#
# What it creates: one task, "Jarvis backup", for the current user only. It
# runs `wsl.exe --exec bash <repo>/infra/laptop/backup-cycle.sh` every day at
# 03:00: no shell in between, and no login profile is loaded. If the laptop
# was asleep or off at 03:00, it runs as soon as it can ("StartWhenAvailable").
# It runs only while you are signed in (no stored password). A console window
# may open briefly while it runs. Remove it with:
#   Unregister-ScheduledTask -TaskName "Jarvis backup" -Confirm:$false
#
# It changes nothing else: no firewall rule, no service, no admin rights.
#
# After registering, run it once and check it worked (an owner step):
#   Start-ScheduledTask -TaskName "Jarvis backup"
# then, after a minute or two, status.json in your backup folder shows
# "ok": true (and Settings, Security in the app shows the backup).
param(
  [string]$Time = "03:00",
  [string]$Distro = "",
  [string]$TaskName = "Jarvis backup"
)
$ErrorActionPreference = "Stop"

$repo = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path

# The task runs this checkout every night: it must be the permanent one, on a
# drive letter WSL can map, and free of characters that a command line,
# PowerShell or Task Scheduler could read as something else.
if ($repo -like '*\.claude\worktrees\*') {
  throw "Run this from your main checkout, not a temporary worktree: $repo"
}
if ($repo -notmatch '^[A-Za-z]:\\') {
  throw "The repo must be on a local drive letter: $repo"
}
foreach ($bad in @("'", '"', '`', '$', '%')) {
  if ($repo.Contains($bad)) {
    throw "The repo path must not contain the character $bad : $repo"
  }
}
if ($Distro -and $Distro -notmatch '^[A-Za-z0-9._-]+$') {
  throw "Unexpected WSL distribution name: $Distro"
}

# The repo as WSL sees it, e.g. D:\Projects\Jarvis -> /mnt/d/Projects/Jarvis.
$drive = $repo.Substring(0, 1).ToLower()
$wslRepo = "/mnt/$drive" + ($repo.Substring(2) -replace '\\', '/')
$script = "$wslRepo/infra/laptop/backup-cycle.sh"

$wslArgs = @()
if ($Distro) { $wslArgs += @("-d", $Distro) }
# --exec: bash runs directly with the script path as its only argument
# (quoted, for a path with spaces); bash isn't a login shell.
$wslArgs += @("--exec", "bash", ('"' + $script + '"'))

$action = New-ScheduledTaskAction -Execute "wsl.exe" -Argument ($wslArgs -join " ")
$trigger = New-ScheduledTaskTrigger -Daily -At $Time
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable `
  -ExecutionTimeLimit (New-TimeSpan -Hours 1) -MultipleInstances IgnoreNew
$principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive

Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger `
  -Settings $settings -Principal $principal -Force | Out-Null
Write-Output "Registered '$TaskName': daily at $Time, runs $script in WSL."
Write-Output "Now run it once: Start-ScheduledTask -TaskName '$TaskName'"
Write-Output 'Then check that status.json in your backup folder shows "ok": true.'
