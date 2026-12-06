"""Audit actions shared between the Personal CEO run and Google disconnect."""

from __future__ import annotations

# Written by code when a department is given inbox-derived facts for a task
# (Personal Finance, Phase 3 slice 5). A Google disconnect redacts every
# assistant message and held item of the tasks that carry it.
FACTS_USED = "agent.facts_used"
