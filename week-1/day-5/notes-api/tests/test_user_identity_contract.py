"""UserRepo's external-login methods: every test runs against EACH implementation.

A Google user is found by (provider, subject) only, never by email (threat model row 11).
"""

import pytest
from notes_api.store import (
    EmailTakenError,
    IdentityTakenError,
    UsernameTakenError,
    UserRepo,
    UserStore,
)
from notes_api.store_pg import PgUserStore

SUB = "100000000000000000001"


@pytest.fixture(params=["memory", "postgres"])
def users(request: pytest.FixtureRequest) -> UserRepo:
    if request.param == "memory":
        return UserStore()
    return PgUserStore(request.getfixturevalue("session"))


def test_unknown_identity_is_none(users: UserRepo) -> None:
    assert users.get_by_identity("google", SUB) is None


def test_create_with_identity_then_find_it(users: UserRepo) -> None:
    created = users.create_with_identity(
        "User_Ab12", email="Rishab@Gmail.com", provider="google", subject=SUB
    )
    assert created.username == "user_ab12"
    assert created.role == "user"
    assert users.get_by_identity("google", SUB) == created
    assert users.get(created.id) == created


def test_identity_user_has_no_password(users: UserRepo) -> None:
    """So password login (and password reset) can't be used to get into a Google account."""
    users.create_with_identity(
        "user_ab12", email="rishab@gmail.com", provider="google", subject=SUB
    )
    assert users.get_credentials("rishab@gmail.com") is None


def test_subject_is_matched_exactly(users: UserRepo) -> None:
    users.create_with_identity(
        "user_ab12", email="rishab@gmail.com", provider="google", subject=SUB
    )
    assert users.get_by_identity("google", SUB + "0") is None
    assert users.get_by_identity("google", SUB[:-1]) is None


def test_an_identity_links_to_only_one_user(users: UserRepo) -> None:
    users.create_with_identity(
        "user_ab12", email="rishab@gmail.com", provider="google", subject=SUB
    )
    with pytest.raises(IdentityTakenError):
        users.create_with_identity(
            "user_cd34", email="other@gmail.com", provider="google", subject=SUB
        )
    assert users.get_by_username("user_cd34") is None  # nothing half-created


def test_email_of_a_password_account_is_refused(users: UserRepo) -> None:
    """No automatic linking: an existing password account is never taken over."""
    users.create("rishab", email="rishab@gmail.com", password_hash="h")
    with pytest.raises(EmailTakenError):
        users.create_with_identity(
            "user_ab12", email="RISHAB@gmail.com", provider="google", subject=SUB
        )
    assert users.get_by_identity("google", SUB) is None
    assert users.get_by_username("user_ab12") is None


def test_email_of_a_google_account_blocks_password_signup(users: UserRepo) -> None:
    users.create_with_identity(
        "user_ab12", email="rishab@gmail.com", provider="google", subject=SUB
    )
    with pytest.raises(EmailTakenError):
        users.create("rishab", email="Rishab@gmail.com", password_hash="h")


def test_username_collision_is_reported(users: UserRepo) -> None:
    users.create("user_ab12")
    with pytest.raises(UsernameTakenError):
        users.create_with_identity(
            "USER_AB12", email="rishab@gmail.com", provider="google", subject=SUB
        )
    assert users.get_by_identity("google", SUB) is None
