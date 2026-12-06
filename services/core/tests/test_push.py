"""Web Push (issue #32): crypto vectors, endpoint allowlist, API, reminders."""

from __future__ import annotations

import json
import os
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
from pydantic import SecretStr
from signing_client import SigningTestClient as TestClient
from softauthn import issue_session
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from jarvis_core.app import create_app
from jarvis_core.db.models import (
    Approval,
    AuditLogEntry,
    AuthSession,
    Device,
    PushSubscription,
    User,
    UserSettings,
)
from jarvis_core.push import service
from jarvis_core.push.webpush import (
    Vapid,
    WebPushError,
    b64u_decode,
    b64u_encode,
    encrypt,
)
from jarvis_core.settings import Settings
from jarvis_guardian import egress
from jarvis_guardian.crypto import generate_key

# --- RFC 8291 Appendix A ------------------------------------------------------

RFC_PLAINTEXT = b"When I grow up, I want to be a watermelon"
RFC_AS_PRIVATE = "yfWPiYE-n46HLnH0KqZOF1fJJU3MYrct3AELtAQ-oRw"
RFC_UA_PUBLIC = (
    "BCVxsr7N_eNgVRqvHtD0zTZsEc6-VV-JvLexhqUzORcxaOzi6-AYWXvTBHm4bjyPjs7Vd8pZGH6S"
    "RpkNtoIAiw4"
)
RFC_AUTH = "BTBZMqHH6r4Tts7J_aSIgg"
RFC_SALT = "DGv6ra1nlYgDCS1FRnbzlw"
RFC_BODY = (
    "DGv6ra1nlYgDCS1FRnbzlwAAEABBBP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27mlmlMoZIIgDll6e3vCYLo"
    "cInmYWAmS6TlzAC8wEqKK6PBru3jl7A_yl95bQpu6cVPTpK4Mqgkf1CXztLVBSt2Ks3oZwbuwXPXLWyouB"
    "WLVWGNWQexSgSxsj_Qulcy4a-fN"
)


def test_rfc8291_test_vector() -> None:
    as_private = ec.derive_private_key(
        int.from_bytes(b64u_decode(RFC_AS_PRIVATE), "big"), ec.SECP256R1()
    )
    body = encrypt(
        RFC_PLAINTEXT,
        b64u_decode(RFC_UA_PUBLIC),
        b64u_decode(RFC_AUTH),
        as_private=as_private,
        salt=b64u_decode(RFC_SALT),
    )
    assert body == b64u_decode(RFC_BODY)


@pytest.mark.parametrize(
    ("ua_public", "auth"),
    [
        (b"\x04" + b"\x00" * 64, os.urandom(16)),
        (b"\x02" + os.urandom(32), os.urandom(16)),
        (None, b"short"),
    ],
)
def test_encrypt_rejects_bad_keys(ua_public: bytes | None, auth: bytes) -> None:
    key = ua_public or ec.generate_private_key(
        ec.SECP256R1()
    ).public_key().public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
    )
    with pytest.raises(WebPushError):
        encrypt(b"x", key, auth)


def test_vapid_jwt_is_valid_es256() -> None:
    vapid = Vapid(Vapid.generate(), "https://app.example.test")
    header = vapid.authorization(
        "https://fcm.googleapis.com/fcm/send/abc", now=1_000_000
    )
    token = header.split("t=")[1].split(",")[0]
    k = header.split("k=")[1]
    assert k == vapid.public_key
    head_b64, claims_b64, sig_b64 = token.split(".")
    claims = json.loads(b64u_decode(claims_b64))
    assert claims == {
        "aud": "https://fcm.googleapis.com",
        "exp": 1_000_000 + 43200,
        "sub": "https://app.example.test",
    }
    assert json.loads(b64u_decode(head_b64)) == {"typ": "JWT", "alg": "ES256"}
    sig = b64u_decode(sig_b64)
    der = encode_dss_signature(
        int.from_bytes(sig[:32], "big"), int.from_bytes(sig[32:], "big")
    )
    pub = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), b64u_decode(k))
    pub.verify(der, f"{head_b64}.{claims_b64}".encode(), ec.ECDSA(hashes.SHA256()))


