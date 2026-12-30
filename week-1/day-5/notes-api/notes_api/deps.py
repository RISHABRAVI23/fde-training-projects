"""Dependencies: the database session, the stores, the caller's identity (401) and the validated JSON body (422).

Why the body is read by a dependency instead of a normal FastAPI body parameter:
FastAPI parses JSON *before* running dependencies, so "no token + broken JSON" would give 422.
The contract says 401 must win. Reading the body in a dependency that depends on current_user
means validation can only happen after authentication succeeded.
"""

import os
import uuid
from collections.abc import Awaitable, Callable, Iterator
from functools import cache
from typing import Annotated, TypeVar

from fastapi import Depends, Header, Request
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, ValidationError
from redis import Redis
from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker

from notes_api.cache import CachedNoteRepo
from notes_api.db import make_engine, make_session_factory
from notes_api.errors import APIError
from notes_api.exports import export_dir
from notes_api.google import (
    GoogleClient,
    GoogleSettings,
    load_google_settings,
    make_google_client,
)
from notes_api.jobs import TAG_NOTE, JobQueue
from notes_api.metered_client import MeteredModelClient
from notes_api.model_client import ModelClient, StubModelClient
from notes_api.model_factory import make_model_client
from notes_api.model_settings import (
    ModelSettings,
    load_model_settings,
    load_tagging_settings,
)
from notes_api.prompts import load_prompt
from notes_api.rate_limit import RateLimiter, rate_limiter_from_env
from notes_api.redis_client import make_redis
from notes_api.redis_throttle import redis_auth_throttle
from notes_api.security import InvalidTokenError, TokenCodec, load_jwt_secret, now
from notes_api.services import AuthService, ExportService, NoteService
from notes_api.store import (
    Clock,
    ExportRepo,
    NoteAiRepo,
    NoteRepo,
    PasswordResetRepo,
    RefreshTokenRepo,
    User,
    UserRepo,
)
from notes_api.store_pg import (
    PgExportStore,
    PgJobQueue,
    PgNoteAiStore,
    PgNoteStore,
    PgPasswordResetStore,
    PgRefreshTokenStore,
    PgUserStore,
)
from notes_api.throttle import AuthThrottle

MAX_BODY_BYTES = 4096
ASSISTANT_PROMPT = "assistant_v1"

Model = TypeVar("Model", bound=BaseModel)

# ---------- database session and stores (tests replace these with app.dependency_overrides) ----------


@cache  # create the engine (and its connection pool) once, on first use, not at import time
def get_session_factory() -> sessionmaker:  # type: ignore[type-arg]
    return make_session_factory(make_engine())


def get_session() -> Iterator[Session]:
    """One session per request. FastAPI caches it, so every store in a request shares it.

    The stores commit their own writes; closing the session returns the connection to the pool
    (and rolls back anything left uncommitted, e.g. after an error).
    """
    with get_session_factory()() as session:
        yield session


def get_user_store(session: Annotated[Session, Depends(get_session)]) -> UserRepo:
    return PgUserStore(session)


@cache  # one Redis client (and its connection pool) for the whole process
def get_redis() -> Redis:
    return make_redis()


def get_readiness_problems(
    session: Annotated[Session, Depends(get_session)],
    redis: Annotated[Redis, Depends(get_redis)],
) -> list[str]:
    """Names of the dependencies that do not answer right now (empty list = ready).

    Only names, never the exception text: this is shown to anyone who can reach /health/ready.
    """
    problems: list[str] = []
    try:
        session.execute(text("SELECT 1"))
    except Exception:  # noqa: BLE001 - any failure at all means "not ready"
        problems.append("database")
    try:
        redis.ping()
    except Exception:  # noqa: BLE001 - any failure at all means "not ready"
        problems.append("redis")
    return problems


def get_note_store(
    session: Annotated[Session, Depends(get_session)],
    redis: Annotated[Redis, Depends(get_redis)],
) -> NoteRepo:
    if load_tagging_settings() is None:
        store = PgNoteStore(session)
    else:
        store = PgNoteStore(session, on_text_saved=tag_later(PgJobQueue(session)))
    # NOTE_CACHE=off skips the cache, so a load test can compare with and without it
    if os.environ.get("NOTE_CACHE") == "off":
        return store
    return CachedNoteRepo(store, redis)


