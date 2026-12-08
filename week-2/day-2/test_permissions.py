"""can_edit: who may edit a note. Deny by default: anything not explicitly allowed is refused."""

import pytest
from permissions import Note, User, can_edit

OWNER = "rishab"


def user(username: str, role: str = "user") -> User:
    return User(username=username, role=role)


def note(shares: dict[str, str] | None = None) -> Note:
    """A note written by OWNER, shared as given."""
    return Note(author=OWNER, shares=shares or {})


@pytest.mark.parametrize(
    ("who", "the_note", "expected"),
    [
        # the five required cases
        pytest.param(user(OWNER), note(), True, id="owner"),
        pytest.param(user("priya"), note({"priya": "editor"}), True, id="editor"),
        pytest.param(user("priya"), note({"priya": "viewer"}), False, id="viewer"),
        pytest.param(user("boss", "admin"), note(), True, id="admin-not-owner"),
        pytest.param(user("stranger"), note({"priya": "editor"}), False, id="stranger"),
        # edge cases
        pytest.param(
            user(OWNER), note({OWNER: "viewer"}), True, id="owner-also-listed-as-viewer"
        ),
        pytest.param(
            user("priya"), note({"priya": "commenter"}), False, id="unknown-share-level"
        ),
        pytest.param(user("boss", "Admin"), note(), False, id="role-Admin-capitalised"),
        pytest.param(user(OWNER), note({}), True, id="no-shares-owner"),
        pytest.param(user("priya"), note({}), False, id="no-shares-stranger"),
        pytest.param(
            user("priya"), note({"sam": "editor"}), False, id="someone-else-is-editor"
        ),
        pytest.param(user("Rishab"), note(), False, id="username-differs-by-case"),
    ],
)
def test_can_edit(who: User, the_note: Note, expected: bool) -> None:
    assert can_edit(who, the_note) is expected
