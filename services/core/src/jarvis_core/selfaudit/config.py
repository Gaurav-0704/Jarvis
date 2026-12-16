"""Configuration checks: what the settings and environment say (#140).

No check reads a ``.env`` file or prints a value: secrets are reported as
set, unset or malformed. Each check catches its own errors, so one broken
setting doesn't hide the others.
"""

from __future__ import annotations

import ipaddress
import os
import re
import stat
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit

from jarvis_agents.anthropic_provider import anthropic_env_names
from jarvis_core.selfaudit.results import Result, fail, passed, warn
from jarvis_core.settings import (
    DEPLOYED_ENVIRONMENTS,
    Settings,
    check_anthropic_key_shape,
    normalise_database_url,
)
from jarvis_guardian.crypto import CryptoError

# The defaults the owner set (ADR 0016, ADR 0002); longer is weaker.
MAX_SESSION_TTL_HOURS = 168
MAX_SESSION_IDLE_HOURS = 48
_RAILWAY_MARKERS = (
    "RAILWAY_ENVIRONMENT_NAME",
    "RAILWAY_ENVIRONMENT",
    "RAILWAY_PROJECT_ID",
)


def _on_railway(env: Mapping[str, str]) -> bool:
    return any(env.get(name) for name in _RAILWAY_MARKERS)


def _deployed(settings: Settings, env: Mapping[str, str]) -> bool:
    return settings.environment in DEPLOYED_ENVIRONMENTS or _on_railway(env)


def check_environment(settings: Settings, env: Mapping[str, str]) -> Result:
    """On Railway the environment must say staging or production, or every
    deployed-only check is skipped (fail open)."""
    name = "config.environment"
    if _on_railway(env) and settings.environment not in DEPLOYED_ENVIRONMENTS:
        return fail(
            name,
            "Running on Railway but JARVIS_ENVIRONMENT is not staging or production.",
            "Set JARVIS_ENVIRONMENT to staging or production.",
        )
    return passed(name, f"Environment is {settings.environment.value}.")


def check_origins(settings: Settings, env: Mapping[str, str]) -> Result:
    """Deployed: a real relying-party id and https origins only."""
    name = "config.origins"
    if not _deployed(settings, env):
        return passed(name, "Local environment: localhost origins allowed.")
    if settings.rp_id == "localhost" or not settings.allowed_origins:
        return fail(
            name,
            "JARVIS_RP_ID or JARVIS_ALLOWED_ORIGINS still names localhost or is empty.",
            "Set both to the app's domain.",
        )
    if any(not o.startswith("https://") for o in settings.allowed_origins):
        return fail(
            name,
            "An allowed origin is not https.",
            "Use https:// origins only in JARVIS_ALLOWED_ORIGINS.",
        )
    rp = settings.rp_id.lower().rstrip(".")
    if _loopback(rp) or _ip_like(rp) or "." not in rp:
        return fail(
            name,
            "JARVIS_RP_ID is a loopback name, an IP address or a bare top-level name.",
            "Set JARVIS_RP_ID to the app's own domain name.",
        )
    for origin in settings.allowed_origins:
        host = (urlsplit(origin).hostname or "").lower().rstrip(".")
        if _loopback(host):
            return fail(
                name,
                "An allowed origin is a loopback name or address.",
                "Remove localhost and 127.0.0.1 from JARVIS_ALLOWED_ORIGINS.",
            )
        if host != rp and not host.endswith("." + rp):
            return fail(
                name,
                "An allowed origin is not on JARVIS_RP_ID's domain: passkeys "
                "made there won't work, or work for the wrong site.",
                "Make every origin JARVIS_RP_ID or a subdomain of it.",
            )
    return passed(
        name, "Relying-party id is set; every allowed origin is https on its domain."
    )


def _ip_like(host: str) -> bool:
    """An IP address in any form, including short ones like ``127.1``
    (WebAuthn doesn't allow IP addresses as relying-party ids)."""
    host = host.strip("[]")
    if ":" in host:
        return True
    return all(part.isdigit() for part in host.split(".") if part)


def _loopback(host: str) -> bool:
    """localhost, *.localhost, or a loopback address (#172)."""
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(host.strip("[]")).is_loopback
    except ValueError:
        return False


