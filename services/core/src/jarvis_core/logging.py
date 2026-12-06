"""Structured JSON logging with secret redaction.

Every log record passes through :class:`RedactingFilter` before it is
formatted. The filter masks:

* exact secret values registered at startup (settings secrets),
* common credential shapes (bearer tokens, ``key=value`` secrets, API keys),
* personal sensitive data via the guardian data-loss filter (cards, IBANs,
  SSNs, account numbers, OTPs, passwords).

Redaction runs on the fully rendered message and on ``extra`` fields, so a
secret passed as a ``%s`` argument is caught too.
"""

from __future__ import annotations

import json
import logging
import re
import sys
import threading
from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any, ClassVar

from jarvis_guardian.dlp import Ref
from jarvis_guardian.dlp import redact_text as dlp_redact_text

REDACTED = "[REDACTED]"

# Credential shapes. Order matters: specific prefixes before generic key=value.
_CREDENTIAL_PATTERNS: list[re.Pattern[str]] = [
    re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]{8,}"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{16,}"),
    re.compile(r"\bjvs_[A-Za-z0-9_-]{16,}"),  # our own session tokens
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}"),
    re.compile(r"\bxox[abpr]-[A-Za-z0-9-]{10,}"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{30,}"),
    re.compile(
        r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----"
    ),
    # postgres://user:password@host -> keep scheme/user/host, hide password
    re.compile(r"(?<=://)([^:/@\s]+):([^@\s]+)(?=@)"),
]
_KEY_VALUE = re.compile(
    r"(?i)\b(password|passwd|pwd|secret|token|api[_-]?key|access[_-]?key|"
    r"authorization|cookie|session|otp|private[_-]?key)\b([\"']?\s*[:=]\s*)"
    r"(\"[^\"]*\"|'[^']*'|[^\s,;&]+)"
)

# Query strings carry one-time secrets (an OAuth callback's ``code`` and
# ``state``, reset tokens): request lines are logged with the query removed
# (#229), and these keys are masked in any other log text.
QUERY_REMOVED = "[query removed]"
_SENSITIVE_QUERY = re.compile(
    r"(?i)([?&#;](?:code|state|token|[a-z_]*_token|id_token|access_token|"
    r"refresh_token|iss|session_state|key|sig|signature|secret|auth|ticket|otp)=)"
    r"[^&#\s\"']*"
)
# Loggers whose records carry a request target as an argument: uvicorn's
# access log (client, method, path with query, version, status) and the HTTP
# client's request line (method, URL, ...).
_TARGET_ARG = {"uvicorn.access": 2, "httpx2": 1, "httpx": 1}


def strip_query(target: object) -> str:
    """A path or URL without its query string or fragment."""
    text = str(target)
    cut = min((i for i in (text.find("?"), text.find("#")) if i >= 0), default=-1)
    return text if cut < 0 else f"{text[:cut]}?{QUERY_REMOVED}"


_STD_ATTRS = frozenset(
    vars(logging.LogRecord("x", logging.INFO, "x", 0, "x", None, None)).keys()
) | {"message", "asctime", "taskName", "color_message"}


class SecretRegistry:
    """Process-wide set of exact secret values to mask in logs."""

    _lock: ClassVar[threading.Lock] = threading.Lock()
    _values: ClassVar[tuple[str, ...]] = ()

    @classmethod
    def register(cls, values: Iterable[str]) -> None:
        """Add secret values (ignores values shorter than 6 chars)."""
        with cls._lock:
            merged = set(cls._values) | {v for v in values if len(v) >= 6}
            # Longest first so a secret that contains another is fully masked.
            cls._values = tuple(sorted(merged, key=len, reverse=True))

    @classmethod
    def values(cls) -> tuple[str, ...]:
        """Return the registered values."""
        return cls._values

    @classmethod
    def clear(cls) -> None:
        """Forget all registered values (tests only)."""
        with cls._lock:
            cls._values = ()


def redact(text: str) -> str:
    """Return ``text`` with secrets and sensitive data masked."""
    for secret in SecretRegistry.values():
        text = text.replace(secret, REDACTED)
    for pattern in _CREDENTIAL_PATTERNS:
        text = pattern.sub(_mask_match, text)
    text = _KEY_VALUE.sub(lambda m: f"{m.group(1)}{m.group(2)}{REDACTED}", text)
    text = _SENSITIVE_QUERY.sub(lambda m: f"{m.group(1)}{REDACTED}", text)
    # Personal sensitive data (cards, SSNs, accounts, OTPs): CLAUDE.md rule 9.
    return dlp_redact_text(text)


def _mask_match(match: re.Match[str]) -> str:
    # For the URL userinfo pattern keep the username, hide the password.
    if match.re.pattern.startswith("(?<=://)"):
        return f"{match.group(1)}:{REDACTED}"
    return REDACTED


def _redact_value(value: Any) -> Any:
    if isinstance(value, Ref):
        return value  # a typed id (ADR 0009 follow-up): not free text
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, dict):
        return {k: _redact_value(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_redact_value(v) for v in value]
    return value


class RedactingFilter(logging.Filter):
    """Render the message, then redact it and every ``extra`` field."""

    def filter(self, record: logging.LogRecord) -> bool:
        index = _TARGET_ARG.get(record.name)
        if (
            index is not None
            and isinstance(record.args, tuple)
            and len(record.args) > index
        ):
            args = list(record.args)
            args[index] = strip_query(args[index])
            record.args = tuple(args)
        record.msg = redact(record.getMessage())
        record.args = None
        if record.exc_info:
            record.exc_text = redact(
                logging.Formatter().formatException(record.exc_info)
            )
            record.exc_info = None
        for key, value in list(vars(record).items()):
            if key not in _STD_ATTRS:
                setattr(record, key, _redact_value(value))
        return True


class JsonFormatter(logging.Formatter):
    """One JSON object per line."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        if record.exc_text:
            payload["exc"] = record.exc_text
        for key, value in vars(record).items():
            if key not in _STD_ATTRS and key not in payload:
                payload[key] = value
        return json.dumps(payload, default=str)


def configure_logging(level: str = "INFO", secrets: Iterable[str] = ()) -> None:
    """Route all logging (including uvicorn) through one redacting JSON handler."""
    SecretRegistry.register(secrets)
    handler = logging.StreamHandler(sys.stdout)
    handler.addFilter(RedactingFilter())
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(level.upper())
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        logger = logging.getLogger(name)
        logger.handlers = []
        logger.propagate = True
