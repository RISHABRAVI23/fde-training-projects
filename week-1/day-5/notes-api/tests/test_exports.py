"""Building the zip (exports.py): file names, content, and the all-or-nothing write."""

import os
import time
import uuid
import zipfile
from datetime import UTC, datetime
from pathlib import Path

import pytest
from notes_api import exports
from notes_api.exports import (
    build_zip,
    export_dir,
    export_path,
    filename_for,
    markdown_for,
    slug,
)
from notes_api.store import Note


def make_note(
    title: str = "Shopping",
    body: str = "milk\neggs",
    *,
    tags: tuple[str, ...] = ("home",),
    created: int = 0,
    note_id: uuid.UUID | None = None,
) -> Note:
    stamp = datetime(2026, 12, 1, 10, 0, created, tzinfo=UTC)
    return Note(
        id=note_id or uuid.uuid4(),
        author="rishab",
        title=title,
        body=body,
        tags=tags,
        created_at=stamp,
        updated_at=stamp,
        version=1,
    )


# ---------- names ----------


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("Shopping list", "shopping-list"),
        ("  Hello,   World!!  ", "hello-world"),
        ("../../etc/passwd", "etc-passwd"),
        ("C:\\Windows\\system32", "c-windows-system32"),
        ("Café ☕", "caf"),
        ("🙂🙂", "note"),  # nothing usable left: a fallback name
        ("", "note"),
        ("a" * 100, "a" * 40),
    ],
)
def test_slug_keeps_only_safe_characters(title: str, expected: str) -> None:
    assert slug(title) == expected


def test_two_notes_with_the_same_title_get_different_file_names() -> None:
    first, second = make_note("Same"), make_note("Same")
    assert filename_for(first) != filename_for(second)
    assert filename_for(first).startswith("same-") and filename_for(first).endswith(
        ".md"
    )


def test_the_export_path_is_built_from_the_id_alone(tmp_path: Path) -> None:
    export_id = uuid.uuid4()
    assert export_path(tmp_path, export_id) == tmp_path / f"{export_id}.zip"


# ---------- the Markdown ----------


def test_markdown_has_title_tags_dates_and_body() -> None:
    text = markdown_for(make_note("Plan", "step one", tags=("work", "q4"), created=5))
    assert text == (
        "# Plan\n\n"
        "Tags: work, q4\n"
        "Created: 2026-12-01T10:00:05+00:00\n"
        "Updated: 2026-12-01T10:00:05+00:00\n\n"
        "step one\n"
    )


def test_a_note_without_tags_says_so() -> None:
    assert "Tags: (none)\n" in markdown_for(make_note(tags=()))


# ---------- the zip ----------


def read_zip(path: Path) -> dict[str, str]:
    with zipfile.ZipFile(path) as archive:
        assert archive.testzip() is None  # every entry's checksum is fine
        return {name: archive.read(name).decode() for name in archive.namelist()}


def test_the_zip_holds_one_markdown_file_per_note(tmp_path: Path) -> None:
    notes = [make_note("One", created=1), make_note("Two", created=2)]
    destination = tmp_path / "out.zip"
    build_zip(notes, destination)
    content = read_zip(destination)
    assert set(content) == {filename_for(note) for note in notes}
    assert content[filename_for(notes[1])] == markdown_for(notes[1])


def test_a_user_with_no_notes_gets_a_valid_empty_zip(tmp_path: Path) -> None:
    destination = tmp_path / "out.zip"
    build_zip([], destination)
    assert read_zip(destination) == {}


def test_the_same_notes_give_the_same_bytes_whatever_their_order(
    tmp_path: Path,
) -> None:
    """What makes running a job twice harmless: the second file is identical to the first."""
    notes = [
        make_note("A", created=1),
        make_note("B", created=2),
        make_note("C", created=3),
    ]
    first, second = tmp_path / "1.zip", tmp_path / "2.zip"
    build_zip(notes, first)
    build_zip(list(reversed(notes)), second)
    assert first.read_bytes() == second.read_bytes()


def test_a_note_titled_like_a_path_cannot_escape_the_zip(tmp_path: Path) -> None:
    build_zip([make_note("../../evil")], tmp_path / "out.zip")
    [name] = read_zip(tmp_path / "out.zip")
    assert "/" not in name and ".." not in name


# ---------- all or nothing ----------


def test_a_failure_halfway_leaves_no_file_and_no_leftovers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = exports.markdown_for
    seen: list[str] = []

    def dies_on_the_second_note(note: Note) -> str:
        seen.append(note.title)
        if len(seen) == 2:
            raise OSError("disk full")
        return real(note)

    monkeypatch.setattr(exports, "markdown_for", dies_on_the_second_note)
    destination = tmp_path / "out.zip"
    with pytest.raises(OSError, match="disk full"):
        build_zip([make_note("A", created=1), make_note("B", created=2)], destination)
    assert list(tmp_path.iterdir()) == []  # no zip, and no ".part" file either


def test_a_failure_keeps_the_previous_complete_file_untouched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    destination = tmp_path / "out.zip"
    build_zip([make_note("Old")], destination)
    before = destination.read_bytes()

    def always_fails(note: Note) -> str:
        raise OSError("boom")

    monkeypatch.setattr(exports, "markdown_for", always_fails)
    with pytest.raises(OSError):
        build_zip([make_note("New")], destination)
    assert destination.read_bytes() == before  # readers never see a half-written zip
    assert [p.name for p in tmp_path.iterdir()] == ["out.zip"]


# ---------- the folder setting ----------


def test_export_dir_is_required(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("EXPORT_DIR", raising=False)
    with pytest.raises(RuntimeError, match="EXPORT_DIR"):
        export_dir()


def test_export_dir_creates_the_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "deep" / "exports"
    monkeypatch.setenv("EXPORT_DIR", str(target))
    assert export_dir() == target
    assert target.is_dir()


def test_a_rebuild_removes_abandoned_part_files_but_not_fresh_ones(
    tmp_path: Path,
) -> None:
    destination = tmp_path / "a.zip"
    abandoned = tmp_path / "a.zip.dead.part"
    in_progress = tmp_path / "a.zip.alive.part"
    other_export = tmp_path / "b.zip.dead.part"
    for path in (abandoned, in_progress, other_export):
        path.write_bytes(b"half")
    an_hour_ago = time.time() - 3600
    for path in (abandoned, other_export):
        os.utime(path, (an_hour_ago, an_hour_ago))

    build_zip([], destination)

    assert sorted(p.name for p in tmp_path.iterdir()) == [
        "a.zip",
        "a.zip.alive.part",
        "b.zip.dead.part",
    ]
