"""Runtime settings, read from environment variables (prefix ``JARVIS_``).

Secrets are ``SecretStr`` so they never appear in ``repr`` or logs. Every
secret value is also registered with the log redactor at startup.
"""

from __future__ import annotations

import ipaddress
import os
import uuid
from decimal import Decimal
from enum import StrEnum
from functools import lru_cache
from typing import Literal
from urllib.parse import urlsplit

from pydantic import (
    Field,
    SecretStr,
    ValidationInfo,
    field_validator,
    model_validator,
)
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
)

from jarvis_agents.anthropic_provider import check_no_anthropic_env
from jarvis_agents.roles import MAX_OUTPUT_TOKENS, Role, RoleModels
from jarvis_core.secret_files import SecretFileSource
from jarvis_guardian.crypto import CryptoError, Keyring


class Environment(StrEnum):
    """Deployment environment."""

    LOCAL = "local"
    TEST = "test"
    STAGING = "staging"
    PRODUCTION = "production"


class Settings(BaseSettings):
    """All runtime configuration for the core service."""

    model_config = SettingsConfigDict(env_prefix="JARVIS_", extra="ignore")

    environment: Environment = Environment.LOCAL
    log_level: str = "INFO"
    # postgres:// or postgresql:// URLs (as Railway provides) are accepted and
    # normalised to the psycopg 3 driver by ``sqlalchemy_url``.
    database_url: SecretStr | None = None
    # The database owner, for migrations only (#18, ADR 0015). Once set, the
    # app checks at startup that JARVIS_DATABASE_URL's role can't rewrite the
    # audit log. Unset: migrations use JARVIS_DATABASE_URL (no check).
    migration_database_url: SecretStr | None = None
    # Password for the app role `jarvis_app` (#136). When set, the migrate
    # step lets the role log in with it (sent to Postgres as a SCRAM
    # verifier, never in plain text). The laptop host sets it from a file.
    app_role_password: SecretStr | None = None
    # Refuse to start unless the app's own database role is least-privilege
    # (the check below runs anyway once migration_database_url is set). The
    # laptop host sets it, so its core never holds the owner's URL (#136).
    require_app_role: bool = False
    # Envelope-encryption keyring: "kid:base64key[,kid2:base64key]". First is
    # primary. Generate a key with: python -m jarvis_guardian.crypto generate
    encryption_keys: SecretStr | None = None
    # Audit-log keys (#18, ADR 0015): "kid:base64key[,...]", first primary.
    # Entries are HMAC-chained with a key derived from these, and checkpoints
    # are signed with another. Unset: plain SHA-256 entries, no checkpoints.
    audit_keys: SecretStr | None = None
    # Append-only file for signed audit checkpoints, outside Postgres (a
    # Railway volume). Unset: no checkpoints. Needs audit_keys.
    audit_checkpoint_path: str | None = None
    audit_checkpoint_minutes: int = Field(default=60, ge=5, le=24 * 60)
    # Keys for the keyed name hash on people cards (ADR 0009). Same format
    # as encryption_keys, separate keys. Rotate with rehash-names.
    name_hash_keys: SecretStr | None = None
    # The job scheduler and worker (#55). Unset: on, except in tests (which
    # drive jobs directly).
    run_jobs: bool | None = None

    # Where rate limits (ADR 0013) read the client address: "x-real-ip" (a
    # proxy that overwrites the header, as Railway's edge does), "peer" (the
    # socket peer: the laptop host, #136), or "auto" (x-real-ip when
    # deployed, else peer), or "proxy" (the laptop behind the tailnet sidecar,
    # #201: the rightmost X-Forwarded-For, trusted only when the socket peer is
    # one of trusted_proxies). Deployed off Railway it must be set explicitly.
    client_ip_source: Literal["auto", "x-real-ip", "peer", "proxy"] = "auto"
    # Exact proxy addresses (no networks, no wildcards) whose X-Forwarded-For
    # is believed. Only used with client_ip_source="proxy" (JSON list in env).
    trusted_proxies: list[str] = []

    # --- Auth (passkeys / WebAuthn) ---
    # Relying-party id: the app's domain (no scheme/port), e.g. "app.example.com".
    rp_id: str = "localhost"
    # Name shown in the passkey prompt. Not the assistant name (that's a user
    # setting); keep it generic.
    rp_name: str = "Personal assistant"
    # Exact origins allowed in WebAuthn client data (JSON list in env).
    allowed_origins: list[str] = ["http://localhost:8081"]
    # One-time secret that allows registering the first owner. Registration
    # is closed once any user exists.
    bootstrap_token: SecretStr | None = None
    session_ttl_hours: int = Field(default=168, ge=1, le=24 * 90)
    # A session not used for this long ends (#17), whatever its expiry.
    session_idle_hours: int = Field(default=48, ge=1, le=24 * 90)
    # A kept session ("Keep me signed in on this device", ADR 0041) may be
    # idle this long; it still ends at its absolute expiry.
    # Never longer than the kept lifetime itself (7 days).
    session_kept_idle_hours: int = Field(default=168, ge=1, le=168)
    challenge_ttl_seconds: int = Field(default=300, ge=30, le=900)
    # Sensitive actions (add passkey, revoke device, kill switch off) need a
    # passkey proof within this window (ADR 0002).
    step_up_window_seconds: int = Field(default=300, ge=30, le=3600)
    # Cap on outstanding unauthenticated login challenges (DoS guard).
    max_open_login_challenges: int = Field(default=1000, ge=10, le=100_000)

    # Directory of the exported web app, served at /app/ (#33). The image sets
    # it; unset (local dev, tests) means no web app is served.
    web_dir: str | None = None

    # --- Web Push (VAPID, RFC 8292). Push is off unless both are set. ---
    # Private key, base64url. Generate: python -m jarvis_core.push generate-vapid
    vapid_private_key: SecretStr | None = None
    # Contact URI sent to push services: mailto: or https:// (e.g. the app URL).
    vapid_subject: str | None = None

    # --- Models (Phase 2). Calls are refused while the key is unset. ---
    # Anthropic Console API key, passed explicitly to the provider adapter.
    # Never read from an unprefixed ANTHROPIC_API_KEY.
    anthropic_api_key: SecretStr | None = None
    # The local redaction model sidecar (#155, ADR 0033): a second DLP layer
    # after the regex filter. Both set, or neither. When set, a model call
    # whose texts the sidecar can't redact is refused (fail closed).
    redactor_url: str | None = None
    redactor_token: SecretStr | None = None
    # The laptop profile sets this: the core then refuses to start without
    # the redactor settings, so the second layer can't be silently off.
    require_redactor: bool = False
    # The local embedding sidecar for memory search (Phase 13.1b, ADR 0046).
    # Both set, or neither. Unset (Railway staging, CI): memory searches by
    # keyword only and new memories wait as pending.
    embedder_url: str | None = None
    embedder_token: SecretStr | None = None
    # Per-role model overrides; unset means the default in jarvis_agents.roles.
    # Every model must be in the price table (jarvis_agents.pricing).
    model_router: str | None = None
    model_ceo: str | None = None
    model_department: str | None = None
    model_verifier: str | None = None
    model_verifier_high_stakes: str | None = None
    model_board: str | None = None
    model_memory: str | None = None
    # Per-role output caps; unset means DEFAULT_MAX_TOKENS (jarvis_agents.roles).
    max_tokens_router: int | None = Field(default=None, ge=1, le=MAX_OUTPUT_TOKENS)
    max_tokens_ceo: int | None = Field(default=None, ge=1, le=MAX_OUTPUT_TOKENS)
    max_tokens_department: int | None = Field(default=None, ge=1, le=MAX_OUTPUT_TOKENS)
    max_tokens_verifier: int | None = Field(default=None, ge=1, le=MAX_OUTPUT_TOKENS)
    max_tokens_board: int | None = Field(default=None, ge=1, le=MAX_OUTPUT_TOKENS)
    max_tokens_memory: int | None = Field(default=None, ge=1, le=MAX_OUTPUT_TOKENS)
    max_tokens_verifier_high_stakes: int | None = Field(
        default=None, ge=1, le=MAX_OUTPUT_TOKENS
    )
    # Model spend caps in USD (#49), enforced in code and failing closed.
    # Days and months are counted in the owner's time zone (ADR 0010).
    llm_monthly_budget_usd: Decimal = Field(default=Decimal(20), ge=0, le=10_000)
    llm_daily_budget_usd: Decimal = Field(default=Decimal(5), ge=0, le=10_000)
    # Memory extraction's own monthly cap, per owner, so N owners can spend
    # N times it (Phase 13.2, #662; owner decision D9). Unset means no
    # extraction at all: it fails closed, so no model money is spent on
    # memory until the owner sets a number. Extraction also stops when the
    # memory role's spend this month reaches it; the two caps above still
    # apply to every call.
    memory_monthly_budget_usd: Decimal | None = Field(default=None, ge=0, le=10_000)

    # Fetched web pages' text and readings are dropped this many days after
    # the fetch; the row (sealed URL, status, size) stays as the record
    # (#269; privacy policy, "Keeping and deleting").
    web_page_retention_days: int = Field(default=30, ge=1, le=3650)

    # Decrypted memory vectors kept in each worker (Phase 13, ADR 0046
    # decision 10): one owner's matrix may not pass the first, all owners'
    # together not the second (least recently used dropped first). 160 MB
    # holds 50,000 vectors at 768 dims. Size to the box: owners x workers.
    memory_vector_owner_mb: int = Field(default=160, ge=8, le=4096)
    memory_vector_process_mb: int = Field(default=320, ge=8, le=16384)

    # --- Filing Engineering issues on GitHub (Phase 7 slice 2, ADR 0040) ---
    # Owner decisions (phase-07.md): the repository is set per instance and a
    # model never chooses it (decision 8); a fine-grained token for that one
    # repository with "Issues: read and write" only, in config only, never
    # stored or shown (decision 2, D3); only the instance operator files (D1).
    # Filing is off unless all three are set.
    engineering_repo: str | None = Field(
        default=None, pattern=r"^[A-Za-z0-9-]{1,39}/[A-Za-z0-9._-]{1,100}$"
    )
    github_token: SecretStr | None = None
    engineering_operator_id: uuid.UUID | None = None

    # --- Emergency calls (Phase 8, ADR 0038; owner decisions D4, D6) ---
    # "fake" records calls in memory (CI, evals, smoke); "twilio" places real
    # calls through the telephony egress purpose. Unset: no calls are placed
    # (the executor records "not_configured").
    telephony_provider: Literal["fake", "twilio"] | None = None
    twilio_account_sid: str | None = None  # AC + 32 hex
    twilio_api_key_sid: str | None = None  # SK + 32 hex (an API key, D6)
    twilio_api_key_secret: SecretStr | None = None
    twilio_from_number: str | None = None  # E.164
    # Defaults written into a new standing approval (the owner signs them).
    emergency_wait_minutes: int = Field(default=10, ge=1, le=24 * 60)
    emergency_max_per_day: int = Field(default=3, ge=1, le=10)
    emergency_min_gap_minutes: int = Field(default=15, ge=1, le=24 * 60)
    # Owner decision 2026-12-06 ("no telephony"): the alarm is repeated
    # pushes; phone calls stay built but are off unless turned on here.
    emergency_calls_enabled: bool = False
    # Developer tools (#378): the verifier eval spends real model budget, so
    # it shows and runs only on staging with this on. Off for owners.
    developer_tools: bool = False
    # Repeated emergency pushes a day, per owner (5, 15, 30 min, then hourly).
    emergency_push_max_per_day: int = Field(default=24, ge=1, le=48)

    # --- Backups (#150, ADR 0037). Unset: not monitored (e.g. staging). ---
    # status.json written by infra/laptop/backup-cycle.sh, mounted read-only.
    backup_status_path: str | None = None
    # A backup older than this is a finding (daily schedule plus slack).
    backup_max_age_hours: int = Field(default=36, ge=2, le=24 * 30)

    # --- Guardian monitor (#143, ADR 0036; owner decision D3, 2026-12-05) ---
    guardian_monitor_minutes: int = Field(default=5, ge=1, le=60)
    # How far back each pass looks (a rescan finds the same findings).
    guardian_lookback_hours: int = Field(default=48, ge=1, le=24 * 14)
    # Failed sign-ins or step-ups: this many within the window is a finding.
    guardian_failure_burst: int = Field(default=5, ge=2, le=1000)
    guardian_failure_minutes: int = Field(default=15, ge=1, le=24 * 60)
    # Scope-guard blocks: this many within the window is a finding.
    guardian_scope_burst: int = Field(default=3, ge=2, le=1000)
    guardian_scope_minutes: int = Field(default=60, ge=1, le=24 * 60)
    # Weekly report push: Monday from this hour, the owner's time (D5).
    guardian_report_hour: int = Field(default=8, ge=0, le=20)
    # --- Google, Gmail read-only (Phase 3 slice 3, ADR 0021). Off unless all
    # three are set. Nothing here assumes a host (ADR 0017): the redirect URI
    # is the app's own callback page on whatever origin serves it.
    google_client_id: str | None = None
    google_client_secret: SecretStr | None = None
    # Must be on one of JARVIS_ALLOWED_ORIGINS and end in /google-callback,
    # e.g. https://app.example.com/app/google-callback.
    google_redirect_uri: str | None = None
    # --- Federation (Phase 10, ADR 0034). Off unless set: the origin peers
    # reach this instance at (https://<host>, no path). The public agent card
    # is served only while it is set.
    federation_origin: str | None = None
    # The tailnet sidecar's outbound proxy (http://<private IPv4>:<port>):
    # the only route to a .ts.net peer. Unset = tailnet peers unreachable.
    federation_proxy: str | None = None
    # First sync: this many days of INBOX, at most this many messages.
    gmail_initial_days: int = Field(default=14, ge=1, le=90)
    gmail_initial_max: int = Field(default=200, ge=1, le=2000)
    gmail_sync_minutes: int = Field(default=15, ge=5, le=24 * 60)
    # The server ceiling on reader calls per owner per day in their time zone
    # (one model call per email). Each owner sets their own limit up to it
    # (#351; the owner's default is 40). Backlog (older than 48 hours) may
    # use half of it (#345). Defaults to the owner maximum, 200, so the
    # owner's setting is what applies unless an operator lowers it (#369).
    gmail_reader_daily_cap: int = Field(default=200, ge=0, le=1000)

    @field_validator(
        "database_url",
        "migration_database_url",
        "app_role_password",
        "audit_keys",
        "audit_checkpoint_path",
        "telephony_provider",
        "engineering_repo",
        "github_token",
        "engineering_operator_id",
        "twilio_account_sid",
        "twilio_api_key_sid",
        "twilio_api_key_secret",
        "twilio_from_number",
        "backup_status_path",
        "encryption_keys",
        "name_hash_keys",
        "bootstrap_token",
        "vapid_private_key",
        "anthropic_api_key",
        "redactor_url",
        "redactor_token",
        "embedder_url",
        "embedder_token",
        "google_client_id",
        "google_client_secret",
        "google_redirect_uri",
        "federation_origin",
        "federation_proxy",
        "model_router",
        "model_ceo",
        "model_department",
        "model_verifier",
        "model_verifier_high_stakes",
        "model_board",
        "model_memory",
        "memory_monthly_budget_usd",
        mode="before",
    )
    @classmethod
    def _empty_is_unset(cls, value: object) -> object:
        """Treat ``VAR=`` (empty) like an unset variable."""
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator(
        "llm_monthly_budget_usd",
        "llm_daily_budget_usd",
        "emergency_calls_enabled",
        "emergency_push_max_per_day",
        mode="before",
    )
    @classmethod
    def _empty_budget_is_default(cls, value: object, info: ValidationInfo) -> object:
        """``VAR=`` (empty, as Compose passes an unset variable) keeps the
        default (#291): never zero, never on, never an error."""
        if isinstance(value, str) and not value.strip():
            return cls.model_fields[info.field_name or ""].default
        return value

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        """Environment variables, then ``JARVIS_<NAME>_FILE`` secret files
        (#139). Setting both for one secret is refused by the file source."""
        return (
            init_settings,
            env_settings,
            SecretFileSource(settings_cls, prefix="JARVIS_"),
        )

    @model_validator(mode="after")
    def _guardian_windows_fit(self) -> Settings:
        """A burst is reported only once two of its windows are inside the
        lookback (ADR 0036), so a lookback that short would turn the burst
        rules off without a word."""
        widest = max(self.guardian_failure_minutes, self.guardian_scope_minutes)
        if (
            self.guardian_lookback_hours * 60
            <= 2 * widest + self.guardian_monitor_minutes
        ):
            msg = (
                "JARVIS_GUARDIAN_LOOKBACK_HOURS must be longer than twice the "
                "widest burst window plus the monitor interval"
            )
            raise ValueError(msg)
        return self

    def is_deployed(self) -> bool:
        """Staging/production, or running on Railway whatever the setting says."""
        return self.environment in DEPLOYED_ENVIRONMENTS or running_on_railway()

    def _check_trusted_proxies(self) -> None:
        """The "proxy" source needs exact addresses: a network or a wildcard would let
        any client in it choose its own rate-limit key (#201)."""
        if not self.trusted_proxies:
            msg = "JARVIS_CLIENT_IP_SOURCE=proxy needs JARVIS_TRUSTED_PROXIES"
            raise RuntimeError(msg)
        for value in self.trusted_proxies:
            try:
                ipaddress.ip_address(value)
            except ValueError:
                msg = "JARVIS_TRUSTED_PROXIES must list exact IP addresses"
                raise RuntimeError(msg) from None
        if len(self.trusted_proxies) > 1 and self.federation_proxy is None:
            # Review of #323: the federation node is told apart from the
            # phone node only by JARVIS_FEDERATION_PROXY's host, and it is
            # trusted on the federation paths alone. Without that setting a
            # second trusted proxy would be believed on every route, so
            # refuse to start (fail closed) rather than guess which it is.
            msg = (
                "JARVIS_TRUSTED_PROXIES lists more than one proxy: set "
                "JARVIS_FEDERATION_PROXY so the federation node is trusted "
                "only on the federation paths"
            )
            raise RuntimeError(msg)

    def client_ip_header(self) -> str | None:
        """The header that carries the client IP for rate limits (#15), or
        ``None`` to use the socket peer. Deployed apps on Railway sit behind
        its edge, which overwrites ``X-Real-IP`` on every request (ADR 0013).
        The laptop host (#136) uses the socket peer."""
        if self.client_ip_source in ("peer", "proxy"):
            return None  # proxy: see auth.ratelimit.client_key
        if self.client_ip_source == "x-real-ip":
            return "x-real-ip"
        return "x-real-ip" if self.is_deployed() else None

    def validate_for_environment(self) -> None:
        """Fail fast when a deployed environment is missing required config."""
        if running_on_railway() and self.environment not in DEPLOYED_ENVIRONMENTS:
            # A missing JARVIS_ENVIRONMENT would otherwise default to "local"
            # and skip every check below (fail open).
            msg = "JARVIS_ENVIRONMENT must be staging or production on Railway"
            raise RuntimeError(msg)
        if self.environment in DEPLOYED_ENVIRONMENTS:
            missing = [
                f"JARVIS_{name.upper()}"
                for name in ("database_url", "encryption_keys", "name_hash_keys")
                if getattr(self, name) is None
            ]
            if missing:
                msg = f"missing required settings: {', '.join(missing)}"
                raise RuntimeError(msg)
            if self.environment is Environment.PRODUCTION and self.developer_tools:
                # The verifier eval spends model budget (#378): never on.
                msg = "JARVIS_DEVELOPER_TOOLS must not be on in production"
                raise RuntimeError(msg)
            if self.rp_id == "localhost" or not self.allowed_origins:
                msg = "JARVIS_RP_ID and JARVIS_ALLOWED_ORIGINS must name the domain"
                raise RuntimeError(msg)
            if any(not o.startswith("https://") for o in self.allowed_origins):
                msg = "JARVIS_ALLOWED_ORIGINS must all be https:// when deployed"
                raise RuntimeError(msg)
            if not running_on_railway() and self.client_ip_source == "auto":
                # Off Railway nothing is known to overwrite X-Real-IP: a
                # guess either trusts a client-set header or puts every
                # client in one rate-limit bucket (#136).
                msg = "JARVIS_CLIENT_IP_SOURCE must be set explicitly off Railway"
                raise RuntimeError(msg)
        if self.client_ip_source == "proxy":
            self._check_trusted_proxies()
        if running_on_railway() and self.client_ip_source == "peer":
            # The socket peer on Railway is its edge: one bucket for everyone.
            msg = "JARVIS_CLIENT_IP_SOURCE=peer is wrong on Railway (peer = its edge)"
            raise RuntimeError(msg)
        if self.encryption_keys is not None:
            self.keyring()  # raises CryptoError if malformed
        if self.name_hash_keys is not None:
            self.name_hash_keyring()
        if self.audit_keys is not None:
            self.audit_keyring()
        if self.audit_checkpoint_path is not None and self.audit_keys is None:
            msg = "JARVIS_AUDIT_CHECKPOINT_PATH needs JARVIS_AUDIT_KEYS"
            raise RuntimeError(msg)
        if self.vapid_private_key is not None:
            # Fail fast on a malformed key or subject (lazy import: no cycle).
            from jarvis_core.push.webpush import Vapid

            Vapid(self.vapid_private_key.get_secret_value(), self.vapid_subject or "")
        if self.anthropic_api_key is not None:
            check_anthropic_key_shape(self.anthropic_api_key.get_secret_value())
        if self.anthropic_api_key is not None or self.is_deployed():
            # The SDK reads ANTHROPIC_* variables on its own (ADR 0007).
            check_no_anthropic_env()
        self._check_redactor()
        self._check_embedder()
        self.role_models()  # raises ValueError for an unpriced or empty model
        self._check_google()
        if self.federation_origin is not None:
            from jarvis_federation.card import check_origin

            try:
                check_origin(self.federation_origin)
            except ValueError as exc:
                raise RuntimeError(f"JARVIS_FEDERATION_ORIGIN: {exc}") from None
        if self.federation_proxy is not None:
            from jarvis_guardian import egress

            try:
                egress.federation_proxy_url(self.federation_proxy)
            except ValueError as exc:
                raise RuntimeError(f"JARVIS_FEDERATION_PROXY: {exc}") from None

    def github_configured(self) -> bool:
        """Whether Engineering items can be filed (repo, token, operator)."""
        return (
            self.engineering_repo is not None
            and self.github_token is not None
            and self.engineering_operator_id is not None
        )

    def google_configured(self) -> bool:
        """Whether the Gmail connection can be offered (all three set)."""
        return (
            self.google_client_id is not None
            and self.google_client_secret is not None
            and self.google_redirect_uri is not None
        )

    def _check_google(self) -> None:
        values = (
            self.google_client_id,
            self.google_client_secret,
            self.google_redirect_uri,
        )
        if all(v is None for v in values):
            return
        if any(v is None for v in values):
            msg = (
                "JARVIS_GOOGLE_CLIENT_ID, JARVIS_GOOGLE_CLIENT_SECRET and "
                "JARVIS_GOOGLE_REDIRECT_URI must be set together"
            )
            raise RuntimeError(msg)
        uri = self.google_redirect_uri or ""
        parts = urlsplit(uri)
        origin = f"{parts.scheme}://{parts.netloc}"
        if (
            parts.query
            or parts.fragment
            or not parts.path.endswith("/google-callback")
            or origin not in self.allowed_origins
        ):
            msg = (
                "JARVIS_GOOGLE_REDIRECT_URI must be <an allowed origin>/.../"
                "google-callback, with no query"
            )
            raise RuntimeError(msg)
        if self.is_deployed() and parts.scheme != "https":
            msg = "JARVIS_GOOGLE_REDIRECT_URI must be https:// when deployed"
            raise RuntimeError(msg)

    def _check_redactor(self) -> None:
        """Both redactor settings or neither (both when required); a usable
        URL; a long token."""
        if self.require_redactor and self.redactor_url is None:
            msg = "JARVIS_REQUIRE_REDACTOR is set: JARVIS_REDACTOR_URL is needed"
            raise RuntimeError(msg)
        if (self.redactor_url is None) != (self.redactor_token is None):
            msg = "JARVIS_REDACTOR_URL and JARVIS_REDACTOR_TOKEN go together"
            raise RuntimeError(msg)
        if self.redactor_url is not None and self.redactor_token is not None:
            from jarvis_core.llm.redactor_client import check_url

            try:
                check_url(self.redactor_url)
            except ValueError as exc:
                raise RuntimeError(str(exc)) from None
            if len(self.redactor_token.get_secret_value()) < 32:
                msg = "JARVIS_REDACTOR_TOKEN must be at least 32 characters"
                raise RuntimeError(msg)

    def _check_embedder(self) -> None:
        """Both embedder settings or neither; a usable URL; a long token."""
        if (self.embedder_url is None) != (self.embedder_token is None):
            msg = "JARVIS_EMBEDDER_URL and JARVIS_EMBEDDER_TOKEN go together"
            raise RuntimeError(msg)
        if self.embedder_url is not None and self.embedder_token is not None:
            from jarvis_core.memory.embedder_client import check_url

            try:
                check_url(self.embedder_url)
            except ValueError as exc:
                raise RuntimeError(str(exc)) from None
            if len(self.embedder_token.get_secret_value()) < 32:
                msg = "JARVIS_EMBEDDER_TOKEN must be at least 32 characters"
                raise RuntimeError(msg)

    def role_models(self) -> RoleModels:
        """Model and output cap for every role: defaults plus any overrides."""
        return RoleModels.with_overrides(
            {
                Role.ROUTER: self.model_router,
                Role.CEO: self.model_ceo,
                Role.DEPARTMENT: self.model_department,
                Role.VERIFIER: self.model_verifier,
                Role.VERIFIER_HIGH_STAKES: self.model_verifier_high_stakes,
                Role.BOARD: self.model_board,
                Role.MEMORY: self.model_memory,
            },
            {
                Role.ROUTER: self.max_tokens_router,
                Role.CEO: self.max_tokens_ceo,
                Role.DEPARTMENT: self.max_tokens_department,
                Role.VERIFIER: self.max_tokens_verifier,
                Role.VERIFIER_HIGH_STAKES: self.max_tokens_verifier_high_stakes,
                Role.BOARD: self.max_tokens_board,
                Role.MEMORY: self.max_tokens_memory,
            },
        )

    def keyring(self) -> Keyring:
        """Return the parsed encryption keyring."""
        if self.encryption_keys is None:
            msg = "JARVIS_ENCRYPTION_KEYS is not set"
            raise RuntimeError(msg)
        return _parse_keyring("JARVIS_ENCRYPTION_KEYS", self.encryption_keys)

    def reader_cap(self, owner_limit: int) -> int:
        """Emails an owner's reader may read per day (#351): their own
        limit (0 pauses reading), never above ``gmail_reader_daily_cap``."""
        return max(min(owner_limit, self.gmail_reader_daily_cap), 0)

    def jobs_on(self) -> bool:
        """Whether this process runs the job scheduler and worker."""
        if self.run_jobs is not None:
            return self.run_jobs
        return self.environment is not Environment.TEST

    def name_hash_keyring(self) -> Keyring:
        """Return the parsed name-hash keyring."""
        if self.name_hash_keys is None:
            msg = "JARVIS_NAME_HASH_KEYS is not set"
            raise RuntimeError(msg)
        return _parse_keyring("JARVIS_NAME_HASH_KEYS", self.name_hash_keys)

    def audit_keyring(self) -> Keyring | None:
        """The parsed audit keyring, or ``None`` when unset."""
        if self.audit_keys is None:
            return None
        return _parse_keyring("JARVIS_AUDIT_KEYS", self.audit_keys)

    def migration_sqlalchemy_url(self) -> str:
        """The URL migrations use: the owner's, else the app's."""
        if self.migration_database_url is not None:
            url = self.migration_database_url.get_secret_value()
            return normalise_database_url(url)
        return self.sqlalchemy_url()

    def sqlalchemy_url(self) -> str:
        """Return the database URL with the psycopg driver selected."""
        if self.database_url is None:
            msg = "JARVIS_DATABASE_URL is not set"
            raise RuntimeError(msg)
        return normalise_database_url(self.database_url.get_secret_value())

    def secret_values(self) -> list[str]:
        """Return every secret value so the log redactor can mask it."""
        values: list[str] = []
        for name in type(self).model_fields:
            value = getattr(self, name)
            if isinstance(value, SecretStr):
                raw = value.get_secret_value()
                if raw:
                    values.append(raw)
            elif isinstance(value, dict):
                values.extend(
                    v.get_secret_value()
                    for v in value.values()
                    if isinstance(v, SecretStr)
                )
        for ring in (self.encryption_keys, self.name_hash_keys, self.audit_keys):
            if ring is None:
                continue
            # Also mask each individual key, not just the whole env value.
            for item in ring.get_secret_value().split(","):
                values.append(item.strip().partition(":")[2])
        return values


