"""Ranking metrics and bootstrap confidence intervals.

Exact definitions (there are competing ones, so every report prints them):

- A note is RELEVANT when its grade is 1 or 2.
- precision@k = relevant notes in the top k / k. The bottom is always k, even when fewer than
  k notes came back: a short list does not score better for being short.
- recall@k    = relevant notes in the top k / all relevant notes.
- reciprocal rank@k = 1 / rank of the first relevant note, or 0 if none is in the top k.
  MRR is its mean over questions.
- nDCG@k = DCG@k / ideal DCG@k. DCG adds up gain / discount over the top k, with
  gain = 2**grade - 1 (grade 2 is worth 3, grade 1 is worth 1) and discount = log2(rank + 1).
  The ideal is the same sum for the best possible order of the graded notes.

A question with no relevant notes has no recall (0 / 0), so these raise ValueError for it.
The caller reports such questions separately instead of averaging in a made-up 0 or 1.
"""

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

import numpy as np

Grades = Mapping[str, int]  # note id -> grade; a note that is missing has grade 0


@dataclass(frozen=True)
class Interval:
    mean: float
    low: float
    high: float
    n: int  # how many values (questions) the mean is over

    def excludes_zero(self) -> bool:
        return self.low > 0 or self.high < 0


def _relevant(ranked: Sequence[str], grades: Grades, k: int) -> set[str]:
    """Check the inputs, then return the ids of all relevant notes."""
    if k < 1:
        raise ValueError("k must be at least 1")
    if len(set(ranked)) != len(ranked):
        # the same note twice would be counted twice, and recall could pass 1
        raise ValueError("a note appears twice in the ranking")
    relevant = {note for note, grade in grades.items() if grade >= 1}
    if not relevant:
        raise ValueError("no relevant notes: report this question separately")
    return relevant


def precision_at_k(ranked: Sequence[str], grades: Grades, k: int) -> float:
    relevant = _relevant(ranked, grades, k)
    return sum(note in relevant for note in ranked[:k]) / k


def recall_at_k(ranked: Sequence[str], grades: Grades, k: int) -> float:
    relevant = _relevant(ranked, grades, k)
    return sum(note in relevant for note in ranked[:k]) / len(relevant)


def reciprocal_rank(ranked: Sequence[str], grades: Grades, k: int) -> float:
    relevant = _relevant(ranked, grades, k)
    for rank, note in enumerate(ranked[:k], start=1):
        if note in relevant:
            return 1 / rank
    return 0.0


def _dcg(grades_in_order: Sequence[int]) -> float:
    return sum(
        (2.0**grade - 1) / math.log2(rank + 1)
        for rank, grade in enumerate(grades_in_order, start=1)
    )


def ndcg_at_k(ranked: Sequence[str], grades: Grades, k: int) -> float:
    _relevant(ranked, grades, k)
    actual = _dcg([grades.get(note, 0) for note in ranked[:k]])
    ideal = _dcg(sorted(grades.values(), reverse=True)[:k])
    return actual / ideal


def bootstrap_ci(
    values: Sequence[float],
    *,
    seed: int,
    resamples: int = 10_000,
    confidence: float = 0.95,
) -> Interval:
    """Percentile bootstrap interval for the mean.

    Pretend the questions we have are the whole world: draw n of them WITH replacement, take the
    mean, and repeat. The middle 95% of those means is the interval. It shows how much the result
    depends on which questions happened to be picked. It cannot show that the questions are
    unrepresentative, or that their grades are wrong.

    For two systems on the same questions, pass the per-question DIFFERENCES (a paired
    comparison). That cancels out how hard each question is.
    """
    if len(values) == 0:
        raise ValueError("no values to resample")
    if resamples < 1:
        raise ValueError("resamples must be at least 1")
    if not 0 < confidence < 1:
        raise ValueError("confidence must be between 0 and 1")
    data = np.asarray(values, dtype=np.float64)  # shape (n,)
    if not np.all(np.isfinite(data)):
        raise ValueError("values must be finite numbers")
    rng = np.random.default_rng(seed)
    picks = rng.integers(0, len(data), size=(resamples, len(data)))  # (resamples, n)
    means = data[picks].mean(axis=1)  # axis 1 = across one resample -> (resamples,)
    tail = (1 - confidence) / 2
    low, high = np.quantile(means, [tail, 1 - tail])
    return Interval(float(data.mean()), float(low), float(high), len(data))