@pytest.mark.parametrize("subject", ["", "admin@example.com", "http://x.test"])
def test_vapid_subject_validated(subject: str) -> None:
    with pytest.raises(WebPushError):
        Vapid(Vapid.generate(), subject)


# --- endpoint allowlist (SSRF guard) ------------------------------------------


@pytest.mark.parametrize(
    "endpoint",
    [
        "https://fcm.googleapis.com/fcm/send/abc",
        "https://updates.push.services.mozilla.com/wpush/v2/abc",
        "https://web.push.apple.com/abc",
        "https://wns2-par02p.notify.windows.com/w/?token=abc",
    ],
)
def test_known_push_services_allowed(endpoint: str) -> None:
    service.check_endpoint(endpoint)


@pytest.mark.parametrize(
    "endpoint",
    [
        "http://fcm.googleapis.com/fcm/send/abc",
        "https://fcm.googleapis.com:8443/x",
        "https://fcm.googleapis.com.evil.test/x",
        "https://evilpush.apple.com/x",
        "https://user:pw@fcm.googleapis.com/x",
        "https://169.254.169.254/latest/meta-data",
        "https://localhost/x",
        "https://core.railway.internal/x",
        "file:///etc/passwd",
    ],
)
def test_other_endpoints_rejected(endpoint: str) -> None:
    with pytest.raises(service.InvalidSubscriptionError):
        service.check_endpoint(endpoint)


def test_payloads_are_fixed_and_contentless() -> None:
    """Pushes cross third-party services: only fixed titles, no data."""
    assert {k.value for k in service.Kind} == {
        "approval_waiting",
        "test",
        "budget_warning",
        "budget_stopped",
        "morning_brief",
        "nudge",
        "evening_wrap_up",
        "audit_alert",
        "security_alert",
        "security_report",
        "egress_blocked",
        "google_disconnected",
        "emergency_alert",
    }
    for kind in service.Kind:
        body = json.loads(service.payload(kind))
        # A fixed tag only on the repeated emergency alert (2026-12-06).
        tag = {"tag"} if kind is service.Kind.EMERGENCY_ALERT else set()
        assert set(body) == {"title", "body", "url"} | tag
        assert body["url"].startswith("/")
    assert json.loads(service.payload(service.Kind.EMERGENCY_ALERT))["tag"] == (
        "emergency-alert"
    )


# --- API ------------------------------------------------------------------------


def _browser_subscription() -> tuple[dict[str, Any], ec.EllipticCurvePrivateKey, bytes]:
    ua = ec.generate_private_key(ec.SECP256R1())
    auth = os.urandom(16)
    p256dh = ua.public_key().public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
    )
    sub = {
        "endpoint": f"https://fcm.googleapis.com/fcm/send/{uuid.uuid4()}",
        "keys": {"p256dh": b64u_encode(p256dh), "auth": b64u_encode(auth)},
    }
    return sub, ua, auth


@pytest.fixture
def push_settings(app_settings: Settings) -> Settings:
    return app_settings.model_copy(
        update={
            "encryption_keys": SecretStr("k1:" + generate_key()),
            "vapid_private_key": SecretStr(Vapid.generate()),
            "vapid_subject": "https://app.example.test",
        }
    )


@pytest.fixture
def push_client(push_settings: Settings, clean_accounts: None) -> Iterator[TestClient]:
    app = create_app(push_settings)
    with TestClient(app) as c:
        yield c
    app.state.engine.dispose()


def _owner(
    engine: Engine, settings: Settings, devices: int = 1
) -> tuple[uuid.UUID, list[uuid.UUID], dict[str, str]]:
    with Session(engine) as db, db.begin():
        uid = uuid.uuid4()
        db.add(User(id=uid, owner_id=uid, display_name="Owner"))
        db.flush()
        db.add(UserSettings(owner_id=uid, kill_switch=False))
        made = []
        for _ in range(devices):
            d = Device(
                owner_id=uid, name="d", credential_id=os.urandom(16), public_key=b"k"
            )
            db.add(d)
            db.flush()
            made.append(d)
        token = issue_session(db, settings, made[0]).token
        return uid, [d.id for d in made], {"Authorization": f"Bearer {token}"}


