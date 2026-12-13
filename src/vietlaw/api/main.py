"""FastAPI application factory."""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable, Sequence

import structlog
import uvicorn
from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from vietlaw import __version__
from vietlaw.api import chat, compare, demo, documents, grounding, health, ontology, search, updates
from vietlaw.api import eval as eval_api
from vietlaw.api import feedback as feedback_api
from vietlaw.api import research as research_api
from vietlaw.api import retrieve as retrieve_api
from vietlaw.api import traces as traces_api
from vietlaw.api.security import AccessGuard, install_security
from vietlaw.config import Settings, get_settings
from vietlaw.logs import configure_logging, get_logger
from vietlaw.observability import setup_tracing

log = get_logger(__name__)

REQUEST_ID_HEADER = "X-Request-ID"


def default_health_checks(settings: Settings) -> list[health.HealthCheck]:
    from vietlaw.db.session import get_engine  # deferred: no engine is built when tests inject fake checks

    api_key = settings.qdrant_api_key.get_secret_value() if settings.qdrant_api_key else None
    return [
        health.database_check(get_engine()),
        health.qdrant_check(settings.qdrant_url, settings.health_check_timeout_seconds, api_key),
    ]


def create_app(
    settings: Settings | None = None, *, health_checks: Sequence[health.HealthCheck] | None = None
) -> FastAPI:
    settings = settings or get_settings()
    app = FastAPI(
        title="VietLaw Agent API",
        version=__version__,
        description="Vietnamese legal research with temporal, version-aware retrieval. Not legal advice.",
    )
    app.state.settings = settings
    app.state.health_checks = list(health_checks) if health_checks is not None else default_health_checks(settings)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
        allow_headers=["*"],
    )

    # Registered first so that the request-id middleware below wraps it: rejections carry a request id too.
    install_security(app, settings)

    @app.middleware("http")
    async def request_context(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        incoming = request.headers.get(REQUEST_ID_HEADER, "")
        request_id = incoming if 0 < len(incoming) <= 64 and incoming.isprintable() else uuid.uuid4().hex
        structlog.contextvars.bind_contextvars(request_id=request_id)
        try:
            response = await call_next(request)
        except Exception:
            # Last resort for bugs: log the traceback with the request id, return no internals to the client.
            log.exception("unhandled_error", method=request.method, path=request.url.path)
            response = JSONResponse(
                status_code=500, content={"detail": "internal server error", "request_id": request_id}
            )
        finally:
            structlog.contextvars.clear_contextvars()
        response.headers[REQUEST_ID_HEADER] = request_id
        return response

    app.include_router(health.router)
    app.include_router(compare.router)
    app.include_router(documents.router)
    app.include_router(search.router)
    app.include_router(retrieve_api.router)
    app.include_router(chat.router, dependencies=[AccessGuard])
    app.include_router(updates.router)
    app.include_router(eval_api.router)
    app.include_router(demo.router, dependencies=[AccessGuard])
    app.include_router(research_api.router, dependencies=[AccessGuard])
    app.include_router(ontology.router)
    app.include_router(grounding.router)
    app.include_router(traces_api.router, dependencies=[AccessGuard])
    app.include_router(feedback_api.router)
    setup_tracing(settings, app)
    return app


def run() -> None:
    settings = get_settings()
    configure_logging(settings.log_level, json=settings.log_json)
    log.info("api_starting", host=settings.api_host, port=settings.api_port, env=settings.env.value)
    uvicorn.run(
        create_app(settings),
        host=settings.api_host,
        port=settings.api_port,
        log_config=None,
        proxy_headers=True,
        forwarded_allow_ips=settings.forwarded_allow_ips,
        timeout_graceful_shutdown=settings.shutdown_grace_seconds,
    )
