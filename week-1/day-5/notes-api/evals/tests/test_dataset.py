import json
from pathlib import Path
from typing import Any

import pytest

from evals.dataset import DatasetError, fingerprint, load_corpus, load_questions

NOTE = {"id": "n1", "owner": "asha", "title": "Milk", "body": "Buy milk"}
OTHER = {"id": "n2", "owner": "ben", "title": "Tea", "body": "Buy tea"}
QUESTION = {
    "id": "q1",
    "user": "asha",
    "kind": "keyword",
    "question": "milk",
    "grades": {"n1": 2},
}


def write(path: Path, *rows: dict[str, Any]) -> Path:
    path.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")
    return path


def check(tmp_path: Path, **changes: Any) -> None:
    corpus = load_corpus(write(tmp_path / "c.jsonl", NOTE, OTHER))
    load_questions(write(tmp_path / "q.jsonl", QUESTION | changes), corpus)


def test_valid_files_load(tmp_path: Path) -> None:
    check(tmp_path)
    check(tmp_path, kind="no_answer", grades={})
    check(tmp_path, kind="blocked", grades={}, blocked=["n2"])


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"question": "  "}, "blank"),
        ({"grades": {"n1": 3}}, "1 or 2"),
        ({"grades": {"n1": 1}}, "at least one note with grade 2"),
        ({"kind": "no_answer"}, "must have no grades"),
        ({"kind": "blocked", "grades": {}}, "only with it"),
        ({"blocked": ["n2"]}, "only with it"),
        ({"kind": "vibes"}, "kind"),
        ({"surprise": 1}, "surprise"),
        ({"user": "nobody"}, "owns no notes"),
        ({"grades": {"nope": 2}}, "not in the corpus"),
        ({"grades": {"n2": 2}}, "asha cannot read"),
        ({"kind": "blocked", "grades": {}, "blocked": ["n1"]}, "asha can read"),
    ],
)
def test_a_bad_question_is_refused(
    tmp_path: Path, changes: dict[str, Any], message: str
) -> None:
    with pytest.raises(DatasetError, match=message):
        check(tmp_path, **changes)


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"title": "x" * 76}, "75"),  # the app's own limits
        ({"body": "x" * 301}, "300"),
        ({"shared_with": ["asha"]}, "its owner"),
    ],
)
def test_a_note_the_app_would_refuse_is_refused(
    tmp_path: Path, changes: dict[str, Any], message: str
) -> None:
    with pytest.raises(DatasetError, match=message):
        load_corpus(write(tmp_path / "c.jsonl", NOTE | changes))


def test_file_problems_name_the_place(tmp_path: Path) -> None:
    with pytest.raises(DatasetError, match="does not exist"):
        load_corpus(tmp_path / "missing.jsonl")
    with pytest.raises(DatasetError, match="empty"):
        load_corpus(write(tmp_path / "c.jsonl"))
    with pytest.raises(DatasetError, match="'n1' is used more than once"):
        load_corpus(write(tmp_path / "c.jsonl", NOTE, NOTE))
    (tmp_path / "c.jsonl").write_text(json.dumps(NOTE) + "\n{oops", encoding="utf-8")
    with pytest.raises(DatasetError, match="line 2"):
        load_corpus(tmp_path / "c.jsonl")


def test_fingerprint_ignores_line_endings_but_not_content(tmp_path: Path) -> None:
    files = {"unix": b"a\nb\n", "windows": b"a\r\nb\r\n", "changed": b"a\nc\n"}
    prints = {}
    for name, content in files.items():
        (tmp_path / name).write_bytes(content)
        prints[name] = fingerprint(tmp_path / name)
    assert prints["unix"] == prints["windows"] != prints["changed"]