def _keyring_check(
    name: str,
    variable: str,
    is_set: bool,
    parse: Callable[[], object],
    *,
    required: bool,
    purpose: str,
) -> Result:
    if not is_set:
        fix = f"Set {variable} (see docs/OWNER_ACTIONS.md)."
        reason = f"{variable} is not set: {purpose}."
        return fail(name, reason, fix) if required else warn(name, reason, fix)
    try:
        parse()
    except (CryptoError, RuntimeError, ValueError):
        return fail(
            name,
            f"{variable} is set but malformed.",
            f"Re-create {variable} in the kid:base64key format.",
        )
    return passed(name, f"{variable} is set and well-formed.")


def check_encryption_keys(settings: Settings, env: Mapping[str, str]) -> Result:
    """Field-level encryption keyring (ADR 0009)."""
    return _keyring_check(
        "config.encryption_keys",
        "JARVIS_ENCRYPTION_KEYS",
        settings.encryption_keys is not None,
        settings.keyring,
        required=_deployed(settings, env),
        purpose="sensitive fields can't be sealed",
    )


def check_name_hash_keys(settings: Settings, env: Mapping[str, str]) -> Result:
    """Keyed name-hash keyring (ADR 0009)."""
    return _keyring_check(
        "config.name_hash_keys",
        "JARVIS_NAME_HASH_KEYS",
        settings.name_hash_keys is not None,
        settings.name_hash_keyring,
        required=_deployed(settings, env),
        purpose="names on people cards can't be hashed",
    )


def check_audit_keys(settings: Settings, env: Mapping[str, str]) -> Result:
    """Keyed audit hashes (ADR 0015)."""
    return _keyring_check(
        "config.audit_keys",
        "JARVIS_AUDIT_KEYS",
        settings.audit_keys is not None,
        settings.audit_keyring,
        required=_deployed(settings, env),
        purpose="anyone who can write to the database can rewrite the activity log",
    )


def check_audit_checkpoints(settings: Settings, env: Mapping[str, str]) -> Result:
    """Signed checkpoints outside Postgres (ADR 0015): set, keyed, and a
    directory only this user can read and write."""
    name = "config.audit_checkpoints"
    raw = settings.audit_checkpoint_path
    if raw is None:
        if _deployed(settings, env):
            return warn(
                name,
                "JARVIS_AUDIT_CHECKPOINT_PATH is not set: cutting the newest "
                "activity-log entries goes unseen.",
                "Mount a volume and set JARVIS_AUDIT_CHECKPOINT_PATH "
                "(docs/OWNER_ACTIONS.md #11).",
            )
        return passed(name, "Checkpoints are not required locally.")
    if settings.audit_keys is None:
        return fail(
            name,
            "JARVIS_AUDIT_CHECKPOINT_PATH is set without JARVIS_AUDIT_KEYS.",
            "Set JARVIS_AUDIT_KEYS.",
        )
    path = Path(raw)
    directory = path.parent
    try:
        dir_mode = directory.stat().st_mode
    except OSError:
        return fail(
            name,
            "The checkpoint directory does not exist or can't be read.",
            "Mount the volume at the configured path.",
        )
    if not os.access(directory, os.W_OK):
        return fail(
            name,
            "The checkpoint directory is not writable by the app.",
            "Give the directory to the app's user (the entrypoint does this "
            "when started as root, ADR 0015).",
        )
    try:
        file_mode = path.stat().st_mode if path.exists() else None
    except OSError:
        file_mode = None
    if dir_mode & (stat.S_IWGRP | stat.S_IWOTH) or (
        file_mode is not None and file_mode & (stat.S_IWGRP | stat.S_IWOTH)
    ):
        return fail(
            name,
            "Other users can write the checkpoint file or its directory.",
            "chmod 0700 the directory and 0600 the file.",
        )
    if dir_mode & (stat.S_IRWXG | stat.S_IRWXO):
        return warn(
            name,
            "Other users can read the checkpoint directory.",
            "chmod 0700 the directory.",
        )
    return passed(name, "Checkpoints are on, in a directory only the app can use.")


def check_database_roles(settings: Settings, env: Mapping[str, str]) -> Result:
    """The app and migrations use different roles (ADR 0015)."""
    name = "config.database_roles"
    if settings.migration_database_url is None:
        if _deployed(settings, env):
            return warn(
                name,
                "JARVIS_MIGRATION_DATABASE_URL is not set: the app likely "
                "connects as the database owner.",
                "Split the URLs (docs/OWNER_ACTIONS.md #11).",
            )
        return passed(name, "One database role is fine locally.")
    app_url = settings.database_url
    if app_url is not None and (
        normalise_database_url(app_url.get_secret_value())
        == normalise_database_url(settings.migration_database_url.get_secret_value())
    ):
        return warn(
            name,
            "JARVIS_MIGRATION_DATABASE_URL is the same as JARVIS_DATABASE_URL.",
            "Point JARVIS_DATABASE_URL at the jarvis_app role.",
        )
    return passed(name, "Migrations and the app use separate database URLs.")


