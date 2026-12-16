"""Request IDs: one short label that follows a request through every log line it causes.

The id enters at the edge (an X-Request-ID header, or made here), lives in a ContextVar while the
request runs, is copied into any job the request enqueues, and is restored by the worker when it
runs that job. So `grep <id>` on the API log and the worker log shows one story.

No web or storage imports here: any layer may use it.
"""

import logging
import re
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

HEADER = "X-Request-ID"

# A ContextVar is a variable whose value is private to the current request (or job): two requests
# running at once each see their own value. "-" means "no request": startup, scheduler, tests.
NO_REQUEST = "-"
_current: ContextVar[str] = ContextVar("request_id", default=NO_REQUEST)

# An id from outside goes into logs and a response header, so it must not carry newlines or other
# surprises (log injection). Anything that does not match is replaced, not cleaned up.
_SAFE = re.compile(r"[A-Za-z0-9._-]{1,64}")

LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s [%(request_id)s] %(message)s"


def new_request_id() -> str:
    return uuid.uuid4().hex


def accept_or_new(incoming: str | None) -> str:
    """The caller's id if it looks safe, else a fresh one."""
    if incoming is not None and _SAFE.fullmatch(incoming):
        return incoming
    return new_request_id()


def current() -> str:
    return _current.get()


def set_current(request_id: str) -> None:
    _current.set(request_id)


@contextmanager
def bound(value: object) -> Iterator[None]:
    """Run a block under the given id (say, the one stored in a job), then put the old one back.
    Anything that is not a safe string (missing, wrong type) means "no request"."""
    token = _current.set(
        value if isinstance(value, str) and _SAFE.fullmatch(value) else NO_REQUEST
    )
    try:
        yield
    finally:
        _current.reset(token)


def install_log_field() -> None:
    """Give every log record a `request_id` attribute, so LOG_FORMAT works on any handler.

    A record factory (not a Filter) because a logger-level filter only sees that logger's own
    records, not those from child loggers. Safe to call twice.
    """
    previous = logging.getLogRecordFactory()
    if getattr(previous, "adds_request_id", False):
        return

    def factory(*args: object, **kwargs: object) -> logging.LogRecord:
        record = previous(*args, **kwargs)
        record.request_id = _current.get()
        return record

    factory.adds_request_id = True  # type: ignore[attr-defined]
    logging.setLogRecordFactory(factory)
