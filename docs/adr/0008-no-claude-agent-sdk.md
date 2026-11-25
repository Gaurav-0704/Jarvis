# ADR 0008: Drop the Claude Agent SDK from the stack

Status: **accepted** by the owner on 2026-11-23 (Phase 2). Proposed the same day. It takes effect when the Phase 2 PR merges.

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

## Decision
1. **Remove the Claude Agent SDK from the tech stack.** All agents, including those in the laptop worker and the Engineering department, use our own orchestrator and call models only through the gateway. The boundary test enforces this.
2. **The laptop worker (Phase 4) calls models with the API key, through the gateway**: DLP, the spend guard and the cost ledger all apply, the same as in the cloud core. It doesn't use the owner's Claude Max login. Its budget is set when Phase 4 starts.
3. **The Engineering department (Phase 7) never runs code changes itself** (owner decision, 2026-11-23).
   - It gets no repository write access, no shell and no code execution.
   - For each fix or feature it produces two things: a GitHub issue (an outbound action, so it needs approval) and a ready-to-run **Claude Code prompt**.
   - The prompt is written to follow CLAUDE.md and the build workflow: issue, branch, tests, PR, no merge.
   - The owner reviews the prompt and runs it in Claude Code on **their own Max login**. The change then goes through the usual PR review and merge.
   - Jarvis's own model calls for this work (drafting the issue and the prompt) go through the gateway on the API key.
   - This replaces master brief section 8's "proposes PRs ... deploy ... auto-rollback" and ADR 0001 decision 10 as far as who runs the change.
4. If a later phase ever needs Jarvis to run a coding agent with file and shell tools, write a new ADR first. It must show how the guarantees above hold, for example through the proxy design and its threat model.

## Consequences
- More orchestration code is ours (context management, structured outputs). The Engineering department needs no file or shell tools, because the owner runs code changes in Claude Code.
- The master brief is updated (sections 6, 8 and 10): laptop calls go through the gateway; the Engineering department writes issues and prompts, and the owner runs them.
- Claude Max is used only by the owner, in Claude Code, outside Jarvis. Jarvis never holds or uses the owner's Max credentials.
- Phase 7 work goes onto the API budget: drafting issues and prompts costs model calls. It must not run code.
- The boundary test (ADR 0007) keeps `claude_agent_sdk` out of the repo. Changing that needs a new ADR.
