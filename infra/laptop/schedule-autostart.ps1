# Registers a Windows logon task that brings the laptop stack back after a
# reboot (#608). The OWNER runs this once, from the MAIN checkout, in their
# own PowerShell (no admin needed):
#
#   powershell -ExecutionPolicy Bypass -File infra\laptop\schedule-autostart.ps1
#
# If your stack runs in another WSL distro than "Ubuntu" (see `wsl -l -v`),
# add -Distro <name>.
#
# What it creates: one task, "Jarvis start", for the current user only. When
# you sign in, it runs `wsl.exe -d <distro> --exec bash <repo>/infra/laptop/autostart.sh`:
# no shell in between, and no login profile is loaded. autostart.sh waits for
# Docker Desktop, then starts only the Jarvis containers Docker failed to
# restart (it never recreates or reconfigures one). It runs only while you are
# signed in (no stored password). A console window may open briefly. What it
# did is in ~/.jarvis/autostart.log in WSL. Remove it with:
#   Unregister-ScheduledTask -TaskName "Jarvis start" -Confirm:$false
#
# It changes nothing else: no firewall rule, no service, no admin rights.
#
# After registering, check it (an owner step): restart the laptop, sign in,
# wait two or three minutes, then in WSL `docker ps` lists the jarvis-laptop
# containers as Up, and ~/.jarvis/autostart.log says what was started.
param(
  # The WSL distro that runs the stack (`wsl -l -v`): the start must come
  # from the distro that owns the bind mounts, not whichever is the default.
  [string]$Distro = "Ubuntu",
  [string]$TaskName = "Jarvis start"
)
$ErrorActionPreference = "Stop"

$repo = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path

# The task runs this checkout at every sign-in: it must be the permanent one,
# on a drive letter WSL can map, and free of characters that a command line,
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
if ($Distro -notmatch '^[A-Za-z0-9._-]+$') {
  throw "Unexpected WSL distribution name: $Distro"
}

# The repo as WSL sees it, e.g. D:\Projects\Jarvis -> /mnt/d/Projects/Jarvis.
$drive = $repo.Substring(0, 1).ToLower()
$wslRepo = "/mnt/$drive" + ($repo.Substring(2) -replace '\\', '/')
$script = "$wslRepo/infra/laptop/autostart.sh"

$wslArgs = @("-d", $Distro)
# --exec: bash runs directly with the script path as its only argument
# (quoted, for a path with spaces); bash isn't a login shell.
$wslArgs += @("--exec", "bash", ('"' + $script + '"'))

$action = New-ScheduledTaskAction -Execute "wsl.exe" -Argument ($wslArgs -join " ")
# Your sign-in only; a minute's delay lets Docker Desktop begin starting.
$trigger = New-ScheduledTaskTrigger -AtLogOn -User "$env:USERDOMAIN\$env:USERNAME"
$trigger.Delay = "PT1M"
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable `
  -ExecutionTimeLimit (New-TimeSpan -Minutes 30) -MultipleInstances IgnoreNew
$principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive

Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger `
  -Settings $settings -Principal $principal -Force | Out-Null
Write-Output "Registered '$TaskName': at your sign-in, runs $script in WSL ($Distro)."
Write-Output "Check it after your next restart: in WSL, docker ps and ~/.jarvis/autostart.log."
Write-Output "To check now without starting anything: wsl.exe -d $Distro --exec bash `"$script`" --dry-run"
