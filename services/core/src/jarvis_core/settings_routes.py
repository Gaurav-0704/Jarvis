"""Owner settings endpoints, including the kill switch (issue #11).

The kill switch toggle deliberately does **not** go through the policy gate
(ADR 0002, decision 7): with the switch on the gate denies everything, so a
gated toggle could never be turned off again.
"""

from __future__ import annotations

import zoneinfo
from decimal import Decimal
from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    Field,
    StringConstraints,
    model_validator,
)
from sqlalchemy import select

from jarvis_core import audit, plan_cost
from jarvis_core.audit import ref
from jarvis_core.auth.deps import (
    CurrentPrincipal,
    DbSession,
    SettingsDep,
    require_principal,
)
from jarvis_core.auth.service import end_kept_sessions, require_recent_auth
from jarvis_core.db.models import (
    DEFAULT_ASSISTANT_NAME,
    DEFAULT_EMAIL_DAILY_LIMIT,
    DEFAULT_TIME_ZONE,
    MAX_CONFIRM_ABOVE_USD,
    MAX_EMAIL_DAILY_LIMIT,
    UserSettings,
)

router = APIRouter(
    prefix="/settings", tags=["settings"], dependencies=[Depends(require_principal)]
)


class SettingsOut(BaseModel):
    """The owner's settings."""

    assistant_name: str
    kill_switch: bool
    time_zone: str = DEFAULT_TIME_ZONE

    @classmethod
    def of(cls, row: UserSettings) -> SettingsOut:
        """From the stored row."""
        return cls(
            assistant_name=row.assistant_name,
            kill_switch=row.kill_switch,
            time_zone=row.time_zone,
        )


class KillSwitchIn(BaseModel):
    """Turn the kill switch on or off."""

    enabled: bool


# LOCK_ORDER: a transaction that locks the owner's settings row and writes
# the activity log locks the row first. The audit append takes a per-owner
# advisory lock held to commit; the Daily thread's job (daily.daily_task)
# locks the row and then appends, so a route that appended first and then
# locked the row deadlocked with it (#658).


def _settings_row(db: DbSession, principal: CurrentPrincipal) -> UserSettings:
    """The owner's row, created on first write. A newly created row starts
    with the kill switch ON, matching the gate's fail-closed reading of a
    missing row; the write that follows sets the requested value."""
    row = db.scalar(
        select(UserSettings)
        .where(UserSettings.owner_id == principal.user_id)
        .with_for_update()
    )
    if row is None:
        row = UserSettings(owner_id=principal.user_id, kill_switch=True)
        db.add(row)
        db.flush()
    return row


@router.get("")
def get_settings(principal: CurrentPrincipal, db: DbSession) -> SettingsOut:
    """Read settings. Never creates a row (a missing row reads as kill switch
    on, exactly as the policy gate treats it)."""
    row = db.scalar(
        select(UserSettings).where(UserSettings.owner_id == principal.user_id)
    )
    if row is None:
        return SettingsOut(assistant_name=DEFAULT_ASSISTANT_NAME, kill_switch=True)
    return SettingsOut.of(row)


@router.put("/kill-switch")
def set_kill_switch(
    body: KillSwitchIn,
    principal: CurrentPrincipal,
    db: DbSession,
    settings: SettingsDep,
) -> SettingsOut:
    """Turn the kill switch on (deny every gated action) or off. Audited.

    Turning it **on** never needs step-up: stopping things must be easy.
    Turning it **off** needs a recent passkey proof, so a stolen session token
    can't re-enable agents.
    """
    if not body.enabled:
        require_recent_auth(settings, principal)
    # The settings row first, then anything that writes the activity log:
    # the same order as every other writer of this row (LOCK_ORDER).
    row = _settings_row(db, principal)
    if body.enabled:
        # Kept sessions end with the kill switch (ADR 0041): a lost phone
        # signed in for days is what it is for.
        end_kept_sessions(db, principal, reason="kill_switch")
    previous = row.kill_switch
    row.kill_switch = body.enabled
    db.flush()
    audit.append(
        db,
        owner_id=principal.user_id,
        actor=principal.actor,
        action="settings.kill_switch.on"
        if body.enabled
        else "settings.kill_switch.off",
        target="settings:kill_switch",
        details={"previous": previous, "device": ref(principal.device_id)},
    )
    return SettingsOut.of(row)


