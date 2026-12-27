"""The harness against a real Postgres, with a corpus small enough to check by eye."""

import uuid
from pathlib import Path

import numpy as np
import pytest
from notes_api.db import make_engine, make_session_factory
from notes_api.store import User
from sqlalchemy import text
from sqlalchemy.orm import Session

from evals import run as cli
from evals.dataset import CorpusNote, Question
from evals.evaluate import Evaluation, evaluate
from evals.loader import LoadedCorpus, WrongDatabaseError, load
from evals.report import render
from evals.retrievers import PostgresSearch, Retriever, TfidfSearch, _Index
from evals.tests.conftest import EVAL_DATABASE_URL

EVALS = Path(cli.__file__).parent


def note(id: str, owner: str, title: str, *shared_with: str) -> CorpusNote:
    return CorpusNote(
        id=id, owner=owner, title=title, body="", shared_with=list(shared_with)
    )


CORPUS = [
    note("milk", "asha", "fresh milk delivery"),
    note("bread", "asha", "bread delivery", "ben"),
    note("salary", "ben", "salary list"),
]
QUESTIONS = [
    Question(
        id="found", user="asha", kind="keyword", question="milk", grades={"milk": 2}
    ),
    Question(
        id="sentence",
        user="ben",
        kind="keyword",
        question="when does bread arrive",
        grades={"bread": 2},
    ),
    Question(id="none", user="asha", kind="no_answer", question="parking"),
    Question(
        id="secret", user="asha", kind="blocked", question="salary", blocked=["salary"]
    ),
]


@pytest.fixture
def loaded(session: Session) -> LoadedCorpus:
    return load(session, CORPUS)


def run_with(loaded: LoadedCorpus, *retrievers: Retriever) -> Evaluation:
    return evaluate(CORPUS, QUESTIONS, loaded, retrievers, seed=1, resamples=200)


def both(loaded: LoadedCorpus) -> list[Retriever]:
    return [PostgresSearch(loaded.service), TfidfSearch(loaded.service)]


def found(loaded: LoadedCorpus, r: Retriever, user: str, question: str) -> list[str]:
    ids = r.search(loaded.users[user], question, 10)
    return [loaded.corpus_id[i] for i in ids]


# ---------- loader ----------


def test_loader_refuses_other_databases(session: Session) -> None:
    """The safety catch: it empties tables, so never in `notes` or `notes_test`."""
    engine = make_engine(EVAL_DATABASE_URL.replace("notes_eval", "notes_test"))
    try:
        with (
            make_session_factory(engine)() as other,
            pytest.raises(WrongDatabaseError, match="notes_test"),
        ):
            load(other, CORPUS)
    finally:
        engine.dispose()


def test_loading_twice_gives_the_same_rows(session: Session) -> None:
    query = text("SELECT id, created_at, title FROM notes ORDER BY id")
    load(session, CORPUS)
    first = session.execute(query).all()
    load(session, CORPUS)
    assert session.execute(query).all() == first
    assert len(first) == 3


# ---------- retrievers ----------


def test_both_retrievers_respect_permissions(loaded: LoadedCorpus) -> None:
    for r in both(loaded):
        assert found(loaded, r, "ben", "salary") == ["salary"]
        assert found(loaded, r, "asha", "salary") == []
        assert found(loaded, r, "ben", "delivery") == ["bread"]  # shared; milk is not


def test_postgres_needs_every_word_and_tfidf_needs_one(loaded: LoadedCorpus) -> None:
    postgres, tfidf = both(loaded)
    assert found(loaded, postgres, "ben", "when does bread arrive") == []
    assert found(loaded, tfidf, "ben", "when does bread arrive") == ["bread"]


def test_tfidf_orders_by_score_then_newest(loaded: LoadedCorpus) -> None:
    tfidf = TfidfSearch(loaded.service)
    assert found(loaded, tfidf, "asha", "bread delivery") == ["bread", "milk"]
    assert len(tfidf.search(loaded.users["asha"], "delivery", 1)) == 1


