"""Routes. Run with:  uvicorn tickets_api.main:app --reload

Auth (simplified for the drill): a logged-in caller sends `X-User-Id: <id>`.
Guests can book without it by giving `guest_email` instead.
"""

import logging
import sqlite3
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated

from fastapi import Depends, FastAPI, Header, HTTPException, Query, status

from tickets_api import repo
from tickets_api.db import get_db, init_db
from tickets_api.schemas import (
    BookingIn,
    BookingOut,
    EventIn,
    EventOut,
    EventPage,
    RevenueRow,
    UserBrief,
    UserIn,
    UserOut,
)

log = logging.getLogger("tickets_api")


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    init_db()
    yield


app = FastAPI(title="Tickets API", lifespan=lifespan)

Db = Annotated[sqlite3.Connection, Depends(get_db)]


def current_user_id(
    db: Db, x_user_id: Annotated[int | None, Header()] = None
) -> int | None:
    """The caller's user id, or None for a guest. An unknown id is rejected."""
    if x_user_id is None:
        return None
    if not repo.user_exists(db, x_user_id):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "unknown user")
    return x_user_id


def require_user(user_id: Annotated[int | None, Depends(current_user_id)]) -> int:
    if user_id is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "log in first")
    return user_id


CurrentUser = Annotated[int | None, Depends(current_user_id)]
RequiredUser = Annotated[int, Depends(require_user)]


# ---------- users ----------


@app.post("/users", status_code=status.HTTP_201_CREATED, response_model=UserOut)
def create_user(body: UserIn, db: Db) -> dict[str, object]:
    try:
        return repo.create_user(db, body.name, body.email)
    except sqlite3.IntegrityError:
        raise HTTPException(status.HTTP_409_CONFLICT, "email already registered")


# ---------- events ----------


@app.post("/events", status_code=status.HTTP_201_CREATED, response_model=EventOut)
def create_event(body: EventIn, db: Db) -> dict[str, object]:
    event_id = repo.create_event(db, **body.model_dump())
    event = repo.get_event(db, event_id)
    assert event is not None
    return event


@app.get("/events", response_model=EventPage)
def list_events(
    db: Db,
    q: Annotated[str | None, Query(max_length=100)] = None,
    date_from: Annotated[
        str | None, Query(alias="from", pattern=r"^\d{4}-\d{2}-\d{2}$")
    ] = None,
    date_to: Annotated[
        str | None, Query(alias="to", pattern=r"^\d{4}-\d{2}-\d{2}$")
    ] = None,
    page: Annotated[int, Query(ge=1)] = 1,
    size: Annotated[int, Query(ge=1)] = 10,
) -> dict[str, object]:
    items = repo.list_events(
        db, q=q, date_from=date_from, date_to=date_to, page=page, size=size
    )
    return {"items": items, "page": page, "size": size}


@app.get("/events/{event_id}", response_model=EventOut)
def get_event(event_id: int, db: Db) -> dict[str, object]:
    event = repo.get_event(db, event_id)
    if event is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "event not found")
    return event


# ---------- bookings ----------


@app.post(
    "/events/{event_id}/bookings",
    status_code=status.HTTP_201_CREATED,
    response_model=BookingOut,
)
def create_booking(
    event_id: int,
    body: BookingIn,
    db: Db,
    user_id: CurrentUser,
    idempotency_key: Annotated[str | None, Header(max_length=100)] = None,
) -> dict[str, object]:
    if user_id is None and body.guest_email is None:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "guests must give guest_email"
        )
    try:
        booking_id = repo.create_booking(
            db,
            event_id=event_id,
            user_id=user_id,
            guest_email=body.guest_email if user_id is None else None,
            quantity=body.quantity,
            idempotency_key=idempotency_key,
        )
    except Exception:
        log.exception("booking failed")
        raise HTTPException(status.HTTP_409_CONFLICT, "not enough seats left")
    booking = repo.get_booking(db, booking_id)
    assert booking is not None
    return booking


@app.get("/bookings/{booking_id}", response_model=BookingOut)
def get_booking(booking_id: int, db: Db, user_id: RequiredUser) -> dict[str, object]:
    booking = repo.get_booking(db, booking_id)
    if booking is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "booking not found")
    return booking


@app.get("/me/bookings", response_model=list[BookingOut])
def my_bookings(db: Db, user_id: RequiredUser) -> list[dict[str, object]]:
    return repo.list_user_bookings(db, user_id)


@app.post("/bookings/{booking_id}/cancel", response_model=BookingOut)
def cancel_booking(booking_id: int, db: Db, user_id: RequiredUser) -> dict[str, object]:
    if not repo.cancel_booking(db, booking_id, user_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "booking not found")
    booking = repo.get_booking(db, booking_id)
    assert booking is not None
    return booking


# ---------- reports ----------


@app.get("/reports/revenue", response_model=list[RevenueRow])
def revenue(db: Db) -> list[dict[str, object]]:
    return repo.revenue_by_event(db)


@app.get("/reports/users-without-bookings", response_model=list[UserBrief])
def users_without_bookings(db: Db) -> list[dict[str, object]]:
    return repo.users_without_bookings(db)
