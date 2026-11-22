"""FastAPI application factory.

Routing rule (CLAUDE.md rule 13): every endpoint requires auth. Public
routes are the explicit exception and are registered only through
:data:`public_router`. FastAPI's own docs and OpenAPI routes are disabled
because they would otherwise be served without auth.
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, FastAPI

from jarvis_core import __version__
from jarvis_core.db.engine import make_engine, make_session_factory
from jarvis_core.logging import configure_logging
from jarvis_core.settings import Settings, get_settings

logger = logging.getLogger(__name__)

public_router = APIRouter()


@public_router.get("/health", include_in_schema=False)
def health() -> dict[str, str]:
    """Liveness probe. Unauthenticated by design; reveals nothing but status."""
    return {"status": "ok"}


def create_app(settings: Settings | None = None) -> FastAPI:
    """Build the application. ``uvicorn jarvis_core.app:create_app --factory``."""
    settings = settings or get_settings()
    configure_logging(settings.log_level, settings.secret_values())
    settings.validate_for_environment()

    app = FastAPI(
        title="core",
        version=__version__,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.settings = settings
    if settings.database_url is not None:
        engine = make_engine(settings.sqlalchemy_url())
        app.state.engine = engine
        app.state.session_factory = make_session_factory(engine)
    app.include_router(public_router)
    logger.info("core started", extra={"environment": settings.environment.value})
    return app
