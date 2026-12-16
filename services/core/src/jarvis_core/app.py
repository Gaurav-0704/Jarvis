"""FastAPI application factory.

Routing rule (CLAUDE.md rule 13): every endpoint requires auth. The only
exceptions are listed in :data:`PUBLIC_ROUTES`: the health probe and the
passkey ceremony endpoints, which can't require a session because they
create one. Every other router is mounted behind ``require_principal``.
A test enumerates all routes and checks both directions. FastAPI's docs and
OpenAPI routes are disabled because they'd be served without auth.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import anyio
import anyio.to_thread
from fastapi import APIRouter, FastAPI, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError

from jarvis_core import (
    __version__,
    audit,
    audit_checkpoint,
    daily,
    egress_events,
    execute_job,
    federation,
    federation_freebusy,
    federation_inbox,
    federation_lists,
    federation_meetings,
    federation_messages,
    federation_pairing,
    personal,
    settings_routes,
    wakeup,
)
from jarvis_core.api import approvals as approvals_api
from jarvis_core.api import badges as badges_api
from jarvis_core.api import captures as captures_api
from jarvis_core.api import chat as chat_api
from jarvis_core.api import commitments as commitments_api
from jarvis_core.api import drafts as drafts_api
from jarvis_core.api import engineering as engineering_api
from jarvis_core.api import google as google_api
from jarvis_core.api import held as held_api
from jarvis_core.api import inbox as inbox_api
from jarvis_core.api import memory as memory_api
from jarvis_core.api import people as people_api
from jarvis_core.api import plan_confirm as plan_confirm_api
from jarvis_core.api import records as records_api
from jarvis_core.api import sources as sources_api
from jarvis_core.api import suggestions as suggestions_api
from jarvis_core.api import tasks as tasks_api
from jarvis_core.api import verifications as verifications_api
from jarvis_core.api import web as web_api
from jarvis_core.auth import handoff, handoff_routes, link
from jarvis_core.auth import routes as auth_routes
from jarvis_core.auth import service as auth_service
from jarvis_core.auth.deps import purge_expired_proofs
from jarvis_core.auth.ratelimit import RateLimiter
from jarvis_core.auth.unbound import revoke_unbound_sessions
from jarvis_core.db import sealed
from jarvis_core.db.engine import make_engine, make_session_factory
from jarvis_core.db.roles import check_app_role
from jarvis_core.emergency import alerts as emergency_alerts
from jarvis_core.emergency import escalation as emergency_escalation
from jarvis_core.emergency import routes as emergency_routes
from jarvis_core.google.client import GoogleClient
from jarvis_core.llm import routes as llm_routes
from jarvis_core.llm.spend import build_gateway, push_notifier, settle_orphaned_holds
from jarvis_core.logging import configure_logging
from jarvis_core.memory import vectors as memory_vectors
from jarvis_core.migrate import require_schema_at_head
from jarvis_core.push import routes as push_routes
from jarvis_core.push import service as push_service
from jarvis_core.security import monitor as guardian_monitor
from jarvis_core.security import routes as security_routes
from jarvis_core.settings import Settings, get_settings
from jarvis_core.web import add_security_headers, mount_web_app
from jarvis_core.worker_health import WorkerHeartbeat
from jarvis_guardian import egress

logger = logging.getLogger(__name__)

# (method, path) pairs reachable without a session. Keep this list short.
PUBLIC_ROUTES: frozenset[tuple[str, str]] = frozenset(
    {
        ("GET", "/health"),
        ("POST", "/auth/register/options"),
        ("POST", "/auth/register/verify"),
        ("POST", "/auth/login/options"),
        ("POST", "/auth/login/verify"),
        ("POST", "/auth/recover/options"),
        ("POST", "/auth/recover/verify"),
        # Link a new device (#45): the new device has no session yet.
        ("POST", "/auth/link/options"),
        ("POST", "/auth/link/verify"),
        ("POST", "/auth/link/claim"),
        # Native passkey ceremonies in the browser sheet (#263, ADR 0023): the
        # page has no session (a one-time token in the URL fragment); the app
        # claims with its verifier and a proof from its key. Starting one
        # (/auth/handoff/start) needs the app's session.
        ("POST", "/auth/handoff/view"),
        ("POST", "/auth/handoff/options"),
        ("POST", "/auth/handoff/verify"),
        ("POST", "/auth/handoff/link/verify"),
        ("POST", "/auth/handoff/claim"),
        # The federation agent card (ADR 0034): fixed public metadata, 404
        # unless JARVIS_FEDERATION_ORIGIN is set, rate-limited.
        ("GET", "/.well-known/agent-card.json"),
        # The federation inbox (ADR 0034): authenticated by the envelope (a
        # paired peer's signature), never by a session; one generic refusal.
        ("POST", "/federation/inbox"),
        # Pairing (ADR 0034): authenticated by the one-time invite code; every
        # refusal the same in code, body and timing.
        ("POST", "/federation/pair"),
    }
)

health_router = APIRouter()


# Every route stays in the (never served) OpenAPI schema: the auth test walks
# app.openapi() to find all routes. Never set include_in_schema=False.
@health_router.get("/health")
def health(request: Request) -> dict[str, str]:
    """Liveness probe. Unauthenticated by design. Reveals only status and
    whether this process's job worker is ok, stale or off (#95), never a
    timestamp. A stale worker doesn't fail the probe: it would restart the
    service rather than say what's wrong."""
    beat: WorkerHeartbeat | None = getattr(request.app.state, "worker", None)
    return {"status": "ok", "worker": beat.status() if beat else "off"}