def test_push_off_without_vapid(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    _, _, h = _owner(migrated_engine, app_settings)
    assert client.get("/push/config", headers=h).json() == {
        "public_key": None,
        "subscribed": False,
        "endpoint_sha256": None,
        "last_delivered_at": None,
        "failing": False,
    }
    sub, _, _ = _browser_subscription()
    assert client.put("/push/subscription", json=sub, headers=h).status_code == 503
    assert client.post("/push/test", headers=h).status_code == 503


def test_subscribe_stores_encrypted_and_test_push_decrypts(
    push_client: TestClient,
    migrated_engine: Engine,
    push_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    uid, _, h = _owner(migrated_engine, push_settings)
    config = push_client.get("/push/config", headers=h).json()
    assert config["public_key"] and config["subscribed"] is False
    sub, _ua, _auth = _browser_subscription()
    assert push_client.put("/push/subscription", json=sub, headers=h).status_code == 204
    assert push_client.get("/push/config", headers=h).json()["subscribed"] is True

    with Session(migrated_engine) as db:
        row = db.scalars(
            select(PushSubscription).where(PushSubscription.owner_id == uid)
        ).one()
    assert (
        sub["endpoint"] not in row.data_enc and sub["keys"]["auth"] not in row.data_enc
    )

    sent: list[tuple[str, dict[str, str], bytes]] = []

    def fake_transport(e: str, hd: dict[str, str], b: bytes) -> int:
        sent.append((e, hd, b))
        return 201

    monkeypatch.setattr(service, "http_transport", fake_transport)
    r = push_client.post("/push/test", headers=h)
    assert r.json() == {"sent": 1, "failed": 0, "removed": 0, "this_device": "sent"}
    endpoint, headers, body = sent[0]
    assert endpoint == sub["endpoint"]
    assert headers["Content-Encoding"] == "aes128gcm" and headers[
        "Authorization"
    ].startswith("vapid t=")
    assert b"Test notification" not in body  # encrypted on the wire


@pytest.mark.parametrize(
    "mutate",
    [
        lambda s: s.update(endpoint="https://evil.test/x"),
        lambda s: s.update(endpoint="http://fcm.googleapis.com/x"),
        lambda s: s["keys"].update(auth="AAAA"),
        lambda s: s["keys"].update(p256dh="not base64!"),
    ],
)
def test_bad_subscription_rejected(
    push_client: TestClient,
    migrated_engine: Engine,
    push_settings: Settings,
    mutate: Any,
) -> None:
    _, _, h = _owner(migrated_engine, push_settings)
    sub, _, _ = _browser_subscription()
    mutate(sub)
    assert push_client.put("/push/subscription", json=sub, headers=h).status_code in (
        400,
        422,
    )


def test_gone_subscription_is_removed(
    push_client: TestClient,
    migrated_engine: Engine,
    push_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    uid, _, h = _owner(migrated_engine, push_settings)
    sub, _, _ = _browser_subscription()
    push_client.put("/push/subscription", json=sub, headers=h)
    monkeypatch.setattr(service, "http_transport", lambda e, hd, b: 410)
    assert push_client.post("/push/test", headers=h).json()["removed"] == 1
    with Session(migrated_engine) as db:
        assert (
            db.scalars(
                select(PushSubscription).where(PushSubscription.owner_id == uid)
            ).first()
            is None
        )


def test_unsubscribe(
    push_client: TestClient, migrated_engine: Engine, push_settings: Settings
) -> None:
    _, _, h = _owner(migrated_engine, push_settings)
    sub, _, _ = _browser_subscription()
    push_client.put("/push/subscription", json=sub, headers=h)
    assert push_client.delete("/push/subscription", headers=h).status_code == 204
    assert push_client.get("/push/config", headers=h).json()["subscribed"] is False


# --- reminders and revocation ---------------------------------------------------


def _subscribe_directly(
    engine: Engine, settings: Settings, uid: uuid.UUID, device: uuid.UUID
) -> None:
    sub, _, _ = _browser_subscription()
    with Session(engine) as db, db.begin():
        service.subscribe(
            db,
            settings,
            owner_id=uid,
            device_id=device,
            data=service.SubscriptionData(
                sub["endpoint"], sub["keys"]["p256dh"], sub["keys"]["auth"]
            ),
        )


def test_reminders_respect_interval_cap_and_seen(
    push_client: TestClient, migrated_engine: Engine, push_settings: Settings
) -> None:
    uid, devices, h = _owner(migrated_engine, push_settings)
    _subscribe_directly(migrated_engine, push_settings, uid, devices[0])
    with Session(migrated_engine) as db, db.begin():
        a = Approval(
            owner_id=uid, action="email.draft", target="t", summary="s", risk="low"
        )
        db.add(a)
        db.flush()
        aid = a.id
    calls: list[int] = []

    def transport(e: str, hd: dict[str, str], b: bytes) -> int:
        calls.append(1)
        return 201

    t0 = datetime.now(UTC)

    def run(at: datetime) -> int:
        with Session(migrated_engine) as db, db.begin():
            return service.remind_pending_approvals(
                db, push_settings, now=at, transport=transport
            )

    assert run(t0) == 1 and len(calls) == 1
    assert run(t0 + timedelta(minutes=30)) == 0  # too soon
    for i in range(1, 10):
        run(t0 + service.REMINDER_INTERVAL * i)
    assert len(calls) == service.REMINDER_CAP  # capped

    with Session(migrated_engine) as db, db.begin():
        b = Approval(
            owner_id=uid, action="email.draft", target="t", summary="s2", risk="low"
        )
        db.add(b)
        db.flush()
        bid = b.id
    push_client.get(f"/approvals/{bid}", headers=h)  # opening it marks it seen
    assert run(t0 + timedelta(days=2)) == 0
    assert aid != bid


def test_revoking_device_deletes_its_subscription(
    migrated_engine: Engine, push_settings: Settings
) -> None:
    from jarvis_core.auth.service import Principal, revoke_device

    uid, devices, _ = _owner(migrated_engine, push_settings, devices=2)
    _subscribe_directly(migrated_engine, push_settings, uid, devices[1])
    with Session(migrated_engine) as db, db.begin():
        principal = Principal(
            user_id=uid,
            device_id=devices[0],
            session_id=uuid.uuid4(),
            authenticated_at=datetime.now(UTC),
        )
        assert revoke_device(db, push_settings, principal, devices[1])
    with Session(migrated_engine) as db:
        assert (
            db.scalars(
                select(PushSubscription).where(PushSubscription.device_id == devices[1])
            ).first()
            is None
        )


def test_push_never_crosses_owners(
    push_client: TestClient,
    migrated_engine: Engine,
    push_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Rule 10: owner B's test push must not reach owner A's devices."""
    uid_a, devices_a, _ = _owner(migrated_engine, push_settings)
    _subscribe_directly(migrated_engine, push_settings, uid_a, devices_a[0])
    _, _, h_b = _owner(migrated_engine, push_settings)
    hit: list[str] = []

    def transport(e: str, hd: dict[str, str], b: bytes) -> int:
        hit.append(e)
        return 201

    monkeypatch.setattr(service, "http_transport", transport)
    assert push_client.post("/push/test", headers=h_b).json()["sent"] == 0
    assert hit == []


# --- review fixes (Phase 1 gate) --------------------------------------------------


@pytest.mark.parametrize(
    "endpoint",
    [
        "https://:x@fcm.googleapis.com/x",
        "https://@fcm.googleapis.com/x",
        "https://fcm.googleapis.com:notaport/x",
    ],
)
def test_userinfo_and_bad_ports_rejected(endpoint: str) -> None:
    with pytest.raises(service.InvalidSubscriptionError):
        service.check_endpoint(endpoint)


def test_vapid_aud_has_no_port() -> None:
    vapid = Vapid(Vapid.generate(), "https://app.example.test")
    token = (
        vapid.authorization("https://fcm.googleapis.com:443/x")
        .split("t=")[1]
        .split(",")[0]
    )
    assert (
        json.loads(b64u_decode(token.split(".")[1]))["aud"]
        == "https://fcm.googleapis.com"
    )


def test_transport_errors_do_not_abort_the_batch(
    migrated_engine: Engine, push_settings: Settings
) -> None:
    uid, devices, _ = _owner(migrated_engine, push_settings, devices=2)
    _subscribe_directly(migrated_engine, push_settings, uid, devices[0])
    _subscribe_directly(migrated_engine, push_settings, uid, devices[1])
    calls: list[int] = []

    def flaky(e: str, hd: dict[str, str], b: bytes) -> int:
        calls.append(1)
        if len(calls) == 1:
            raise ConnectionResetError("reset by peer")
        return 201

    with Session(migrated_engine) as db, db.begin():
        r = service.send(
            db,
            push_settings,
            owner_id=uid,
            kind=service.Kind.TEST,
            now=datetime.now(UTC),
            transport=flaky,
        )
    assert (r.sent, r.failed) == (1, 1)


def test_http_transport_swallows_low_level_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import httpcore2

    def boom(*a: object, **k: object) -> None:
        raise httpcore2.ConnectError("gone")

    monkeypatch.setattr(httpcore2.SyncBackend, "connect_tcp", boom)
    monkeypatch.setattr(egress, "resolve", lambda host, port: ["142.250.72.10"])
    assert service.http_transport("https://fcm.googleapis.com/x", {}, b"") == 0


def test_http_transport_goes_through_the_egress_allowlist(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A push host that resolves to a private address is refused (#69)."""
    blocks: list[egress.Block] = []
    egress.set_block_handler(blocks.append)
    monkeypatch.setattr(egress, "resolve", lambda host, port: ["10.0.0.7"])
    try:
        assert service.http_transport("https://fcm.googleapis.com/x", {}, b"") == 0
    finally:
        egress.set_block_handler(None)
    assert [b.reason for b in blocks] == ["private_address"]


def test_undecryptable_subscription_is_dropped(
    migrated_engine: Engine, push_settings: Settings
) -> None:
    uid, devices, _ = _owner(migrated_engine, push_settings)
    _subscribe_directly(migrated_engine, push_settings, uid, devices[0])
    rotated = push_settings.model_copy(
        update={"encryption_keys": SecretStr("k2:" + generate_key())}
    )
    with Session(migrated_engine) as db, db.begin():
        r = service.send(
            db,
            rotated,
            owner_id=uid,
            kind=service.Kind.TEST,
            now=datetime.now(UTC),
            transport=lambda e, h, b: 201,
        )
    assert r.removed == 1


def test_persistent_auth_rejection_removes_subscription(
    migrated_engine: Engine, push_settings: Settings
) -> None:
    uid, devices, _ = _owner(migrated_engine, push_settings)
    _subscribe_directly(migrated_engine, push_settings, uid, devices[0])
    removed = 0
    for _ in range(service.MAX_AUTH_FAILURES):
        with Session(migrated_engine) as db, db.begin():
            removed += service.send(
                db,
                push_settings,
                owner_id=uid,
                kind=service.Kind.TEST,
                now=datetime.now(UTC),
                transport=lambda e, h, b: 403,
            ).removed
    assert removed == 1


def test_cannot_take_over_another_owners_endpoint(
    migrated_engine: Engine, push_settings: Settings
) -> None:
    """Rule 10: replaying owner A's endpoint as owner B is refused, and A keeps it."""
    uid_a, dev_a, _ = _owner(migrated_engine, push_settings)
    uid_b, dev_b, _ = _owner(migrated_engine, push_settings)
    sub, _, _ = _browser_subscription()
    data = service.SubscriptionData(
        sub["endpoint"], sub["keys"]["p256dh"], sub["keys"]["auth"]
    )
    with Session(migrated_engine) as db, db.begin():
        service.subscribe(
            db, push_settings, owner_id=uid_a, device_id=dev_a[0], data=data
        )
    with (
        Session(migrated_engine) as db,
        db.begin(),
        pytest.raises(service.InvalidSubscriptionError),
    ):
        service.subscribe(
            db, push_settings, owner_id=uid_b, device_id=dev_b[0], data=data
        )
    with Session(migrated_engine) as db:
        assert (
            db.scalars(
                select(PushSubscription).where(PushSubscription.owner_id == uid_a)
            ).first()
            is not None
        )


def test_logout_stops_push_on_that_device(
    push_client: TestClient, migrated_engine: Engine, push_settings: Settings
) -> None:
    uid, devices, h = _owner(migrated_engine, push_settings)
    _subscribe_directly(migrated_engine, push_settings, uid, devices[0])
    assert push_client.post("/auth/logout", headers=h).status_code == 204
    with Session(migrated_engine) as db:
        assert (
            db.scalars(
                select(PushSubscription).where(PushSubscription.device_id == devices[0])
            ).first()
            is None
        )


def test_opening_the_approvals_list_stops_reminders(
    push_client: TestClient, migrated_engine: Engine, push_settings: Settings
) -> None:
    uid, devices, h = _owner(migrated_engine, push_settings)
    _subscribe_directly(migrated_engine, push_settings, uid, devices[0])
    with Session(migrated_engine) as db, db.begin():
        db.add(
            Approval(
                owner_id=uid, action="email.draft", target="t", summary="s", risk="low"
            )
        )
    push_client.get("/approvals", headers=h)
    with Session(migrated_engine) as db, db.begin():
        n = service.remind_pending_approvals(
            db,
            push_settings,
            now=datetime.now(UTC) + timedelta(days=1),
            transport=lambda e, hd, b: 201,
        )
    assert n == 0


# --- delivery status and renewal (Phase 9 re-plan, daily use) -----------------


def test_config_tells_the_app_which_endpoint_and_when_it_last_delivered(
    push_client: TestClient,
    migrated_engine: Engine,
    push_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The app compares the hash with its own subscription and re-sends it
    when they differ (renewal); the endpoint itself is never returned."""
    import hashlib

    _, _, h = _owner(migrated_engine, push_settings)
    sub, _, _ = _browser_subscription()
    push_client.put("/push/subscription", json=sub, headers=h)
    config = push_client.get("/push/config", headers=h).json()
    assert (
        config["endpoint_sha256"]
        == hashlib.sha256(sub["endpoint"].encode()).hexdigest()
    )
    assert sub["endpoint"] not in json.dumps(config)
    assert config["last_delivered_at"] is None and config["failing"] is False

    monkeypatch.setattr(service, "http_transport", lambda e, hd, b: 500)
    assert push_client.post("/push/test", headers=h).json()["this_device"] == "failed"
    assert push_client.get("/push/config", headers=h).json()["failing"] is True

    monkeypatch.setattr(service, "http_transport", lambda e, hd, b: 201)
    assert push_client.post("/push/test", headers=h).json()["this_device"] == "sent"
    after = push_client.get("/push/config", headers=h).json()
    assert after["last_delivered_at"] is not None and after["failing"] is False

    # A renewed subscription replaces the old one: a new hash.
    renewed, _, _ = _browser_subscription()
    push_client.put("/push/subscription", json=renewed, headers=h)
    assert push_client.get("/push/config", headers=h).json()["endpoint_sha256"] == (
        hashlib.sha256(renewed["endpoint"].encode()).hexdigest()
    )


def test_test_result_names_only_the_asking_device(
    push_client: TestClient,
    migrated_engine: Engine,
    push_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Another device's success doesn't count as this one's."""
    uid, devices, h = _owner(migrated_engine, push_settings, devices=2)
    _subscribe_directly(migrated_engine, push_settings, uid, devices[1])
    monkeypatch.setattr(service, "http_transport", lambda e, hd, b: 201)
    r = push_client.post("/push/test", headers=h).json()
    assert r["sent"] == 1 and r["this_device"] == "none"
    monkeypatch.setattr(service, "http_transport", lambda e, hd, b: 410)
    _subscribe_directly(migrated_engine, push_settings, uid, devices[0])
    assert push_client.post("/push/test", headers=h).json()["this_device"] == "removed"


def _pending(engine: Engine, uid: uuid.UUID) -> uuid.UUID:
    with Session(engine) as db, db.begin():
        a = Approval(
            owner_id=uid, action="email.draft", target="t", summary="s", risk="low"
        )
        db.add(a)
        db.flush()
        return a.id


def _counting(calls: list[int]) -> service.Transport:
    """A transport that counts its sends and answers 201."""

    def send(endpoint: str, headers: dict[str, str], body: bytes) -> int:
        del endpoint, headers, body
        calls.append(1)
        return 201

    return send


def test_no_reminder_while_the_kill_switch_is_on(
    migrated_engine: Engine, push_settings: Settings, clean_accounts: None
) -> None:
    uid, devices, _ = _owner(migrated_engine, push_settings)
    _subscribe_directly(migrated_engine, push_settings, uid, devices[0])
    aid = _pending(migrated_engine, uid)
    calls: list[int] = []

    def run(at: datetime) -> int:
        with Session(migrated_engine) as db, db.begin():
            return service.remind_pending_approvals(
                db,
                push_settings,
                now=at,
                transport=_counting(calls),
            )

    def kill(on: bool) -> None:
        with Session(migrated_engine) as db, db.begin():
            row = db.scalars(
                select(UserSettings).where(UserSettings.owner_id == uid)
            ).one()
            row.kill_switch = on

    kill(True)
    assert run(datetime.now(UTC)) == 0 and calls == []
    with Session(migrated_engine) as db:
        assert db.get(Approval, aid).notified_count == 0  # type: ignore[union-attr]
    kill(False)  # control: the same approval is reminded once it is off
    assert run(datetime.now(UTC)) == 1 and len(calls) == 1


def test_a_long_sleep_sends_one_reminder_not_a_backlog(
    migrated_engine: Engine, push_settings: Settings, clean_accounts: None
) -> None:
    """#197: after the laptop wakes, one push per owner, whatever the gap."""
    uid, devices, _ = _owner(migrated_engine, push_settings)
    _subscribe_directly(migrated_engine, push_settings, uid, devices[0])
    for _ in range(3):
        _pending(migrated_engine, uid)
    calls: list[int] = []
    t0 = datetime.now(UTC)
    with Session(migrated_engine) as db, db.begin():
        service.remind_pending_approvals(
            db, push_settings, now=t0, transport=_counting(calls)
        )
    assert len(calls) == 1  # three approvals, one push
    with Session(migrated_engine) as db, db.begin():
        service.remind_pending_approvals(
            db,
            push_settings,
            now=t0 + timedelta(hours=12),  # slept through six intervals
            transport=_counting(calls),
        )
    assert len(calls) == 2


def test_no_reminder_or_count_without_push_set_up(
    migrated_engine: Engine, app_settings: Settings, clean_accounts: None
) -> None:
    uid, _, _ = _owner(migrated_engine, app_settings)
    aid = _pending(migrated_engine, uid)
    with Session(migrated_engine) as db, db.begin():
        assert (
            service.remind_pending_approvals(db, app_settings, now=datetime.now(UTC))
            == 0
        )
    with Session(migrated_engine) as db:
        assert db.get(Approval, aid).notified_count == 0  # type: ignore[union-attr]


def test_the_job_pass_runs_approval_reminders() -> None:
    from jarvis_core import app as app_module

    assert "_reminder_tick(app)" in __import__("inspect").getsource(
        app_module._jobs_once
    )


def test_the_unbound_sweep_stops_push_on_signed_out_devices(
    migrated_engine: Engine, push_settings: Settings, clean_accounts: None
) -> None:
    """#255: a device whose only session the #117 sweep revokes loses its
    subscription, like a sign-out; a device that still has a live session
    keeps it (control)."""
    from sqlalchemy import update
    from sqlalchemy.orm import sessionmaker

    from jarvis_core.auth.unbound import ACTION, revoke_unbound_sessions

    uid, devices, _ = _owner(migrated_engine, push_settings, devices=2)
    with Session(migrated_engine) as db, db.begin():
        second = db.get(Device, devices[1])
        assert second is not None
        issue_session(db, push_settings, second)  # device 2: one bound session
        issue_session(db, push_settings, second)  # ... and one to unbind
    for d in devices:
        _subscribe_directly(migrated_engine, push_settings, uid, d)
    with Session(migrated_engine) as db, db.begin():
        s2 = list(
            db.scalars(
                select(AuthSession.id)
                .where(AuthSession.device_id == devices[1])
                .order_by(AuthSession.created_at, AuthSession.id)
            )
        )
        # Device 1's only session and one of device 2's are unbound.
        db.execute(
            update(AuthSession)
            .where((AuthSession.device_id == devices[0]) | (AuthSession.id == s2[0]))
            .values(jkt=None)
        )
    assert revoke_unbound_sessions(sessionmaker(bind=migrated_engine)) == {uid: 2}
    with Session(migrated_engine) as db:
        left = set(
            db.scalars(
                select(PushSubscription.device_id).where(
                    PushSubscription.owner_id == uid
                )
            )
        )
        details = db.scalars(
            select(AuditLogEntry.details).where(
                AuditLogEntry.owner_id == uid, AuditLogEntry.action == ACTION
            )
        ).one()
    assert left == {devices[1]}
    assert details["push_stopped"] == 1


def test_an_expired_session_does_not_keep_a_devices_alerts(
    migrated_engine: Engine, push_settings: Settings, clean_accounts: None
) -> None:
    """Slice 3 review: a device whose other session has expired (never
    usable again) is signed out too, so the sweep stops its push."""
    from sqlalchemy import update
    from sqlalchemy.orm import sessionmaker

    from jarvis_core.auth.unbound import revoke_unbound_sessions

    uid, devices, _ = _owner(migrated_engine, push_settings, devices=2)
    with Session(migrated_engine) as db, db.begin():
        second = db.get(Device, devices[1])
        assert second is not None
        issue_session(db, push_settings, second)
        issue_session(db, push_settings, second)
    _subscribe_directly(migrated_engine, push_settings, uid, devices[1])
    with Session(migrated_engine) as db, db.begin():
        s2 = list(
            db.scalars(
                select(AuthSession.id)
                .where(AuthSession.device_id == devices[1])
                .order_by(AuthSession.created_at, AuthSession.id)
            )
        )
        db.execute(update(AuthSession).where(AuthSession.id == s2[0]).values(jkt=None))
        # Every other session of device 2 has expired.
        db.execute(
            update(AuthSession)
            .where(AuthSession.device_id == devices[1], AuthSession.id != s2[0])
            .values(expires_at=datetime.now(UTC) - timedelta(minutes=1))
        )
    revoke_unbound_sessions(sessionmaker(bind=migrated_engine))
    with Session(migrated_engine) as db:
        assert (
            db.scalars(
                select(PushSubscription).where(PushSubscription.owner_id == uid)
            ).all()
            == []
        )


def test_a_reminder_that_reached_no_device_is_not_counted(
    migrated_engine: Engine, push_settings: Settings, clean_accounts: None
) -> None:
    """Slice 3 review: without a subscribed device (or when every send
    fails) the approval keeps its count, so turning push on later still
    brings the reminder."""
    uid, devices, _ = _owner(migrated_engine, push_settings)
    aid = _pending(migrated_engine, uid)
    calls: list[int] = []

    def run() -> int:
        with Session(migrated_engine) as db, db.begin():
            return service.remind_pending_approvals(
                db, push_settings, now=datetime.now(UTC), transport=_counting(calls)
            )

    assert run() == 0 and calls == []
    with Session(migrated_engine) as db:
        assert db.get(Approval, aid).notified_count == 0  # type: ignore[union-attr]
    _subscribe_directly(migrated_engine, push_settings, uid, devices[0])
    assert run() == 1 and len(calls) == 1  # control: now it reaches the device
    with Session(migrated_engine) as db:
        assert db.get(Approval, aid).notified_count == 1  # type: ignore[union-attr]
