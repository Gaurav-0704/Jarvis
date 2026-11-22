# services/executor

**Protected path.** The only component that runs actions that leave the system.
It verifies a signed user approval before every action (CLAUDE.md rule 1) and writes the audit log entry itself (rule 5).

Agents never call this directly; they create proposals.
