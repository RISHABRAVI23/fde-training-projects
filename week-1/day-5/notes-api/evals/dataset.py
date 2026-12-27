"""The two input files, checked before anything runs: the corpus and the questions about it.

Both are JSON Lines: one JSON object per line.
"""

import hashlib
from collections import Counter
from pathlib import Path
from typing import Literal

from notes_api.schemas import NoteCreate, Username
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

Kind = Literal[
    "paraphrase", "exact_term", "multi_part", "keyword", "no_answer", "blocked"
]


class DatasetError(Exception):
    """An input file is wrong. The message says where."""


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


class CorpusNote(_Strict):
    id: str = Field(min_length=1)
    owner: Username
    shared_with: list[Username] = []
    title: str
    body: str
    tags: list[str] = []

    @model_validator(mode="after")
    def _the_api_would_accept_it(self) -> "CorpusNote":
        NoteCreate(title=self.title, body=self.body, tags=self.tags)
        if self.owner in self.shared_with:
            raise ValueError("a note cannot be shared with its owner")
        return self

    def readable_by(self, username: str) -> bool:
        """Worked out from the FILE, not by asking the app, so it can catch the app's mistakes."""
        return username == self.owner or username in self.shared_with


class Question(_Strict):
    id: str = Field(min_length=1)
    user: Username
    kind: Kind
    question: str
    grades: dict[str, Literal[1, 2]] = {}  # 2 = answers the question, 1 = partly
    blocked: list[str] = []  # notes that answer it, but which this user may not read

    @model_validator(mode="after")
    def _kind_matches_notes(self) -> "Question":
        if not self.question.strip():
            # a blank search means "show everything" in the app, so it would look like a success
            raise ValueError("the question is blank")
        if self.kind in ("no_answer", "blocked") and self.grades:
            raise ValueError(f"a {self.kind} question must have no grades")
        if self.kind not in ("no_answer", "blocked") and 2 not in self.grades.values():
            raise ValueError("needs at least one note with grade 2")
        if (self.kind == "blocked") != bool(self.blocked):
            raise ValueError("'blocked' notes go with kind 'blocked', and only with it")
        return self

    @property
    def scored(self) -> bool:
        """Has relevant notes, so recall and the others are defined for it."""
        return bool(self.grades)


def _load[T: (CorpusNote, Question)](path: Path, model: type[T]) -> list[T]:
    if not path.is_file():
        raise DatasetError(f"{path} does not exist")
    items: list[T] = []
    problems: list[str] = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            items.append(model.model_validate_json(line))
        except ValidationError as e:
            for error in e.errors():
                where = ".".join(str(part) for part in error["loc"])
                problems.append(f"{path.name} line {number}: {where} {error['msg']}")
    repeated = [i for i, times in Counter(x.id for x in items).items() if times > 1]
    problems += [f"{path.name}: id {i!r} is used more than once" for i in repeated]
    if not items and not problems:
        problems.append(f"{path.name} is empty")
    if problems:
        raise DatasetError("\n".join(problems))
    return items


def load_corpus(path: Path) -> list[CorpusNote]:
    return _load(path, CorpusNote)


def load_questions(path: Path, corpus: list[CorpusNote]) -> list[Question]:
    """The questions, checked against the corpus: every note exists and has the right reader."""
    questions = _load(path, Question)
    notes = {note.id: note for note in corpus}
    users = {note.owner for note in corpus}
    problems: list[str] = []
    for q in questions:
        if q.user not in users:
            problems.append(f"{q.id}: user {q.user!r} owns no notes in the corpus")
        for note_id in [*q.grades, *q.blocked]:
            if note_id not in notes:
                problems.append(f"{q.id}: note {note_id!r} is not in the corpus")
            elif (note_id in q.grades) != notes[note_id].readable_by(q.user):
                can = "cannot" if note_id in q.grades else "can"
                problems.append(f"{q.id}: {q.user} {can} read note {note_id!r}")
    if problems:
        raise DatasetError("\n".join(problems))
    return questions


def fingerprint(path: Path) -> str:
    """SHA-256 of the text. Read as text, so Windows and Linux line endings give the same value."""
    return hashlib.sha256(path.read_text(encoding="utf-8").encode()).hexdigest()
