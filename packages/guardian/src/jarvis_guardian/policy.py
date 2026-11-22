"""Default-deny policy gate.

``decide(policy, actor, action, target, context) -> Verdict`` with decision
``allow`` / ``deny`` / ``needs_approval``. Evaluation order (first hit wins):

1. **Kill switch on** -> deny everything.
2. **No valid policy** -> deny (fail closed). **Malformed names** (action not
   lowercase-ASCII dotted, actor not ``kind[:id]``) -> deny, which blocks
   homoglyph and case tricks.
3. **Forbidden domains** (payments, purchases, banking, trading; CLAUDE.md
   rule 2) -> deny. A policy file can't override this.
4. **Untrusted input** in context (email, web, documents, other assistants;
   rule 7) -> deny any action not explicitly marked ``untrusted_ok``.
5. **Rules**: every rule that matches (actor, action, target globs) is
   collected; the strictest effect wins (deny > needs_approval > allow), so a
   broad allow can never override a narrower deny.
6. **Outbound floor** (rule 1): actions that leave the system are at least
   ``needs_approval``; an ``allow`` rule is raised to ``needs_approval``.
7. **No matching rule** -> deny.

Policy files are TOML, validated strictly: unknown keys, bad effects, empty
patterns or duplicate ids make the whole file invalid (fail closed).
"""

from __future__ import annotations

import fnmatch
import re
import tomllib
from dataclasses import dataclass, field
from enum import StrEnum
from importlib import resources
from typing import Any

POLICY_VERSION = 1
MAX_PATTERN = 200
_ID = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
_ACTION = re.compile(r"[a-z0-9][a-z0-9_-]*(?:\.[a-z0-9][a-z0-9_-]*)*", re.ASCII)
_ACTOR = re.compile(r"[a-z][a-z0-9_-]*(?::[A-Za-z0-9_.@-]+)?", re.ASCII)
_RULE_KEYS = {"id", "actor", "action", "target", "effect", "reason", "untrusted_ok"}
_REQUIRED_RULE_KEYS = {"id", "actor", "action", "effect", "reason"}

# Never permitted, whatever the policy says (CLAUDE.md rule 2).
FORBIDDEN_ACTIONS = (
    "payment.*",
    "purchase.*",
    "bank.*",
    "banking.*",
    "trade.*",
    "transfer.*",
    "checkout.*",
    "crypto.*",
)

# Actions that leave the system: always need explicit approval (rule 1).
OUTBOUND_ACTIONS = (
    "email.send*",
    "email.draft.send*",
    "message.*",
    "post.*",
    "publish.*",
    "share.*",
    "booking.*",
    "calendar.invite*",
    "calendar.event.create*",
    "*.delete*",
    "*.share*",
    "*.send*",
    "federation.message.*",
    "terms.accept*",
)


class Decision(StrEnum):
    """Gate outcomes, ordered by strictness."""

    ALLOW = "allow"
    NEEDS_APPROVAL = "needs_approval"
    DENY = "deny"


_STRICTNESS = {Decision.ALLOW: 0, Decision.NEEDS_APPROVAL: 1, Decision.DENY: 2}


class PolicyError(ValueError):
    """The policy file is invalid. Callers must treat this as deny-all."""


@dataclass(frozen=True)
class Rule:
    """One policy rule. Patterns are shell-style globs (``*``, ``?``)."""

    id: str
    actor: str
    action: str
    effect: Decision
    reason: str
    target: str = "*"
    untrusted_ok: bool = False

    def matches(self, actor: str, action: str, target: str) -> bool:
        """Return whether this rule applies to the request."""
        return (
            fnmatch.fnmatchcase(actor, self.actor)
            and fnmatch.fnmatchcase(action, self.action)
            and fnmatch.fnmatchcase(target, self.target)
        )


@dataclass(frozen=True)
class Policy:
    """A validated policy."""

    version: int
    rules: tuple[Rule, ...]


@dataclass(frozen=True)
class Context:
    """Facts about the request that the gate must consider."""

    owner_id: str
    kill_switch: bool = False
    # True when the requesting agent has read untrusted content in this task.
    untrusted_input: bool = False
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Verdict:
    """The gate's answer, with the rule that produced it."""

    decision: Decision
    reason: str
    rule_id: str | None = None


