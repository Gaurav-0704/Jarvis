# ADR 0042: CI runs on a self-hosted runner on the laptop

Status: accepted (owner decision, 2026-12-07)
Issue: #420

## Context

All CI jobs ran on GitHub-hosted `ubuntu-24.04` runners. The repo is private,
so every job minute is billed after the free 2,000 a month. December used about
5,800 billed minutes (each short job rounds up to a whole minute) and hit the
$20 Actions budget, which then blocked every check. About 6,000-10,000 more
minutes of work remain. The owner does not want to pay for CI.

A self-hosted runner costs nothing in minutes, however many jobs run. The
laptop already runs WSL2 Ubuntu and Docker Desktop for the laptop host.

## Decision

- Every job in `ci.yml`, `laptop-stack.yml` and `release.yml` runs on
  `[self-hosted, linux, x64, jarvis-ci]`.
- One runner, `laptop-wsl-1`, registered to this repo only, runs as the WSL
  user (not root) from the official `actions/runner` release, verified by its
  published SHA-256. It connects out to GitHub only; nothing listens on the
  laptop (CLAUDE.md rule 13).
- One runner, not several: jobs share one Docker engine, and the jobs use fixed
  host ports (Postgres service on 5432, the smoke test on 8765, probe-core's
  ports) and a fixed image tag. Running them one at a time avoids clashes. A
  CI run takes about as long as the sum of its jobs (roughly 8-10 minutes).
- The owner sets the GitHub Actions budget to $0, so nothing can be billed.
- Setup and recovery steps are in `docs/ci-runner.md`.

## Consequences

- CI is free and unlimited, but runs only while the laptop is on and awake.
  A PR pushed while the laptop sleeps waits in the queue.
- Jobs run on the owner's machine with the runner user's Docker access, which
  is equivalent to root on the Docker engine. That is acceptable only while the
  repo is private and every PR comes from the owner's own sessions.
- Release (`release.yml`) uses the production Railway token on the laptop.
  The token is a GitHub environment secret, given only to that job.
- **Before the repo goes public** (Phase 11), remove the runner or restrict it
  to trusted refs. A public repo with a self-hosted runner lets fork pull
  requests run code on the laptop. Public repos get free hosted minutes, so the
  jobs can move back to `ubuntu-24.04` at that point.
- **Dependabot and fork PRs never run on the laptop** (Track D threat review).
  A first job, "Trusted source", fails for them without checking anything out,
  so no job runs their code and the CI result fails. A dependency bump is
  re-created on an owner branch before it is merged. Install flags alone
  (`npm ci --ignore-scripts`, pip `--require-hashes`) aren't enough, because a
  bad package version still runs when tests import it.
- **The release job stays on `ubuntu-24.04`**, so the production Railway token
  never reaches the shared laptop runner. Releases are rare and fit in the
  free monthly minutes.
- **Next hardening step (zero cost):** move the runner out of the owner's
  everyday Ubuntu into its own WSL distro, `jarvis-ci`. That distro has drive
  automount and Windows interop off (so a job can't read C:/D: or call
  `gh.exe` for the owner's token), its own Docker engine instead of Docker
  Desktop's, and a `runner` user without sudo. WSL is not a hard boundary, so
  this stops opportunistic code, not an attacker aiming at this setup.
