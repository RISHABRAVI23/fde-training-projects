"""Turns an Evaluation into the text report (Markdown). Only formatting, no calculations of scores."""

from collections import defaultdict
from collections.abc import Iterable, Sequence

from evals.evaluate import DEPTH, METRICS, RECALL_K, Evaluation, QuestionResult
from evals.metrics import Interval

DEFINITIONS = f"""\
- Relevant = grade 1 or 2. Intervals are 95% percentile bootstrap intervals over questions.
- recall@{RECALL_K} = relevant notes in the top {RECALL_K} / all relevant notes.
- MRR@{DEPTH} = mean of 1 / rank of the first relevant note, 0 if none is in the top {DEPTH}.
- nDCG@{DEPTH}: gain 2^grade - 1, discount log2(rank + 1), ideal order from the graded notes."""


def _table(header: Sequence[str], rows: Iterable[Sequence[str]]) -> str:
    lines = [header, ["---"] * len(header), *rows]
    return "\n".join("| " + " | ".join(cells) + " |" for cells in lines)


def _interval(i: Interval, sign: str = "") -> list[str]:
    return [f"{i.mean:{sign}.3f}", f"{i.low:{sign}.3f} to {i.high:{sign}.3f}", str(i.n)]


def render(result: Evaluation, *, title: str, warning: str | None) -> str:
    scored = [q for q in result.questions if q.question.scored]
    no_answer = [q for q in result.questions if q.question.kind == "no_answer"]
    blocked = [q for q in result.questions if q.question.kind == "blocked"]
    counts = (
        f"{len(result.questions)} questions: {len(scored)} scored, {len(no_answer)} with no "
        f"answer and {len(blocked)} permission-blocked. The last two are not in the averages."
    )
    parts = [f"# {title}"]
    if warning:
        parts.append(f"> **{warning}**")
    parts += [
        counts,
        DEFINITIONS,
        "## Scores",
        _table(
            ["metric", "retriever", "mean", "95% interval", "n"],
            (
                [m, name, *_interval(result.summary[name][m])]
                for m in METRICS
                for name in result.retrievers
            ),
        ),
        "## Paired comparison",
        _table(
            ["metric", "difference", "mean", "95% interval", "n", "excludes zero"],
            (
                [
                    d.metric,
                    f"{d.second} - {d.first}",
                    *_interval(d.interval, "+"),
                    "yes" if d.interval.excludes_zero() else "no",
                ]
                for d in result.differences
            ),
        ),
        f"## Mean recall@{RECALL_K} by kind of question",
        "Few questions per kind: use this to choose what to read, not to draw conclusions.",
        _by_kind(result, scored),
        "## Returned nothing at all",
        _table(
            ["retriever", "scored questions", "no-answer questions (nothing is right)"],
            (
                [name, _empty_count(scored, name), _empty_count(no_answer, name)]
                for name in result.retrievers
            ),
        ),
        "## Permissions",
        _permissions(result, blocked),
        f"## Misses (recall@{RECALL_K} below 1)",
        _misses(result, scored),
    ]
    return "\n\n".join(parts) + "\n"


def _by_kind(result: Evaluation, scored: list[QuestionResult]) -> str:
    kinds: dict[str, list[QuestionResult]] = defaultdict(list)
    for q in scored:
        kinds[q.question.kind].append(q)

    def mean(questions: list[QuestionResult], name: str) -> str:
        numbers = [q.answers[name].scores[METRICS[0]] for q in questions]
        return f"{sum(numbers) / len(numbers):.2f}"

    return _table(
        ["kind", "n", *result.retrievers],
        (
            [kind, str(len(qs)), *(mean(qs, name) for name in result.retrievers)]
            for kind, qs in kinds.items()
        ),
    )


def _empty_count(questions: list[QuestionResult], name: str) -> str:
    return f"{sum(not q.answers[name].ranked for q in questions)} of {len(questions)}"


def _permissions(result: Evaluation, blocked: list[QuestionResult]) -> str:
    leaks = result.leaks()
    if leaks:
        found = "\n".join(
            f"- {q}: {name} returned {', '.join(ids)}" for q, name, ids in leaks
        )
        verdict = (
            f"**LEAK: notes were returned to someone who may not read them.**\n{found}"
        )
    else:
        verdict = (
            f"No leaks: over all {len(result.questions)} questions, no retriever returned a "
            "note its user may not read (checked against the corpus file)."
        )
    if not blocked:
        return verdict + "\n\nThere were no permission-blocked questions."

    def cell(q: QuestionResult, name: str) -> str:
        answer = q.answers[name]
        if answer.leaked:
            return "LEAKED"
        # the control: hidden from the asker only means something if the owner finds it
        return "hidden, owner finds it" if answer.owner_finds_it else "proves nothing"

    return "\n\n".join(
        [
            verdict,
            _table(
                ["blocked question", *result.retrievers],
                (
                    [q.question.id, *(cell(q, name) for name in result.retrievers)]
                    for q in blocked
                ),
            ),
            '"Proves nothing": the note\'s own owner cannot find it with this question either.',
        ]
    )


def _misses(result: Evaluation, scored: list[QuestionResult]) -> str:
    def cell(q: QuestionResult, name: str) -> str:
        top = q.answers[name].ranked[:RECALL_K]
        missing = [i for i in q.question.grades if i not in top]
        return "missed " + ", ".join(missing) if missing else "ok"

    rows = [
        [
            q.question.id,
            q.question.kind,
            q.question.question.replace("|", "\\|"),
            *(cell(q, name) for name in result.retrievers),
        ]
        for q in scored
        if any(a.scores[METRICS[0]] < 1 for a in q.answers.values())
    ]
    return (
        _table(["id", "kind", "question", *result.retrievers], rows)
        if rows
        else "None."
    )
