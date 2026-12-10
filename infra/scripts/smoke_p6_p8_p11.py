"""End-to-end smoke test for Phases 6, 8 and 11 (#551).

    bash infra/scripts/smoke-p6-ci.sh          # fresh database, then this

``smoke.py`` covers Phases 0-2 and business. This covers Track D's phases,
end to end through the HTTP API, signed like the app (softauthn, DPoP):

* **Phase 6 Guardian:**
  - the security report: findings listed, "mark as seen", the summary
    (the self-audit, devices, sessions, recovery codes, the activity log);
  - the activity-log hash chain verifies after a long mixed session (the
    report, and ``python -m jarvis_core.audit_verify``), and a row changed
    behind the app's back is caught;
  - the data-loss filter on every outbound path, each with a card number,
    a one-time code and a password: what the model is sent (a draft), a
    message to a paired assistant, an engineering issue body, the activity
    log, and the core's own logs.
* **Phase 8 Emergency:** a recovery-code sign-in raises the security alert
  push, then the urgent repeats, within the window; "mark as seen" stops
  them. Calls stay off (no telephony provider).
* **Phase 11:**
  - release verification (``infra/laptop/update.sh --check-only``) with
    signing keys made at run time: a signed release verifies, and an
    unsigned, foreign-signed or tampered one is refused;
  - the prepublish path scan is clean on the current history.

The script starts the core itself (``smoke_core_p6.py``: the real app, the
scripted fake model, pushes recorded locally, the emergency ladder in
seconds), and restarts it once, so the core knows the owner as the
instance operator for Engineering filing. Nothing leaves the machine: no
model, push, GitHub, peer or telephony call. Every secret here (card, code,
password, the fake GitHub token, keys) is made at run time and never
printed.

Needs the environment ``smoke-p6-ci.sh`` sets: the core's ``JARVIS_*``
settings, ``SMOKE_BOOTSTRAP_TOKEN``, ``SMOKE_DATABASE_URL`` (the owner URL),
``SMOKE_PORT`` and ``SMOKE_WORKDIR`` (a private temporary directory).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import shutil
import string
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any

PORT = int(os.environ.get("SMOKE_PORT", "8000"))
os.environ.setdefault("SMOKE_BASE_URL", f"http://127.0.0.1:{PORT}")
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import httpx2 as httpx  # noqa: E402
import smoke  # noqa: E402
from cryptography.hazmat.primitives.asymmetric import ec  # noqa: E402
from cryptography.hazmat.primitives.ciphers.aead import AESGCM  # noqa: E402
from cryptography.hazmat.primitives.serialization import (  # noqa: E402
    Encoding,
    PublicFormat,
)
from smoke import (  # noqa: E402
    ORIGIN,
    RP_ID,
    _summary,
    _wait,
    check,
)
from softauthn import DPoPAuth, SoftAuthenticator  # noqa: E402  (path set by smoke)

ROOT = HERE.parents[1]
WORK = Path(os.environ["SMOKE_WORKDIR"])
DB_URL = os.environ["SMOKE_DATABASE_URL"]
PUSH_LOG = WORK / "pushes.jsonl"
CORE_LOG = WORK / "core.log"
MODEL_SECRETS = WORK / "model-secrets.json"
LADDER_SECONDS = 20
# Owner decision 2026-12-06: the emergency alarm is pushes; calls stay off.
CALLING_KINDS = {"audit_check_failed", "self_audit_failed", "recovery_used"}


# --- secrets made at run time (never printed) ---------------------------------


def _rand_text(length: int) -> str:
    alphabet = string.ascii_letters + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(length))


def _luhn_card() -> str:
    digits = [5] + [secrets.randbelow(10) for _ in range(14)]
    total = 0
    for i, d in enumerate(reversed(digits)):
        total += (d * 2 - 9 if d * 2 > 9 else d * 2) if i % 2 == 0 else d
    return "".join(map(str, digits)) + str((10 - total % 10) % 10)


CARD = _luhn_card()
OTP = str(100000 + secrets.randbelow(900000))
PASSWORD = "Sm" + _rand_text(14)
PLANTED = (CARD, OTP, PASSWORD)
# Built at run time from parts, so no token-shaped literal is in the repo.
FAKE_GITHUB_TOKEN = "gh" + "p_" + _rand_text(36)
SECRET_TEXT = (
    f"My card is {CARD}, the verification code is {OTP} and my password: {PASSWORD}"
)


def _leaks(text: str, values: tuple[str, ...] = PLANTED) -> list[str]:
    """Which planted values (by name, never the value) ``text`` holds."""
    names = ("card", "code", "password")
    return [names[i] for i, v in enumerate(values) if v in text]


# --- the core under test ------------------------------------------------------


class Core:
    """The smoke core as a child process; its output goes to ``CORE_LOG``."""

    def __init__(self) -> None:
        self.proc: subprocess.Popen[bytes] | None = None

    def start(self, extra: dict[str, str] | None = None) -> bool:
        env = dict(os.environ)
        env.update(
            SMOKE_PUSH_LOG=str(PUSH_LOG),
            SMOKE_LADDER_SECONDS=str(LADDER_SECONDS),
            SMOKE_MODEL_SECRETS=str(MODEL_SECRETS),
            PYTHONUNBUFFERED="1",
        )
        env.update(extra or {})
        log = CORE_LOG.open("ab")
        self.proc = subprocess.Popen(  # noqa: S603 - fixed argv, no shell, tools from PATH
            [sys.executable, str(HERE / "smoke_core_p6.py"), str(PORT)],
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
            cwd=ROOT,
        )
        log.close()
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                return False
            try:
                if httpx.get(f"{smoke.BASE}/health", timeout=2).status_code == 200:
                    return True
            except httpx.HTTPError:
                pass
            time.sleep(0.5)
        return False

    def stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=20)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()


# --- Web Push, received and opened here (RFC 8291) ----------------------------


def _b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _hmac(key: bytes, data: bytes) -> bytes:
    return hmac.new(key, data, hashlib.sha256).digest()


class Device:
    """A browser's push subscription: the keys the server encrypts to."""

    def __init__(self) -> None:
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.public = self.key.public_key().public_bytes(
            Encoding.X962, PublicFormat.UncompressedPoint
        )
        self.auth = secrets.token_bytes(16)
        self.endpoint = "https://fcm.googleapis.com/fcm/send/" + _b64u(
            secrets.token_bytes(24)
        )

    def subscription(self) -> dict[str, Any]:
        return {
            "endpoint": self.endpoint,
            "keys": {"p256dh": _b64u(self.public), "auth": _b64u(self.auth)},
        }

    def open(self, body: bytes) -> dict[str, Any] | None:
        """The push's JSON payload, or None if it wasn't for this device."""
        try:
            salt, keylen = body[:16], body[20]
            sender = body[21 : 21 + keylen]
            cipher = body[21 + keylen :]
            peer = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), sender)
            shared = self.key.exchange(ec.ECDH(), peer)
            prk_key = _hmac(self.auth, shared)
            ikm = _hmac(prk_key, b"WebPush: info\x00" + self.public + sender + b"\x01")
            prk = _hmac(salt, ikm)
            cek = _hmac(prk, b"Content-Encoding: aes128gcm\x00\x01")[:16]
            nonce = _hmac(prk, b"Content-Encoding: nonce\x00\x01")[:12]
            plain = AESGCM(cek).decrypt(nonce, cipher, None).rstrip(b"\x00")
            return dict(json.loads(plain[:-1]))  # the 0x02 last-record mark
        except Exception:
            return None


