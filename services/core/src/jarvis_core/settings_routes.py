"""Owner settings endpoints, including the kill switch (issue #11).

The kill switch toggle deliberately does **not** go through the policy gate
(ADR 0002, decision 7): with the switch on the gate denies everything, so a
gated toggle could never be turned off again.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import select

from jarvis_core import audit
from jarvis_core.auth.deps import (
    CurrentPrincipal,
    DbSession,
    SettingsDep,
    require_principal,
)
from jarvis_core.auth.service import require_recent_auth
from jarvis_core.db.models import DEFAULT_ASSISTANT_NAME, UserSettings

router = APIRouter(
    prefix="/settings", tags=["settings"], dependencies=[Depends(require_principal)]
)


class SettingsOut(BaseModel):
    """The owner's settings."""

    assistant_name: str
    kill_switch: bool


class KillSwitchIn(BaseModel):
    """Turn the kill switch on or off."""

    enabled: bool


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
    return SettingsOut(assistant_name=row.assistant_name, kill_switch=row.kill_switch)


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
    row = _settings_row(db, principal)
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
        details={"previous": previous, "device": str(principal.device_id)},
    )
    return SettingsOut(assistant_name=row.assistant_name, kill_switch=row.kill_switch)
