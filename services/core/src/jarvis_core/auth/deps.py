"""FastAPI dependencies for authentication."""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy.orm import Session

from jarvis_core.auth.service import AuthError, Principal, authenticate
from jarvis_core.db.engine import get_db
from jarvis_core.settings import Settings

UNAUTHORIZED = HTTPException(
    status_code=status.HTTP_401_UNAUTHORIZED,
    detail="unauthorized",
    headers={"WWW-Authenticate": "Bearer"},
)

# scope="function": the commit after get_db's yield runs before the response is
# sent. With the default ("request") scope FastAPI sends the response first, so
# a client's next request could read before this one's commit landed (#96).
DbSession = Annotated[Session, Depends(get_db, scope="function")]


def get_settings_dep(request: Request) -> Settings:
    """The app's settings."""
    settings: Settings = request.app.state.settings
    return settings


SettingsDep = Annotated[Settings, Depends(get_settings_dep)]


def require_principal(request: Request, db: DbSession) -> Principal:
    """Resolve ``Authorization: Bearer <session token>`` or answer 401."""
    header = request.headers.get("authorization", "")
    scheme, _, token = header.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise UNAUTHORIZED
    try:
        return authenticate(db, token.strip())
    except AuthError:
        raise UNAUTHORIZED from None


CurrentPrincipal = Annotated[Principal, Depends(require_principal)]


def fail_unauthorized(db: Session) -> HTTPException:
    """Commit what the failed attempt must keep (consumed challenge, failure
    audit entry), then return the 401 to raise."""
    db.commit()
    return UNAUTHORIZED
