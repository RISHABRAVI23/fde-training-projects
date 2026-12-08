from dataclasses import dataclass


@dataclass(frozen=True)
class User:
    username: str
    role: str


@dataclass(frozen=True)
class Note:
    author: str
    shares: dict[str, str]


def can_edit(user: User, note: Note) -> bool:
    if user.role == "admin":
        return True

    return (user.username == note.author) or (
        note.shares.get(user.username) == "editor"
    )
