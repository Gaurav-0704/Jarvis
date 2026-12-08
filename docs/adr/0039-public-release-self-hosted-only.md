# ADR 0039: Public release as self-hosting only: no hosted service, no phone-home

Status: **accepted by the owner, 2026-12-06** (decisions D1-D12 in `docs/phases/phase-11.md` accepted as recommended; Step A #277).

## Context
The master brief's Phase 11 line is "Public release readiness (one-click deploy, BYO key, docs, license, privacy policy)". The v1.0 host is the owner's own laptop: tailnet only, no public port (ADR 0017, rule 13). Other people will run their own instances from the public repository.

Several pieces of the current build are tied to one publisher:
- the Google OAuth client;
- the Firebase project and Apple team for native push (Phase 9 D13);
- the native app's associated domains (Phase 9 D1).

Whatever the public release adds must not route anyone's data or control through the owner. It must also not open a public endpoint on anyone's instance.

## Decisions
| # | Decision | Why |
|---|---|---|
| 1 | **Deploy = one command on the person's own machine** (the laptop-host stack, tailnet only). No hosted instances, no deploy button in v1 (D1) | Keeps rule 13 and the "your data stays with you" promise. A cloud deploy option is a later, separately reviewed decision |
| 2 | **Each instance brings its own credentials:** an Anthropic key (stored in the secrets folder, D2) and its own Google OAuth client (D5). VAPID keys for Web Push are already per instance. Native push needs the person's own Firebase project and Apple team (D7) | One shared client or project would put the owner in the path of every user's data and make the owner the target of Google's restricted-scope verification |
| 3 | **No phone-home:** no telemetry, no update check, no auto-update. Fixes ship as release tags, signed by the owner, with a GitHub security advisory. `update.sh` applies a tag only if it is on `main` and its signature matches the fingerprint pinned in the repo, then builds locally after a backup. No image registry (D3, D4) | An instance never contacts the project, so the privacy policy can say "the project collects nothing" and mean it. Signed tags stop a moved or forged tag even if the GitHub account is compromised. The "on `main`" check only stops an owner-signed tag from a side branch (a release candidate, an experiment). It is no defence against a malicious remote, which can serve whatever `main` it likes: the signature, the signed tag name and the downgrade check are what hold against one |
| 4 | **The public site is static files only** (GitHub Pages: the privacy policy, D9). It covers the software; an operator who publishes their own Google app out of Testing publishes their own policy (a template in the docs). No instance and no API behind it. No association-file domain at public release (D12). **D9 deferred 2026-12-08: no Pages site; policy stays in the repo** (ADR 0044). | Stores and Google need a policy URL; nothing else needs to be public. Store apps can't list other people's domains anyway |
| 5 | **The repository goes public only after a scan of every ref** (branches, tags, `refs/pull/*`) for secrets and personal data. Commits GitHub serves by SHA with no ref can't be scanned; that limit is stated with the result. If anything can't be removed, a fresh repository with a clean snapshot is published instead of rewriting history (D10, D11) | Closed PRs' commits stay reachable on GitHub; force-push is not allowed (CLAUDE.md) |

## Consequences
- **Harder start:** setting up an instance takes the person's own Google Cloud project and, for Gmail, either weekly reconnection (Testing mode) or Google's unverified-app route (D6). The docs must make this step-by-step.
- **Push:** public users get Web Push through the installed web app. Native push only works for people who build their own app.
- **Security fixes:** these reach other instances only when their operators update. `SECURITY.md` states the response times (D4), and release notes name the minimum safe version.
- **The owner's own setup is unchanged.**