def check_model_key(settings: Settings, env: Mapping[str, str]) -> Result:
    """No unprefixed ``ANTHROPIC_*`` variables (ADR 0007); no admin key."""
    name = "config.model_key"
    stray = len(anthropic_env_names(dict(env)))
    if stray:
        return fail(
            name,
            f"{stray} ANTHROPIC_* variable(s) are set; the SDK would read them "
            "on its own.",
            "Remove them; use JARVIS_ANTHROPIC_API_KEY only.",
        )
    if settings.anthropic_api_key is None:
        return passed(name, "No model key is set (model calls are off).")
    try:
        check_anthropic_key_shape(settings.anthropic_api_key.get_secret_value())
    except RuntimeError:
        return fail(
            name,
            "JARVIS_ANTHROPIC_API_KEY is an admin key or not an API key.",
            "Use a standard API key from the Console workspace.",
        )
    return passed(name, "The model key is a standard API key.")


def check_sessions(settings: Settings, env: Mapping[str, str]) -> Result:
    """Session lifetimes no longer than the owner's defaults."""
    name = "config.sessions"
    if (
        settings.session_ttl_hours > MAX_SESSION_TTL_HOURS
        or settings.session_idle_hours > MAX_SESSION_IDLE_HOURS
    ):
        return warn(
            name,
            "Sessions last longer than the defaults (7 days, 48 hours idle).",
            "Lower JARVIS_SESSION_TTL_HOURS / JARVIS_SESSION_IDLE_HOURS.",
        )
    return passed(name, "Session lifetimes are within the defaults.")


def check_jobs(settings: Settings, env: Mapping[str, str]) -> Result:
    """The job worker runs the hourly audit verification (ADR 0015)."""
    name = "config.jobs"
    if not settings.jobs_on() and _deployed(settings, env):
        return warn(
            name,
            "The job worker is off: the activity-log check never runs.",
            "Unset JARVIS_RUN_JOBS on the service.",
        )
    return passed(name, "The job worker is on (or not needed here).")


def check_push(settings: Settings, env: Mapping[str, str]) -> Result:
    """Alerts reach the owner only by push."""
    name = "config.push"
    if settings.vapid_private_key is None and _deployed(settings, env):
        return warn(
            name,
            "Push is not configured: security alerts can't reach the owner.",
            "Set JARVIS_VAPID_PRIVATE_KEY and JARVIS_VAPID_SUBJECT.",
        )
    return passed(name, "Push is configured (or not needed here).")


_TWILIO = {
    "JARVIS_TWILIO_ACCOUNT_SID": re.compile(r"^AC[0-9a-f]{32}$"),
    "JARVIS_TWILIO_API_KEY_SID": re.compile(r"^SK[0-9a-f]{32}$"),
    "JARVIS_TWILIO_API_KEY_SECRET": re.compile(r"^[A-Za-z0-9]{32}$"),
    # The same shape as the telephony adapter's E164 check.
    "JARVIS_TWILIO_FROM_NUMBER": re.compile(r"^\+[1-9][0-9]{6,14}$"),
}


def check_telephony(settings: Settings, env: Mapping[str, str]) -> Result:
    """Emergency calls (Phase 8, ADR 0038): the provider's variables are
    well formed. Values are never shown, only which name is wrong."""
    name = "config.telephony"
    provider = settings.telephony_provider
    if provider is None:
        return passed(name, "Emergency calls are off (no phone provider set).")
    if provider == "fake":
        if _deployed(settings, env):
            return warn(
                name,
                "The fake phone provider is set: no real emergency call is placed.",
                "Set JARVIS_TELEPHONY_PROVIDER=twilio and its variables "
                "(docs/emergency-calls.md), or unset it.",
            )
        return passed(name, "The fake phone provider is set (tests only).")
    secret = settings.twilio_api_key_secret
    values = {
        "JARVIS_TWILIO_ACCOUNT_SID": settings.twilio_account_sid,
        "JARVIS_TWILIO_API_KEY_SID": settings.twilio_api_key_sid,
        "JARVIS_TWILIO_API_KEY_SECRET": secret.get_secret_value() if secret else None,
        "JARVIS_TWILIO_FROM_NUMBER": settings.twilio_from_number,
    }
    bad = [k for k, v in values.items() if v is None or not _TWILIO[k].match(v)]
    if bad:
        return fail(
            name,
            "Emergency calls can't be placed: missing or malformed: "
            + ", ".join(bad)
            + ".",
            "Fix them as in docs/emergency-calls.md (the secret via set-secret.sh).",
        )
    return passed(name, "The phone provider (Twilio) is configured.")


