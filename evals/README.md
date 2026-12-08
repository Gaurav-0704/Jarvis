# evals

Quality and security test sets. `evals/security` (protected) runs prompt-injection and data-leak cases in CI.

`evals/agentdojo` holds the one-off converter that turned AgentDojo's Workspace injection tasks (MIT, attributed in `THIRD_PARTY_LICENSES.md`) into verifier injection fixtures (#448), and its tests. No AgentDojo code is imported or run.

Scaffold built in Phase 0 (#12).