def get_job_queue(session: Annotated[Session, Depends(get_session)]) -> JobQueue:
    """The job queue, on the SAME session as the stores: a job written here is committed or
    rolled back together with the change that caused it (the transactional outbox)."""
    return PgJobQueue(session)


def tag_later(jobs: JobQueue) -> Callable[[uuid.UUID, int], None]:
    """Queue the tagging of a note. The caller's commit saves the job together with the note."""

    def enqueue(note_id: uuid.UUID, version: int) -> None:
        jobs.enqueue(
            kind=TAG_NOTE,
            payload={"note_id": str(note_id)},
            idempotency_key=f"tag-note:{note_id}:{version}",
            max_attempts=3,  # each attempt may cost money
        )

    return enqueue


def get_note_ai_store(session: Annotated[Session, Depends(get_session)]) -> NoteAiRepo:
    return PgNoteAiStore(session)


def get_note_service(
    notes: Annotated[NoteRepo, Depends(get_note_store)],
    users: Annotated[UserRepo, Depends(get_user_store)],
    jobs: Annotated[JobQueue, Depends(get_job_queue)],
    ai: Annotated[NoteAiRepo, Depends(get_note_ai_store)],
) -> NoteService:
    return NoteService(notes, users, jobs, ai)


def get_export_store(session: Annotated[Session, Depends(get_session)]) -> ExportRepo:
    return PgExportStore(session)


def get_export_service(
    exports: Annotated[ExportRepo, Depends(get_export_store)],
    jobs: Annotated[JobQueue, Depends(get_job_queue)],
) -> ExportService:
    # export_dir() is read per request (not cached) so tests can point it at a temporary folder
    return ExportService(exports, jobs, export_dir())


@cache  # read the secret once; main.py's startup check has already made sure it exists
def get_token_codec() -> TokenCodec:
    return TokenCodec(load_jwt_secret())


def get_refresh_token_store(
    session: Annotated[Session, Depends(get_session)],
) -> RefreshTokenRepo:
    return PgRefreshTokenStore(session)


def get_clock() -> Clock:
    """The clock for refresh-token times. Tests swap it for one they can move forward."""
    return now


@cache  # the counts live in Redis; one object per process is enough
def get_auth_throttle() -> AuthThrottle:
    return redis_auth_throttle(get_redis(), now)


def get_reset_token_store(
    session: Annotated[Session, Depends(get_session)],
) -> PasswordResetRepo:
    return PgPasswordResetStore(session)


@cache
def get_app_base_url() -> str:
    """Where the app's pages live: reset links point here, and Google sign-in ends here."""
    return os.environ.get("APP_BASE_URL", "http://127.0.0.1:8000")


# ---------- sign in with Google (optional) ----------


@cache  # main.py's startup check has already rejected half a configuration
def get_google_settings() -> GoogleSettings | None:
    return load_google_settings()


@cache  # one client per process: it keeps Google's keys cached between sign-ins
def _google_client_for(settings: GoogleSettings) -> GoogleClient:
    return make_google_client(settings)


def require_google_settings(
    settings: Annotated[GoogleSettings | None, Depends(get_google_settings)],
) -> GoogleSettings:
    """Not configured → the same 404 as a route that doesn't exist."""
    if settings is None:
        raise APIError(404, "not_found", "Sign-in with Google is not set up here.")
    return settings


def get_google_client(
    settings: Annotated[GoogleSettings, Depends(require_google_settings)],
) -> GoogleClient:
    return _google_client_for(settings)


