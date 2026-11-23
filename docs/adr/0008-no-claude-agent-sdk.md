# ADR 0008: Drop the Claude Agent SDK from the stack

Status: **proposed** (2026-11-23, Phase 2). It needs the owner's decision, made by reviewing the CLAUDE.md change in the Phase 2 PR.

## Context
CLAUDE.md lists "Agents: Claude Agent SDK (Python) + own orchestrator". The master brief (section 6) plans "laptop via Claude Max (Agent SDK sign-in)" for the laptop worker (Phase 4) and the Engineering department (Phase 7).

The owner asked whether any planned code uses the Agent SDK, and if so, how we guarantee two things:
1. Every model call goes through the gateway (DLP, budget, cost log).
2. Nothing reads a plain `ANTHROPIC_API_KEY`.

**Current code:** nothing uses the Agent SDK. Phase 2 calls models only through the gateway (ADR 0007), and the boundary test fails CI if `claude_agent_sdk` is imported or declared anywhere.

**Planned code:** Phases 4 and 7, as the tech stack and master brief describe them.

## Can the guarantees hold with the Agent SDK?
No, not with reasonable effort.

- **Its own process makes the calls.** The Agent SDK runs the Claude Code runtime as a separate process. That process makes its own model requests, with its own HTTP client and its own agent loop. Our gateway never sees those requests.
- **DLP can't run on what's sent.** Inside the loop, tool results such as file contents, command output and fetched pages go into the next model request directly. Hooks can inspect tool calls, but they can't rewrite the request payload that goes to the API. So rule 9 (redact before any LLM call) can't be enforced in code.
- **The budget can't be enforced up front.** It reports cost after a run. There's no point before each request where our spend guard can reserve the worst-case cost and refuse. So the cap becomes a best-effort check after the fact, and our ledger isn't the source of truth.
- **It authenticates from the environment.** It reads `ANTHROPIC_API_KEY` (or a subscription login) itself. That contradicts the rule that the key comes only from `JARVIS_ANTHROPIC_API_KEY` and that no `ANTHROPIC_*` variable exists in our processes (ADR 0007, decision 5).
- **The only workaround is a second gateway.** We'd point the runtime at a local proxy (`ANTHROPIC_BASE_URL` plus a dummy key) that re-implements the Messages API with streaming, applies DLP and the budget to every request, and forwards it. That needs `ANTHROPIC_*` variables in the environment, and it's a second, larger gateway to secure and keep compatible with API changes.

Separately, the brief's "Agent SDK sign-in with Claude Max" relies on a consumer subscription login inside our own product. ADR 0001 (decision 9) already notes that consumer logins can't be used inside third-party apps.

## Decision (proposed)
1. **Remove the Claude Agent SDK from the tech stack.** All agents, including those in the laptop worker and the Engineering department, use our own orchestrator and call models only through the gateway. The boundary test enforces this.
2. **Phase 4 and Phase 7 run on the API key under the same spend guard**, not on the owner's Claude Max login. This changes the cost picture for those phases. The owner decides the budget when those phases start.
3. If a later phase needs a coding agent with file and shell tools, write a new ADR first. It must show how the guarantees above hold, for example through the proxy design and its threat model.

## Consequences
- More orchestration code is ours: the tool loop, file and shell tools for the Engineering department, and context management. Those tools must also respect the approval-first rules, which we'd need anyway.
- The master brief's "laptop via Claude Max (Agent SDK sign-in)" line needs the owner's decision. It isn't edited by this ADR.
- If the owner rejects this ADR, the CLAUDE.md change is reverted in the PR. The boundary test then needs an explicit, reviewed exception before any Agent SDK code lands.