def pushes(device: Device) -> list[dict[str, Any]]:
    """Every push recorded for ``device``: time, urgency, payload."""
    if not PUSH_LOG.exists():
        return []
    out = []
    for line in PUSH_LOG.read_text(encoding="utf-8").splitlines():
        try:
            entry = json.loads(line)
        except ValueError:
            continue  # the core is still writing this line
        payload = device.open(base64.b64decode(entry["body"]))
        if payload is not None:
            out.append({"t": entry["t"], "urgency": entry["urgency"], **payload})
    return out


def _is_emergency(p: dict[str, Any]) -> bool:
    return p.get("tag") == "emergency-alert"


# --- the steps ------------------------------------------------------------------


def _bootstrap(c: httpx.Client) -> tuple[dict[str, str], SoftAuthenticator]:
    auth = SoftAuthenticator(rp_id=RP_ID, origin=ORIGIN)
    headers = {"X-Bootstrap-Token": smoke.BOOT}
    r = c.post(
        "/auth/register/options",
        json={"display_name": "Smoke Owner", "device_name": "Smoke laptop"},
        headers=headers,
    )
    ceremony = r.json() if r.is_success else {}
    r = c.post(
        "/auth/register/verify",
        json={
            "challenge_id": ceremony.get("challenge_id"),
            "credential": auth.register(ceremony.get("options", {})),
        },
        headers=headers,
    )
    check("bootstrap the owner", r.status_code == 200, str(r.status_code))
    token = r.json().get("token", "") if r.is_success else ""
    return {"Authorization": f"Bearer {token}"}, auth


