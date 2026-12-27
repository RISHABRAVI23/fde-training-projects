"""Runs every question through every retriever and works out the numbers. No printing here."""

from collections.abc import Sequence
from itertools import combinations

from notes_api.store import User
from pydantic import BaseModel

from evals.dataset import CorpusNote, Question
from evals.loader import LoadedCorpus
from evals.metrics import (
    Interval,
    bootstrap_ci,
    ndcg_at_k,
    recall_at_k,
    reciprocal_rank,
)
from evals.retrievers import Retriever

RECALL_K = 5
DEPTH = 10  # how many notes each retriever returns; also the cutoff for MRR and nDCG
METRICS = (f"recall@{RECALL_K}", f"MRR@{DEPTH}", f"nDCG@{DEPTH}")


class Answer(BaseModel):
    """What one retriever returned for one question."""

    ranked: list[str]  # corpus ids, best first
    scores: dict[str, float]  # by metric; empty for a question that is not scored
    leaked: list[str]  # returned, but this user may not read them. Must be empty.
    # Blocked questions only: does the note's OWNER find it with the same words? If not, "it did
    # not leak" proves nothing, because the retriever could not find the note for anybody.
    owner_finds_it: bool | None = None


class QuestionResult(BaseModel):
    question: Question
    answers: dict[str, Answer]  # by retriever


class Difference(BaseModel):
    """`second` minus `first`, per question, then averaged. Above 0: `second` is better."""

    first: str
    second: str
    metric: str
    interval: Interval


class Evaluation(BaseModel):
    retrievers: list[str]
    summary: dict[str, dict[str, Interval]]  # retriever -> metric -> mean and interval
    differences: list[Difference]
    questions: list[QuestionResult]

    def leaks(self) -> list[tuple[str, str, list[str]]]:
        return [
            (q.question.id, name, answer.leaked)
            for q in self.questions
            for name, answer in q.answers.items()
            if answer.leaked
        ]


def evaluate(
    corpus: Sequence[CorpusNote],
    questions: Sequence[Question],
    loaded: LoadedCorpus,
    retrievers: Sequence[Retriever],
    *,
    seed: int,
    resamples: int,
) -> Evaluation:
    scored = [q for q in questions if q.scored]
    if not scored:
        raise ValueError("no question has relevant notes, so there is nothing to score")
    notes = {note.id: note for note in corpus}

    def ranked_ids(retriever: Retriever, user: User, question: str) -> list[str]:
        found = retriever.search(user, question, DEPTH)
        return [loaded.corpus_id[note_id] for note_id in found]

    def ask(retriever: Retriever, q: Question) -> Answer:
        ranked = ranked_ids(retriever, loaded.users[q.user], q.question)
        answer = Answer(
            ranked=ranked,
            scores=_scores(ranked, q),
            leaked=[i for i in ranked if not notes[i].readable_by(q.user)],
        )
        if q.blocked:
            answer.owner_finds_it = all(
                i in ranked_ids(retriever, loaded.users[notes[i].owner], q.question)
                for i in q.blocked
            )
        return answer

    results = [
        QuestionResult(question=q, answers={r.name: ask(r, q) for r in retrievers})
        for q in questions
    ]

    def values(name: str, metric: str) -> list[float]:
        return [r.answers[name].scores[metric] for r in results if r.question.scored]

    def interval(numbers: list[float]) -> Interval:
        return bootstrap_ci(numbers, seed=seed, resamples=resamples)

    names = [r.name for r in retrievers]
    return Evaluation(
        retrievers=names,
        summary={n: {m: interval(values(n, m)) for m in METRICS} for n in names},
        differences=[
            Difference(
                first=a,
                second=b,
                metric=m,
                interval=interval(
                    [y - x for x, y in zip(values(a, m), values(b, m), strict=True)]
                ),
            )
            for a, b in combinations(names, 2)
            for m in METRICS
        ],
        questions=results,
    )


def _scores(ranked: list[str], q: Question) -> dict[str, float]:
    if not q.scored:
        return {}
    numbers = (
        recall_at_k(ranked, q.grades, RECALL_K),
        reciprocal_rank(ranked, q.grades, DEPTH),
        ndcg_at_k(ranked, q.grades, DEPTH),
    )
    return dict(zip(METRICS, numbers, strict=True))
