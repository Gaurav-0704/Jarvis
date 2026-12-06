"""Error reporting can't carry secrets (#307, rule 8; ADR 0040).

Sentry is not used yet. When it is, the executor and the core hold tokens
in local variables while they call out (the GitHub token, Google access
tokens, the telephony key), and Sentry's SDKs can attach local variables,
request data and personal data to error events. This test fails CI on any
Sentry init in shipped code that doesn't switch those off:

* Python ``sentry_sdk.init(...)``: ``include_local_variables=False``,
  ``send_default_pii=False``, ``max_request_body_size="never"`` and a
  ``before_send`` hook;
* JavaScript ``Sentry.init({...})``: ``sendDefaultPii: false`` and a
  ``beforeSend`` hook.

Each rule has a positive control, so the scan can't silently see nothing.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

PY_INIT = re.compile(r"sentry_sdk\.init\(([^)]*)\)", re.S)
JS_INIT = re.compile(r"Sentry\.init\(\{(.*?)\}\)", re.S)
PY_REQUIRED = (
    re.compile(r"include_local_variables\s*=\s*False"),
    re.compile(r"send_default_pii\s*=\s*False"),
    re.compile(r"max_request_body_size\s*=\s*[\"']never[\"']"),
    re.compile(r"before_send\s*="),
)
JS_REQUIRED = (
    re.compile(r"sendDefaultPii\s*:\s*false"),
    re.compile(r"beforeSend\s*:"),
)


def _sources() -> list[Path]:
    found = [
        p
        for d in ("packages", "services")
        for p in (ROOT / d).rglob("*.py")
        if "tests" not in p.parts and ".venv" not in p.parts
    ]
    app = ROOT / "apps/mobile"
    found += [
        p
        for d in ("src", "app")
        for p in (app / d).rglob("*.ts*")
        if "node_modules" not in p.parts
    ]
    return found


def _missing(text: str) -> list[str]:
    problems = []
    for m in PY_INIT.finditer(text):
        problems += [r.pattern for r in PY_REQUIRED if not r.search(m.group(1))]
    for m in JS_INIT.finditer(text):
        problems += [r.pattern for r in JS_REQUIRED if not r.search(m.group(1))]
    return problems


def test_every_sentry_init_keeps_secrets_out() -> None:
    offenders = {
        p.relative_to(ROOT).as_posix(): _missing(p.read_text(encoding="utf-8"))
        for p in _sources()
        if "sentry" in p.read_text(encoding="utf-8").lower()
    }
    assert {k: v for k, v in offenders.items() if v} == {}


def test_the_scan_sees_unsafe_inits() -> None:
    """Positive controls: unsafe inits are caught, safe ones pass."""
    assert _missing('sentry_sdk.init(dsn="x")')
    assert _missing('sentry_sdk.init(dsn="x", include_local_variables=True)')
    assert not _missing(
        "sentry_sdk.init(dsn=d, include_local_variables=False, "
        'send_default_pii=False, max_request_body_size="never", before_send=f)'
    )
    assert _missing("Sentry.init({ dsn: d, sendDefaultPii: true })")
    assert not _missing("Sentry.init({ dsn: d, sendDefaultPii: false, beforeSend: f })")
    assert len(_sources()) > 100