def _register_error_handlers(app: FastAPI) -> None:
    """Map auth policy exceptions to stable status codes and error codes."""

    def _json(code: int, detail: str) -> JSONResponse:
        return JSONResponse(status_code=code, content={"detail": detail})

    async def step_up(_: Request, __: Exception) -> JSONResponse:
        return _json(status.HTTP_403_FORBIDDEN, "step_up_required")

    async def last_device(_: Request, __: Exception) -> JSONResponse:
        return _json(status.HTTP_409_CONFLICT, "cannot_revoke_last_device")

    app.add_exception_handler(auth_service.StepUpRequiredError, step_up)
    app.add_exception_handler(auth_service.LastDeviceError, last_device)


def _add_cors(app: FastAPI, settings: Settings) -> None:
    """Allow the app's own origins (the WebAuthn ``allowed_origins``) only.

    No cookies are used (bearer tokens), so credentials stay off and there is
    no wildcard. CORS doesn't replace auth: every route still checks the
    session (ADR 0004).
    """
    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(settings.allowed_origins),
        allow_credentials=False,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
        allow_headers=["Authorization", "Content-Type", "DPoP", "X-Bootstrap-Token"],
        # The clock 401 carries the server's time for the app to read (#113).
        expose_headers=["Server-Time"],
        max_age=600,
    )


def _sweeps() -> tuple[tuple[str, Callable[[Any], object]], ...]:
    return (
        ("stale_runs", personal.fail_stale_runs),
        ("orphaned_holds", settle_orphaned_holds),
        ("expired_proofs", purge_expired_proofs),
        ("ended_handoffs", handoff.purge_ended),  # #263
        ("ended_links", link.purge_ended),
        ("stuck_executions", execute_job.sweep),  # → failed (ADR 0022 D4)
        ("unbound_sessions", revoke_unbound_sessions),  # #117
        ("federation_seen_ids", federation.purge_expired_seen),  # #303
        ("federation_pairings", federation_pairing.purge_expired_pairings),
    )


def _sweep_once(factory: Any) -> None:
    # Each sweep has its own try, so one failing doesn't hold up the rest
    # until the next tick (#242).
    for name, sweep in _sweeps():
        try:
            sweep(factory)
        except SQLAlchemyError as exc:
            # No schema yet (local dev before migrating). Deployed apps refuse
            # to start without the schema, so this doesn't hide a real failure.
            logger.warning(
                "sweep skipped", extra={"sweep": name, "error": type(exc).__name__}
            )
        except Exception as exc:
            logger.error(
                "sweep failed", extra={"sweep": name, "error": type(exc).__name__}
            )


