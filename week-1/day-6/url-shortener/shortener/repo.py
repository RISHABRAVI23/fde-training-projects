"""All database queries, as plain functions that take a Session.

Write functions commit their own transaction. Uniqueness (emails, codes) is enforced by the
database: we INSERT and react to the IntegrityError, never "check first, then insert" (that has a race).
"""

import datetime as dt
import logging
from collections.abc import Callable

from sqlalchemy import func, insert, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from shortener import security
from shortener.db import ClickRow, LinkRow, SessionRow, UserRow

log = logging.getLogger("shortener.repo")

SESSION_LIFETIME = dt.timedelta(days=7)
CODE_ATTEMPTS = 5


class EmailTaken(Exception):
    pass


class NoFreeCode(Exception):
    """Every attempt collided with an existing code. Practically impossible with random codes,
    so if it happens, something is wrong (e.g. a broken generator) and it must be loud."""


def _violated_constraint(exc: IntegrityError) -> str | None:
    """The name of the constraint Postgres says was broken (psycopg puts it in .diag)."""
    diag = getattr(exc.orig, "diag", None)
    return getattr(diag, "constraint_name", None)


# ---------- users and login ----------


def create_user(session: Session, *, name: str, email: str, password: str) -> UserRow:
    user = UserRow(
        name=name, email=email, password_hash=security.hash_password(password)
    )
    session.add(user)
    try:
        session.commit()  # the users_lower_email_key index decides whether the email is free
    except IntegrityError as exc:
        session.rollback()
        if _violated_constraint(exc) == "users_lower_email_key":
            raise EmailTaken from exc
        raise  # any other integrity problem is a bug: don't relabel it
    return user


def login(
    session: Session, *, email: str, password: str
) -> tuple[str, dt.datetime] | None:
    """Check the password; on success create a session and return (token, expires_at). None = wrong."""
    user = session.scalars(
        select(UserRow).where(
            func.lower(UserRow.email) == email.lower(), UserRow.deleted_at.is_(None)
        )
    ).one_or_none()
    if user is None:
        # Spend the same scrypt time as a real check, so response time doesn't reveal
        # whether the email is registered. The result is ignored: there's no user.
        security.verify_password(password, security.dummy_password_hash())
        return None
    if not security.verify_password(password, user.password_hash):
        return None

    token = security.new_token()
    expires_at = session.execute(
        insert(SessionRow)
        .values(
            token_hash=security.token_digest(token),
            user_id=user.id,
            expires_at=func.now()
            + SESSION_LIFETIME,  # the database's clock, like every other timestamp
        )
        .returning(SessionRow.expires_at)
    ).scalar_one()
    session.commit()
    return token, expires_at


def user_for_token(session: Session, token: str) -> int | None:
    """The user id behind a token, or None if it's unknown, expired, or its user was deleted."""
    return session.scalars(
        select(UserRow.id)
        .join(SessionRow, SessionRow.user_id == UserRow.id)
        .where(
            SessionRow.token_hash == security.token_digest(token),
            SessionRow.expires_at > func.now(),
            UserRow.deleted_at.is_(None),
        )
    ).one_or_none()


# ---------- links ----------


def create_link(
    session: Session,
    *,
    owner_id: int,
    target_url: str,
    title: str,
    make_code: Callable[[], str],
) -> LinkRow:
    """Insert a link with a fresh random code. If the database says the code is taken
    (unique violation on links_code_key), try a new code, up to CODE_ATTEMPTS times."""
    for attempt in range(1, CODE_ATTEMPTS + 1):
        link = LinkRow(
            code=make_code(), owner_id=owner_id, target_url=target_url, title=title
        )
        session.add(link)
        try:
            session.commit()
            return link
        except IntegrityError as exc:
            session.rollback()
            if _violated_constraint(exc) != "links_code_key":
                raise  # some other constraint failed: a real bug, don't retry it away
            log.warning(
                "short code collision (attempt %d of %d)", attempt, CODE_ATTEMPTS
            )
    raise NoFreeCode


def list_links(
    session: Session, *, owner_id: int, page: int, size: int
) -> list[LinkRow]:
    """The owner's links, newest first. id breaks ties, so links created at the same instant
    keep a fixed order and never repeat or vanish between pages."""
    return list(
        session.scalars(
            select(LinkRow)
            .where(LinkRow.owner_id == owner_id)
            .order_by(LinkRow.created_at.desc(), LinkRow.id.desc())
            .offset((page - 1) * size)
            .limit(size)
        )
    )


def get_link(session: Session, code: str) -> LinkRow | None:
    return session.scalars(select(LinkRow).where(LinkRow.code == code)).one_or_none()


# ---------- clicks ----------


def record_click(session: Session, *, link_id: int, clicked_at: dt.datetime) -> None:
    """One new row per click: concurrent clicks never wait for each other's row locks."""
    session.execute(insert(ClickRow).values(link_id=link_id, clicked_at=clicked_at))
    session.commit()


def clicks_by_day(
    session: Session,
    *,
    link_id: int,
    start: dt.datetime | None,
    end: dt.datetime | None,
) -> list[tuple[dt.date, int]]:
    """(UTC day, clicks) for one link, oldest day first; days without clicks don't appear.

    The range is HALF-OPEN: start <= clicked_at < end. The caller passes `end` as midnight
    at the start of the day AFTER the last day wanted, so that whole last day is included.
    Served by the clicks (link_id, clicked_at) index.
    """
    # timezone('UTC', ts) turns the absolute time into UTC wall-clock time; date() then
    # gives the UTC calendar day, whatever the database session's time zone is.
    day = func.date(func.timezone("UTC", ClickRow.clicked_at)).label("day")
    query = select(day, func.count()).where(ClickRow.link_id == link_id)
    if start is not None:
        query = query.where(ClickRow.clicked_at >= start)
    if end is not None:
        query = query.where(ClickRow.clicked_at < end)
    rows = session.execute(query.group_by(day).order_by(day))
    return [(row[0], row[1]) for row in rows]
