"""Policy gate wiring: builds the gate context from stored state.

Every agent or executor action asks :func:`check` before doing anything. The
kill switch is read from the owner's settings row on every call, never
cached, so turning it on takes effect for the very next decision. A missing
settings row counts as kill switch **on** (fail closed).
"""

from __future__ import annotations

import uuid
from functools import lru_cache

from sqlalchemy import select
from sqlalchemy.orm import Session

from jarvis_core.db.models import UserSettings
from jarvis_guardian.policy import Context, Policy, Verdict, decide, default_policy


@lru_cache(maxsize=1)
def loaded_policy() -> Policy | None:
    """The active policy, or None if it fails validation (gate then denies)."""
    try:
        return default_policy()
    except (ValueError, OSError):  # PolicyError is a ValueError
        return None


def kill_switch_on(db: Session, owner_id: uuid.UUID) -> bool:
    """Current kill-switch state. No settings row means on (fail closed)."""
    value = db.scalar(
        select(UserSettings.kill_switch).where(UserSettings.owner_id == owner_id)
    )
    return True if value is None else bool(value)


def check(
    db: Session,
    *,
    owner_id: uuid.UUID,
    actor: str,
    action: str,
    target: str,
    untrusted_input: bool = False,
    policy: Policy | None = None,
) -> Verdict:
    """Ask the policy gate about one action for ``owner_id``."""
    context = Context(
        owner_id=str(owner_id),
        kill_switch=kill_switch_on(db, owner_id),
        untrusted_input=untrusted_input,
    )
    return decide(policy or loaded_policy(), actor, action, target, context)
