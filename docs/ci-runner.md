# CI runner on the laptop

CI runs on one self-hosted GitHub Actions runner in WSL2 Ubuntu on the laptop
(ADR 0042, issue #420). It costs nothing in Actions minutes.

## What is installed

| Item | Where |
|---|---|
| Runner (official `actions/runner`, SHA-256 checked) | `~/ghrunner/r1` in WSL Ubuntu |
| ICU library the runner needs (unpacked from Ubuntu's `libicu` package, no sudo) | `~/ghrunner/icu` |
| Start script (starts the runner, restarts it if it exits) | `~/ghrunner/start.sh` |
| Logs | `~/ghrunner/r1.log` and `~/ghrunner/r1/_diag/` |
| Start at Windows sign-in (hidden window) | `%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\jarvis-ci-runner.vbs` |

Runner name `laptop-wsl-1`, labels `self-hosted, Linux, X64, jarvis-ci`.
GitHub shows it under Settings > Actions > Runners.

## Everyday

- CI runs only while the laptop is on and awake. A queued job starts when the
  laptop wakes.
- Jobs run one at a time on purpose (fixed ports and image tags; ADR 0042).

## If the runner shows Offline

1. Sign out of Windows and back in, or run the Startup script by hand:
   `wscript "%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\jarvis-ci-runner.vbs"`.
2. If WSL itself doesn't respond (`wsl -l -v` hangs or errors), run
   `wsl --shutdown`, then start Docker Desktop and the script again.
3. Check `~/ghrunner/r1.log` for errors.

## Re-register (for example after removing it)

A registration token comes from
`gh api -X POST repos/Gaurav-0704/Jarvis/actions/runners/registration-token --jq .token`
and goes straight into `./config.sh --unattended --url https://github.com/Gaurav-0704/Jarvis --token <token> --name laptop-wsl-1 --labels jarvis-ci`
with `LD_LIBRARY_PATH=$HOME/ghrunner/icu/root/usr/lib/x86_64-linux-gnu`.
Never paste the token into chat or logs.

## Before the repo goes public

Remove the runner (`./config.sh remove` with a removal token, or Settings >
Actions > Runners > Remove) and move the jobs back to `ubuntu-24.04`, which is
free for public repos. A self-hosted runner on a public repo would run fork
PRs' code on the laptop.