# --- from OpenClaw's audit-check catalogue (#449) ---------------------------------
# Ideas only (docs/gateway/security/audit-checks.md, MIT); the checks are ours.


def check_client_ip(settings: Settings, env: Mapping[str, str]) -> Result:
    """Rate limits key on an address a client can't choose (ADR 0013).

    Uvicorn rewrites the socket address from ``X-Forwarded-For`` for every
    peer in ``FORWARDED_ALLOW_IPS``. With ``*`` that is every client, so
    where the limits read the socket address (the laptop host) a client
    picks its own and gets a fresh limit per request. On Railway the limits
    read ``X-Real-IP``, which its edge overwrites (OpenClaw:
    ``gateway.real_ip_fallback_enabled``, ``gateway.trusted_proxies_missing``).
    """
    name = "config.client_ip"
    trusted = {part.strip() for part in env.get("FORWARDED_ALLOW_IPS", "").split(",")}
    header = settings.client_ip_header()
    if header is None and any(_everyone(part) for part in trusted):
        return fail(
            name,
            "FORWARDED_ALLOW_IPS is * while rate limits use the socket address: "
            "any client can set its own address and get around the limits.",
            "Unset FORWARDED_ALLOW_IPS, or set it to the proxy's exact address.",
        )
    networks = sorted(part for part in trusted if _network(part))
    if header is None and networks:
        return warn(
            name,
            "FORWARDED_ALLOW_IPS trusts whole networks while rate limits use "
            "the socket address: any client in them can set its own address.",
            "List the proxy's exact addresses, as JARVIS_TRUSTED_PROXIES requires.",
        )
    if header is not None and not _on_railway(env):
        return warn(
            name,
            "Rate limits read X-Real-IP outside Railway: safe only behind a "
            "proxy that overwrites it on every request.",
            "Set JARVIS_CLIENT_IP_SOURCE to peer, or proxy with "
            "JARVIS_TRUSTED_PROXIES (ADR 0031, infra/laptop/compose.yaml).",
        )
    return passed(name, "Rate limits key on an address the client can't set.")


def _network(entry: str) -> bool:
    """A network wider than one address ("10.0.0.0/8", "100.64.0.0/10"), as
    ``Settings._check_trusted_proxies`` refuses for JARVIS_TRUSTED_PROXIES."""
    if "/" not in entry:
        return False
    try:
        net = ipaddress.ip_network(entry, strict=False)
    except ValueError:
        return False
    return net.num_addresses > 1


def _everyone(entry: str) -> bool:
    """``*``, or a network that holds every address (``0.0.0.0/0``, ``::/0``)."""
    if entry == "*":
        return True
    try:
        return ipaddress.ip_network(entry, strict=False).prefixlen == 0
    except ValueError:
        return False


# Values that are someone's example, not a secret (OpenClaw:
# ``gateway.token_placeholder_value``, ``gateway.password_placeholder_value``).
_PLACEHOLDERS = frozenset(
    {"undefined", "null", "none", "secret", "password", "token", "test", "xxx"}
)
_PLACEHOLDER_START = ("change-me", "changeme", "replace", "your-", "your_", "example")
_SHORT = 24  # characters; a shared secret shorter than this is guessable
_SHORT_DB = 16  # characters, for a database password (coordinator, #469)
# Passwords from tutorials and default images, not secrets.
_DB_DEFAULTS = frozenset({"postgres", "jarvis", "password", "admin", "root"})
_SECRETS = {
    "bootstrap_token": "JARVIS_BOOTSTRAP_TOKEN",
    "redactor_token": "JARVIS_REDACTOR_TOKEN",
    "embedder_token": "JARVIS_EMBEDDER_TOKEN",
    "app_role_password": "JARVIS_APP_ROLE_PASSWORD",
    "github_token": "JARVIS_GITHUB_TOKEN",
    "google_client_secret": "JARVIS_GOOGLE_CLIENT_SECRET",
    "twilio_api_key_secret": "JARVIS_TWILIO_API_KEY_SECRET",
}
# Ours to choose, so a length is required (the others are issued by Google,
# GitHub or Twilio in their own formats).
_CHOSEN = ("bootstrap_token", "redactor_token", "embedder_token", "app_role_password")


