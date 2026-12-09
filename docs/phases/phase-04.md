# Phase 4: Laptop host, phone path and pairing

Status (2026-12-08): **built; at the phase gate.** Step A and the owner decisions (2026-12-05, end of this file); slice 1 (#196), slice 2 (#233) and slice 3 (#278) merged; later fixes #239 (link limits, #524) and #240 (revoking a device ends its links, #495). The gate waits on the owner's checks (Owner actions, item 6). Open: #153, #281.
Milestone: `Phase 4 - Laptop host` (milestone 5). Issues: #136, #139, #142, #145, #148, #151, #153, #154, #155, and #45 (moved here).
Base: `main` at `f9cb5d3`.
Release tag at completion: `v0.4.0`
Track: C (Laptop), ROADMAP (ADR 0019). ADR numbers for this track: 0030-0034.

## Why this phase changed
On 2026-11-30 the owner decided that for v1.0 **the user's own laptop is the server** (ADR 0017). The master brief's Phase 4 described a laptop *worker* next to a cloud core; that no longer matches. ADR 0017 says Phase 4 is rewritten at its Step A. This file is that rewrite. The scope change is shown side by side and **waits for the owner** (`docs/OPERATING_MODEL.md`).

## Scope change, side by side (decision D0)

| | Original text (quoted in full) | Proposed |
|---|---|---|
| Master brief section 10, Phase 4 | "4. Laptop worker + local redaction model (model calls through the gateway on the API key). **Needs redesign (ADR 0017):** the laptop now hosts the core; Phase 4 becomes laptop host, outbound relay and phone pairing. Rewritten at its Step A." | "4. Laptop host + phone path + pairing + local redaction model. The laptop runs the whole core (API, agents, scheduler, Postgres) in WSL2 + Docker, outbound only. The phone reaches it through an outbound path that can't read the traffic (D1). Devices pair with a link code confirmed on an existing device (#45). A local redaction model runs after the regex DLP. Model calls go through the gateway on the API key." |
| Master brief section 6, laptop bullet | "Laptop worker (Windows 11 Home, WSL2 + Docker; i9-13980HX, 16 GB, RTX 4050): heavy research and a local redaction model. It connects outbound only. Its model calls use the API key **through the gateway** (DLP, spend guard, cost ledger), like the cloud core (ADR 0008)." | Unchanged facts (hardware, outbound only, gateway on the API key). **Changed:** there is no separate worker process; "heavy research" runs in the core, which is now on the laptop. `services/worker` becomes the outbound connector (only if D1 = relay; with a tailnet it is a sidecar config). |
| `docs/BUILD_PROMPT.md` phase table | "4 \| Laptop worker \| Phase 4 - Laptop Worker" | "4 \| Laptop host \| Phase 4 - Laptop host" (the milestone was created with this name; the coordinator owns the table) |
| Moved in from Phase 3 | `phase-03.md` out of scope: "The link-device flow and the Add-passkey copy in #45 (moved to the pairing phase)." | #45 parts 1 and 2 are slice 2 here. Part 3 (recovery codes) already shipped (#16). |

What does **not** change: Railway staging stays the development environment (CI deploys, the owner's phone checks, real-model evals with test data). v1.0 user data lives only on the laptop.

## Goal
The owner's laptop runs Jarvis for real: the core and its database on the laptop, the phone (and any other device) paired to it and reaching it from anywhere, with no listening port on the laptop and nothing in between that can read the traffic. When the laptop is asleep or off, the phone says so plainly and nothing is lost. A local redaction model adds a second DLP layer before any model call.

## Slices
One PR per slice, each from the latest `main`, targeting `main`, never stacked. **Slice 1 owns this file** and any migrations; slices 2 and 3 touch neither (they report in their PRs). `BUILD_STATE.md`, `CHANGELOG.md`, `OWNER_ACTIONS.md`, `ROADMAP.md` and the master brief are the coordinator's (ROADMAP rule 3): this track sends the coordinator the text.

### Slice 1: laptop host (`phase-04/slice-1-laptop-host`)
1. **#136** Core + Postgres on the laptop: Compose profile, Postgres in a Docker volume in WSL2 (D4), loopback binds only, starts at Windows sign-in, host settings as configuration (`rp_id`, origins, client-IP source, checkpoint path, DB roles). Startup refuses a missing keyring, a stronger DB role or a non-loopback bind.
2. **#139** Secrets and keyrings on the laptop (D5).
3. **#142** Model calls through the gateway on the API key from the laptop; egress limited; `services/worker` README updated.
4. **#145** Sleep and offline behaviour: scheduler catch-up on wake, last-seen, the phone's offline screen (D6).
5. **#148** Encrypted dump and tested restore (D4); the interface agreed with Track D (Phase 6 owns schedule and off-site copies).

### Slice 2: phone path and pairing (`phase-04/slice-2-phone-path`)
6. **#151** The phone path chosen in D1, ADR 0030.
7. **#153** A certificate only the laptop can obtain (D1).
8. **#45** (parts 1 and 2) Link-device code flow and the clearer Add-passkey copy (D2).
9. **#154** Security evals and threat-model rows for the path and pairing.

### Slice 3: local redaction model (`phase-04/slice-3-redaction`)
10. **#155** The redaction model chosen in D3, in its own container with no egress, fail-closed, with a DLP eval set.

## Coverage table (brief's Phase 4 line, word by word)

| Brief item | Where | Note |
|---|---|---|
| "Laptop worker" | Slice 1 (#136, #142) | **Changed** to laptop host (D0). Shown to the owner, not dropped |
| "+ local redaction model" | Slice 3 (#155) | Which model and where: D3 |
| "(model calls through the gateway on the API key)" | Slice 1 (#142) | Unchanged |
| "laptop now hosts the core" | Slice 1 (#136) | |
| "outbound relay" | Slice 2 (#151, #153) | Relay or tailnet: D1 |
| "phone pairing" | Slice 2 (#45) | Method: D2 |
| Section 6: "heavy research" | Slice 1 (#142) | Runs in the core; no separate worker (D0) |
| Section 6: "connects outbound only" | Slices 1, 2 | Rule 13 check below |
| ADR 0017: "Phase 4 must say what the phone shows" when asleep/offline | Slice 1 (#145) | D6 |
| ADR 0017: Railway-only features keep a laptop equivalent (X-Real-IP, ADR 0013; checkpoint volume, ADR 0015) | Slice 1 (#136), slice 2 (#151) | Client IP from the path; checkpoint file on the laptop plus a copy in backups (D4) |
| ADR 0017: "Backups (Phase 6) target the laptop's database" | Slice 1 (#148) minimum; Phase 6 the rest | Split agreed with Track D before building |
| ADR 0017: "how pairing keys are made and revoked" | Slice 2 (#151, #45) | Device revoke exists; path credential revoke in #151 |
| ADR 0017: "who runs the relay ... its threat model" | ADR 0030, threat model below | D1 |
| #45 parts 1 and 2 (moved from Phase 3) | Slice 2 | |

## Rules check (all 13 `CLAUDE.md` rules against this scope)

| # | Rule | Phase 4 |
|---|---|---|
| 1 | Approval-first | Complies. No new outbound action. Pairing confirmation on an existing device is an owner security action (ADR 0002 decision 7), not an agent action |
| 2 | No banks, payments, purchases | Complies. None added |
| 3 | Gmail read + compose, Calendar app-created | Not touched. Google tokens move to the laptop database, still encrypted (ADR 0009) |
| 4 | Scope guard | Not touched |
| 5 | Activity log by code | Complies. Pairing steps, path credential changes, certificate events and catch-up runs are audit entries by code, ids only. **Weakens one control**: the checkpoint file (ADR 0015) moves from a Railway volume to the laptop disk, the same disk as the database. Mitigation in D4 (a copy in each encrypted backup) |
| 6 | Provenance | Not touched |
| 7 | Untrusted content quarantine | Not touched. The redaction model reads untrusted text but has no tools and no network (#155) |
| 8 | Secrets | Complies by design (D5): files outside the repo, owner-only permissions, never in images or logs; no `.env` read by sessions. **Honest gap:** on one laptop the keys and the database share a disk; field encryption then protects dumps and backups, not a running or unlocked laptop |
| 9 | DLP before LLM, logs, outbound | Strengthened by the redaction model (slice 3); the regex DLP stays first and authoritative |
| 10 | Multi-user ready | Complies. Pairing tables carry `owner_id`. The host serves any owner it has |
| 11 | Protected paths | Slice 2 touches auth (#45) and slice 3 touches `packages/guardian` (DLP hook): those commits are flagged for owner review. `services/executor` not touched |
| 12 | No plugin marketplaces | Complies. Any third-party piece (Tailscale, a PII model) is a pinned dependency, not a marketplace |
| 13 | No public ports; every endpoint authed; WebSocket Origin | **The point of the phase.** The laptop opens no listening port beyond loopback. With D1 option A (relay) the core is reachable from the internet *through* the relay, as staging is today: every route still needs a session, the auth routes are rate limited on the real client address, and the relay's own laptop endpoint authenticates the laptop by key. With D1 option B (tailnet) the core is reachable only from the owner's own devices. Any WebSocket keeps its Origin check |

## Threat model for the phone path (who can reach what)

| Actor | Option A: TLS-passthrough relay | Option B: private tailnet |
|---|---|---|
| Anyone on the internet | Can open a TLS connection to the core through the relay and reach the public auth routes (`login`, `register` with bootstrap token, `recover`), rate limited per real client address. Everything else is 401 | Can't reach the core at all (no address on the internet) |
| The relay operator / a compromised relay | Sees ciphertext, the server name, client addresses, timing and sizes. Can't read or change traffic: TLS ends on the laptop and the CAA `accounturi` pin stops it getting a certificate for the name. Can drop traffic (availability) | Tailscale's DERP relays see WireGuard ciphertext only. The coordination server could add a node to the tailnet; **Tailnet Lock** (owner turns it on) stops that |
| On-path network (café Wi-Fi) | TLS; nothing more than the relay sees | WireGuard; nothing more than DERP sees |
| A stolen, locked phone | Passkey needs the device unlock; the session is DPoP-bound to a non-extractable key (ADR 0016). Owner revokes the device from another device | Same, plus the owner removes the phone from the tailnet |
| A stolen, unlocked phone | Acts as the owner until revoked; step-up guards sensitive actions | Same |
| Someone who photographs a link code | Can start a link, but the owner must confirm on an existing device and compare the match string (#45) | Same, and they also need to be on the tailnet |
| Malware on the laptop under the owner's Windows account | Can read WSL files, the keys and the database. **Out of scope**: no control in this design stops it. Device Encryption protects only a powered-off laptop | Same |
| Another process on the laptop | Loopback binds; the core still needs a session for every route (rule 13), so a local process gets 401 | Same |
| DNS registrar / account takeover | Could point the name elsewhere, but can't get a certificate while the CAA pin holds unless they also change CAA: Certificate Transparency monitoring (owner step) catches a new certificate | The `ts.net` name is Tailscale's; trust in Tailscale's DNS and cert issuance |

## Decisions for the owner (Step A)
Each has options with trade-offs, a recommendation and a confidence. Nothing is built until these are answered. Answers are recorded below under "Owner decisions (date)".

### D0. Accept the Phase 4 rewrite
Shown side by side above. **Recommendation:** accept. **Confidence: high** (it follows ADR 0017, which the owner already accepted).

### D1. How the phone reaches the laptop
The web app is served by the core (ADR 0005), so whoever serves the JavaScript can read everything. App-level encryption inside a relay that terminates TLS doesn't help in a browser: the relay would serve the code. So the only honest "relay holds no data" design is **TLS ending on the laptop**.

| Option | Cost | Security | Effort | Locks in |
|---|---|---|---|---|
| **A. Self-run TLS-passthrough relay** on a small VPS with port 443 (Hetzner, Fly.io with a dedicated IPv4). Our own small relay (`services/relay`): the laptop keeps an outbound tunnel, the relay forwards raw TLS by server name. Owner domain, CAA pinned to the laptop's ACME account | ~$4-6/month VPS + ~$12/year domain | Good. Relay sees only ciphertext and metadata; the core is internet-reachable but fully authed (like staging today). New security-critical code to own (~2-3 days) | High | A domain and a VPS account; our relay code. Ready for Phase 10 federation (other people's assistants need a public address) and Phase 11 (users without Tailscale) |
| **B. Private tailnet** (Tailscale, no Funnel). Tailscale runs as a sidecar container next to the core; the phone runs the Tailscale app. Certificate for the `*.ts.net` name from Tailscale | $0 (personal plan) | Best for one owner: the core has no internet address at all. WireGuard end to end. Trust in Tailscale's coordination server, reduced by Tailnet Lock | Low (~half a day) | Tailscale account and its app on every device (on iPhone it takes the VPN slot). Phase 10 federation will still need a public path (then A) |
| C. Cloudflare Tunnel | $0 | **Fails ADR 0017**: TLS ends at Cloudflare's edge, which reads all traffic | Low | Cloudflare |
| D. Relay on Railway | Existing plan | Railway terminates TLS on 443 (reads traffic); its TCP proxy passes TLS through only on a Railway-assigned port (for example `:15140`), which some networks block and which has no TLS-ALPN or HTTP ACME challenge | Medium | Odd port in every URL and passkey origin |

**Recommendation: B for v1.0 (owner only), with A designed now in ADR 0030 and built in Phase 10 when federation needs a public address.** Confidence: **medium**. Pick **A now** if v1.0 must work for people who won't install Tailscale, or if you want no third-party dependency on the phone path. The Railway option is ruled out for passthrough on 443 (Railway support answers; not in its versioned docs, confidence medium).

### D2. How a new device pairs
| Option | Security | Effort | Notes |
|---|---|---|---|
| **A. #45 link code** (QR + short code, ≤10 min, single use, hashed, rate limited) **plus confirmation on an existing device with a match string** | Strongest: a stolen code alone isn't enough | Medium (~1 day; auth code, owner review) | Already specified and agreed in #45 |
| B. Link code only, no confirmation on the existing device | A photographed QR code links an attacker's device | Low | Not recommended |
| C. No new flow: the browser's cross-device passkey prompt (QR + Bluetooth) to sign in on the phone, then Add passkey | Good (Bluetooth proximity) | None | Confusing; already the case today and the reason #45 exists |

With D1 = B the device also joins the tailnet first (owner approves it in the Tailscale admin, device approval on). The laptop's own browser must use the same host name as the phone, not `localhost`, because passkeys are bound to the name (`rp_id`). Staging passkeys don't carry over (different name), which is expected.
**Recommendation: A.** Confidence: **high**.

### D3. The local redaction model: what, where, which
Scope first: it is a **second layer after the regex DLP** for what patterns miss (passwords, PINs and OTPs written in prose, account numbers in odd formats, ID numbers, street addresses). It must **not** remove names and dates: commitments and people cards need them.

| Option | Resources | Quality | Risk / effort |
|---|---|---|---|
| A. Presidio + a small spaCy model, CPU | ~0.5 GB RAM, ms per message | Mostly patterns plus context words; small gain over today's regex | Low effort, mature, MIT |
| **B. A small PII token-classification model (for example a GLiNER-PII or DeBERTa PII model) on CPU via ONNX Runtime**, in its own container | ~0.5-1 GB RAM, tens of ms per message (to measure) | Better at secrets in prose | Medium effort; weights pinned by hash; licence checked before use |
| C. A small local LLM (Ollama) on the RTX 4050 (6 GB) | 4-6 GB VRAM, slow cold start | Flexible, but non-deterministic | GPU passthrough in WSL2 Docker, large supply chain, hard to test. Not recommended |

In every option: its own container on an internal network with **no egress**, called by the gateway with a timeout, **fail closed** (the model call is refused, never sent unredacted), and a DLP eval set decides whether it ships (recall and false-redaction rate reported, names and dates kept as positive controls).
**Recommendation: B, CPU only.** Confidence: **medium-low**: the eval may show A is enough; if so I'll say so and ship A.

### D4. Postgres and backups on the laptop
| Choice | Options | Recommendation |
|---|---|---|
| Where Postgres lives | **A. Docker named volume inside WSL2 (ext4)**: fast, isolated from Windows apps. B. Bind mount on NTFS: slow, permission problems. C. Native Windows Postgres: a second install path; Smart App Control may block parts | A. Confidence high |
| Backups in Phase 4 | **A. Encrypted dump command + tested restore** now (encrypted to an owner public key with `age`; the private key stays offline in the owner's password manager); Phase 6 (Track D) adds the schedule, an off-site copy and monitoring. B. Nothing until Phase 6: real data would sit on one disk with no tested restore. C. Off-site object storage now (Backblaze B2 / Cloudflare R2, ~$0-1/month for this size): more work in this phase, overlaps Phase 6 | A. Confidence high |
| Audit checkpoints (ADR 0015) | The file moves to the laptop disk, beside the database. Each encrypted dump carries the checkpoint file, so a later rollback on the laptop is caught on restore. (With D1 = A, the relay could also keep signed chain heads: ids and hashes only. Phase 10 option) | As stated. Confidence medium |
| Disk encryption | Windows 11 Home "Device encryption" protects a powered-off laptop. It is an owner check, not code | Owner action 3 |

Lost encryption keys mean lost data (ADR 0009): the keyrings must be backed up separately from the dumps (D5).

### D5. Where keys and secrets live on the laptop
| Option | Security | Effect on restart |
|---|---|---|
| **A. Files in a directory inside WSL with owner-only permissions, mounted as Docker secrets**; copies in the owner's password manager | Anyone running as the owner's Windows user can read them (WSL files are reachable from Windows). Device Encryption covers a powered-off laptop | Starts unattended after a reboot |
| B. Windows Credential Manager (DPAPI), fed in by a small launcher at start | Encrypted to the Windows login; same exposure to malware running as the owner | Unattended; a launcher Smart App Control may block if unsigned |
| C. An encrypted secrets file unlocked by a passphrase the owner types at each start | Best against a stolen laptop, even powered on and locked | **Jarvis stays down after every reboot until the owner unlocks it** (no briefs, no reminders) |

**Recommendation: A**, plus Device Encryption on and the password-manager copy. Confidence: **medium**. Choose C if you'd rather lose availability than risk a stolen running laptop.

### D6. When the laptop is asleep, offline or off
| Option | Notes |
|---|---|
| **A. Say so, catch up, keep it awake when plugged in.** The app's shell is cached by the service worker (no data, no token) and shows "*{assistant name}* is offline, last seen 14:05". On wake the scheduler runs a missed midnight build or morning brief once, drops nudges that are too late, never runs anything twice. Pending approvals survive; reminders resume. No push while asleep. Owner sets "sleep: never when plugged in" | Small change to ADR 0006 decision 6 (the service worker caches the shell only). Nothing new holds data |
| B. A queue in the relay for captures made while offline | The relay would hold data (even encrypted, it needs app-level crypto in the browser, which the relay-serves-code problem in D1 undermines). Conflicts with ADR 0017 ("holds no keys or data") |
| C. A fallback core on Railway | Contradicts ADR 0017 (user data would live in the cloud) |

**Recommendation: A.** Confidence: **high**.

### D7. Cost
| Item | Option chosen | Cost |
|---|---|---|
| Phone path | D1 = B (tailnet) | $0 |
| | D1 = A (relay) | ~$4-6/month VPS + ~$12/year domain |
| Redaction model | Any | $0 (runs on the laptop) |
| Backups | D4 = A | $0 in Phase 4 (Phase 6 off-site: ~$0-1/month) |
| Model calls | Unchanged | Same Console credits and caps as today |
| Railway staging | Unchanged | Same as today |
| Electricity | Laptop on and awake when plugged in | Small |

**Recommendation:** with the recommended options, Phase 4 adds **$0/month**. Confidence: **high**.

### D8. Who builds the dump/restore (#148): Track C or Track D
ADR 0017 puts backups in Phase 6 (Track D), but real data reaches the laptop in this phase. **Recommendation:** Track C builds dump + restore (#148) in slice 1 against an interface agreed with Track D; Track D builds the schedule, off-site copy and monitoring on top. Confidence: **medium** (the coordinator may prefer Track D to own all of it).

## Out of scope for Phase 4
- A cloud fallback core or any user data on Railway (ADR 0017).
- Offline use of data on the phone (no data cached on the phone).
- Backup schedule, off-site copies and backup monitoring (Phase 6).
- Native apps and their key storage (Phase 9; ADR 0016 decision 8).
- Federation, and a public relay if D1 = B (Phase 10).
- GPU models; Wake-on-LAN.
- Anything Railway staging does today: it keeps running unchanged.

## Definition of done
Every issue: the ten items of `BUILD_PROMPT.md` section 2a, reported pass / fail / n/a in its slice PR. In addition:

| # | Item | Slice |
|---|---|---|
| 1 | The laptop profile starts at sign-in; `ss`/`netstat` in WSL and Windows show no listener beyond loopback (evidence pasted); the smoke test passes against it | 1 |
| 2 | Startup refuses a missing keyring, a world-readable secret file, a stronger DB role and a non-loopback bind, each with a test and a positive control | 1 |
| 3 | A simulated 10-hour sleep: the missed brief runs once, late nudges are dropped, nothing runs twice; the offline screen shows with the network cut, and holds no data or token (checked in the real web build under `/app`) | 1 |
| 4 | Dump is encrypted (no plaintext on disk at any point); restore on a fresh database verifies the audit chain with the audit key and the checkpoint file | 1 |
| 5 | Phone reaches the laptop over the D1 path from a mobile network (owner check on the iPhone); the path can't decrypt (relay: a test with the relay's whole state finds no key; tailnet: Tailnet Lock on) | 2 |
| 6 | Rate limits see the real client address through the path; a forged address header is ignored (eval with a control) | 2 |
| 7 | #45 parts 1 and 2 per its acceptance criteria, including confirmation on the existing device, the match string, expiry, reuse, wrong owner, rate limits, device-name-as-injection evals, each with a control; owner check: pair the iPhone | 2 |
| 8 | Redaction model: no egress (test), fail closed on timeout or crash (test), eval set results with recall and false-redaction rate, names and dates kept | 3 |
| 9 | CI green, full tests and security evals pass with counts, a fresh-context review per slice, no attribution lines | 1, 2, 3 |

## Owner actions
1. Answer D0-D8 (the coordinator forwards them).
2. If D1 = B: create a Tailscale account, turn on device approval and Tailnet Lock. If D1 = A: buy a domain and a small VPS (exact steps in `OWNER_ACTIONS.md`, via the coordinator).
3. Check Windows Device Encryption is on (Settings > Privacy & security > Device encryption).
4. Power settings: never sleep when plugged in (already on the ROADMAP setup list).
5. Store the keyrings and the backup private key in the password manager when slice 1 asks (variable names only; never sent to a session).
6. After slice 2: pair the iPhone and use it from a mobile network. **iPhone pairing done** (owner confirmed 2026-12-08). **Pending at the gate:** use the iPhone over mobile data (Wi-Fi off), and check Tailnet Lock is on in the Tailscale admin console.

## Owner decisions (2026-12-05)
The owner answered "All recommendations" for D0-D8 (relayed by the coordinator session):
- **D0:** the Phase 4 rewrite is accepted (laptop host, phone path, pairing, local redaction model).
- **D1:** private Tailscale tailnet for v1.0, with device approval and Tailnet Lock on. The TLS-passthrough relay (ADR 0030 Design A) is built in Phase 10, when federation needs a public address.
- **D2:** #45 link code (QR + short code, ≤10 min, single use, hashed, rate limited), confirmed on an already signed-in device, with a match string on both screens.
- **D3:** a small PII token-classification model on the CPU, in its own container with no egress, fail closed. It ships only if the DLP eval shows a gain over the regex filter; otherwise the slice 3 PR says so and ships nothing (or Presidio, if that shows the gain).
- **D4:** Postgres in a Docker named volume inside WSL2; an encrypted dump (`age`, private key offline in the owner's password manager) and a tested restore in slice 1; each dump carries the audit checkpoint file.
- **D5:** secrets as owner-only files inside WSL, mounted as Docker secrets; Windows Device Encryption on; a copy of every key in the password manager.
- **D6:** the cached app shell shows an offline screen with the last-seen time and holds no data; the scheduler catches up on wake; the laptop doesn't sleep on power.
- **D7:** $0/month added.
- **D8:** Track C builds dump and restore (#148, slice 1); Track D builds the schedule, off-site copy and monitoring in Phase 6.
