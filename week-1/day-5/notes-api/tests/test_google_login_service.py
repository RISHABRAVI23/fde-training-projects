"""AuthService.login_with_google against Postgres: find by subject, create, never auto-link."""

import re
from collections.abc import Callable, Iterator

import pytest
from notes_api.mailer import LogMailer
from notes_api.security import TokenCodec, now
from notes_api.services import (
    USERNAME_ATTEMPTS,
    AccountExistsError,
    AuthService,
    random_username,
)
from notes_api.store import Provider, User, UserRepo
from notes_api.store_pg import (
    PgPasswordResetStore,
    PgRefreshTokenStore,
    PgUserStore,
)
from notes_api.throttle import AuthThrottle
from sqlalchemy.orm import Session

from tests.helpers import TEST_JWT_SECRET

SUB = "100000000000000000001"
MakeAuth = Callable[..., AuthService]


@pytest.fixture
def make_auth(session: Session) -> MakeAuth:
    def make(
        users: UserRepo | None = None,
        new_username: Callable[[], str] = random_username,
    ) -> AuthService:
        return AuthService(
            users or PgUserStore(session),
            TokenCodec(TEST_JWT_SECRET),
            PgRefreshTokenStore(session),
            PgPasswordResetStore(session),
            AuthThrottle(now),
            LogMailer("http://testserver"),
            new_username=new_username,
        )

    return make


def names(*values: str) -> Callable[[], str]:
    """A username generator that returns these names in order."""
    it: Iterator[str] = iter(values)
    return lambda: next(it)


def user_of(auth: AuthService, access_token: str) -> User:
    return auth.user_for_token(access_token)


def test_random_usernames_look_right() -> None:
    made = {random_username() for _ in range(200)}
    assert len(made) == 200
    assert all(re.fullmatch(r"user_[a-z0-9]{8}", name) for name in made)


def test_first_sign_in_creates_a_user(make_auth: MakeAuth, session: Session) -> None:
    auth = make_auth(new_username=names("user_aaaa1111"))
    issued = auth.login_with_google(subject=SUB, email="rishab@gmail.com")
    user = user_of(auth, issued.access_token)
    assert user.username == "user_aaaa1111"
    assert PgUserStore(session).get_by_identity("google", SUB) == user
    assert issued.refresh_token  # a refresh token was issued too


def test_next_sign_in_finds_the_same_user(make_auth: MakeAuth) -> None:
    auth = make_auth()
    first = auth.login_with_google(subject=SUB, email="rishab@gmail.com")
    again = auth.login_with_google(subject=SUB, email="rishab@gmail.com")
    assert user_of(auth, first.access_token) == user_of(auth, again.access_token)
    assert first.refresh_token != again.refresh_token  # each sign-in is its own session


def test_user_is_found_by_subject_not_email(make_auth: MakeAuth) -> None:
    """The person changed their Google email: still the same account here."""
    auth = make_auth()
    first = auth.login_with_google(subject=SUB, email="old@gmail.com")
    later = auth.login_with_google(subject=SUB, email="new@gmail.com")
    assert user_of(auth, first.access_token) == user_of(auth, later.access_token)


def test_same_email_different_subject_is_not_the_same_user(make_auth: MakeAuth) -> None:
    """A recycled address now owned by someone else must not open the old account."""
    auth = make_auth()
    auth.login_with_google(subject=SUB, email="rishab@gmail.com")
    with pytest.raises(AccountExistsError):
        auth.login_with_google(subject="999", email="rishab@gmail.com")


def test_email_of_a_password_account_is_never_linked(
    make_auth: MakeAuth, session: Session
) -> None:
    auth = make_auth()
    auth.register(
        email="rishab@gmail.com", username="rishab", password="pw-long-enough"
    )
    with pytest.raises(AccountExistsError):
        auth.login_with_google(subject=SUB, email="Rishab@Gmail.com")
    assert PgUserStore(session).get_by_identity("google", SUB) is None


def test_a_taken_random_username_is_retried(
    make_auth: MakeAuth, session: Session
) -> None:
    PgUserStore(session).create("user_taken000")
    auth = make_auth(new_username=names("user_taken000", "user_free0000"))
    issued = auth.login_with_google(subject=SUB, email="rishab@gmail.com")
    assert user_of(auth, issued.access_token).username == "user_free0000"


def test_retries_are_limited(make_auth: MakeAuth, session: Session) -> None:
    PgUserStore(session).create("user_taken000")
    auth = make_auth(new_username=lambda: "user_taken000")
    with pytest.raises(RuntimeError, match=str(USERNAME_ATTEMPTS)):
        auth.login_with_google(subject=SUB, email="rishab@gmail.com")


class LateLookupUsers(PgUserStore):
    """Pretends the first identity lookup happened just BEFORE another request linked it."""

    def __init__(self, session: Session) -> None:
        super().__init__(session)
        self.lookups = 0

    def get_by_identity(self, provider: Provider, subject: str) -> User | None:
        self.lookups += 1
        return None if self.lookups == 1 else super().get_by_identity(provider, subject)


def test_two_sign_ins_at_once_end_up_as_one_user(
    make_auth: MakeAuth, session: Session
) -> None:
    other_tab = PgUserStore(session).create_with_identity(
        "user_tab00001", email="rishab@gmail.com", provider="google", subject=SUB
    )
    auth = make_auth(users=LateLookupUsers(session))
    issued = auth.login_with_google(subject=SUB, email="rishab@gmail.com")
    assert user_of(auth, issued.access_token) == other_tab
