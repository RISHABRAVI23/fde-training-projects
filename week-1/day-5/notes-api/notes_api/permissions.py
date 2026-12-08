"""Who may do what to a note. Pure functions: no database, no HTTP, easy to test exhaustively.

Each function gets the caller, the note's author (a username) and the caller's share on
the note (None if the note isn't shared with them). The table these implement is in
CONTRACT.md ("Who can do what") and the threat model (rows 1, 2, decisions D1 and D5).

Admins are deliberately NOT allowed to read or edit other people's notes (D5): they may
only delete them (moderation).
"""

from notes_api.store import ShareRole, User


def is_owner(user: User, author: str) -> bool:
    return user.username == author


def can_read(user: User, author: str, share: ShareRole | None) -> bool:
    return is_owner(user, author) or share is not None


def can_edit(user: User, author: str, share: ShareRole | None) -> bool:
    return is_owner(user, author) or share == "editor"


def can_delete(user: User, author: str, share: ShareRole | None) -> bool:
    # the one rule that ignores `share`: an editor still can't delete
    return is_owner(user, author) or user.role == "admin"


def can_manage_shares(user: User, author: str, share: ShareRole | None) -> bool:
    return is_owner(user, author)
