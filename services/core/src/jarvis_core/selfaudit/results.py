"""Self-audit result types and rendering (#140, ADR 0035).

Every reason and fix is a fixed string written in code (or built only from
counts, fixed codes and route templates), so the output never carries a
secret, a token, message text or an owner id. :func:`render` also masks any
secret value of the settings as a last line of defence.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Sequence
from dataclasses import asdict, dataclass
from enum import StrEnum

MASK = "[redacted]"


class Status(StrEnum):
    """Outcome of one check. ``skip`` means it could not be checked."""

    PASS = "pass"  # noqa: S105 - a status, not a password
    WARN = "warn"
    FAIL = "fail"
    SKIP = "skip"


@dataclass(frozen=True)
class Result:
    """One check's outcome: a stable id, a status, a reason and a fix."""

    check: str
    status: Status
    reason: str
    fix: str = ""


def passed(check: str, reason: str) -> Result:
    """A passing result."""
    return Result(check, Status.PASS, reason)


def warn(check: str, reason: str, fix: str) -> Result:
    """A warning: recommended hardening is missing."""
    return Result(check, Status.WARN, reason, fix)


def fail(check: str, reason: str, fix: str) -> Result:
    """A failure: a security control is off or broken."""
    return Result(check, Status.FAIL, reason, fix)


def skip(check: str, reason: str) -> Result:
    """Not checked, and why. Never counted as a pass."""
    return Result(check, Status.SKIP, reason)


def exit_code(results: Iterable[Result]) -> int:
    """1 if any check failed, else 0."""
    return 1 if any(r.status is Status.FAIL for r in results) else 0


def counts(results: Sequence[Result]) -> dict[str, int]:
    """How many results have each status."""
    return {s.value: sum(1 for r in results if r.status is s) for s in Status}


def _mask(text: str, secrets: Sequence[str]) -> str:
    for value in sorted(set(secrets), key=len, reverse=True):
        if value:
            text = text.replace(value, MASK)
    return text


def render(
    results: Sequence[Result],
    *,
    environment: str,
    as_json: bool,
    secrets: Sequence[str] = (),
) -> str:
    """The report as text or JSON, with every secret value masked."""
    if as_json:
        body = {
            "environment": environment,
            "summary": counts(results),
            "results": [{**asdict(r), "status": r.status.value} for r in results],
        }
        return _mask(json.dumps(body, indent=2, sort_keys=True), secrets)
    width = max((len(r.check) for r in results), default=0)
    lines = [f"Security self-audit (environment: {environment})", ""]
    for r in results:
        lines.append(f"{r.status.value.upper():<5} {r.check:<{width}}  {r.reason}")
        if r.fix:
            lines.append(f"{'':<5} {'':<{width}}  Fix: {r.fix}")
    summary = counts(results)
    lines += [
        "",
        "Summary: " + ", ".join(f"{summary[s.value]} {s.value}" for s in Status),
    ]
    return _mask("\n".join(lines), secrets)
