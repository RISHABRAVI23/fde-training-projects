"""Puts the corpus into the eval database through the service layer, the way the API would.

Going through NoteService means Postgres builds the search vectors and the share rows are the
real ones. Ids and times are fixed, because search breaks ties by time and then by id: with random
ids, two runs could rank tied notes differently.
"""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from notes_api.services import NoteService
from notes_api.store import User
from notes_api.store_pg import PgJobQueue, PgNoteStore, PgUserStore
from sqlalchemy import text
from sqlalchemy.orm import Session

from evals.dataset import CorpusNote

START = datetime(2026, 1, 1, tzinfo=UTC)
NAMESPACE = uuid.UUID("5b0c2b0e-7a53-4c58-9a51-3f1f4f0f7c11")  # any fixed value


class WrongDatabaseError(Exception):
    """The database is not one that may be emptied."""


@dataclass(frozen=True)
class LoadedCorpus:
    service: NoteService
    users: dict[str, User]  # by username
    corpus_id: dict[
        uuid.UUID, str
    ]  # the database's note id -> the id in the corpus file


def _fixed_id(kind: str, name: str) -> uuid.UUID:
    return uuid.uuid5(NAMESPACE, f"{kind}:{name}")  # same name in, same id out


def _empty(session: Session) -> None:
    """Delete everything, but only in a database whose name ends in _eval."""
    name = session.scalar(text("SELECT current_database()"))
    if not str(name).endswith("_eval"):
        raise WrongDatabaseError(
            f"refusing to empty {name!r}: the eval database's name must end in _eval"
        )
    session.execute(
        text(
            "TRUNCATE note_shares, note_tags, notes, tags, users, audit_log, jobs"
            " RESTART IDENTITY CASCADE"
        )
    )
    session.commit()


def load(session: Session, corpus: Sequence[CorpusNote]) -> LoadedCorpus:
    """Empty the eval database and load the corpus into it."""
    _empty(session)
    # Do not wait for the disk on every commit: hundreds of small ones, and a crash loses nothing
    # that the next run does not rebuild. This setting ends with the connection.
    session.execute(text("SET synchronous_commit = off"))
    session.commit()
    now = START
    next_id = uuid.UUID(int=0)

    def clock() -> datetime:
        nonlocal now
        now += timedelta(seconds=1)
        return now

    def new_id() -> uuid.UUID:
        return next_id  # set just before each create, below

    user_store = PgUserStore(session, clock=clock, new_id=new_id)
    # Shares queue emails in this database's jobs table. No worker reads it, so none are sent.
    service = NoteService(
        PgNoteStore(session, clock=clock, new_id=new_id),
        user_store,
        PgJobQueue(session, clock=clock),
    )

    names = {n.owner for n in corpus} | {u for n in corpus for u in n.shared_with}
    users: dict[str, User] = {}
    for name in sorted(names):
        next_id = _fixed_id("user", name)
        users[name] = user_store.create(name)

    corpus_id: dict[uuid.UUID, str] = {}
    for item in corpus:
        next_id = _fixed_id("note", item.id)
        owner = users[item.owner]
        note = service.create(owner, title=item.title, body=item.body, tags=item.tags)
        corpus_id[note.id] = item.id
        for reader in item.shared_with:
            service.share(note.id, owner, username=reader, role="viewer")
    return LoadedCorpus(service, users, corpus_id)
