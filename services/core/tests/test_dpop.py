"""DPoP-style proofs (#17, ADR 0016): the verifier on its own."""

from __future__ import annotations

import json
import os
import time
from datetime import UTC, datetime
from typing import Any

import pytest
from softauthn import ClientKey, b64url

from jarvis_core.auth import dpop

URL = "https://app.example/auth/me"
TOKEN = "jvs_" + "t" * 43


def _now() -> datetime:
    return datetime.fromtimestamp(time.time(), UTC)


def _verify(proof: str, **kw: Any) -> dpop.Proof:
    args: dict[str, Any] = {
        "method": "GET",
        "urls": (URL,),
        "now": _now(),
        "access_token": TOKEN,
    }
    args.update(kw)
    return dpop.verify(proof, **args)


def test_a_good_proof_passes_and_names_its_key() -> None:
    key = ClientKey()
    proof = _verify(key.proof("GET", URL, TOKEN))
    assert proof.jkt == key.jkt == dpop.thumbprint(key.jwk)


def test_the_url_query_and_case_of_host_are_ignored() -> None:
    key = ClientKey()
    _verify(key.proof("GET", "https://APP.example/auth/me", TOKEN))
    _verify(key.proof("GET", URL, TOKEN), urls=(URL + "?page=2",))


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"method": "POST"}, "htm"),
        ({"urls": ("https://app.example/auth/devices",)}, "htu"),
        ({"urls": ("https://other.example/auth/me",)}, "htu"),
        ({"access_token": "jvs_other"}, "ath"),
        ({"access_token": None}, "ath on a request"),
        ({"offset": 120}, "too old"),
        ({"offset": -60}, "future"),
    ],
)
def test_a_proof_for_something_else_fails(change: dict[str, Any], reason: str) -> None:
    if "offset" in change:  # relative to when the test runs, not to import
        change = {"now": datetime.fromtimestamp(time.time() + change["offset"], UTC)}
    proof = ClientKey().proof("GET", URL, TOKEN)
    _verify(proof)  # control: as signed, it passes
    with pytest.raises(dpop.ProofError, match=reason):
        _verify(proof, **change)


def _forge(header: dict[str, Any], claims: dict[str, Any], sig: bytes) -> str:
    enc = [
        b64url(json.dumps(header).encode()),
        b64url(json.dumps(claims).encode()),
        b64url(sig),
    ]
    return ".".join(enc)


def _claims(**kw: Any) -> dict[str, Any]:
    base = {
        "jti": b64url(os.urandom(16)),
        "htm": "GET",
        "htu": URL,
        "iat": int(time.time()),
        "ath": dpop.token_hash(TOKEN),
    }
    base.update(kw)
    return base


@pytest.mark.parametrize(
    "proof",
    [
        None,
        "",
        "a.b",
        "x" * (dpop.MAX_PROOF_CHARS + 1),
        "!!.!!.!!",
        _forge({"typ": "JWT", "alg": "ES256", "jwk": {}}, _claims(), bytes(64)),
        _forge({"typ": "dpop+jwt", "alg": "none"}, _claims(), b""),
        _forge({"typ": "dpop+jwt", "alg": "HS256", "jwk": {}}, _claims(), bytes(32)),
    ],
)
def test_malformed_proofs_fail(proof: str | None) -> None:
    with pytest.raises(dpop.ProofError):
        _verify(proof)  # type: ignore[arg-type]


def test_header_and_jwk_must_be_exact() -> None:
    key = ClientKey()
    extra = {"typ": "dpop+jwt", "alg": "ES256", "jwk": key.jwk, "kid": "x"}
    with pytest.raises(dpop.ProofError, match="header"):
        _verify(key.proof("GET", URL, TOKEN, header=extra))
    bad_curve = {"typ": "dpop+jwt", "alg": "ES256", "jwk": {**key.jwk, "crv": "P-384"}}
    with pytest.raises(dpop.ProofError, match="P-256"):
        _verify(key.proof("GET", URL, TOKEN, header=bad_curve))
    off_curve = {
        "typ": "dpop+jwt",
        "alg": "ES256",
        "jwk": {**key.jwk, "y": b64url(bytes(31) + b"\x01")},
    }
    with pytest.raises(dpop.ProofError, match="point"):
        _verify(key.proof("GET", URL, TOKEN, header=off_curve))


def test_signature_must_match_the_header_key() -> None:
    signer, other = ClientKey(), ClientKey()
    header = {"typ": "dpop+jwt", "alg": "ES256", "jwk": other.jwk}
    with pytest.raises(dpop.ProofError, match="signature"):
        _verify(signer.proof("GET", URL, TOKEN, header=header))


@pytest.mark.parametrize(
    "claims",
    [
        {"jti": "short"},
        {"jti": "j" * 129},
        {"jti": 12345678901234567},
        {"iat": "now"},
        {"iat": True},
    ],
)
def test_claim_types_are_checked(claims: dict[str, Any]) -> None:
    with pytest.raises(dpop.ProofError):
        _verify(ClientKey().proof("GET", URL, TOKEN, extra=claims))


def test_jti_hash_is_fixed_size() -> None:
    assert len(dpop.jti_hash("x" * 100)) == 32


@pytest.mark.parametrize("offset", [61, -31])
def test_a_proof_off_only_in_time_is_a_clock_error(offset: int) -> None:
    """#113: told apart, with the proof's key, and still refused."""
    key = ClientKey()
    proof = key.proof("GET", URL, TOKEN)
    when = datetime.fromtimestamp(time.time() + offset + (1 if offset > 0 else -1), UTC)
    with pytest.raises(dpop.ProofClockError) as caught:
        _verify(proof, now=when)
    assert caught.value.proof.jkt == key.jkt


@pytest.mark.parametrize(
    "change",
    [
        {"method": "POST"},
        {"urls": ("https://other.example/auth/me",)},
        {"access_token": "jvs_other"},
    ],
)
def test_a_stale_proof_with_another_fault_is_not_a_clock_error(
    change: dict[str, Any],
) -> None:
    """The clock error is only for a proof right in every other way."""
    proof = ClientKey().proof("GET", URL, TOKEN)
    when = datetime.fromtimestamp(time.time() + 120, UTC)
    with pytest.raises(dpop.ProofError) as caught:
        _verify(proof, now=when, **change)
    assert not isinstance(caught.value, dpop.ProofClockError)
