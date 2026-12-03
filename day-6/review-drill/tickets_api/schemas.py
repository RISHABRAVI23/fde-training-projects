"""Request and response models."""

from datetime import datetime

from pydantic import BaseModel, Field

# a deliberately simple email check (no extra dependency)
EMAIL_PATTERN = r"^[^@\s]+@[^@\s]+\.[^@\s]+$"


class UserIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    email: str = Field(pattern=EMAIL_PATTERN, max_length=254)


class UserOut(BaseModel):
    id: int
    name: str
    email: str


class EventIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    venue: str = Field(min_length=1, max_length=200)
    starts_at: datetime
    capacity: int = Field(gt=0, le=100_000)
    price_paise: int = Field(ge=0)


class EventOut(BaseModel):
    id: int
    name: str
    venue: str
    starts_at: str
    capacity: int
    price_paise: int
    seats_left: int


class EventPage(BaseModel):
    items: list[EventOut]
    page: int
    size: int


class BookingIn(BaseModel):
    quantity: int
    guest_email: str | None = Field(default=None, pattern=EMAIL_PATTERN, max_length=254)


class BookingOut(BaseModel):
    id: int
    event_id: int
    event_name: str
    quantity: int
    total_paise: int
    status: str
    created_at: str


class RevenueRow(BaseModel):
    event_id: int
    event_name: str
    tickets_sold: int
    revenue_rupees: float


class UserBrief(BaseModel):
    id: int
    name: str