# "<your token>", "<APP_ROLE_PASSWORD>": a template's blank, not a generated
# value with symbols (which may start with < and end with >).
_BRACKETED = re.compile(r"<[A-Za-z][A-Za-z0-9 _:.-]*>")


def _placeholder(value: str) -> bool:
    low = value.strip().lower().strip("<>\"'")
    bracketed = _BRACKETED.fullmatch(value.strip()) is not None
    return low in _PLACEHOLDERS or low.startswith(_PLACEHOLDER_START) or bracketed


def _secret_values(settings: Settings) -> dict[str, str]:
    """Each set secret by its variable name; the database password too."""
    values: dict[str, str] = {}
    for field, variable in _SECRETS.items():
        secret = getattr(settings, field)
        if secret is not None:
            values[variable] = secret.get_secret_value()
    for field, variable in (
        ("database_url", "JARVIS_DATABASE_URL"),
        ("migration_database_url", "JARVIS_MIGRATION_DATABASE_URL"),
    ):
        url = getattr(settings, field)
        try:
            password = urlsplit(url.get_secret_value()).password if url else None
        except ValueError:  # an unencoded [ or ] in the password
            password = None
        if password:
            values[f"the password in {variable}"] = password
    return values


def _one_per_job(settings: Settings) -> dict[str, str]:
    """The secrets, with the ones that must be equal counted once.

    The app connects as the app role, so the password in
    JARVIS_DATABASE_URL is JARVIS_APP_ROLE_PASSWORD by design; and two
    database URLs for one role (``config.database_roles`` reports that)
    share a password by design too.
    """
    values = _secret_values(settings)
    app = "the password in JARVIS_DATABASE_URL"
    migration = "the password in JARVIS_MIGRATION_DATABASE_URL"
    if app in values and values[app] == values.get("JARVIS_APP_ROLE_PASSWORD"):
        del values[app]
    urls = (settings.database_url, settings.migration_database_url)
    if migration in values and all(urls):
        try:
            users = {urlsplit(u.get_secret_value()).username for u in urls if u}
        except ValueError:
            users = set()
        if len(users) == 1:
            values.pop(migration)
    return values


def check_secrets(settings: Settings, env: Mapping[str, str]) -> Result:
    """No secret is a placeholder ("change-me", "<token>", "null") or a
    default database password ("postgres", "jarvis"); where we choose it, no
    token is shorter than 24 characters and no database password shorter
    than 16. Names only, never values."""
    name = "config.secrets"
    values = _secret_values(settings)
    db = {v for v in values if v.startswith("the password in ")}
    placeholders = sorted(
        v
        for v, s in values.items()
        if _placeholder(s) or (v in db and s.lower() in _DB_DEFAULTS)
    )
    short = sorted(
        _SECRETS[f]
        for f in _CHOSEN
        if _SECRETS[f] in values
        and not _placeholder(values[_SECRETS[f]])
        and len(values[_SECRETS[f]]) < _SHORT
    ) + sorted(v for v in db if v not in placeholders and len(values[v]) < _SHORT_DB)
    if placeholders:
        reason = "Placeholder values, not secrets: " + ", ".join(placeholders) + "."
        fix = "Generate real values (docs/OWNER_ACTIONS.md)."
        deployed = _deployed(settings, env)
        return fail(name, reason, fix) if deployed else warn(name, reason, fix)
    if short:
        return warn(
            name,
            f"Too short ({_SHORT} characters for a token, {_SHORT_DB} for a "
            "database password): " + ", ".join(short) + ".",
            'Generate longer values (python -c "import secrets; '
            'print(secrets.token_urlsafe(32))").',
        )
    return passed(name, "No secret is a placeholder or too short.")


