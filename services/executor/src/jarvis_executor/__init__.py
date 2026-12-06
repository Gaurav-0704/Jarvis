"""The executor (ADR 0022): the only code that runs actions that leave the
system, and only after verifying the owner's signed approval. **Protected
path** (CLAUDE.md rule 11). Only ``jarvis_core.execute_job`` imports it
(repo test)."""

from jarvis_executor.run import execute, sweep_interrupted

__all__ = ["execute", "sweep_interrupted"]
