"""Routes (DESIGN.md section 2). Run locally with:  uvicorn shortener.main:app --reload

Route order matters: FastAPI tries routes in the order they are defined, so the catch-all
redirect `/{code}` is registered LAST, after every fixed path.
"""

import datetime as dt
import logging
import re
from typing import Annotated

from fastapi import BackgroundTasks, Depends, FastAPI, HTTPException, Query, status
from fastapi.responses import JSONResponse, RedirectResponse
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from shortener import repo
from shortener.codes import CODE_PATTERN
from shortener.config import base_url
from shortener.db import LinkRow
from shortener.deps import (
    CodeGenerator,
    CurrentUser,
    DbSession,
    SessionFactory,
    get_session_factory,
)
from shortener.schemas import (
    DayClicks,
    LinkIn,
    LinkOut,
    LinkPage,
    LoginIn,
    StatsOut,
    TokenOut,
    UserIn,
    UserOut,
)

logging.basicConfig(
    level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
)
log = logging.getLogger("shortener")

app = FastAPI(title="URL shortener")


def find_link_or_404(session: DbSession, code: str) -> LinkRow:
    """The link for `code`, or 404. A code that can't be valid (not 8 letters/digits) is a 404
    without touching the database. (Path(pattern=...) would answer 422 instead, so we check here.)"""
    link = repo.get_link(session, code) if re.fullmatch(CODE_PATTERN, code) else None
    if link is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "code not found")
    return link


def link_out(link: LinkRow) -> LinkOut:
    return LinkOut(
        code=link.code,
        short_url=f"{base_url()}/{link.code}",
        title=link.title,
        target_url=link.target_url,
        created_at=link.created_at,
    )


# ---------- users and login ----------


@app.post("/users", status_code=status.HTTP_201_CREATED, response_model=UserOut)
def create_user(body: UserIn, session: DbSession) -> UserOut:
    try:
        user = repo.create_user(
            session, name=body.name, email=body.email, password=body.password
        )
    except repo.EmailTaken:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "email already registered"
        ) from None
    return UserOut.model_validate(user, from_attributes=True)


@app.post("/login", response_model=TokenOut)
def login(body: LoginIn, session: DbSession) -> TokenOut:
    result = repo.login(session, email=body.email, password=body.password)
    if result is None:
        # One message for "no such email" and "wrong password": nobody can probe which emails exist.
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "wrong email or password",
            headers={"WWW-Authenticate": "Bearer"},
        )
    token, expires_at = result
    return TokenOut(token=token, expires_at=expires_at)


# ---------- links ----------


@app.post("/links", status_code=status.HTTP_201_CREATED, response_model=LinkOut)
def create_link(
    body: LinkIn, session: DbSession, user_id: CurrentUser, make_code: CodeGenerator
) -> LinkOut:
    try:
        link = repo.create_link(
            session,
            owner_id=user_id,  # from the token, never from the request body
            target_url=body.url,
            title=body.title,
            make_code=make_code,
        )
    except repo.NoFreeCode:
        log.error("no free short code after %d attempts", repo.CODE_ATTEMPTS)
        raise HTTPException(
            status.HTTP_500_INTERNAL_SERVER_ERROR, "could not generate a short code"
        ) from None
    return link_out(link)


@app.get("/links", response_model=LinkPage)
def list_links(
    session: DbSession,
    user_id: CurrentUser,
    page: Annotated[int, Query(ge=1)] = 1,
    size: Annotated[int, Query(ge=1, le=100)] = 20,
) -> LinkPage:
    links = repo.list_links(session, owner_id=user_id, page=page, size=size)
    return LinkPage(items=[link_out(link) for link in links], page=page, size=size)


@app.get("/links/{code}", response_model=LinkOut)
def preview_link(code: str, session: DbSession) -> LinkOut:
    """Public: where does this short link go? No owner, no clicks."""
    return link_out(find_link_or_404(session, code))


# ---------- stats ----------


def parse_day(value: str | None, name: str) -> dt.date | None:
    if value is None:
        return None
    try:
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            raise ValueError
        return dt.date.fromisoformat(value)  # also rejects 2026-02-30
    except ValueError:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            f"'{name}' must be a date like 2026-12-03",
        ) from None


def utc_midnight(day: dt.date) -> dt.datetime:
    return dt.datetime.combine(day, dt.time.min, tzinfo=dt.UTC)


@app.get("/links/{code}/stats", response_model=StatsOut)
def link_stats(
    code: str,
    session: DbSession,
    user_id: CurrentUser,  # 1. not logged in → 401 (dependencies run before the body)
    from_: Annotated[str | None, Query(alias="from")] = None,
    to: Annotated[str | None, Query()] = None,
) -> StatsOut:
    link = find_link_or_404(session, code)  # 2. no such code → 404
    if link.owner_id != user_id:  # 3. not yours → 403
        raise HTTPException(
            status.HTTP_403_FORBIDDEN, "only the link's owner can see its stats"
        )
    # 4. dates are parsed here, not by FastAPI, so a bad date can't jump ahead of 404/403
    first_day, last_day = parse_day(from_, "from"), parse_day(to, "to")
    if first_day and last_day and first_day > last_day:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "'from' is after 'to'"
        )

    days = repo.clicks_by_day(
        session,
        link_id=link.id,
        start=utc_midnight(first_day) if first_day else None,
        # half-open: "to=Dec 3" means "before midnight starting Dec 4", so all of Dec 3 counts
        end=utc_midnight(last_day + dt.timedelta(days=1)) if last_day else None,
    )
    return StatsOut(
        code=link.code,
        title=link.title,
        target_url=link.target_url,
        created_at=link.created_at,
        total_clicks=sum(clicks for _, clicks in days),
        by_day=[DayClicks(date=day, clicks=clicks) for day, clicks in days],
    )


# ---------- health ----------


@app.get("/health")
def health(session: DbSession) -> JSONResponse:
    """For docker compose and monitoring: is the app up AND can it reach the database?"""
    try:
        session.execute(text("SELECT 1"))
    except DBAPIError:
        log.exception("health check: database unreachable")
        return JSONResponse(
            {"status": "database unreachable"},
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        )
    return JSONResponse({"status": "ok"})


# ---------- redirect (registered LAST: `/{code}` would otherwise catch /links, /health, /docs) ----------


def record_click_safely(
    factory: SessionFactory, link_id: int, clicked_at: dt.datetime
) -> None:
    """Runs AFTER the 302 has been sent. Uses its own session, never the request's.

    The visitor is already gone, so there's nobody to return an error to: a failure is logged
    with its full traceback (never silently ignored) and that one click is lost.
    """
    try:
        with factory() as session:
            repo.record_click(session, link_id=link_id, clicked_at=clicked_at)
    except Exception:
        log.exception("could not record click for link %d", link_id)


@app.get("/{code}", status_code=status.HTTP_302_FOUND, response_class=RedirectResponse)
def follow(
    code: str,
    session: DbSession,
    factory: Annotated[SessionFactory, Depends(get_session_factory)],
    background: BackgroundTasks,
) -> RedirectResponse:
    link = find_link_or_404(session, code)
    # the time of the click, not of the (slightly later) insert
    background.add_task(record_click_safely, factory, link.id, dt.datetime.now(dt.UTC))
    return RedirectResponse(link.target_url, status_code=status.HTTP_302_FOUND)