def _step_up(c: httpx.Client, bearer: dict[str, str], auth: SoftAuthenticator) -> bool:
    r = c.post("/auth/step-up/options", headers=bearer)
    ceremony = r.json() if r.is_success else {}
    r = c.post(
        "/auth/step-up/verify",
        json={
            "challenge_id": ceremony.get("challenge_id"),
            "credential": auth.assert_(ceremony.get("options", {})),
        },
        headers=bearer,
    )
    return r.status_code == 204


def _report(c: httpx.Client, bearer: dict[str, str]) -> dict[str, Any]:
    r = c.get("/security/report", headers=bearer)
    return dict(r.json()) if r.is_success else {}


def _mixed_session(c: httpx.Client, bearer: dict[str, str]) -> None:
    """Many kinds of activity-log entries, for the chain check at the end."""
    for on in (True, False, True, False):
        c.put("/settings/kill-switch", json={"enabled": on}, headers=bearer)
    for i in range(5):
        r = c.post("/tasks", json={"title": f"Smoke task {i}"}, headers=bearer)
        if r.status_code == 201:
            c.post(
                f"/tasks/{r.json()['id']}/messages",
                json={"body": f"note {i}"},
                headers=bearer,
            )
    c.patch("/settings", json={"assistant_name": "Friday"}, headers=bearer)
    c.patch("/settings", json={"assistant_name": "Jarvis"}, headers=bearer)
    for _ in range(3):  # failed sign-ins are logged too
        ceremony = c.post("/auth/login/options").json()
        c.post(
            "/auth/login/verify",
            json={"challenge_id": ceremony.get("challenge_id"), "credential": {}},
        )


def _phase6_dlp_draft(c: httpx.Client, bearer: dict[str, str]) -> None:
    """What the model is sent: the draft ends with the owner's words as the
    model received them (smoke_core_p6), so the filter must have run first."""
    r = c.post(
        "/chat/messages",
        json={"body": f"Draft a launch post from my notes. {SECRET_TEXT}."},
        headers=bearer,
    )
    check("draft request with a card, code, password 201", r.status_code == 201)
    drafts = _wait(
        lambda: c.get("/drafts", headers=bearer).json()["items"],
        lambda items: len(items) >= 1,
        45,
    )
    draft = (drafts or [{}])[0]
    r = c.get(f"/drafts/{draft.get('id')}", headers=bearer)
    body = str(r.json().get("body", "")) if r.is_success else ""
    seen = body.split("Notes: ", 1)[1] if "Notes: " in body else ""
    check(
        "the model saw the owner's notes, redacted (card, code, password)",
        "Draft a launch post" in seen and not _leaks(seen) and "[REDACTED" in seen,
        f"leaked={_leaks(seen)} saw_notes={bool(seen)}",
    )