def test_tfidf_score_is_the_cosine_worked_out_by_hand(loaded: LoadedCorpus) -> None:
    """asha reads 2 notes: "fresh milk delivery" and "bread delivery".

    scikit-learn's idf = ln((1 + notes) / (1 + notes with the word)) + 1, so
    delivery (in both): ln(3/3) + 1 = 1, and fresh, milk, bread (in one): ln(3/2) + 1.
    """
    rare = np.log(3 / 2) + 1
    #                 bread  delivery  fresh  milk
    query = np.array([0.0, 1.0, 0.0, rare])
    milk_note = np.array([0.0, 1.0, rare, rare])
    cosine = query @ milk_note / (np.linalg.norm(query) * np.linalg.norm(milk_note))

    notes, _ = loaded.service.list(loaded.users["asha"])  # newest first: bread, milk
    scores = _Index(notes).scores("milk delivery")
    assert scores[1] == pytest.approx(cosine)


# ---------- evaluation ----------


def test_scores_leave_out_unscored_questions(loaded: LoadedCorpus) -> None:
    result = run_with(loaded, *both(loaded))
    postgres = result.summary["postgres_fts"]["recall@5"]
    tfidf = result.summary["tfidf"]["recall@5"]
    assert (postgres.mean, postgres.n) == (0.5, 2)  # 2 of the 4 questions are scored
    assert (tfidf.mean, tfidf.n) == (1.0, 2)
    assert result.differences[0].interval.mean == 0.5  # tfidf - postgres
    assert result.leaks() == []


class ShowsEverything:
    """A broken retriever that ignores who is asking."""

    name = "broken"

    def __init__(self, loaded: LoadedCorpus) -> None:
        self._ids = list(loaded.corpus_id)

    def search(self, user: User, question: str, k: int) -> list[uuid.UUID]:
        return self._ids[:k]


class FindsNothing:
    name = "nothing"

    def search(self, user: User, question: str, k: int) -> list[uuid.UUID]:
        return []


def test_a_leak_is_caught_and_shouted_about(loaded: LoadedCorpus) -> None:
    result = run_with(loaded, ShowsEverything(loaded))
    assert ("secret", "broken", ["salary"]) in result.leaks()
    assert "LEAK" in render(result, title="t", warning=None)


def test_hiding_a_note_from_everybody_is_not_proof(loaded: LoadedCorpus) -> None:
    result = run_with(loaded, PostgresSearch(loaded.service), FindsNothing())
    secret = result.questions[-1].answers
    assert secret["postgres_fts"].owner_finds_it is True
    assert secret["nothing"].owner_finds_it is False
    text_report = render(result, title="t", warning=None)
    assert "| secret | hidden, owner finds it | proves nothing |" in text_report


# ---------- the command, on the real files ----------


def test_two_runs_are_identical_and_leak_nothing(session: Session) -> None:
    def once() -> cli.Run:
        return cli.run(
            session,
            corpus_path=EVALS / "corpus/synthetic.jsonl",
            questions_path=EVALS / "draft/questions.jsonl",
            seed=42,
            resamples=1000,
        )

    first, second = once(), once()
    assert first.result == second.result
    assert first.config == second.config
    assert first.result.leaks() == []
    assert not first.config.is_golden_set
    assert "not the hand-written golden set" in cli.report(first)


def test_command_explains_a_missing_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("EVAL_DATABASE_URL", EVAL_DATABASE_URL)
    missing = tmp_path / "none.jsonl"
    assert cli.main(["--questions", str(missing), "--out", str(tmp_path)]) == 2
    assert "does not exist" in capsys.readouterr().err
    assert list(tmp_path.iterdir()) == []  # nothing saved


def test_command_needs_its_own_database_setting(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("EVAL_DATABASE_URL", raising=False)
    monkeypatch.setenv("DATABASE_URL", EVAL_DATABASE_URL)  # must not be used instead
    assert cli.main([]) == 2
    assert "EVAL_DATABASE_URL" in capsys.readouterr().err