DEPLOYED_ENVIRONMENTS = frozenset({Environment.STAGING, Environment.PRODUCTION})
_RAILWAY_MARKERS = (
    "RAILWAY_ENVIRONMENT_NAME",
    "RAILWAY_ENVIRONMENT",
    "RAILWAY_PROJECT_ID",
)


def _parse_keyring(variable: str, value: SecretStr) -> Keyring:
    """Parse a keyring variable; a parse error names the variable (never the
    value), so a failed deploy says which one to fix (#72)."""
    try:
        return Keyring.from_env_value(value.get_secret_value())
    except CryptoError as exc:
        # The guardian's messages carry no key material.
        raise CryptoError(f"{variable}: {exc}") from None


def check_anthropic_key_shape(key: str) -> None:
    """Refuse a value that can't be a standard Anthropic API key.

    Admin keys (``sk-ant-admin...``) manage the whole organization and are
    refused outright. The message never includes the value.
    """
    if key != key.strip() or any(c.isspace() for c in key):
        msg = "JARVIS_ANTHROPIC_API_KEY contains whitespace"
        raise RuntimeError(msg)
    if key.startswith("sk-ant-admin"):
        msg = "JARVIS_ANTHROPIC_API_KEY is an admin key; use a standard API key"
        raise RuntimeError(msg)
    if not key.startswith("sk-ant-") or len(key) < 40:
        msg = "JARVIS_ANTHROPIC_API_KEY does not look like an Anthropic API key"
        raise RuntimeError(msg)


def running_on_railway() -> bool:
    """Whether Railway injected its runtime variables (it always does)."""
    return any(os.environ.get(name) for name in _RAILWAY_MARKERS)


def normalise_database_url(url: str) -> str:
    """Map ``postgres://`` / ``postgresql://`` to ``postgresql+psycopg://``."""
    for prefix in ("postgres://", "postgresql://"):
        if url.startswith(prefix):
            return "postgresql+psycopg://" + url.removeprefix(prefix)
    return url


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return the process-wide settings (read once)."""
    return Settings()