def get_auth_service(
    users: Annotated[UserRepo, Depends(get_user_store)],
    tokens: Annotated[TokenCodec, Depends(get_token_codec)],
    refresh_tokens: Annotated[RefreshTokenRepo, Depends(get_refresh_token_store)],
    reset_tokens: Annotated[PasswordResetRepo, Depends(get_reset_token_store)],
    throttle: Annotated[AuthThrottle, Depends(get_auth_throttle)],
    jobs: Annotated[JobQueue, Depends(get_job_queue)],
    clock: Annotated[Clock, Depends(get_clock)],
) -> AuthService:
    return AuthService(
        users, tokens, refresh_tokens, reset_tokens, throttle, jobs, clock
    )


# ---------- identity ----------


@cache
def get_rate_limiter() -> RateLimiter:
    return rate_limiter_from_env(get_redis())


def current_user(
    auth: Annotated[AuthService, Depends(get_auth_service)],
    limiter: Annotated[RateLimiter, Depends(get_rate_limiter)],
    authorization: Annotated[str | None, Header()] = None,
) -> User:
    """The caller, from `Authorization: Bearer <token>`. Every failure is the same 401.

    A known caller then spends one rate-limit token, or gets 429.

    One message for all failures: telling an attacker *why* a token failed (expired vs
    bad signature) helps them; the real reason is only useful in server logs.
    """
    scheme, _, token = (authorization or "").partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise APIError(
            401,
            "unauthenticated",
            "An 'Authorization: Bearer <token>' header is required.",
        )
    try:
        user = auth.user_for_token(token.strip())
    except InvalidTokenError:
        raise APIError(
            401, "unauthenticated", "The access token is invalid or expired."
        ) from None
    wait = limiter.seconds_to_wait(f"user:{user.id}")
    if wait:
        raise APIError(
            429,
            "rate_limited",
            "Too many requests. Wait a moment and try again.",
            headers={"Retry-After": str(wait)},
        )
    return user


def current_user_no_session(
    user: Annotated[User, Depends(current_user)],
    session: Annotated[Session, Depends(get_session)],
) -> User:
    """current_user, then give the database connection back at once.

    A streamed answer can last a minute, and FastAPI keeps get_session open until the response is
    finished. Without this, 30 people chatting would use up the pool and stop the whole API.
    """
    session.close()
    return user


# ---------- the assistant ----------


@cache  # one client (and connection pool) per process; main.py closes it at shutdown
def _model_client_for(settings: ModelSettings) -> StubModelClient | MeteredModelClient:
    return make_model_client(settings, load_prompt(ASSISTANT_PROMPT))


def get_model_client() -> ModelClient:
    """A model is optional: without one the rest of the app works and the assistant says 503."""
    settings = load_model_settings()
    if settings is None:
        raise APIError(
            503, "assistant_unavailable", "The assistant is not set up here."
        )
    return _model_client_for(settings)


async def close_model_client() -> None:
    settings = load_model_settings()
    if settings and _model_client_for.cache_info().currsize:
        await _model_client_for(settings).aclose()
        _model_client_for.cache_clear()


# ---------- the request body ----------


async def _read_and_validate(request: Request, model: type[Model]) -> Model:
    raw = await request.body()
    # second line of defence: the middleware checks the Content-Length header first
    if len(raw) > MAX_BODY_BYTES:
        raise APIError(
            413, "payload_too_large", f"Request body is over {MAX_BODY_BYTES} bytes."
        )
    try:
        return model.model_validate_json(raw)
    except ValidationError as e:
        # Re-raise in FastAPI's format so the same 422 handler formats it. "body" prefix = where the error is.
        errors = [
            {**err, "loc": ("body", *err["loc"])} for err in e.errors(include_url=False)
        ]
        raise RequestValidationError(errors) from None


def body_of(model: type[Model]) -> Callable[[Request], Awaitable[Model]]:
    """A dependency that returns the validated body. No identity needed (POST /users)."""

    async def dependency(request: Request) -> Model:
        return await _read_and_validate(request, model)

    return dependency


def authed_body_of(model: type[Model]) -> Callable[..., Awaitable[Model]]:
    """Like body_of, but only after current_user succeeded (so 401 comes before 422)."""

    async def dependency(
        request: Request, _user: Annotated[User, Depends(current_user)]
    ) -> Model:
        return await _read_and_validate(request, model)

    return dependency