async def _sweep_forever(factory: Any) -> None:
    while True:
        await anyio.sleep(personal.SWEEP_SECONDS)
        await anyio.to_thread.run_sync(_sweep_once, factory)


JOB_POLL_SECONDS = 30.0


def _audit_alert(settings: Settings) -> audit_checkpoint.Alert:
    notify = push_notifier(settings)

    def alert(db: Any, owner_id: Any) -> None:
        notify(db, owner_id, push_service.Kind.AUDIT_ALERT, datetime.now(UTC))

    return alert


def _audit_tick(app: FastAPI) -> bool:
    """The audit verification job; runs whatever the daily jobs did."""
    try:
        settings: Settings = app.state.settings
        path = settings.audit_checkpoint_path
        app.state.audit_checkpoints.tick(
            app.state.session_factory,
            path=Path(path) if path else None,
            alert=_audit_alert(settings),
        )
    except Exception as exc:
        logger.error("audit verification failed", extra={"error": type(exc).__name__})
        return False
    return True


def _reminder_tick(app: FastAPI) -> bool:
    """Approval reminders (#197, ADR 0006 decision 5): a pending approval the
    owner hasn't opened is pushed again every 2 hours, at most 5 times."""
    try:
        with app.state.session_factory() as db, db.begin():
            push_service.remind_pending_approvals(
                db, app.state.settings, now=datetime.now(UTC)
            )
    except Exception as exc:
        logger.error("approval reminders failed", extra={"error": type(exc).__name__})
        return False
    return True


def _escalation_tick(app: FastAPI) -> bool:
    """Phase 8 (ADR 0038): repeat the push for unanswered critical findings,
    and queue calls only if the owner turned calls on (2026-12-06)."""
    try:
        settings: Settings = app.state.settings
        emergency_alerts.tick(
            app.state.session_factory,
            settings,
            guardian_monitor.push_sender(settings),
        )
        if settings.emergency_calls_enabled:
            emergency_escalation.tick(app.state.session_factory)
    except Exception as exc:
        logger.error("emergency escalation failed", extra={"error": type(exc).__name__})
        return False
    return True


def _monitor_tick(app: FastAPI) -> bool:
    """The Guardian monitor (#143): code rules over the activity log."""
    try:
        settings: Settings = app.state.settings
        scheduler = app.state.guardian_monitor
        tick = scheduler.tick(
            app.state.session_factory,
            settings,
            guardian_monitor.push_sender(settings),
        )
    except Exception as exc:
        logger.error("guardian monitor failed", extra={"error": type(exc).__name__})
        return False
    del tick  # what this tick did doesn't matter: a stuck lock does
    if getattr(scheduler, "stuck", False):
        # Another holder kept the lock for several passes (a slow process or
        # a leaked lock): alerts may have stopped, so the heartbeat stops too,
        # on every tick until a pass runs (most ticks are "not due").
        logger.error("guardian monitor lock held elsewhere for several passes")
        return False
    return True


def _memory_tick(app: FastAPI) -> None:
    """Embed pending memories through the local sidecar (Phase 13.1b, ADR
    0046). Never stops the heartbeat: with the sidecar down, memories wait
    as pending and search uses keywords."""
    embedder = getattr(app.state, "embedder", None)
    if embedder is None:
        return
    try:
        memory_vectors.embed_due(app.state.session_factory, embedder)
    except Exception as exc:
        logger.error("memory embedding failed", extra={"error": type(exc).__name__})


def _jobs_once(app: FastAPI) -> None:
    daily_ok = True
    try:
        daily.tick(app.state.session_factory, app.state.gateway, app.state.settings)
    except Exception as exc:
        logger.error("job tick failed", extra={"error": type(exc).__name__})
        daily_ok = False
    # Its own try: a failing daily job must not stop the audit check (#18).
    audit_ok = _audit_tick(app)
    # Its own try too: the Guardian monitor (#143) runs whatever else failed.
    monitor_ok = _monitor_tick(app)
    # After the monitor: this pass's findings can be called about (ADR 0038).
    calls_ok = _escalation_tick(app)
    reminders_ok = _reminder_tick(app)
    _memory_tick(app)
    if daily_ok and audit_ok and monitor_ok and calls_ok and reminders_ok:
        app.state.worker.beat()  # only completed ticks count (#95)


