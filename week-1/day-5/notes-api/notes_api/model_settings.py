"""Which model the assistant uses, and what it costs. Read from environment variables.

MODEL_PROVIDER=stub (the default)   MODEL_URL
MODEL_PROVIDER=claude               ANTHROPIC_API_KEY, MODEL_NAME and the four MODEL_PRICE_* below
MODEL_PROVIDER=gemini               GEMINI_API_KEY, MODEL_NAME and the same, without CACHE_WRITE
AUTO_TAGGING=on                     also send every new or edited note to that model (default: off)

Prices have no defaults on purpose: a forgotten price would quietly make every cost wrong.

No web framework or storage imports here.
"""

import os
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation

CLAUDE_EFFORTS = ("low", "medium", "high", "xhigh", "max")
GEMINI_EFFORTS = (
    "minimal",
    "low",
    "medium",
    "high",
    "xhigh",
)  # not every model has all
DEFAULT_EFFORT = "low"
DEFAULT_MAX_TOKENS = 4096
MILLION = Decimal(1_000_000)


@dataclass(frozen=True)
class TokenCounts:
    """Claude reports cached tokens apart from input_tokens, and each kind has its own price."""

    input: int = 0  # neither written to nor read from the cache
    cache_write: int = 0
    cache_read: int = 0
    output: int = 0  # includes thinking

    @property
    def total_input(self) -> int:
        return self.input + self.cache_write + self.cache_read


@dataclass(frozen=True)
class Prices:
    """Dollars per million tokens."""

    input: Decimal
    output: Decimal
    cache_write: Decimal
    cache_read: Decimal

    def cost(self, tokens: TokenCounts) -> Decimal:
        return (
            tokens.input * self.input
            + tokens.cache_write * self.cache_write
            + tokens.cache_read * self.cache_read
            + tokens.output * self.output
        ) / MILLION


@dataclass(frozen=True)
class StubSettings:
    url: str


@dataclass(frozen=True)
class PaidSettings:
    api_key: str = field(repr=False)  # so that printing the settings cannot leak it
    model: str
    prices: Prices
    max_tokens: int = DEFAULT_MAX_TOKENS
    effort: str = DEFAULT_EFFORT


@dataclass(frozen=True)
class ClaudeSettings(PaidSettings):
    pass


@dataclass(frozen=True)
class GeminiSettings(PaidSettings):
    pass


ModelSettings = StubSettings | ClaudeSettings | GeminiSettings


def load_model_settings() -> ModelSettings | None:
    """None when no model is set up (it's optional). Half-configured → crash at startup."""
    provider = os.environ.get("MODEL_PROVIDER") or "stub"
    if provider == "stub":
        url = os.environ.get("MODEL_URL")
        return StubSettings(url) if url else None
    if provider == "claude":
        return ClaudeSettings(
            api_key=_required("ANTHROPIC_API_KEY"),
            model=_required("MODEL_NAME"),
            prices=Prices(
                input=_price("MODEL_PRICE_INPUT"),
                output=_price("MODEL_PRICE_OUTPUT"),
                cache_write=_price("MODEL_PRICE_CACHE_WRITE"),
                cache_read=_price("MODEL_PRICE_CACHE_READ"),
            ),
            max_tokens=_max_tokens(),
            effort=_effort(CLAUDE_EFFORTS),
        )
    if provider == "gemini":
        return GeminiSettings(
            api_key=_required("GEMINI_API_KEY"),
            model=_required("MODEL_NAME"),
            prices=Prices(
                input=_price("MODEL_PRICE_INPUT"),
                output=_price("MODEL_PRICE_OUTPUT"),
                cache_write=Decimal(0),  # Gemini does not report cache writes
                cache_read=_price("MODEL_PRICE_CACHE_READ"),
            ),
            max_tokens=_max_tokens(),
            effort=_effort(GEMINI_EFFORTS),
        )
    raise RuntimeError("MODEL_PROVIDER must be stub, claude or gemini.")


def load_tagging_settings() -> ModelSettings | None:
    """The model for auto-tagging, or None when it is off. Off by default: it sends the text of
    notes to another company, and costs money."""
    switch = os.environ.get("AUTO_TAGGING") or "off"
    if switch not in ("on", "off"):
        raise RuntimeError("AUTO_TAGGING must be on or off.")
    if switch == "off":
        return None
    settings = load_model_settings()
    if settings is None:
        raise RuntimeError("AUTO_TAGGING=on needs a model: see MODEL_PROVIDER.")
    return settings


def _required(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise RuntimeError(f"This MODEL_PROVIDER needs {name}.")
    return value


def _price(name: str) -> Decimal:
    try:
        price = Decimal(_required(name))
    except InvalidOperation:
        price = Decimal(-1)
    if not price.is_finite() or price < 0:
        raise RuntimeError(f"{name} must be dollars per million tokens, such as 0.10.")
    return price


def _effort(allowed: tuple[str, ...]) -> str:
    effort = os.environ.get("MODEL_EFFORT") or DEFAULT_EFFORT
    if effort not in allowed:
        raise RuntimeError(f"MODEL_EFFORT must be one of: {', '.join(allowed)}.")
    return effort


def _max_tokens() -> int:
    raw = os.environ.get("MODEL_MAX_TOKENS") or str(DEFAULT_MAX_TOKENS)
    if not raw.isdecimal() or int(raw) < 1:
        raise RuntimeError("MODEL_MAX_TOKENS must be a whole number above 0.")
    return int(raw)
