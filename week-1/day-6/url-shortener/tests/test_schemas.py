import pytest
from pydantic import ValidationError

from shortener.schemas import LinkIn, LoginIn, UserIn, check_target_url


@pytest.mark.parametrize(
    "url",
    [
        "https://example.com",
        "http://example.com/a/b?q=1#frag",
        "HTTPS://Example.com/Path",  # scheme and host are case-insensitive
        "https://example.com:8443/x",
        "https://user@example.com/",
        "https://"
        + "a" * 10
        + ".com/"
        + "p" * (2048 - len("https://aaaaaaaaaa.com/")),  # exactly 2048
    ],
)
def test_accepts_http_and_https(url: str) -> None:
    assert check_target_url(url) == url


@pytest.mark.parametrize(
    ("url", "reason"),
    [
        ("javascript:alert(1)", "http"),
        ("JavaScript:alert(1)", "http"),
        (" javascript:alert(1)", "spaces"),
        ("java\tscript:alert(1)", "spaces"),
        ("data:text/html,<script>alert(1)</script>", "http"),
        ("ftp://example.com/file", "http"),
        ("mailto:someone@example.com", "http"),
        ("example.com", "http"),  # no scheme at all
        ("https://", "host"),
        ("http:example.com", "host"),
        ("https://exa mple.com", "spaces"),
        ("https://example.com/\n", "spaces"),
        ("https://example.com/" + "p" * 2048, "longer"),
        # our own host (the default BASE_URL)
        ("http://localhost:8000/aB3xK9q2", "shortener"),
        ("https://LOCALHOST/anything", "shortener"),
    ],
)
def test_rejects_bad_urls(url: str, reason: str) -> None:
    with pytest.raises(ValueError, match=reason):
        check_target_url(url)


def test_own_host_follows_base_url(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BASE_URL", "https://sho.rt")
    with pytest.raises(ValueError, match="shortener"):
        check_target_url("https://sho.rt/abcdefgh")
    assert check_target_url("http://localhost:8000/x")  # no longer our host


def test_link_in_checks_url_and_title() -> None:
    assert LinkIn(url="https://example.com", title="  Example  ").title == "Example"
    with pytest.raises(ValidationError):
        LinkIn(url="javascript:alert(1)", title="x")
    with pytest.raises(ValidationError):
        LinkIn(url="https://example.com", title="   ")
    with pytest.raises(ValidationError):
        LinkIn(url="https://example.com", title="t" * 101)


@pytest.mark.parametrize(
    "body",
    [
        {"name": "R", "email": "r@x.com", "password": "short"},  # under 8
        {"name": "R", "email": "r@x.com", "password": "p" * 129},  # over 128
        {"name": "", "email": "r@x.com", "password": "longenough"},
        {"name": "R", "email": "not-an-email", "password": "longenough"},
        {"name": "R", "email": "a b@x.com", "password": "longenough"},
        {"name": "R", "email": "r@x.com"},  # missing password
    ],
)
def test_user_in_rejects(body: dict[str, str]) -> None:
    with pytest.raises(ValidationError):
        UserIn.model_validate(body)


def test_user_in_accepts_and_strips() -> None:
    user = UserIn(name=" Rishab ", email=" R@X.com ", password="p" * 128)
    assert user.name == "Rishab"
    # case is kept; uniqueness ignores it (the lower(email) index)
    assert user.email == "R@X.com"


def test_login_allows_short_passwords_but_not_huge_ones() -> None:
    assert LoginIn(email="r@x.com", password="a")
    with pytest.raises(ValidationError):
        LoginIn(email="r@x.com", password="p" * 129)
