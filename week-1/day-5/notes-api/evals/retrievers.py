"""The systems being compared. Week 4's vector and hybrid search will be two more of these."""

import uuid
from typing import Protocol

import numpy as np
from notes_api.services import NoteService
from notes_api.store import Note, User
from sklearn.feature_extraction.text import TfidfVectorizer  # type: ignore[import-untyped]

PAGE = 100


class Retriever(Protocol):
    @property
    def name(self) -> str: ...

    def search(self, user: User, question: str, k: int) -> list[uuid.UUID]:
        """At most k note ids, best first. Only notes `user` may read."""
        ...


class PostgresSearch:
    """The app's own search, unchanged. Every meaningful word of the question must be in the
    note, so a full sentence often finds nothing."""

    name = "postgres_fts"

    def __init__(self, service: NoteService) -> None:
        self._service = service

    def search(self, user: User, question: str, k: int) -> list[uuid.UUID]:
        notes, _total = self._service.list(user, q=question, limit=k)
        return [note.id for note in notes]


class TfidfSearch:
    """TF-IDF vectors compared by cosine similarity. ANY shared word gives a score above 0.

    One index per user, built only from notes that user can read. Filtering after ranking would
    be wrong twice: hidden notes would push readable ones out of the top k, and how rare a word
    is in hidden notes would change the scores.

    Differences from the Postgres search, besides the scoring: no stemming ("refunds" does not
    match "refund") and a title counts the same as the body.
    """

    name = "tfidf"

    def __init__(self, service: NoteService) -> None:
        self._service = service
        self._indexes: dict[uuid.UUID, _Index] = {}

    def search(self, user: User, question: str, k: int) -> list[uuid.UUID]:
        if user.id not in self._indexes:
            self._indexes[user.id] = _Index(_all_readable(self._service, user))
        return self._indexes[user.id].top(question, k)


class _Index:
    def __init__(self, notes: list[Note]) -> None:
        self._ids = [note.id for note in notes]
        # norm="l2": every row has length 1, so a dot product of two rows IS their cosine
        self._vectorizer = TfidfVectorizer(stop_words="english", norm="l2")
        # sparse, float64, shape (notes, distinct words)
        self._matrix = self._vectorizer.fit_transform(document(n) for n in notes)

    def scores(self, question: str) -> np.ndarray:
        """Cosine similarity with every note, shape (notes,). 0 = no word in common."""
        query = self._vectorizer.transform([question])  # shape (1, distinct words)
        return np.asarray((self._matrix @ query.T).toarray()).ravel()

    def top(self, question: str, k: int) -> list[uuid.UUID]:
        scores = self.scores(question)
        # stable: tied notes keep the order they came in (newest first, like the app's search)
        order = np.argsort(-scores, kind="stable")[:k]
        return [self._ids[i] for i in order if scores[i] > 0]


def document(note: Note) -> str:
    return f"{note.title}. {note.body}"


def _all_readable(service: NoteService, user: User) -> list[Note]:
    """Every note the user can read, newest first."""
    notes: list[Note] = []
    while True:
        page, total = service.list(user, offset=len(notes), limit=PAGE)
        notes += page
        if len(notes) >= total or not page:
            return notes