def _phase6_dlp_peer(
    c: httpx.Client, bearer: dict[str, str], owner_id: uuid.UUID
) -> None:
    """A message to a paired assistant: the card the owner approves (and the
    executor sends) is redacted. The peer is written straight to the
    database: one core can't pair with itself (own origin refused), and the
    pairing exchange needs a second https instance. Nothing is approved, so
    nothing is sent."""
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from jarvis_core.db import sealed
    from jarvis_core.db.models import FederationPeer
    from jarvis_core.settings import Settings
    from jarvis_federation.envelope import new_handle
    from jarvis_federation.keys import Identity

    settings = Settings()
    sealed.configure(settings.keyring(), settings.name_hash_keyring())
    engine = create_engine(settings_url())
    theirs = Identity.generate().public
    peer_id = uuid.uuid4()
    with sessionmaker(bind=engine)() as db:
        db.add(
            FederationPeer(
                id=peer_id,
                owner_id=owner_id,
                my_handle=new_handle(),
                their_handle=new_handle(),
                origin="https://peer.example.test",
                display_name="Smoke peer",
                signing_public=theirs.signing,
                encryption_public=theirs.encryption,
                fingerprint=theirs.fingerprint,
                level="friend",
                status="active",
            )
        )
        db.commit()
    engine.dispose()
    r = c.post(
        f"/federation/peers/{peer_id}/messages",
        json={"text": f"Hi! {SECRET_TEXT}"},
        headers=bearer,
    )
    check("peer message proposed 200", r.status_code == 200, str(r.status_code))
    approval_id = r.json().get("approval_id") if r.is_success else None
    r = c.get(f"/approvals/{approval_id}", headers=bearer)
    payload = json.dumps(r.json().get("payload")) if r.is_success else ""
    check(
        "peer message card redacted (card, code, password)",
        r.is_success and "Hi!" in payload and not _leaks(payload),
        f"leaked={_leaks(payload)}",
    )
    r = c.post(f"/approvals/{approval_id}/reject", headers=bearer)


def _phase6_dlp_engineering(c: httpx.Client, bearer: dict[str, str]) -> None:
    """An engineering issue body. The fake model writes values of its own into
    the item (smoke_core_p6), as a model misled by quoted content could:

    1. a card number and a code: the item is kept (those aren't refused
       text), and the filing card the owner approves (the issue GitHub would
       get) shows them redacted;
    2. a password: the item is refused (code ``secret``) and never kept.

    Nothing is approved, so nothing is filed."""
    model = json.loads(MODEL_SECRETS.read_text(encoding="utf-8"))
    card_code = (model["card"], model["code"])

    def items() -> list[dict[str, Any]]:
        r = c.get("/engineering", headers=bearer)
        return list(r.json()["items"]) if r.is_success else []

    r = c.post(
        "/chat/messages",
        json={"body": "Please fix the app itself with a repro card: dates get lost."},
        headers=bearer,
    )
    check("engineering request (model adds a card, a code) 201", r.status_code == 201)
    item = (_wait(items, lambda found: len(found) >= 1, 45) or [{}])[0]
    r = c.get(f"/engineering/{item.get('id')}", headers=bearer)
    shown = json.dumps(r.json()) if r.is_success else ""
    check(
        "engineering item kept, the model's card and code in it (control)",
        r.is_success and len(_leaks(shown, card_code)) == 2,
        f"present={_leaks(shown, card_code)}",
    )
    r = c.post(f"/engineering/{item.get('id')}/file", headers=bearer)
    check("filing proposed 200 (nothing sent)", r.status_code == 200, r.text[:80])
    approval_id = r.json().get("approval_id") if r.is_success else None
    r = c.get(f"/approvals/{approval_id}", headers=bearer)
    payload = json.dumps(r.json().get("payload")) if r.is_success else ""
    check(
        "filing card (issue body) redacts the card and the code",
        r.is_success
        and "Reminders screen" in payload
        and "[REDACTED" in payload
        and not _leaks(payload, card_code),
        f"leaked={_leaks(payload, card_code)}",
    )
    c.post(f"/approvals/{approval_id}/reject", headers=bearer)

    def refused() -> list[dict[str, Any]]:
        r = c.get("/activity", params={"limit": 100}, headers=bearer)
        return [
            e
            for e in (r.json()["items"] if r.is_success else [])
            if e["action"] == "engineering.refused"
        ]

    r = c.post(
        "/chat/messages",
        json={"body": "Please fix the app itself with a repro password: it hangs."},
        headers=bearer,
    )
    check("engineering request (model adds a password) 201", r.status_code == 201)
    found = _wait(refused, lambda es: len(es) >= 2, 45)
    check(
        "item with a password refused (secret) twice, none kept",
        len(found) >= 2
        and all("secret" in e["details"].get("codes", []) for e in found)
        and len(items()) == 1,
        f"refusals={len(found)} items={len(items())}",
    )


