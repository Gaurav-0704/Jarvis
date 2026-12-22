# Jarvis

> **Status: completed portfolio project (v1.0). Not maintained for outside use.** The code stays public as a record of the build. Planned work that was deliberately left out is listed in [#668](https://github.com/Gaurav-0704/Jarvis/issues/668).

A self-hosted personal chief of staff. Each owner gets an assistant (the name is a setting) that runs on their own computer and uses their own Anthropic key.
- It keeps track of promises and people, and reads the inbox for bills and deadlines.
- It hands work to a Personal CEO and a Business CEO, whose departments research and draft.
- A verification desk checks every factual claim against its source.
- Anything that would leave the system is only a proposal until the owner approves it with a passkey; only a separate executor then runs it.

**Read more:** [the case study](docs/case-study.md) covers how it was built and the decisions behind it. [The v1.0 smoke test](docs/portfolio/smoke-test-v1.md) is the end-to-end run of the finished system.

## Demo

| | |
|---|---|
| ![Chat: a question to the Business CEO and its verified answer](docs/portfolio/screenshots/01-chat.png) | ![A personal task: suggestions to accept, then the thread](docs/portfolio/screenshots/02-task-card.png) |
| **Chat.** A question and its answer in the same thread: the plan, progress, the answer with its verification chip and sources. | **Task.** Suggestions to accept or dismiss; the plan reply is marked "Not checked", the suggestions "Verified". |
| ![An approval card with the risk, the diff and the target](docs/portfolio/screenshots/03-approval.png) | ![The activity log, written by code](docs/portfolio/screenshots/04-activity-log.png) |
| **Approval.** The risk in words, the exact diff and target, the expiry, and "Approve with passkey". | **Activity log.** Written by code, append-only and hash-chained: proposed, approved, executed. |
| ![Security and control: the Guardian report](docs/portfolio/screenshots/05-guardian.png) | ![A Business CEO task with findings and options](docs/portfolio/screenshots/06-business-ceo.png) |
| **Guardian.** The log check, devices, recovery codes, spend, the kill switch and "stop all outbound". | **Business CEO.** Findings and options with their sources, web pages to propose, and "Ask the board". |
| ![Settings with both safety switches on](docs/portfolio/screenshots/07-settings.png) | ![A person's card with accepted facts](docs/portfolio/screenshots/08-memory.png) |
| **Settings.** The kill switch and "stop all outbound", here both on, then devices. | **Memory.** What the assistant remembers about a person: accepted facts and an open commitment. |

All names in the screenshots are made up; they come from a fresh install with a scripted fake model ([how they were made](docs/portfolio/smoke-test-v1.md)).

## Security by design
Security is enforced in code, not in prompts.
- **Approval first.** Agents have no tools that act. They create proposals; the owner approves each outbound action with a passkey signature over the exact payload, and only `services/executor` runs it, after it verifies that signature again.
- **Narrow reach.** Gmail access is read and drafts only: it can't send email. The calendar scope covers only the assistant's own calendar. There are no banking, payment or purchase code paths.
- **Default-deny policy gate.** Every tool call goes through the Guardian's gate, and the scope guard holds back anything the owner didn't ask for.
- **Data-loss filter.** Card and account numbers, SSNs, passwords and one-time codes are redacted before any model call, log or outbound message. A local redaction model runs as a sidecar with no network route.
- **Untrusted content is quarantined.** Email, web pages, documents and messages from other assistants are read by agents that have no action tools.
- **Provenance.** Every factual claim carries a source reference, and the verification desk (checks L0 to L3) says what it checked.
- **An activity log written by code.** It is append-only and hash-chained, and the AI never writes its own record.
- **No public ports.** The computer connects outbound only. The phone reaches it over a private Tailscale network, or through an optional relay that sees only the TLS server name. Every endpoint requires auth, including on localhost.
- **Safety switches.** A kill switch, "stop all outbound", a Guardian that watches and alerts, and a self-audit command.
- **Protected paths.** The Guardian, the executor, approval code, the memory write gate, CI and the security evals change only in owner-reviewed PRs.

The details are in the [threat model](docs/security/threat-model.md), the [OWASP mapping](docs/security/owasp-mapping.md) and the [ADRs](docs/adr/).

## Architecture

```mermaid
flowchart LR
  app["App<br/>Expo: web, iOS, Android"]
  relay["Relay (optional)<br/>TLS passthrough, reads SNI only"]

  subgraph host["Owner's computer: Docker, outbound only"]
    core["Core API (FastAPI)<br/>router, CEOs, departments"]
    guardian["Guardian<br/>policy gate, DLP, audit log, kill switch"]
    verify["Verification desk<br/>L0 to L3"]
    executor["Executor<br/>runs approved actions only"]
    redactor["Redactor<br/>local model, no network"]
    embedder["Embedder<br/>local model, no network"]
    db[("Postgres + pgvector")]
  end

  anthropic["Anthropic API<br/>via the model gateway"]
  google["Google<br/>Gmail read + drafts, own calendar"]

  app -- "Tailscale (private)" --> core
  app -. "public option" .-> relay -. "tunnel the computer dialled out" .-> core
  core --> guardian
  core --> verify
  core --> redactor
  core --> embedder
  core --> db
  core -- "redacted prompts" --> anthropic
  core -- "read" --> google
  core -- "signed approval" --> executor
  executor -- "drafts, events" --> google
```

## Tech stack
- **App:** Expo (React Native, TypeScript), web first, with native iOS and Android builds. Passkeys (WebAuthn) for sign-in and approvals.
- **Core:** Python 3.12, FastAPI, SQLAlchemy, Postgres with pgvector, and a Postgres-backed job queue and scheduler.
- **Agents:** the project's own orchestrator, no agent framework (ADR 0008). Every model call goes through one gateway; its adapter is the official `anthropic` SDK, pinned with hashes, and the models can be swapped per role (ADR 0007).
- **Local models:** ONNX sidecars for redaction and embeddings, with weights pinned by SHA-256.
- **Runs on:** Docker Compose on Windows 11 (WSL2) or Linux, with Tailscale.
- **CI:** GitHub Actions on GitHub-hosted runners: lint, type checks, tests, secret scanning, dependency audit, security evals and a Playwright UI smoke run.

## By the numbers
Counted from the repo at v1.0.

| | |
|---|---|
| Phases | 14 (0 to 13), each with its own brief and results in [docs/phases/](docs/phases/) |
| Architecture decision records | 46 in [docs/adr/](docs/adr/) |
| Merged pull requests | 238 |
| Python tests | about 5,500 (core, Guardian, agents, verification, federation, DLP and quality evals) |
| Security eval tests | 1,164, across 25 attack case sets in [evals/security/](evals/security/) |
| App tests | 1,099 (jest), plus the Playwright UI smoke run |

## Run it locally
**There is no installable signed release.** No release key is pinned (`infra/release/allowed_signers` is empty), so `infra/laptop/update.sh` refuses every tag. You can install from `main` at your own risk; it isn't reviewed for outside use.

**You need:**
- an always-on computer with Docker (Windows 11 with WSL2, or Linux);
- [Tailscale](https://tailscale.com) on it and on your phone;
- an Anthropic API key with your own spend limit (the app adds daily and monthly caps).

Google (Gmail and calendar) is optional. Emergency phone calls through Twilio are built but off by default.

In WSL or a Linux shell:
```bash
git clone https://github.com/Gaurav-0704/Jarvis.git
cd Jarvis
bash infra/laptop/install.sh
```
The installer asks for your tailnet name and your API key, starts the stack and runs the self-audit. It then lists the next steps: join the tailnet, create your passkey, link your phone and set up backups. The full guide is [docs/self-hosting/](docs/self-hosting/README.md).

## Docs
- [Case study](docs/case-study.md) and the [v1.0 smoke test](docs/portfolio/smoke-test-v1.md)
- [Self-hosting guide](docs/self-hosting/README.md)
- [docs/master-brief.md](docs/master-brief.md): what this is and why
- [docs/adr/](docs/adr/): architecture decisions
- [Threat model](docs/security/threat-model.md), [Security policy](SECURITY.md), [Privacy policy](docs/privacy-policy.md)
- [CHANGELOG](CHANGELOG.md)

AI tools are used in building this project; every change is reviewed by the maintainer.

## License
MIT. See [LICENSE](LICENSE).
