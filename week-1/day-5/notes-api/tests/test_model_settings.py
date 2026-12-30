"""Which model is used, and what a call costs."""

from decimal import Decimal

import pytest
from notes_api.model_settings import (
    ClaudeSettings,
    GeminiSettings,
    Prices,
    StubSettings,
    TokenCounts,
    load_model_settings,
    load_tagging_settings,
)

CLAUDE = {
    "MODEL_PROVIDER": "claude",
    "ANTHROPIC_API_KEY": "sk-test-secret",
    "MODEL_NAME": "claude-haiku-5-5",
    "MODEL_PRICE_INPUT": "0.10",
    "MODEL_PRICE_OUTPUT": "0.50",
    "MODEL_PRICE_CACHE_WRITE": "0.125",
    "MODEL_PRICE_CACHE_READ": "0.01",
}
GEMINI = {
    "MODEL_PROVIDER": "gemini",
    "GEMINI_API_KEY": "test-secret",
    "MODEL_NAME": "gemini-3.5-flash-lite",
    "MODEL_PRICE_INPUT": "0.30",
    "MODEL_PRICE_OUTPUT": "2.50",
    "MODEL_PRICE_CACHE_READ": "0.03",
}
OPTIONAL = ("AUTO_TAGGING", "MODEL_URL", "MODEL_MAX_TOKENS", "MODEL_EFFORT")


@pytest.fixture(autouse=True)
def clean(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (*CLAUDE, *GEMINI, *OPTIONAL):
        monkeypatch.delenv(name, raising=False)


def use(monkeypatch: pytest.MonkeyPatch, values: dict[str, str]) -> None:
    for name, value in values.items():
        monkeypatch.setenv(name, value)


def test_nothing_set_means_no_model() -> None:
    assert load_model_settings() is None


def test_the_stub_is_the_default(monkeypatch: pytest.MonkeyPatch) -> None:
    # A key lying around must never be enough to start spending money.
    use(monkeypatch, {"MODEL_URL": "http://stub", "ANTHROPIC_API_KEY": "sk-x"})
    assert load_model_settings() == StubSettings("http://stub")


def test_claude(monkeypatch: pytest.MonkeyPatch) -> None:
    use(monkeypatch, CLAUDE)
    settings = load_model_settings()
    assert isinstance(settings, ClaudeSettings)
    assert settings.model == "claude-haiku-5-5"
    assert (settings.max_tokens, settings.effort) == (4096, "low")
    assert settings.prices.cache_write == Decimal("0.125")
    assert "secret" not in repr(settings)


def test_gemini(monkeypatch: pytest.MonkeyPatch) -> None:
    use(monkeypatch, GEMINI)
    settings = load_model_settings()
    assert isinstance(settings, GeminiSettings)
    assert settings.model == "gemini-3.5-flash-lite"
    assert settings.prices.cache_read == Decimal("0.03")
    assert "secret" not in repr(settings)
    monkeypatch.setenv("MODEL_EFFORT", "max")  # Claude has it, Gemini does not
    with pytest.raises(RuntimeError, match="MODEL_EFFORT"):
        load_model_settings()


@pytest.mark.parametrize(
    ("provider", "missing"),
    [(p, n) for p in (CLAUDE, GEMINI) for n in p if n != "MODEL_PROVIDER"],
)
def test_half_a_configuration_is_an_error(
    provider: dict[str, str], missing: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    use(monkeypatch, {**provider, missing: " "})
    with pytest.raises(RuntimeError, match=missing):
        load_model_settings()


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("MODEL_PROVIDER", "openai"),
        ("MODEL_PRICE_INPUT", "cheap"),
        ("MODEL_PRICE_INPUT", "-1"),
        ("MODEL_PRICE_INPUT", "NaN"),
        ("MODEL_MAX_TOKENS", "0"),
        ("MODEL_MAX_TOKENS", "lots"),
        ("MODEL_EFFORT", "extreme"),
    ],
)
def test_bad_values_are_errors(
    name: str, value: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    use(monkeypatch, {**CLAUDE, name: value})
    with pytest.raises(RuntimeError, match=name):
        load_model_settings()


def test_each_kind_of_token_has_its_own_price() -> None:
    prices = Prices(
        input=Decimal(2),
        output=Decimal(10),
        cache_write=Decimal("2.5"),
        cache_read=Decimal("0.2"),
    )
    # The sum from the Topic 2 exercise: 3,000 in and 500 out is 1.1 cents.
    assert prices.cost(TokenCounts(input=3000, output=500)) == Decimal("0.011")
    million = 1_000_000
    assert prices.cost(TokenCounts(cache_write=million)) == Decimal("2.5")
    assert prices.cost(TokenCounts(cache_read=million)) == Decimal("0.2")


def test_tagging_is_off_unless_switched_on(monkeypatch: pytest.MonkeyPatch) -> None:
    use(monkeypatch, {"MODEL_URL": "http://stub"})
    assert load_tagging_settings() is None
    monkeypatch.setenv("AUTO_TAGGING", "on")
    assert load_tagging_settings() == StubSettings("http://stub")


@pytest.mark.parametrize("value", ["on", "yes"])  # on without a model; not on or off
def test_bad_tagging_settings(value: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AUTO_TAGGING", value)
    with pytest.raises(RuntimeError, match="AUTO_TAGGING"):
        load_tagging_settings()
