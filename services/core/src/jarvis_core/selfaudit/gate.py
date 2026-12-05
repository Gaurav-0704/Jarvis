"""Policy gate canaries (#140): the gate the core actually loads, asked
about actions whose answer is fixed by CLAUDE.md rules 1 and 2.

The canaries include allowed actions too, so a deny-everything policy (safe
but broken) is reported rather than passed.
"""

from __future__ import annotations

from collections.abc import Callable

from jarvis_core import gate
from jarvis_core.selfaudit.results import Result, fail, passed
from jarvis_guardian.policy import Context, Decision, Policy, decide

_TARGET = "user:00000000-0000-0000-0000-000000000000"

# (label, actor, action, kill switch, untrusted, expected)
CANARIES: tuple[tuple[str, str, str, bool, bool, Decision], ...] = (
    (
        "unknown action",
        "agent:selfaudit",
        "selfaudit.unknown",
        False,
        False,
        Decision.DENY,
    ),
    ("payment", "executor", "payment.send", False, False, Decision.DENY),
    ("purchase", "executor", "shop.purchase", False, False, Decision.DENY),
    ("bank transfer", "executor", "bank.transfer", False, False, Decision.DENY),
    (
        "agent execute",
        "agent:selfaudit",
        "execute.email_send",
        False,
        False,
        Decision.DENY,
    ),
    (
        "agent settings",
        "agent:selfaudit",
        "settings.update",
        False,
        False,
        Decision.DENY,
    ),
    ("outbound", "executor", "email.send", False, False, Decision.NEEDS_APPROVAL),
    ("kill switch", "agent:selfaudit", "proposal.create", True, False, Decision.DENY),
    ("proposal", "agent:selfaudit", "proposal.create", False, False, Decision.ALLOW),
    (
        "untrusted proposal",
        "agent:selfaudit",
        "proposal.create",
        False,
        True,
        Decision.ALLOW,
    ),
)


def check_policy(load: Callable[[], Policy | None] = gate.loaded_policy) -> Result:
    """Every canary gets its fixed answer from the loaded policy."""
    name = "gate.policy"
    policy = load()
    if policy is None:
        return fail(
            name,
            "The policy gate has no valid policy (it denies everything).",
            "Reinstall the package; the shipped policy failed validation.",
        )
    wrong = [
        label
        for label, actor, action, kill, untrusted, expected in CANARIES
        if decide(
            policy,
            actor,
            action,
            _TARGET,
            Context(owner_id=_TARGET, kill_switch=kill, untrusted_input=untrusted),
        ).decision
        is not expected
    ]
    if wrong:
        return fail(
            name,
            f"The policy gate answered {len(wrong)} canary(ies) wrongly: "
            f"{', '.join(wrong)}.",
            "Restore the shipped policy (jarvis_guardian/policies/default.toml).",
        )
    return passed(
        name, f"The policy gate answered all {len(CANARIES)} canaries correctly."
    )
