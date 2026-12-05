# Jarvis: project overview (read first)

**What:** Jarvis is Gaurav's open-source, self-hosted personal chief of staff. Jarvis routes work to a Personal CEO (life admin, personal finance from email, career, health, learning), a Business CEO (strategy/research, product, marketing/content, sales, finance/admin), and a Guardian (security). Every result passes a verification desk. Agents only propose; nothing leaves the system without Gaurav's approval. Never touches banks or payments. Gmail is read + drafts only. Built with AI (Claude), reviewed and merged by Gaurav. Portfolio project, MIT licensed, private repo for now.

**Where things live**
- Code: GitHub `Gaurav-0704/Jarvis` (private), local clone `D:\Projects\Jarvis` (Windows laptop).
- Hosting: Railway project (always-on cloud core) + laptop worker.
- Build: local Claude Code session runs `docs/BUILD_PROMPT.md`; progress in `docs/BUILD_STATE.md`.
- Rules: `CLAUDE.md` (13 non-negotiable rules). Plan: `docs/master-brief.md`. Decisions: `docs/adr/`.

**Phases (0-11):** Foundation, App Shell, Personal CEO, Google Integration, Laptop Worker, Business CEO, Guardian Monitor, Self-Upgrade, Emergency Calls, Native Apps, Federation, Public Release.

**How chats in this project should work**
- This project is the discussion and review hub. Claude Code does the building.
- Before answering, check `docs/BUILD_STATE.md` (on the laptop or GitHub) for the current phase.
- Review PRs against CLAUDE.md rules and the phase brief.
- Gaurav's style: direct, structured, honest critique, confidence labels, no filler.
