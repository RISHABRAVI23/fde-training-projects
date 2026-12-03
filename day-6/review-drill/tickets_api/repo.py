"""All SQL lives here. Routes call these functions; they never build SQL themselves."""

import sqlite3
from datetime import UTC, datetime
from typing import Any


class NotFoundError(Exception):
    pass


class SoldOutError(Exception):
    pass


class IdempotencyConflictError(Exception):
    pass


def utc_now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S")


def to_utc_text(dt: datetime) -> str:
    """Store timestamps as UTC text. A naive datetime is taken to be UTC already."""
    if dt.tzinfo is not None:
        dt = dt.astimezone(UTC)
    return dt.strftime("%Y-%m-%dT%H:%M:%S")


# ---------- users ----------


def create_user(conn: sqlite3.Connection, name: str, email: str) -> dict[str, Any]:
    cur = conn.execute(
        "INSERT INTO users (name, email) VALUES (?, ?)", (name, email.lower())
    )
    conn.commit()
    return {"id": cur.lastrowid, "name": name, "email": email.lower()}


def user_exists(conn: sqlite3.Connection, user_id: int) -> bool:
    row = conn.execute("SELECT 1 FROM users WHERE id = ?", (user_id,)).fetchone()
    return row is not None


# ---------- events ----------

EVENT_COLUMNS = """
    e.id, e.name, e.venue, e.starts_at, e.capacity, e.price_paise,
    e.capacity - COALESCE((
        SELECT SUM(b.quantity) FROM bookings b
        WHERE b.event_id = e.id AND b.status = 'confirmed'
    ), 0) AS seats_left
"""


def create_event(
    conn: sqlite3.Connection,
    *,
    name: str,
    venue: str,
    starts_at: datetime,
    capacity: int,
    price_paise: int,
) -> int:
    cur = conn.execute(
        "INSERT INTO events (name, venue, starts_at, capacity, price_paise) "
        "VALUES (?, ?, ?, ?, ?)",
        (name, venue, to_utc_text(starts_at), capacity, price_paise),
    )
    conn.commit()
    assert cur.lastrowid is not None
    return cur.lastrowid


def get_event(conn: sqlite3.Connection, event_id: int) -> dict[str, Any] | None:
    row = conn.execute(
        f"SELECT {EVENT_COLUMNS} FROM events e WHERE e.id = ?", (event_id,)
    ).fetchone()
    return dict(row) if row else None


def list_events(
    conn: sqlite3.Connection,
    *,
    q: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    page: int = 1,
    size: int = 10,
) -> list[dict[str, Any]]:
    """Events ordered by start time. `page` is 1-based. Dates are 'YYYY-MM-DD', both inclusive."""
    where = ["1 = 1"]
    params: list[Any] = []
    if q:
        where.append(f"(e.name LIKE '%{q}%' OR e.venue LIKE '%{q}%')")
    if date_from and date_to:
        where.append("e.starts_at BETWEEN ? AND ?")
        params += [date_from, date_to]
    elif date_from:
        where.append("e.starts_at >= ?")
        params.append(date_from)
    elif date_to:
        where.append("e.starts_at <= ?")
        params.append(date_to)

    sql = (
        f"SELECT {EVENT_COLUMNS} FROM events e "
        f"WHERE {' AND '.join(where)} "
        "ORDER BY e.starts_at, e.id "
        "LIMIT ? OFFSET ?"
    )
    params += [size, (page - 1) * size]
    return [dict(r) for r in conn.execute(sql, params).fetchall()]


# ---------- bookings ----------


def create_booking(
    conn: sqlite3.Connection,
    *,
    event_id: int,
    user_id: int | None,
    guest_email: str | None,
    quantity: int,
    idempotency_key: str | None = None,
) -> int:
    """Book `quantity` tickets. Returns the booking id.

    With an idempotency key, a retry of the same request returns the original booking
    instead of booking twice.
    """
    if idempotency_key is not None:
        row = conn.execute(
            "SELECT booking_id FROM idempotency_keys WHERE key = ?",
            (idempotency_key,),
        ).fetchone()
        if row is not None:
            return int(row["booking_id"])

    # BEGIN IMMEDIATE takes the write lock now, so two requests can't both see the
    # same free seats and oversell.
    conn.execute("BEGIN IMMEDIATE")
    try:
        event = get_event(conn, event_id)
        if event["seats_left"] <= 0:  # type: ignore[index]
            raise SoldOutError(event_id)
        total = quantity * event["price_paise"]  # type: ignore[index]
        cur = conn.execute(
            "INSERT INTO bookings "
            "(event_id, user_id, guest_email, quantity, total_paise, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (event_id, user_id, guest_email, quantity, total, utc_now()),
        )
        booking_id = cur.lastrowid
        assert booking_id is not None
        if idempotency_key is not None:
            conn.execute(
                "INSERT INTO idempotency_keys (key, booking_id) VALUES (?, ?)",
                (idempotency_key, booking_id),
            )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return booking_id


BOOKING_COLUMNS = (
    "b.id, b.event_id, b.user_id, b.quantity, b.total_paise, b.status, b.created_at"
)


def get_booking(conn: sqlite3.Connection, booking_id: int) -> dict[str, Any] | None:
    row = conn.execute(
        f"SELECT {BOOKING_COLUMNS}, e.name AS event_name "
        "FROM bookings b JOIN events e ON e.id = b.event_id "
        "WHERE b.id = ?",
        (booking_id,),
    ).fetchone()
    return dict(row) if row else None


def list_user_bookings(conn: sqlite3.Connection, user_id: int) -> list[dict[str, Any]]:
    """A user's bookings, newest first, each with its event's name."""
    rows = conn.execute(
        f"SELECT {BOOKING_COLUMNS} FROM bookings b "
        "WHERE b.user_id = ? ORDER BY b.created_at DESC, b.id DESC",
        (user_id,),
    ).fetchall()
    result = []
    for r in rows:
        booking = dict(r)
        event = conn.execute(
            "SELECT name FROM events WHERE id = ?", (booking["event_id"],)
        ).fetchone()
        booking["event_name"] = event["name"]
        result.append(booking)
    return result


def cancel_booking(conn: sqlite3.Connection, booking_id: int, user_id: int) -> bool:
    """Cancel the user's own confirmed booking. False if there is no such booking."""
    cur = conn.execute(
        "UPDATE bookings SET status = 'cancelled' "
        "WHERE id = ? AND user_id = ? AND status = 'confirmed'",
        (booking_id, user_id),
    )
    conn.commit()
    return cur.rowcount > 0


# ---------- reports ----------


def revenue_by_event(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Tickets sold and revenue (rupees) per event, from confirmed bookings only."""
    rows = conn.execute(
        """
        SELECT e.id AS event_id, e.name AS event_name,
               SUM(b.quantity) AS tickets_sold,
               SUM(b.total_paise) / 100 AS revenue_rupees
        FROM events e
        JOIN bookings b ON b.event_id = e.id
        WHERE b.status = 'confirmed'
        GROUP BY e.id, e.name
        ORDER BY revenue_rupees DESC, e.id
        """
    ).fetchall()
    return [dict(r) for r in rows]


def users_without_bookings(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Registered users who have never made a booking (for a marketing email)."""
    rows = conn.execute(
        """
        SELECT u.id, u.name FROM users u
        WHERE u.id NOT IN (SELECT b.user_id FROM bookings b)
        ORDER BY u.id
        """
    ).fetchall()
    return [dict(r) for r in rows]
