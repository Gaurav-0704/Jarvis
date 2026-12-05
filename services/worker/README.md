# services/worker

Not a separate process any more. ADR 0017 moved the whole core onto the owner's laptop, so the work the brief gave the "laptop worker" now runs in the core itself:
- heavy research;
- model calls through the gateway on the API key.

The stack is `infra/laptop/` (Phase 4 slice 1).

The phone path is a private Tailscale tailnet (ADR 0030, Phase 4 slice 2): a sidecar container next to the core. Like everything on the laptop it connects outbound only and never opens a public port (CLAUDE.md rule 13). The public relay connector this folder was meant for (ADR 0030 Design A) is built in Phase 10.