# Letters (any script), digits, spaces and . ' - only: the name is shown to
# the owner and, from Phase 2, placed in prompts as *data*. Restricting the
# character set keeps markup, braces, colons and newlines (common prompt-
# injection carriers) out of it entirely. 1-64 characters, trimmed.
# Explicit Unicode classes, no \w (which would also admit joiners such as
# U+200C/U+200D): letters and digits, combining marks (needed by scripts like
# Devanagari) inside, plus space . ' -. Starts with a letter or digit, ends
# with a letter, mark or digit. Mirrored exactly in apps/mobile/src/settings.ts.
# (pydantic's Rust regex has no lookahead; the length limit is separate.)
ASSISTANT_NAME_PATTERN = r"^[\p{L}\p{N}](?:[\p{L}\p{M}\p{N} .'-]*[\p{L}\p{M}\p{N}])?$"

# Phone keyboards' "smart punctuation" types a curly apostrophe (U+2019) for '
# and an en or em dash for - (#528).
# Only typographic forms of characters the rule already allows are mapped;
# quotes stay refused (the rule allows none). Mirrored in
# apps/mobile/src/settings.ts.
_PLAIN_PUNCTUATION = str.maketrans(
    {
        "\u2018": "'",  # left single quotation mark
        "\u2019": "'",  # right single quotation mark (the iOS apostrophe)
        "\u201b": "'",  # single high-reversed-9 quotation mark
        "\u02bc": "'",  # modifier letter apostrophe
        "\u2010": "-",  # hyphen
        "\u2011": "-",  # non-breaking hyphen
        "\u2013": "-",  # en dash
        "\u2014": "-",  # em dash
    }
)


def plain_punctuation(value: object) -> object:
    """Typographic apostrophes and dashes as their ASCII forms (#528)."""
    return value.translate(_PLAIN_PUNCTUATION) if isinstance(value, str) else value


# A name under the rule above: the assistant's, and a linking device's.
# The mapping is listed last so it wraps the constrained string and runs first:
# placed before StringConstraints, pydantic would check the length on the
# unstripped value (#528 review).
NameUnderRule = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True,
        min_length=1,
        max_length=64,
        pattern=ASSISTANT_NAME_PATTERN,
    ),
    BeforeValidator(plain_punctuation),
]


# IANA zone names only, such as America/New_York or UTC. Checked against
# the installed time zone database, not just this shape.
TIME_ZONE_PATTERN = r"^[A-Za-z]+(?:/[A-Za-z0-9_+-]+){0,2}$"


def _known_zone(name: str | None) -> str | None:
    if name is None:
        return None
    if name not in zoneinfo.available_timezones():
        msg = "unknown time zone"
        raise ValueError(msg)
    return name


class SettingsPatch(BaseModel):
    """Change owner settings: assistant name and/or time zone."""

    assistant_name: NameUnderRule | None = None
    time_zone: Annotated[
        str | None,
        StringConstraints(max_length=64, pattern=TIME_ZONE_PATTERN),
        AfterValidator(_known_zone),
    ] = None

    @model_validator(mode="after")
    def _something(self) -> SettingsPatch:
        if self.assistant_name is None and self.time_zone is None:
            msg = "nothing to change"
            raise ValueError(msg)
        return self


