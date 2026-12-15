"""Puts the parts together. Run: uvicorn --factory misbeh.main:create_app"""

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from . import __version__
from .ai.model import LanguageModel, OpenAIModel
from .api import router
from .auth import TokenVerifier, build_verifier
from .config import Settings
from .errors import MisbehError
from .logging import configure_logging, get_logger
from .middleware import RequestGuard
from .observability import setup_tracing
from .service import Service

log = get_logger(__name__)


async def _known_error(_: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, MisbehError)  # noqa: S101  (registered for this type only)
    headers = {"WWW-Authenticate": "Bearer"} if exc.status == 401 else None
    body = {"code": exc.code, "detail": str(exc)}
    return JSONResponse(body, status_code=exc.status, headers=headers)


async def _bad_input(_: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, RequestValidationError)  # noqa: S101
    # Without the input itself: it would be copied into every proxy's and client's logs.
    problems = [{"where": list(e["loc"]), "problem": e["msg"]} for e in exc.errors()]
    return JSONResponse({"code": "invalid_input", "detail": problems}, status_code=422)


async def _unexpected(_: Request, exc: Exception) -> JSONResponse:
    # The type only: messages can carry what the user wrote.
    log.error("unexpected_error", error=type(exc).__name__)
    detail = "Something went wrong on our side. Try again later."
    return JSONResponse({"code": "error", "detail": detail}, status_code=500)


def create_app(
    settings: Settings | None = None,
    model: LanguageModel | None = None,
    verifier: TokenVerifier | None = None,
) -> FastAPI:
    settings = settings or Settings()
    configure_logging(settings.log_level, json=settings.log_json)
    # Errors must not show query parameters: they hold what the user wrote.
    engine = create_async_engine(
        settings.database_url.get_secret_value(), pool_pre_ping=True, hide_parameters=True
    )
    model = model or OpenAIModel(settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
        tracing = setup_tracing(app, "misbeh")
        if settings.auth_mode == "dev":
            log.warning("dev_sign_in", note="Static test tokens. Local use only.")
        log.info("startup", environment=settings.environment, tracing=tracing)
        yield
        await model.close()
        await engine.dispose()
        log.info("shutdown")

    show_docs = settings.environment == "dev"
    app = FastAPI(
        title="Misbeh",
        version=__version__,
        lifespan=lifespan,
        openapi_url="/openapi.json" if show_docs else None,
    )
    app.state.verifier = verifier or build_verifier(settings)
    app.state.service = Service(
        async_sessionmaker(engine, expire_on_commit=False),
        model,
        messages_per_day=settings.messages_per_day,
        messages_per_conversation=settings.messages_per_conversation,
    )
    app.include_router(router)
    app.add_exception_handler(MisbehError, _known_error)
    app.add_exception_handler(RequestValidationError, _bad_input)
    app.add_exception_handler(Exception, _unexpected)
    if settings.allowed_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=settings.allowed_origins,
            allow_methods=["GET", "POST", "PATCH", "DELETE"],
            allow_headers=["Authorization", "Content-Type"],
        )
    app.add_middleware(RequestGuard)

    @app.get("/health", tags=["ops"])
    async def health() -> dict[str, str]:
        """The process is up. Checks nothing else."""
        return {"status": "ok"}

    @app.get("/ready", tags=["ops"])
    async def ready() -> JSONResponse:
        """Ready for traffic: the database answers."""
        try:
            async with engine.connect() as connection:
                await connection.execute(text("SELECT 1"))
        except Exception as exc:
            log.error("not_ready", error=type(exc).__name__)
            return JSONResponse({"status": "unavailable"}, status_code=503)
        return JSONResponse({"status": "ok"})

    return app
