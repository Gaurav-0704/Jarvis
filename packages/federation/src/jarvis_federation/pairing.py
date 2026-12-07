"""Pairing crypto (Phase 10 slice 3, ADR 0034 decision 4). Pure code.

* **The invite** is a one-time code in ADR 0032's shape: a 4-character
  lookup and an 8-character secret from a 30-letter alphabet (no 0/O, 1/I/L,
  U). It travels as ``jarvis-invite:v1:<host>:<fingerprint>:<code>``, read
  in the redeemer's own app, never as a link.
* **Requests to the pairing route are authenticated by the code**: the
  lookup finds the invite, and an HMAC of the exact request bytes under a key
  derived from the secret proves the redeemer holds the whole code.
* **The commitment**: the redeemer sends ``H(nB)`` before it sees anything of
  the inviter's, then reveals ``nB``.
* **The verification number**: ``HMAC-SHA256(key(secret), fingerprint A ||
  fingerprint B || nA || nB)`` reduced to 6 digits. Because of the
  commitment, someone holding the invite can't search for keys that give a
  number of their choosing: one guess in a million, and the owners compare it
  over a channel they trust.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
from dataclasses import dataclass, field

ALPHABET = "ABCDEFGHJKMNPQRSTVWXYZ23456789"
LOOKUP_LEN = 4
SECRET_LEN = 8
NONCE_BYTES = 32
PREFIX = "jarvis-invite:v1:"

_KEY_DOMAIN = b"jarvis/fed/v1/pair-key\x00"
_MAC_DOMAIN = b"jarvis/fed/v1/pair-mac\x00"
_COMMIT_DOMAIN = b"jarvis/fed/v1/commit\x00"
_SAS_DOMAIN = b"jarvis/fed/v1/sas\x00"
_LOOKUP_DOMAIN = b"jarvis/fed/v1/invite-lookup\x00"

_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
# A DNS name with at least one dot. IP literals also match this shape, so
# parse_invite refuses a name whose last label is all digits.
_HOST = re.compile(rf"(?=.{{1,253}}$){_LABEL}(?:\.{_LABEL})+")
_FINGERPRINT = re.compile(r"[A-Z2-7]{32}")
_CODE = re.compile(rf"[{ALPHABET}]{{{LOOKUP_LEN + SECRET_LEN}}}")


class InviteError(ValueError):
    """An invite string is malformed."""


@dataclass(frozen=True)
class Invite:
    """A parsed invite. ``secret`` never leaves the redeemer's instance
    except as an HMAC key."""

    host: str
    fingerprint: str  # 32 base32 characters, no spaces
    lookup: str
    secret: str = field(repr=False)

    def to_string(self) -> str:
        code = self.lookup + self.secret
        grouped = "-".join(code[i : i + 4] for i in range(0, len(code), 4))
        return f"{PREFIX}{self.host}:{self.fingerprint}:{grouped}"


def new_code() -> tuple[str, str]:
    """A fresh (lookup, secret) pair from the operating system's randomness."""
    raw = "".join(secrets.choice(ALPHABET) for _ in range(LOOKUP_LEN + SECRET_LEN))
    return raw[:LOOKUP_LEN], raw[LOOKUP_LEN:]


def compact_fingerprint(fingerprint: str) -> str:
    """A shown fingerprint (groups of four) as the invite carries it."""
    return fingerprint.replace(" ", "")


def shown_fingerprint(compact: str) -> str:
    """An invite's fingerprint in the shown form, groups of four (the form
    :func:`jarvis_federation.keys.fingerprint` returns)."""
    return " ".join(compact[i : i + 4] for i in range(0, len(compact), 4))


def parse_invite(text: str) -> Invite:
    """An invite from its string form (spaces, dashes and case forgiven in
    the code), or :class:`InviteError`."""
    text = text.strip()
    if not text.startswith(PREFIX):
        raise InviteError("not an invite")
    parts = text[len(PREFIX) :].split(":")
    if len(parts) != 3:
        raise InviteError("malformed invite")
    host, fp, code = parts[0].lower(), parts[1].upper(), parts[2]
    code = re.sub(r"[\s-]", "", code).upper()
    if not _HOST.fullmatch(host) or not _FINGERPRINT.fullmatch(fp):
        raise InviteError("malformed invite")
    if host.rsplit(".", 1)[1].isdigit():  # an IP literal, not a name
        raise InviteError("malformed invite")
    if not _CODE.fullmatch(code):
        raise InviteError("malformed invite")
    return Invite(host, fp, code[:LOOKUP_LEN], code[LOOKUP_LEN:])


def lookup_hash(lookup: str) -> bytes:
    """What the inviter stores to find an invite (never the lookup itself)."""
    return hashlib.sha256(_LOOKUP_DOMAIN + lookup.encode()).digest()


def invite_key(secret: str) -> bytes:
    """The key derived from an invite's secret: it authenticates pairing
    requests and keys the verification number. The inviter stores this,
    sealed (it is a credential while the invite is open), never the secret
    in plain."""
    return hashlib.sha256(_KEY_DOMAIN + secret.encode()).digest()


def request_mac(key: bytes, body: bytes) -> str:
    """The HMAC that authenticates one request to the pairing route."""
    return hmac.new(key, _MAC_DOMAIN + body, hashlib.sha256).hexdigest()


def mac_matches(key: bytes, body: bytes, mac: str) -> bool:
    return hmac.compare_digest(request_mac(key, body), mac)


def new_nonce() -> bytes:
    return secrets.token_bytes(NONCE_BYTES)


def commitment(nonce: bytes) -> bytes:
    """``H(nB)``, sent before the redeemer sees the inviter's ``nA``."""
    return hashlib.sha256(_COMMIT_DOMAIN + nonce).digest()


def verification_number(
    key: bytes, inviter_fp: str, redeemer_fp: str, n_a: bytes, n_b: bytes
) -> str:
    """The 6-digit number both owners compare. The fingerprints are in a
    fixed order (inviter, then redeemer), compact form."""
    msg = (
        _SAS_DOMAIN
        + compact_fingerprint(inviter_fp).encode()
        + b"\x00"
        + compact_fingerprint(redeemer_fp).encode()
        + b"\x00"
        + n_a
        + n_b
    )
    digest = hmac.new(key, msg, hashlib.sha256).digest()
    return f"{int.from_bytes(digest[:8], 'big') % 1_000_000:06d}"
