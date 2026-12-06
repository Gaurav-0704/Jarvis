"""Push subscription endpoints for the current device (issue #32)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field

from jarvis_core import audit
from jarvis_core.auth.deps import (
    CurrentPrincipal,
    DbSession,
    SettingsDep,
    require_principal,
)
from jarvis_core.push import service
from jarvis_core.push.webpush import WebPushError

router = APIRouter(
    prefix="/push", tags=["push"], dependencies=[Depends(require_principal)]
)

B64U = Annotated[
    str, Field(min_length=1, max_length=200, pattern=r"^[A-Za-z0-9_-]+=*$")
]


class PushConfigOut(BaseModel):
    """Public VAPID key (null when push isn't configured) and this device's
    push status. ``endpoint_sha256`` lets the app tell whether the browser's
    current subscription is the one the server holds (it re-sends it when
    they differ); the endpoint itself is never returned."""

    public_key: str | None
    subscribed: bool
    endpoint_sha256: str | None = None
    last_delivered_at: datetime | None = None
    failing: bool = False


class SubscriptionKeys(BaseModel):
    """Keys from the browser's PushSubscription."""

    p256dh: B64U
    auth: B64U


class SubscriptionIn(BaseModel):
    """A browser PushSubscription (``toJSON()`` shape)."""

    endpoint: Annotated[str, Field(min_length=1, max_length=2048)]
    keys: SubscriptionKeys


class SendOut(BaseModel):
    """Delivery counts, and what happened for the device that asked:
    ``sent`` (the push service accepted it), ``failed``, ``removed`` (the
    push service no longer knows this device: turn notifications on again)
    or ``none`` (this device isn't subscribed)."""

    sent: int
    failed: int
    removed: int
    this_device: Literal["sent", "failed", "removed", "none"] = "none"


def _not_configured() -> HTTPException:
    return HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "push_not_configured")


@router.get("/config")
def push_config(
    principal: CurrentPrincipal, db: DbSession, settings: SettingsDep
) -> PushConfigOut:
    """What the app needs to subscribe this device."""
    try:
        public_key: str | None = service.vapid_from(settings).public_key
    except service.PushNotConfiguredError:
        public_key = None
    device = service.device_status(
        db, owner_id=principal.user_id, device_id=principal.device_id
    )
    return PushConfigOut(
        public_key=public_key,
        subscribed=device.subscribed,
        endpoint_sha256=device.endpoint_sha256,
        last_delivered_at=device.last_delivered_at,
        failing=device.failing,
    )


@router.put("/subscription", status_code=status.HTTP_204_NO_CONTENT)
def put_subscription(
    body: SubscriptionIn,
    principal: CurrentPrincipal,
    db: DbSession,
    settings: SettingsDep,
) -> None:
    """Store this device's subscription (replaces any previous one)."""
    try:
        service.vapid_from(settings)
        service.subscribe(
            db,
            settings,
            owner_id=principal.user_id,
            device_id=principal.device_id,
            data=service.SubscriptionData(
                endpoint=body.endpoint, p256dh=body.keys.p256dh, auth=body.keys.auth
            ),
        )
    except service.PushNotConfiguredError:
        raise _not_configured() from None
    except (service.InvalidSubscriptionError, WebPushError):
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST, "invalid_subscription"
        ) from None
    audit.append(
        db,
        owner_id=principal.user_id,
        actor=principal.actor,
        action="push.subscribe",
        target=f"device:{principal.device_id}",
    )


@router.delete("/subscription", status_code=status.HTTP_204_NO_CONTENT)
def delete_subscription(principal: CurrentPrincipal, db: DbSession) -> None:
    """Stop push notifications on this device."""
    service.unsubscribe(db, owner_id=principal.user_id, device_id=principal.device_id)
    audit.append(
        db,
        owner_id=principal.user_id,
        actor=principal.actor,
        action="push.unsubscribe",
        target=f"device:{principal.device_id}",
    )


@router.post("/test")
def send_test(
    principal: CurrentPrincipal, db: DbSession, settings: SettingsDep
) -> SendOut:
    """Send the fixed test notification to all of the owner's devices."""
    try:
        result = service.send(
            db,
            settings,
            owner_id=principal.user_id,
            kind=service.Kind.TEST,
            now=datetime.now(UTC),
        )
    except service.PushNotConfiguredError:
        raise _not_configured() from None
    audit.append(
        db,
        owner_id=principal.user_id,
        actor=principal.actor,
        action="push.test",
        target=f"owner:{principal.user_id}",
        details={
            "sent": result.sent,
            "failed": result.failed,
            "removed": result.removed,
        },
    )
    this = result.by_device.get(principal.device_id, "none")
    return SendOut(
        sent=result.sent,
        failed=result.failed,
        removed=result.removed,
        this_device=this,  # type: ignore[arg-type]
    )