def load_policy(text: str) -> Policy:
    """Parse and validate a TOML policy. Raises :class:`PolicyError`."""
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise PolicyError(f"invalid TOML: {exc}") from exc
    if set(data) - {"version", "rules"}:
        raise PolicyError(
            f"unknown top-level keys: {sorted(set(data) - {'version', 'rules'})}"
        )
    if data.get("version") != POLICY_VERSION:
        raise PolicyError(f"version must be {POLICY_VERSION}")
    raw_rules = data.get("rules")
    if not isinstance(raw_rules, list) or not raw_rules:
        raise PolicyError("policy needs at least one [[rules]] entry")
    rules: list[Rule] = []
    seen: set[str] = set()
    for index, raw in enumerate(raw_rules):
        rule = _parse_rule(index, raw)
        if rule.id in seen:
            raise PolicyError(f"duplicate rule id {rule.id!r}")
        seen.add(rule.id)
        rules.append(rule)
    return Policy(version=POLICY_VERSION, rules=tuple(rules))


def _parse_rule(index: int, raw: Any) -> Rule:
    where = f"rules[{index}]"
    if not isinstance(raw, dict):
        raise PolicyError(f"{where} must be a table")
    unknown = set(raw) - _RULE_KEYS
    if unknown:
        raise PolicyError(f"{where}: unknown keys {sorted(unknown)}")
    missing = _REQUIRED_RULE_KEYS - set(raw)
    if missing:
        raise PolicyError(f"{where}: missing keys {sorted(missing)}")
    for key in ("id", "actor", "action", "target", "reason"):
        if key in raw and (not isinstance(raw[key], str) or not raw[key].strip()):
            raise PolicyError(f"{where}.{key} must be a non-empty string")
    for key in ("actor", "action", "target"):
        if key in raw and len(raw[key]) > MAX_PATTERN:
            raise PolicyError(f"{where}.{key} is too long")
    if not _ID.match(raw["id"]):
        raise PolicyError(f"{where}.id must match {_ID.pattern}")
    try:
        effect = Decision(raw["effect"])
    except ValueError as exc:
        raise PolicyError(
            f"{where}.effect must be one of {[d.value for d in Decision]}"
        ) from exc
    untrusted_ok = raw.get("untrusted_ok", False)
    if not isinstance(untrusted_ok, bool):
        raise PolicyError(f"{where}.untrusted_ok must be a boolean")
    return Rule(
        id=raw["id"],
        actor=raw["actor"],
        action=raw["action"],
        target=raw.get("target", "*"),
        effect=effect,
        reason=raw["reason"],
        untrusted_ok=untrusted_ok,
    )


def default_policy() -> Policy:
    """Load the policy shipped with this package."""
    text = (
        resources.files("jarvis_guardian.policies")
        .joinpath("default.toml")
        .read_text(encoding="utf-8")
    )
    return load_policy(text)


def _matches_any(action: str, patterns: tuple[str, ...]) -> bool:
    return any(fnmatch.fnmatchcase(action, p) for p in patterns)


def is_forbidden(action: str) -> bool:
    """Return whether ``action`` is in a domain that is never permitted."""
    return _matches_any(action.lower(), FORBIDDEN_ACTIONS)


def is_outbound(action: str) -> bool:
    """Return whether ``action`` leaves the system (needs approval at minimum)."""
    return _matches_any(action.lower(), OUTBOUND_ACTIONS)


def decide(
    policy: Policy | None,
    actor: str,
    action: str,
    target: str,
    context: Context,
) -> Verdict:
    """Decide a request. Default deny; see the module docstring for order."""
    if context.kill_switch:
        return Verdict(Decision.DENY, "kill switch is on")
    if policy is None:
        return Verdict(Decision.DENY, "no valid policy loaded")
    if not actor or not action or not target:
        return Verdict(Decision.DENY, "actor, action and target are required")
    # Canonical names only: lowercase ASCII. Blocks homoglyph and case tricks
    # (e.g. Cyrillic U+0430 in place of "a" in "payment") from slipping past
    # the forbidden list.
    if not _ACTION.fullmatch(action):
        return Verdict(Decision.DENY, "malformed action name")
    if not _ACTOR.fullmatch(actor):
        return Verdict(Decision.DENY, "malformed actor")
    if is_forbidden(action):
        return Verdict(Decision.DENY, "action is in a forbidden domain")

    matched = [r for r in policy.rules if r.matches(actor, action, target)]
    if context.untrusted_input:
        matched = [r for r in matched if r.untrusted_ok]
        if not matched:
            return Verdict(Decision.DENY, "untrusted input: no untrusted_ok rule")
    if not matched:
        return Verdict(Decision.DENY, "no rule matches (default deny)")

    strictest = max(matched, key=lambda r: _STRICTNESS[r.effect])
    decision = strictest.effect
    reason = strictest.reason
    if decision is Decision.ALLOW and is_outbound(action):
        decision = Decision.NEEDS_APPROVAL
        reason = "outbound action: approval required"
    return Verdict(decision, reason, strictest.id)
