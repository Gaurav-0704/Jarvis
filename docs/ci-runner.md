# CI runner on the laptop (retired)

**Retired 2026-12-08 (#475).** The repository is public, so CI runs on GitHub-hosted runners for free. The runner was unregistered and the `jarvis-ci` WSL distro removed (`wsl --unregister jarvis-ci`). The notes below are kept as a record and for a private fork that wants the same setup.

CI runs on one self-hosted GitHub Actions runner on the laptop (ADR 0042,
issue #420). It costs nothing in Actions minutes.

## Isolation

The runner lives in its own WSL distro, `jarvis-ci`, not in the everyday
Ubuntu (Track D threat review):

- imported from Canonical's official Ubuntu 24.04 WSL rootfs, checked by
  SHA-256, stored in `D:\WSL\jarvis-ci`;
- `/etc/wsl.conf`: no drive automount, no fstab mounts, Windows interop off,
  no Windows PATH, so a job can't read C:/D: or run `gh.exe` or other Windows
  programs;
- its own Docker engine (Ubuntu packages `docker.io`, `docker-compose-v2`,
  `docker-buildx`), not Docker Desktop's, so jobs can't
  reach the laptop host or the dev containers;
- user `runner` (docker group, no sudo password).

WSL isn't a hard security boundary (root in the distro could mount drives by
hand), so this stops opportunistic code, not a targeted attack. Dependabot and
fork PRs never run here: the "Trusted source" job fails them first.

## What is installed

| Item | Where |
|---|---|
| Runner `laptop-ci-1` (official `actions/runner` v2.338.2, SHA-256 checked) | `/home/runner/ghrunner/r1` in `jarvis-ci` |
| Start script (waits for Docker, restarts the runner if it exits) | `/home/runner/ghrunner/start.sh` |
| Logs | `/home/runner/ghrunner/r1.log`, `/home/runner/ghrunner/r1/_diag/` |
| Start at Windows sign-in (hidden) | `%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\jarvis-ci-runner.vbs` |

Labels: `self-hosted, Linux, X64, jarvis-ci`. GitHub shows it under
Settings > Actions > Runners.

## Everyday

- CI runs only while the laptop is on and awake; queued jobs start when it
  wakes. Jobs run one at a time on purpose (fixed ports and image tags).
- `release.yml` stays on GitHub-hosted `ubuntu-24.04`, so the production
  token never reaches the laptop.

## If the runner shows Offline

1. Run the Startup script: `wscript "%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\jarvis-ci-runner.vbs"`.
2. If WSL doesn't respond (`wsl -l -v` errors), run `wsl --shutdown`, then
   the script again (and start Docker Desktop for the dev containers).
3. Check the logs: `wsl -d jarvis-ci -- tail -50 /home/runner/ghrunner/r1.log`.

## Re-register

Get a token with
`gh api -X POST repos/Gaurav-0704/Jarvis/actions/runners/registration-token --jq .token`
and pipe it into
`wsl -d jarvis-ci -- bash -lc 'read T; cd ~/ghrunner/r1 && ./config.sh --unattended --url https://github.com/Gaurav-0704/Jarvis --token "$T" --name laptop-ci-1 --labels jarvis-ci --replace'`.
Never paste the token into chat or logs.

## Before the repo goes public

Remove the runner (Settings > Actions > Runners > Remove, then
`wsl --unregister jarvis-ci`) and move the jobs back to `ubuntu-24.04`, which
is free for public repos. See `docs/self-hosting/going-public.md`.