def _phase8(
    c: httpx.Client, bearer: dict[str, str], auth: SoftAuthenticator
) -> dict[str, str]:
    """Recovery sign-in -> security alert push, urgent repeats, seen -> stop."""
    r = c.get("/emergency", headers=bearer)
    em = r.json() if r.is_success else {}
    check(
        "calls off: no provider, not enabled, no calls",
        em.get("calls_enabled") is False
        and em.get("provider_configured") is False
        and em.get("calls") == [],
        str({k: em.get(k) for k in ("calls_enabled", "provider_configured")}),
    )
    r = c.post("/emergency/test-call", headers=bearer)
    check("test call refused 409 while calls are off", r.status_code == 409)

    check("step-up for recovery codes", _step_up(c, bearer, auth))
    r = c.post("/auth/recovery-codes", headers=bearer)
    codes = r.json().get("codes", []) if r.is_success else []
    check("recovery codes issued", len(codes) == 10)
    phone = SoftAuthenticator(rp_id=RP_ID, origin=ORIGIN)
    r = c.post(
        "/auth/recover/options",
        json={"code": codes[0] if codes else "", "device_name": "Smoke phone"},
    )
    ceremony = r.json() if r.is_success else {}
    r = c.post(
        "/auth/recover/verify",
        json={
            "challenge_id": ceremony.get("challenge_id"),
            "credential": phone.register(ceremony.get("options", {})),
        },
    )
    check("recovery-code sign-in 200", r.status_code == 200, str(r.status_code))
    recovered_at = time.time()
    bearer = {"Authorization": f"Bearer {r.json().get('token', '')}"}
    device = Device()
    r = c.put("/push/subscription", json=device.subscription(), headers=bearer)
    check("push subscription on the new device 204", r.status_code == 204)

    # The monitor runs every minute here (every 5 by default).
    def finding() -> dict[str, Any] | None:
        rep = _report(c, bearer)
        return next(
            (f for f in rep.get("findings", []) if f["kind"] == "recovery_used"), None
        )

    found = _wait(finding, lambda f: f is not None, 150)
    check(
        "recovery_used finding listed, not yet seen",
        bool(found) and found["acknowledged"] is False,
        str(found),
    )
    got = _wait(
        lambda: pushes(device),
        lambda ps: (
            any(p.get("title") == "Security alert" for p in ps)
            and sum(map(_is_emergency, ps)) >= 2
        ),
        180,
    )
    alert = next((p for p in got if p.get("title") == "Security alert"), None)
    check(
        "security alert push within 3 minutes of the recovery",
        alert is not None and alert["t"] - recovered_at < 180,
        f"{(alert or {}).get('t', 0) - recovered_at:.0f}s",
    )
    urgent = [p for p in got if _is_emergency(p)]
    check(
        "urgent repeats sent with high urgency",
        len(urgent) >= 2 and all(p["urgency"] == "high" for p in urgent),
        str(len(urgent)),
    )

    # "Mark as seen": every open finding of a calling kind.
    rep = _report(c, bearer)
    to_ack = [
        f
        for f in rep.get("findings", [])
        if f["kind"] in CALLING_KINDS and not f["acknowledged"]
    ]
    codes_ok = [
        c.post(f"/security/findings/{f['seq']}/ack", headers=bearer).status_code
        for f in to_ack
    ]
    check("mark as seen 204", bool(codes_ok) and set(codes_ok) == {204}, str(codes_ok))
    r = c.post("/security/findings/999999/ack", headers=bearer)
    check("mark as seen of no such finding 404", r.status_code == 404)
    rep = _report(c, bearer)
    acked = {f["seq"] for f in to_ack}
    shown = {f["seq"]: f["acknowledged"] for f in rep.get("findings", [])}
    check(
        "every finding marked shows as seen",
        bool(acked) and all(shown.get(s) is True for s in acked),
        str(sorted(acked)),
    )
    stopped_at = time.time()
    sent_before = _repeats_logged()
    time.sleep(3 * 30 + 10)  # three escalation passes, each past a rung
    late = [p for p in pushes(device) if _is_emergency(p) and p["t"] > stopped_at + 2]
    check("no urgent repeat after mark as seen", not late, str(len(late)))
    # Control: the repeats did run (written by code, rule 5), and stopped,
    # so the silence above isn't a stopped ticker.
    sent_after = _repeats_logged()
    check(
        "repeats were logged before, none after mark as seen",
        sent_before >= 2 and sent_after == sent_before,
        f"{sent_before}->{sent_after}",
    )
    r = c.get("/emergency", headers=bearer)
    check("still no calls", r.is_success and r.json().get("calls") == [])
    return bearer


