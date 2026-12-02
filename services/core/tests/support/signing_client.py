"""A TestClient that signs DPoP-style proofs like the app (#17)."""

from __future__ import annotations

from typing import Any

from fastapi.testclient import TestClient as _TestClient
from softauthn import DPoPAuth


class SigningTestClient(_TestClient):
    """``TestClient`` whose requests carry proofs (see ``softauthn.DPoPAuth``)."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.auth = DPoPAuth()
