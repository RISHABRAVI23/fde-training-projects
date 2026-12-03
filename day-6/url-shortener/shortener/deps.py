"""FastAPI dependencies: database sessions and "who is calling".

Tests swap get_session_factory for one pointed at shortener_test (app.dependency_overrides);
everything else, including the background click task, gets its sessions from it.
"""

from collections.abc import Callable, Iterator
from functools import cache
from typing import Annotated

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session, sessionmaker

from shortener import codes, repo
from shortener.db import make_engine, make_session_factory

# "something that makes Sessions when called": the type of a session factory
SessionFactory = sessionmaker[Session]


@cache
def _default_factory() -> SessionFactory:
    """One engine (and connection pool) for the whole process, created on first use."""
    return make_session_factory(make_engine())


def get_session_factory() -> SessionFactory:
    return _default_factory()


def get_session(
    factory: Annotated[SessionFactory, Depends(get_session_factory)],
) -> Iterator[Session]:
    """One session per request, always closed afterwards (which also rolls back anything uncommitted)."""
    with factory() as session:
        yield session


DbSession = Annotated[Session, Depends(get_session)]

# auto_error=False: we raise our own 401 (HTTPBearer's default error status has changed between
# FastAPI versions). Using HTTPBearer at all adds the "Authorize" button to /docs.
bearer = HTTPBearer(auto_error=False)


def current_user(
    session: DbSession,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> int:
    """The caller's user id, from `Authorization: Bearer <token>`. Anything wrong → 401."""
    if credentials is None:  # header missing, or not of the form "Bearer <something>"
        raise _unauthorized("log in first")
    user_id = repo.user_for_token(session, credentials.credentials)
    if user_id is None:
        raise _unauthorized("invalid or expired token")
    return user_id


def _unauthorized(detail: str) -> HTTPException:
    # WWW-Authenticate tells the client which kind of credentials to send (standard for 401)
    return HTTPException(
        status.HTTP_401_UNAUTHORIZED, detail, headers={"WWW-Authenticate": "Bearer"}
    )


CurrentUser = Annotated[int, Depends(current_user)]


def get_code_generator() -> Callable[[], str]:
    """The short-code generator. A dependency so tests can swap in one that collides on purpose."""
    return codes.new_code


CodeGenerator = Annotated[Callable[[], str], Depends(get_code_generator)]