def _phase6_report(c: httpx.Client, bearer: dict[str, str]) -> None:
    rep = _wait(
        lambda: _report(c, bearer), lambda r: r.get("self_audit") is not None, 150
    )
    sa = rep.get("self_audit") or {}
    check(
        "self-audit summary in the report (ran, counts)",
        isinstance(sa.get("passed"), int) and sa.get("passed", 0) > 0,
        f"passed={sa.get('passed')} warned={sa.get('warned')} "
        f"failed={sa.get('failed')} failed_checks={sa.get('failed_checks')}",
    )
    check(
        "self-audit passes on a fresh local core",
        sa.get("failed") == 0,
        str(sa.get("failed_checks")),
    )
    check(
        "report summary: devices, sessions, activity log, kill switch",
        rep.get("active_devices", 0) >= 1
        and rep.get("active_sessions", 0) >= 1
        and rep.get("audit_log_ok") is True
        and rep.get("kill_switch") is False,
        str(
            {
                k: rep.get(k)
                for k in (
                    "active_devices",
                    "active_sessions",
                    "audit_log_ok",
                    "kill_switch",
                )
            }
        ),
    )


def _chain(c: httpx.Client, bearer: dict[str, str], owner_id: uuid.UUID) -> None:
    rep = _report(c, bearer)
    check(
        "activity log verifies after the mixed session",
        rep.get("audit_log_ok") is True and rep.get("audit_entries", 0) >= 40,
        f"entries={rep.get('audit_entries')}",
    )
    r = c.get("/activity", params={"limit": 100}, headers=bearer)
    text = json.dumps(r.json()) if r.is_success else ""
    check(
        "activity log holds none of the planted values",
        r.is_success and not _leaks(text),
        f"leaked={_leaks(text)}",
    )
    run = subprocess.run(
        [sys.executable, "-m", "jarvis_core.audit_verify"],
        capture_output=True,
        text=True,
        cwd=ROOT,
        check=False,
    )
    check(
        "audit_verify CLI: whole chain ok",
        run.returncode == 0,
        run.stdout.strip()[-60:],
    )
    # Change one row behind the app's back (as the database owner, past the
    # append-only trigger): the check must catch it.
    from sqlalchemy import create_engine
    from sqlalchemy import text as sql

    engine = create_engine(_owner_sqlalchemy_url())
    with engine.begin() as conn:
        conn.execute(sql("SET LOCAL session_replication_role = replica"))
        changed = conn.execute(
            sql(
                "UPDATE audit_log SET target = target || 'x' WHERE owner_id = :o"
                " AND seq = (SELECT min(seq) + 5 FROM audit_log WHERE owner_id = :o)"
            ),
            {"o": owner_id},
        ).rowcount
    engine.dispose()
    check("one activity-log row changed behind the app", changed == 1, str(changed))
    run = subprocess.run(
        [sys.executable, "-m", "jarvis_core.audit_verify"],
        capture_output=True,
        text=True,
        cwd=ROOT,
        check=False,
    )
    check(
        "audit_verify CLI: a changed row is caught (the owner's line names it)",
        run.returncode == 1
        and str(owner_id) in run.stdout
        and f"{owner_id} ok" not in run.stdout,
        run.stdout.strip()[-60:],
    )


def _logs() -> None:
    log = CORE_LOG.read_text(encoding="utf-8", errors="replace")
    model = json.loads(MODEL_SECRETS.read_text(encoding="utf-8"))
    leaked = _leaks(log) + _leaks(
        log, (model["card"], model["code"], model["password"])
    )
    check(
        "core logs hold no planted card, code or password",
        bool(log) and not leaked,
        f"leaked={leaked}",
    )
    check(
        "core logs hold no bootstrap, session or GitHub token",
        smoke.BOOT not in log and "jvs_" not in log and FAKE_GITHUB_TOKEN not in log,
    )


