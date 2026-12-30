"""Layer boundaries, enforced as tests so CI fails when one is broken.

The source files are PARSED, not imported or text-searched: the word "sqlalchemy" in a
comment doesn't count, and `from notes_api import db` is caught like `import notes_api.db`.
Only DIRECT imports are checked (routers reach the database indirectly, through deps.py).
"""

import ast
from pathlib import Path

import pytest

PACKAGE = Path(__file__).resolve().parent.parent / "notes_api"
STORAGE = ("sqlalchemy", "notes_api.db", "notes_api.store_pg")
WEB = ("fastapi", "starlette")


def imported_modules(source: str, package: str) -> set[str]:
    """Every module name the source imports; `package` is where the file lives."""
    found: set[str] = set()
    for node in ast.walk(
        ast.parse(source)
    ):  # walk: also finds imports inside functions
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:  # relative: "." is this package, ".." its parent
                parts = package.split(".")
                parent = parts[: len(parts) - node.level + 1]
                base = ".".join(parent + ([base] if base else []))
            found.add(base)
            # "from a import b" may import the SUBMODULE a.b
            found.update(f"{base}.{alias.name}" for alias in node.names)
    return found


def violations(source: str, package: str, forbidden: tuple[str, ...]) -> list[str]:
    return sorted(
        name
        for name in imported_modules(source, package)
        if any(name == bad or name.startswith(bad + ".") for bad in forbidden)
    )


# ---------- the checker itself ----------


@pytest.mark.parametrize(
    "line",
    [
        "import sqlalchemy",
        "import sqlalchemy.orm as orm",
        "from sqlalchemy import select",
        "from sqlalchemy.orm import Session",
        "from notes_api import db",
        "from notes_api.store_pg import PgNoteStore",
        "from .. import db",
        "from ..store_pg import PgNoteStore",
        "def f():\n    import sqlalchemy",
    ],
)
def test_checker_catches_forbidden_imports(line: str) -> None:
    assert violations(line, "notes_api.routers", STORAGE)


@pytest.mark.parametrize(
    "line",
    [
        "# import sqlalchemy",
        "text = 'from sqlalchemy import select'",
        "from notes_api.store import NoteRepo",
        "from notes_api.deps import get_note_service",
        "import sqlalchemy_lookalike",
    ],
)
def test_checker_allows_other_lines(line: str) -> None:
    assert violations(line, "notes_api.routers", STORAGE) == []


# ---------- the real code ----------

ROUTERS = sorted((PACKAGE / "routers").rglob("*.py"))


def test_router_files_are_found() -> None:
    """Guard: if the folder moved, the checks below would silently check nothing."""
    assert {"auth.py", "notes.py"} <= {path.name for path in ROUTERS}


@pytest.mark.parametrize("path", ROUTERS, ids=lambda p: p.name)
def test_router_does_not_import_storage(path: Path) -> None:
    source = path.read_text(encoding="utf-8")
    assert violations(source, "notes_api.routers", STORAGE) == []


@pytest.mark.parametrize(
    "name",
    [
        "services.py",
        "store.py",
        "security.py",
        "permissions.py",
        "throttle.py",
        "mailer.py",
        "jobs.py",
        "exports.py",
        "assistant.py",
        "model_client.py",
        "metered_client.py",
        "claude_client.py",
        "gemini_client.py",
        "model_settings.py",
        "model_factory.py",
        "tagging.py",
        "stream_contract.py",
        "google.py",  # httpx is allowed: it's an HTTP *client*, not the web framework
    ],
)
def test_inner_layers_import_no_web_or_storage(name: str) -> None:
    source = (PACKAGE / name).read_text(encoding="utf-8")
    assert violations(source, "notes_api", STORAGE + WEB) == []
