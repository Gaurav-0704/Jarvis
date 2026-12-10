"""The executor (ADR 0022): the only code that runs actions that leave the
system, and only after verifying the owner's signed approval. **Protected
path** (CLAUDE.md rule 11). Only ``jarvis_core.execute_job`` imports it
(repo test)."""

from jarvis_executor.alarm import execute_alarm, sweep_calls
from jarvis_executor.freebusy import execute_freebusy, sweep_answers
from jarvis_executor.lists import sweep_applies
from jarvis_executor.meetings import execute_hold, sweep_holds
from jarvis_executor.run import execute, sweep_interrupted

__all__ = [
    "execute",
    "execute_alarm",
    "execute_freebusy",
    "execute_hold",
    "sweep_answers",
    "sweep_applies",
    "sweep_calls",
    "sweep_holds",
    "sweep_interrupted",
]