def _jobs_woken(app: FastAPI) -> None:
    """Woken by a new job (#385): run due jobs only. The full tick (and the
    heartbeat) stays on the poll."""
    try:
        daily.run_jobs(app.state.session_factory, app.state.gateway, app.state.settings)
    except Exception as exc:
        logger.error("woken job run failed", extra={"error": type(exc).__name__})


async def _wait_for_wake(seconds: float) -> bool:
    """Wait up to ``seconds`` for :data:`wakeup.signal`; True if it came.
    The event is cleared before returning, so a job added while the
    worker runs wakes it again."""
    woke = await anyio.to_thread.run_sync(
        wakeup.signal.wait, seconds, abandon_on_cancel=True
    )
    wakeup.signal.clear()
    return woke


async def _jobs_forever(app: FastAPI) -> None:
    logger.info("job worker started", extra={"poll_seconds": JOB_POLL_SECONDS})
    while True:
        await anyio.to_thread.run_sync(_jobs_once, app)
        # Until the next poll, run due jobs whenever one is added (#385).
        deadline = anyio.current_time() + JOB_POLL_SECONDS
        while (left := deadline - anyio.current_time()) > 0:
            if await _wait_for_wake(left):
                await anyio.to_thread.run_sync(_jobs_woken, app)


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Background work in this process:

    * fail Personal CEO runs whose process is gone (#51): once at startup,
      then every ``SWEEP_SECONDS``;
    * the job scheduler and worker (#55), every ``JOB_POLL_SECONDS``, when
      ``settings.jobs_on()``. Several instances can run it: jobs are claimed
      with SKIP LOCKED and enqueued idempotently. A new job wakes it at
      once (#385): in this process, and through one LISTEN connection.
    """
    factory = getattr(app.state, "session_factory", None)
    if factory is None:
        yield
        return
    await anyio.to_thread.run_sync(_sweep_once, factory)
    jobs_on = app.state.settings.jobs_on()
    app.state.worker = WorkerHeartbeat(jobs_on, JOB_POLL_SECONDS)
    listener: wakeup.Listener | None = None
    if jobs_on:
        wakeup.enable()
        listener = wakeup.Listener(wakeup.listen_url(app.state.engine.url)).start()
    try:
        async with anyio.create_task_group() as tg:
            tg.start_soon(_sweep_forever, factory)
            if jobs_on:
                tg.start_soon(_jobs_forever, app)
            yield
            tg.cancel_scope.cancel()
    finally:
        if listener is not None:
            wakeup.disable()
            wakeup.signal.set()  # release an abandoned wait's thread
            await anyio.to_thread.run_sync(listener.stop)


def include_api_routers(app: FastAPI) -> None:
    """Mount every API router: public ones (health, passkey ceremonies) and
    the rest, each behind a session (router-level dependency)."""
    # Public: health + passkey ceremonies only.
    app.include_router(health_router)
    app.include_router(federation.router)
    app.include_router(federation_inbox.router)
    app.include_router(federation_pairing.public_router)
    app.include_router(federation_pairing.router)
    app.include_router(federation_messages.router)
    app.include_router(federation_freebusy.router)
    app.include_router(federation_meetings.router)
    app.include_router(federation_lists.router)
    app.include_router(auth_routes.public_router)
    # Everything else: session required (router-level dependency).
    app.include_router(auth_routes.protected_router)
    app.include_router(handoff_routes.public_router)  # native ceremonies (#263)
    app.include_router(handoff_routes.protected_router)
    app.include_router(settings_routes.router)
    app.include_router(tasks_api.router)
    app.include_router(chat_api.router)
    app.include_router(plan_confirm_api.router)
    app.include_router(captures_api.router)
    app.include_router(commitments_api.router)
    app.include_router(drafts_api.router)
    app.include_router(engineering_api.router)
    app.include_router(people_api.router)
    app.include_router(memory_api.router)
    app.include_router(verifications_api.router)
    app.include_router(sources_api.router)
    app.include_router(held_api.router)
    app.include_router(inbox_api.router)
    app.include_router(suggestions_api.router)
    app.include_router(approvals_api.router)
    app.include_router(badges_api.router)
    app.include_router(records_api.router)
    app.include_router(push_routes.router)
    app.include_router(llm_routes.router)
    app.include_router(security_routes.router)
    app.include_router(emergency_routes.router)
    app.include_router(google_api.router)
    app.include_router(google_api.email_router)
    app.include_router(web_api.router)


def api_routes() -> list[tuple[str, str]]:
    """Every API ``(METHOD, path)`` pair, read from a bare app with the same
    routers (no settings, no database). The self-audit probes these."""
    bare = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    include_api_routers(bare)
    methods = {"get", "post", "put", "patch", "delete"}
    return sorted(
        (method.upper(), path)
        for path, ops in bare.openapi()["paths"].items()
        for method in ops
        if method in methods
    )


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
        lifespan=_lifespan,
    )
    app.state.settings = settings
    app.state.rate_limiter = RateLimiter()  # public auth routes (#15)
    app.state.google_client = GoogleClient()  # egress-checked (#69, ADR 0021)
    # Audit keys (#18, ADR 0015): keyed chain hashes once set.
    audit.configure(settings.audit_keyring())
    if settings.audit_keys is None and settings.is_deployed():
        logger.warning("JARVIS_AUDIT_KEYS is not set: audit hashes are unkeyed")
    app.state.guardian_monitor = guardian_monitor.Scheduler(
        settings.guardian_monitor_minutes
    )
    app.state.audit_checkpoints = audit_checkpoint.Scheduler(
        settings.audit_checkpoint_minutes
    )
    if settings.encryption_keys is not None and settings.name_hash_keys is not None:
        # Field-level encryption (ADR 0009). Without both keyrings, sealed
        # reads and writes fail closed; deployed apps refuse to start.
        sealed.configure(settings.keyring(), settings.name_hash_keyring())
    memory_vectors.CACHE.configure(
        settings.memory_vector_owner_mb * memory_vectors.MB,
        settings.memory_vector_process_mb * memory_vectors.MB,
    )
    # The local embedding sidecar (laptop only); None means keyword-only memory.
    app.state.embedder = None
    if settings.embedder_url is not None and settings.embedder_token is not None:
        from jarvis_core.memory.embedder_client import EmbedderClient

        app.state.embedder = EmbedderClient(
            settings.embedder_url, settings.embedder_token.get_secret_value()
        )
    _register_error_handlers(app)
    _add_cors(app, settings)
    add_security_headers(app)
    if settings.database_url is not None:
        engine = make_engine(settings.sqlalchemy_url())
        if settings.is_deployed():
            # Fail the deploy rather than serve 500s on a missing schema (#22).
            require_schema_at_head(engine)
        if settings.migration_database_url is not None or settings.require_app_role:
            # The owner split the URLs (#18), or the host asks for it (the
            # laptop, #136): the app's role must not be able to rewrite the
            # audit log. Refuse to start otherwise.
            with engine.connect() as conn:
                check_app_role(conn)
        app.state.engine = engine
        app.state.session_factory = make_session_factory(engine)
        # Refused outbound requests are audited and the owner told (#69).
        egress.set_block_handler(
            egress_events.make_handler(
                app.state.session_factory, push_notifier(settings)
            )
        )
        # A tailnet peer is reached only through the sidecar's proxy (ADR 0034).
        egress.configure_federation_proxy(settings.federation_proxy)
    app.state.gateway = build_gateway(
        settings, getattr(app.state, "session_factory", None)
    )

    include_api_routers(app)
    # Static web app at /app/ (public, no data) plus GET / redirect (#33).
    mount_web_app(app, settings.web_dir)

    logger.info("core started", extra={"environment": settings.environment.value})
    return app
