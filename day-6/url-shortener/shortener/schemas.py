"""Request and response shapes (DESIGN.md section 2), and URL validation (section 1, "Validation").

Pydantic turns every rule here into a 422 automatically, before a route function even runs.
"""

import datetime as dt
from typing import Annotated
from urllib.parse import urlsplit

from pydantic import AfterValidator, BaseModel, Field, StringConstraints

from shortener.config import base_url

MAX_URL_LENGTH = 2048
ALLOWED_SCHEMES = {"http", "https"}  # an allow-list: everything else is rejected

# strip_whitespace first, so "   " becomes "" and fails min_length
Name = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)
]
Title = Name
# A light check (one @, a dot in the domain, no spaces). Full RFC email validation needs
# the email-validator package, which isn't installed; the real proof would be a confirmation email.
Email = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, max_length=254, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$"
    ),
]


def check_target_url(url: str) -> str:
    """Accept only http(s) URLs with a host, at most 2048 characters, not pointing at this shortener."""
    if len(url) > MAX_URL_LENGTH:
        raise ValueError(f"url is longer than {MAX_URL_LENGTH} characters")
    # Real URLs never contain raw spaces or control characters (a space is written %20).
    # Rejecting them also stops tricks like " javascript:..." or "java\tscript:...".
    if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in url):
        raise ValueError("url must not contain spaces or control characters")
    parts = urlsplit(url)
    # urlsplit keeps the scheme's case ("HTTPS" stays "HTTPS"), so lower() it before comparing
    if parts.scheme.lower() not in ALLOWED_SCHEMES:
        raise ValueError("url must start with http:// or https://")
    if not parts.hostname:  # "https://", "http:example.com"
        raise ValueError("url must include a host")
    # hostname is already lowercased by urlsplit
    if parts.hostname == urlsplit(base_url()).hostname:
        raise ValueError("links to this shortener are not allowed")
    return url


TargetUrl = Annotated[str, AfterValidator(check_target_url)]


# ---------- users and login ----------


class UserIn(BaseModel):
    name: Name
    email: Email
    password: str = Field(min_length=8, max_length=128)


class UserOut(BaseModel):
    """Deliberately has no password_hash field: it can never be sent back, even by mistake."""

    id: int
    name: str
    email: str
    created_at: dt.datetime


class LoginIn(BaseModel):
    email: Email
    # No min_length here: a too-short password is simply wrong (401), not a format error.
    # max_length still stops a huge input from reaching scrypt.
    password: str = Field(max_length=128)


class TokenOut(BaseModel):
    token: str
    expires_at: dt.datetime


# ---------- links ----------


class LinkIn(BaseModel):
    url: TargetUrl
    title: Title


class LinkOut(BaseModel):
    code: str
    short_url: str
    title: str
    target_url: str
    created_at: dt.datetime


class LinkPage(BaseModel):
    items: list[LinkOut]
    page: int
    size: int


# ---------- stats ----------


class DayClicks(BaseModel):
    date: dt.date
    clicks: int


class StatsOut(BaseModel):
    code: str
    title: str
    target_url: str
    created_at: dt.datetime
    total_clicks: int
    by_day: list[DayClicks]