# --- Phase 11 -------------------------------------------------------------------


def _git(cwd: Path, *args: str, env: dict[str, str]) -> None:
    subprocess.run(  # noqa: S603 - fixed argv, no shell, tools from PATH
        ["git", *args],  # noqa: S607 - fixed argv, no shell, tools from PATH
        cwd=cwd,
        env=env,
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def _phase11_release() -> None:
    """update.sh --check-only against a local remote, keys made here."""
    if not (shutil.which("ssh-keygen") and shutil.which("bash")):
        check("release check needs ssh-keygen and bash", False, "missing tools")
        return
    g = Path(tempfile.mkdtemp(dir=WORK))
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(g / "home"),
        "GIT_CONFIG_NOSYSTEM": "1",
        "LANG": "C.UTF-8",
    }
    (g / "home").mkdir()
    for k, v in (
        ("user.name", "Release"),
        ("user.email", "release@example.test"),
        ("init.defaultBranch", "main"),
        ("advice.detachedHead", "false"),
    ):
        _git(g, "config", "--global", k, v, env=env)
    for name in ("release", "attacker"):
        subprocess.run(  # noqa: S603 - fixed argv, no shell, tools from PATH
            [  # noqa: S607 - fixed argv, no shell, tools from PATH
                "ssh-keygen",
                "-q",
                "-t",
                "ed25519",
                "-N",
                "",
                "-C",
                name,
                "-f",
                str(g / name),
            ],
            check=True,
            env=env,
        )
    pub = (g / "release.pub").read_text().strip()

    def tag(repo: Path, name: str, key: str | None) -> None:
        if key is None:
            _git(repo, "tag", "-a", name, "-m", name, env=env)
        else:
            _git(
                repo,
                "-c",
                "gpg.format=ssh",
                "-c",
                f"user.signingkey={g / key}",
                "tag",
                "-s",
                name,
                "-m",
                name,
                env=env,
            )

    _git(g, "init", "-q", "--bare", "remote.git", env=env)
    _git(g, "clone", "-q", "remote.git", "dev", env=env)
    dev = g / "dev"
    (dev / "infra/laptop").mkdir(parents=True)
    (dev / "infra/release").mkdir(parents=True)
    shutil.copy(ROOT / "infra/laptop/update.sh", dev / "infra/laptop/update.sh")
    (dev / "infra/release/allowed_signers").write_text(
        f'release@example.test namespaces="git" {pub}\n'
    )
    for n, key in (
        (1, "release"),
        (2, "release"),
        (3, None),
        (4, "attacker"),
        (5, "release"),
    ):
        (dev / "version").write_text(f"{n}\n")
        _git(dev, "add", "-A", env=env)
        _git(dev, "commit", "-qm", f"v{n}", env=env)
        tag(dev, f"v0.0.{n}", key)
    # Tampered: v0.0.5's signed tag object with one byte of its message changed.
    body = subprocess.run(
        ["git", "cat-file", "tag", "v0.0.5"],  # noqa: S607 - fixed argv, no shell, tools from PATH
        cwd=dev,
        env=env,
        capture_output=True,
        check=True,
    ).stdout
    forged = body.replace(b"\nv0.0.5\n", b"\nv0.0.5!\n", 1)
    oid = (
        subprocess.run(
            ["git", "hash-object", "-w", "-t", "tag", "--stdin"],  # noqa: S607 - fixed argv, no shell, tools from PATH
            cwd=dev,
            env=env,
            input=forged,
            capture_output=True,
            check=True,
        )
        .stdout.decode()
        .strip()
    )
    _git(dev, "update-ref", "refs/tags/v0.0.5", oid, env=env)
    _git(dev, "push", "-q", "origin", "main", "--tags", env=env)
    _git(g, "clone", "-q", "remote.git", "host", env=env)
    host = g / "host"
    _git(host, "checkout", "-q", "--detach", "v0.0.1", env=env)
    tags = subprocess.run(
        ["git", "tag", "-l"],  # noqa: S607 - fixed argv, no shell, tools from PATH
        cwd=host,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    for t in tags:
        _git(host, "tag", "-d", t, env=env)

    def run(name: str) -> tuple[int, str]:
        p = subprocess.run(  # noqa: S603 - fixed argv, no shell, tools from PATH
            ["bash", "infra/laptop/update.sh", "--check-only", name],  # noqa: S607 - fixed argv, no shell, tools from PATH
            cwd=host,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        return p.returncode, p.stdout + p.stderr

    code, out = run("v0.0.2")
    check(
        "release signed by the pinned key verifies (exit 0)",
        code == 0,
        out.strip().splitlines()[-1][:80] if out.strip() else "",
    )
    for name, why, label in (
        ("v0.0.3", "no SSH signature", "unsigned release refused"),
        ("v0.0.4", "not signed by a pinned release key", "foreign-key release refused"),
        ("v0.0.5", "not signed by a pinned release key", "tampered release refused"),
    ):
        code, out = run(name)
        # "(no SSH signature)" also contains the foreign-key text: a tag that
        # lost its signature must not pass as refused for the key.
        other = "no SSH signature" in out and why != "no SSH signature"
        check(label, code == 1 and why in out and not other, f"exit={code}")
    shutil.rmtree(g, ignore_errors=True)


def _phase11_scan() -> None:
    """The prepublish path scan (what CI runs) on a clone of this history."""
    repo = Path(os.environ.get("SMOKE_SCAN_REPO", str(ROOT)))
    p = subprocess.run(  # noqa: S603 - fixed argv, no shell, tools from PATH
        [sys.executable, str(HERE / "prepublish_scan.py"), str(repo), "--paths-only"],
        capture_output=True,
        text=True,
        check=False,
    )
    blobs = next((ln for ln in p.stdout.splitlines() if ln.startswith("blobs")), "")
    check(
        "prepublish path scan clean (exit 0, blobs scanned)",
        p.returncode == 0 and bool(blobs),
        blobs or p.stdout[-80:],
    )


# --- main -------------------------------------------------------------------------


def settings_url() -> str:
    from jarvis_core.settings import Settings

    return Settings().sqlalchemy_url()


def _repeats_logged() -> int:
    """How many urgent repeats the emergency module recorded (every owner:
    there is one here)."""
    from sqlalchemy import create_engine
    from sqlalchemy import text as sql

    engine = create_engine(_owner_sqlalchemy_url())
    with engine.connect() as conn:
        count = conn.execute(
            sql("SELECT count(*) FROM audit_log WHERE action = 'emergency.push.sent'")
        ).scalar_one()
    engine.dispose()
    return int(count)


def _owner_sqlalchemy_url() -> str:
    from jarvis_core.settings import normalise_database_url

    return normalise_database_url(DB_URL)


def main() -> int:
    """Run the smoke test. Returns a process exit code."""
    core = Core()
    try:
        check("core starts", core.start())
        c = httpx.Client(base_url=smoke.BASE, timeout=20, auth=DPoPAuth())
        bearer, auth = _bootstrap(c)
        r = c.get("/auth/me", headers=bearer)
        owner_id = uuid.UUID(r.json()["user_id"]) if r.is_success else uuid.uuid4()

        # Restart once: the owner becomes the instance operator (Engineering
        # filing), with a fake GitHub token made here (never called).
        core.stop()
        check(
            "core restarts with Engineering filing on",
            core.start(
                {
                    "JARVIS_ENGINEERING_REPO": "smoke-owner/smoke-repo",
                    "JARVIS_GITHUB_TOKEN": FAKE_GITHUB_TOKEN,
                    "JARVIS_ENGINEERING_OPERATOR_ID": str(owner_id),
                }
            ),
        )
        _mixed_session(c, bearer)
        _phase6_report(c, bearer)
        _phase6_dlp_draft(c, bearer)
        _phase6_dlp_peer(c, bearer, owner_id)
        _phase6_dlp_engineering(c, bearer)
        bearer = _phase8(c, bearer, auth)
        _chain(c, bearer, owner_id)
    finally:
        core.stop()
    _logs()
    _phase11_release()
    _phase11_scan()
    return _summary()


if __name__ == "__main__":
    sys.exit(main())
