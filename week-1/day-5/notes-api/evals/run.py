"""The command: python -m evals.run (see evals/README.md).

Exit codes: 0 = finished, 1 = a retriever leaked a note, 2 = bad input or setup.
"""

import argparse
import io
import os
import subprocess
import sys
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path

from notes_api.db import make_engine, make_session_factory
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.exc import OperationalError, ProgrammingError
from sqlalchemy.orm import Session

from evals.dataset import DatasetError, fingerprint, load_corpus, load_questions
from evals.evaluate import DEPTH, RECALL_K, Evaluation, evaluate
from evals.loader import WrongDatabaseError, load
from evals.report import render
from evals.retrievers import PostgresSearch, Retriever, TfidfSearch

HERE = Path(__file__).resolve().parent
GOLDEN_FOLDER = HERE / "golden"
NOT_GOLDEN = (
    "These questions are not from evals/golden/, so they are not the hand-written golden set. "
    "Do not report these numbers as the baseline."
)


class Config(BaseModel):
    """Everything needed to tell whether two runs are comparable."""

    commit: str
    uncommitted_changes: bool
    corpus: str
    corpus_sha256: str
    questions: str
    questions_sha256: str
    is_golden_set: bool
    seed: int
    resamples: int
    recall_k: int
    depth: int
    versions: dict[str, str]


class Run(BaseModel):
    started_at: datetime
    config: Config
    result: Evaluation


def _git(*args: str) -> str:
    done = subprocess.run(
        ["git", *args], cwd=HERE, capture_output=True, text=True, check=True
    )
    return done.stdout.strip()


def _shown(path: Path) -> str:
    """Relative to evals/ when it is inside it, so saved runs hold no personal folder names."""
    path = path.resolve()
    return path.relative_to(HERE).as_posix() if path.is_relative_to(HERE) else path.name


def run(
    session: Session,
    *,
    corpus_path: Path,
    questions_path: Path,
    seed: int,
    resamples: int,
) -> Run:
    started_at = datetime.now(UTC)
    corpus = load_corpus(corpus_path)
    questions = load_questions(questions_path, corpus)
    config = Config(
        commit=_git("rev-parse", "HEAD"),
        uncommitted_changes=bool(
            # only the app and this harness; saved runs do not change any result
            _git("status", "--porcelain", "--", "..", ":(exclude)runs")
        ),
        corpus=_shown(corpus_path),
        corpus_sha256=fingerprint(corpus_path),
        questions=_shown(questions_path),
        questions_sha256=fingerprint(questions_path),
        is_golden_set=questions_path.resolve().is_relative_to(GOLDEN_FOLDER),
        seed=seed,
        resamples=resamples,
        recall_k=RECALL_K,
        depth=DEPTH,
        versions={
            "postgres": str(session.scalar(text("SHOW server_version"))),
            "scikit-learn": version("scikit-learn"),
            "numpy": version("numpy"),
        },
    )
    loaded = load(session, corpus)
    retrievers: list[Retriever] = [
        PostgresSearch(loaded.service),
        TfidfSearch(loaded.service),
    ]
    result = evaluate(
        corpus, questions, loaded, retrievers, seed=seed, resamples=resamples
    )
    return Run(started_at=started_at, config=config, result=result)


def report(run: Run) -> str:
    c = run.config
    state = " with uncommitted changes" if c.uncommitted_changes else ""
    return render(
        run.result,
        title=f"Retrieval eval: {c.questions} on {c.corpus}, commit {c.commit[:7]}{state}",
        warning=None if c.is_golden_set else NOT_GOLDEN,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m evals.run")
    parser.add_argument("--corpus", type=Path, default=HERE / "corpus/synthetic.jsonl")
    parser.add_argument(
        "--questions", type=Path, default=GOLDEN_FOLDER / "questions.jsonl"
    )
    parser.add_argument("--out", type=Path, default=HERE / "runs")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--resamples", type=int, default=10_000)
    args = parser.parse_args(argv)

    url = os.environ.get("EVAL_DATABASE_URL")
    if not url:
        print("EVAL_DATABASE_URL is not set. See evals/README.md.", file=sys.stderr)
        return 2
    engine = make_engine(url)
    try:
        with make_session_factory(engine)() as session:
            done = run(
                session,
                corpus_path=args.corpus,
                questions_path=args.questions,
                seed=args.seed,
                resamples=args.resamples,
            )
    except (DatasetError, WrongDatabaseError, ValueError) as e:
        print(e, file=sys.stderr)
        return 2
    except (OperationalError, ProgrammingError) as e:
        print(
            f"Database problem (is it running and migrated?): {e.orig}", file=sys.stderr
        )
        return 2
    finally:
        engine.dispose()

    args.out.mkdir(parents=True, exist_ok=True)
    name = f"{done.started_at:%Y%m%dT%H%M%SZ}-{done.config.commit[:7]}"
    text_report = report(done)
    (args.out / f"{name}.json").write_text(
        done.model_dump_json(indent=2) + "\n", "utf-8"
    )
    (args.out / f"{name}.md").write_text(text_report, "utf-8")
    # Windows terminals may not use UTF-8; the report must not crash on a character they lack
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(errors="replace")
    print(text_report)
    print(f"Saved {name}.json and {name}.md in {args.out}")
    return 1 if done.result.leaks() else 0


if __name__ == "__main__":
    sys.exit(main())