@router.patch("")
def update_settings(
    body: SettingsPatch,
    principal: CurrentPrincipal,
    db: DbSession,
    settings: SettingsDep,
) -> SettingsOut:
    """Rename the assistant and/or set the time zone. Each change is
    audited. Never touches the kill switch (a newly created row starts with
    it ON, as the gate assumes for a missing row).

    Changing the time zone needs a recent passkey: the daily spend cap is
    counted in the owner's day, so a stolen session could otherwise reopen
    it by moving to a zone whose day just began (#64 review, finding 8)."""
    row = _settings_row(db, principal)
    if body.time_zone is not None and body.time_zone != row.time_zone:
        require_recent_auth(settings, principal)
    if body.assistant_name is not None and body.assistant_name != row.assistant_name:
        previous = row.assistant_name
        row.assistant_name = body.assistant_name
        db.flush()
        audit.append(
            db,
            owner_id=principal.user_id,
            actor=principal.actor,
            action="settings.assistant_name",
            target="settings:assistant_name",
            details={"from": previous, "to": body.assistant_name},
        )
    if body.time_zone is not None and body.time_zone != row.time_zone:
        previous = row.time_zone
        row.time_zone = body.time_zone
        db.flush()
        audit.append(
            db,
            owner_id=principal.user_id,
            actor=principal.actor,
            action="settings.time_zone",
            target="settings:time_zone",
            details={"from": previous, "to": body.time_zone},
        )
    return SettingsOut.of(row)


# --- stop all outbound (#70) -----------------------------------------------------


class OutboundOut(BaseModel):
    """Whether the executor refuses every action."""

    stopped: bool


class OutboundIn(BaseModel):
    """Stop (or resume) everything leaving the system."""

    stopped: bool


@router.get("/outbound")
def get_outbound(principal: CurrentPrincipal, db: DbSession) -> OutboundOut:
    """Read the switch. A missing settings row reads as stopped (fail closed,
    as the executor treats it)."""
    row = db.scalar(
        select(UserSettings).where(UserSettings.owner_id == principal.user_id)
    )
    return OutboundOut(stopped=True if row is None else row.outbound_stopped)


@router.put("/outbound")
def set_outbound(
    body: OutboundIn, principal: CurrentPrincipal, db: DbSession, settings: SettingsDep
) -> OutboundOut:
    """Stop all outbound (no step-up: stopping must be easy) or resume it
    (needs a recent passkey proof). Agents keep working while it's on; the
    executor refuses every action, owner-alarm kinds included. Audited."""
    if not body.stopped:
        require_recent_auth(settings, principal)
    row = _settings_row(db, principal)  # before the activity log (LOCK_ORDER)
    if body.stopped:
        # Stopping everything also ends kept sessions (ADR 0041), as the kill
        # switch does: both are what the owner presses when something is wrong.
        end_kept_sessions(db, principal, reason="outbound_stopped")
    previous = row.outbound_stopped
    row.outbound_stopped = body.stopped
    db.flush()
    audit.append(
        db,
        owner_id=principal.user_id,
        actor=principal.actor,
        action="settings.outbound.stop" if body.stopped else "settings.outbound.resume",
        target="settings:outbound",
        details={"previous": previous, "device": ref(principal.device_id)},
    )
    return OutboundOut(stopped=row.outbound_stopped)


# --- email reading limit (#351) --------------------------------------------------


class EmailReadingOut(BaseModel):
    """How many emails the reader may read per day. ``effective`` is the
    owner's limit, never above the server's ceiling."""

    daily_limit: int
    server_cap: int
    effective: int


class EmailReadingIn(BaseModel):
    """Set the daily limit: 0 pauses reading (mail waits, nothing is lost)."""

    daily_limit: Annotated[int, Field(ge=0, le=MAX_EMAIL_DAILY_LIMIT)]


def _email_reading(limit: int, settings: SettingsDep) -> EmailReadingOut:
    return EmailReadingOut(
        daily_limit=limit,
        server_cap=settings.gmail_reader_daily_cap,
        effective=settings.reader_cap(limit),
    )


