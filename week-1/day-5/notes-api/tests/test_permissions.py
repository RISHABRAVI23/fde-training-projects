"""Every cell of the permission table (CONTRACT.md "Who can do what"), one test per row."""

import uuid
from collections.abc import Callable

import pytest
from notes_api.permissions import (
    can_delete,
    can_edit,
    can_manage_shares,
    can_read,
)
from notes_api.store import ShareRole, User

from tests.helpers import ticking_clock

AUTHOR = "rishab"
Check = Callable[[User, str, ShareRole | None], bool]


def person(name: str, role: str = "user") -> User:
    return User(id=uuid.uuid7(), username=name, created_at=ticking_clock()(), role=role)


# (caller, their share on the note) -> (read, edit, delete, manage shares)
TABLE: list[tuple[str, User, ShareRole | None, tuple[bool, bool, bool, bool]]] = [
    ("owner", person(AUTHOR), None, (True, True, True, True)),
    ("editor", person("priya"), "editor", (True, True, False, False)),
    ("viewer", person("priya"), "viewer", (True, False, False, False)),
    ("stranger", person("priya"), None, (False, False, False, False)),
    # D5: an admin may delete, but not read or edit, a note that isn't shared with them
    ("admin", person("boss", "admin"), None, (False, False, True, False)),
    # sharing with an admin gives them the share's rights on top of delete
    ("admin viewer", person("boss", "admin"), "viewer", (True, False, True, False)),
    ("owner who is admin", person(AUTHOR, "admin"), None, (True, True, True, True)),
]
CHECKS: list[Check] = [can_read, can_edit, can_delete, can_manage_shares]


@pytest.mark.parametrize(
    ("caller", "share", "expected"),
    [(user, share, expected) for _, user, share, expected in TABLE],
    ids=[name for name, *_ in TABLE],
)
def test_permission_table(
    caller: User, share: ShareRole | None, expected: tuple[bool, ...]
) -> None:
    assert tuple(check(caller, AUTHOR, share) for check in CHECKS) == expected


def test_username_match_is_exact() -> None:
    """Ownership is by exact username: a similar name owns nothing."""
    assert not can_read(person("rishab2"), AUTHOR, None)
