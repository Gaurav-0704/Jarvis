"""Verification desk (#56): every agent result is checked before the owner
sees it, more deeply the more is at stake.

========  ====================================================  ==========
Level     What                                                  Cost
========  ====================================================  ==========
L0        Code: every claim has a source the owner owns, dates  none
          are plausible, kinds are allowed for the task
L1        Code self-check: each claim is grounded in the text   none
          it cites (people, wants and promises share words
          with their source)
L2        Independent verifier model: a fresh context with      one call
          only the claims and their cited sources, as data;
          no tools, no thread, no producer reasoning
L3        CEO review (``jarvis_agents.personal_ceo``)           one call
========  ====================================================  ==========

Depth comes from :func:`depth`, decided by code, never by an agent. Only
problem codes are recorded; free text (verifier notes) is passed on as
revision notes and never stored.
"""

from jarvis_verify.desk import (
    Check,
    Claim,
    Confidence,
    Level,
    Report,
    Stakes,
    depth,
    l0,
    l1,
    report,
)
from jarvis_verify.verifier import VERIFIER_SCHEMA, verify

__all__ = [
    "VERIFIER_SCHEMA",
    "Check",
    "Claim",
    "Confidence",
    "Level",
    "Report",
    "Stakes",
    "depth",
    "l0",
    "l1",
    "report",
    "verify",
]