@router.get("/email")
def get_email_reading(
    principal: CurrentPrincipal, db: DbSession, settings: SettingsDep
) -> EmailReadingOut:
    """The owner's email reading limit. Never creates a row."""
    limit = db.scalar(
        select(UserSettings.email_daily_limit).where(
            UserSettings.owner_id == principal.user_id
        )
    )
    return _email_reading(
        DEFAULT_EMAIL_DAILY_LIMIT if limit is None else limit, settings
    )


@router.put("/email")
def set_email_reading(
    body: EmailReadingIn,
    principal: CurrentPrincipal,
    db: DbSession,
    settings: SettingsDep,
) -> EmailReadingOut:
    """Set how many emails the reader may read per day. Audited.

    Raising it needs a recent passkey: each email is one model call, so a
    stolen session could otherwise raise the owner's spend. Lowering it, or
    pausing, never does: stopping things must be easy."""
    row = _settings_row(db, principal)
    previous = row.email_daily_limit
    if body.daily_limit > previous:
        require_recent_auth(settings, principal)
    if body.daily_limit != previous:
        row.email_daily_limit = body.daily_limit
        db.flush()
        audit.append(
            db,
            owner_id=principal.user_id,
            actor=principal.actor,
            action="settings.email_daily_limit",
            target="settings:email_daily_limit",
            details={
                "from": previous,
                "to": body.daily_limit,
                "server_cap": settings.gmail_reader_daily_cap,
            },
        )
    return _email_reading(row.email_daily_limit, settings)


class SpendingOut(BaseModel):
    """The ask-first amount (ADR 0043 D4): a turn estimated above it waits
    for the owner's "Go ahead". USD as a string, to the cent."""

    confirm_above_usd: str
    default_usd: str
    is_default: bool


class SpendingIn(BaseModel):
    """Set the ask-first amount, or null for the default."""

    confirm_above_usd: (
        Annotated[
            Decimal,
            Field(ge=0, le=MAX_CONFIRM_ABOVE_USD, max_digits=6, decimal_places=2),
        ]
        | None
    )


def _spending(value: Decimal | None) -> SpendingOut:
    return SpendingOut(
        confirm_above_usd=plan_cost.dollars(
            plan_cost.DEFAULT_CONFIRM_ABOVE_USD if value is None else value
        ),
        default_usd=plan_cost.dollars(plan_cost.DEFAULT_CONFIRM_ABOVE_USD),
        is_default=value is None,
    )


@router.get("/spending")
def get_spending(principal: CurrentPrincipal, db: DbSession) -> SpendingOut:
    """The owner's ask-first amount. Never creates a row."""
    value = db.scalar(
        select(UserSettings.confirm_above_usd).where(
            UserSettings.owner_id == principal.user_id
        )
    )
    return _spending(value)


@router.put("/spending")
def set_spending(
    body: SpendingIn,
    principal: CurrentPrincipal,
    db: DbSession,
    settings: SettingsDep,
) -> SpendingOut:
    """Set the ask-first amount. Audited.

    Raising it needs a recent passkey, as raising the email limit does: a
    stolen session could otherwise let turns spend more without asking.
    Lowering it never does: asking more often must be easy."""
    row = _settings_row(db, principal)
    default = plan_cost.DEFAULT_CONFIRM_ABOVE_USD
    previous = row.confirm_above_usd
    before = default if previous is None else previous
    after = default if body.confirm_above_usd is None else body.confirm_above_usd
    if after > before:
        require_recent_auth(settings, principal)
    if body.confirm_above_usd != previous:
        row.confirm_above_usd = body.confirm_above_usd
        db.flush()
        audit.append(
            db,
            owner_id=principal.user_id,
            actor=principal.actor,
            action="settings.confirm_above_usd",
            target="settings:confirm_above_usd",
            details={
                "from": plan_cost.dollars(before),
                "to": plan_cost.dollars(after),
            },
        )
    return _spending(row.confirm_above_usd)