def check_key_reuse(settings: Settings, env: Mapping[str, str]) -> Result:
    """Each key and secret does one job. The same key in two keyrings (say
    encryption and audit) or one token reused for another, and leaking one
    gives away both (OpenClaw: ``hooks.token_reuse_gateway_token``).
    Malformed keyrings are reported by their own checks and skipped here."""
    name = "config.key_reuse"
    seen: dict[bytes, str] = {}
    shared: set[str] = set()
    rings = (
        (
            "JARVIS_ENCRYPTION_KEYS",
            settings.keyring if settings.encryption_keys else None,
        ),
        (
            "JARVIS_NAME_HASH_KEYS",
            settings.name_hash_keyring if settings.name_hash_keys else None,
        ),
        ("JARVIS_AUDIT_KEYS", settings.audit_keyring),
    )
    for variable, load in rings:
        if load is None:
            continue
        try:
            ring = load()
        except (CryptoError, RuntimeError, ValueError):
            continue
        if ring is None:
            continue
        for key in set(ring.keys.values()):
            if key in seen and seen[key] != variable:
                shared |= {seen[key], variable}
            seen.setdefault(key, variable)
    secrets_seen: dict[str, str] = {}
    for variable, value in _one_per_job(settings).items():
        if value in secrets_seen:
            shared |= {secrets_seen[value], variable}
        secrets_seen.setdefault(value, variable)
    if shared:
        return fail(
            name,
            "The same key or secret does two jobs: " + ", ".join(sorted(shared)) + ".",
            "Give each its own value (docs/OWNER_ACTIONS.md); rotate the one that "
            "was copied.",
        )
    return passed(name, "Every key and secret does one job.")


def check_budget(settings: Settings, env: Mapping[str, str]) -> Result:
    """The daily cap can't exceed the monthly one (ADR 0010)."""
    name = "config.budget"
    if settings.llm_daily_budget_usd > settings.llm_monthly_budget_usd:
        return warn(
            name,
            "The daily model budget is larger than the monthly one.",
            "Lower JARVIS_LLM_DAILY_BUDGET_USD.",
        )
    return passed(name, "Model spend caps are set.")


def check_backups(settings: Settings, env: Mapping[str, str]) -> Result:
    """Backups are monitored and recent (#150, ADR 0037). Read-only: the
    status file the backup cycle writes; never a backup itself."""
    from jarvis_core.security import backups  # no cycle at import time

    name = "config.backups"
    raw = settings.backup_status_path
    if raw is None:
        if _deployed(settings, env) and not _on_railway(env):
            return warn(
                name,
                "Backups are not monitored here (JARVIS_BACKUP_STATUS_PATH unset).",
                "Use infra/laptop/compose.yaml, which sets it.",
            )
        return passed(name, "Backups are not monitored here (staging or local).")
    try:
        status = backups.read_status(Path(raw))
    except backups.UnreadableStatusError:
        return fail(
            name,
            "The backup status file can't be read.",
            "Run infra/laptop/backup-cycle.sh and check its log on the laptop.",
        )
    max_age = timedelta(hours=settings.backup_max_age_hours)
    if backups.stale(status, datetime.now(UTC), max_age):
        return fail(
            name,
            f"No good backup within the last {settings.backup_max_age_hours} hours.",
            "Check the scheduled task (schedule-backup.ps1) and the cycle's log.",
        )
    if status is not None and status.error == "backup_suspect":
        return fail(
            name,
            "The newest backup is much smaller than the ones kept (was the "
            "database reset?); old backups are no longer being deleted.",
            "Check the data; to accept the new size, run backup-cycle.sh once "
            "with JARVIS_BACKUP_ACCEPT_SHRINK=1.",
        )
    if status is not None and status.offsite == "failed":
        return fail(
            name,
            "The off-site copy of the last backup failed.",
            "Check that JARVIS_BACKUP_OFFSITE_DIR is reachable.",
        )
    if status is not None and status.offsite == "off":
        return warn(
            name,
            "Backups stay on this laptop only (no off-site copy).",
            "Set JARVIS_BACKUP_OFFSITE_DIR (owner decision, ADR 0037).",
        )
    return passed(
        name,
        "A recent backup exists and was copied to the off-site folder "
        "(its upload by a sync client is not checked).",
    )


CHECKS: tuple[Callable[[Settings, Mapping[str, str]], Result], ...] = (
    check_environment,
    check_origins,
    check_encryption_keys,
    check_name_hash_keys,
    check_audit_keys,
    check_audit_checkpoints,
    check_database_roles,
    check_model_key,
    check_sessions,
    check_jobs,
    check_push,
    check_budget,
    check_backups,
    check_telephony,
    check_client_ip,
    check_secrets,
    check_key_reuse,
)
