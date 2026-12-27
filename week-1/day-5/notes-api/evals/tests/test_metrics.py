"""Every expected number here is worked out by hand in the comment next to it."""

import math
from collections.abc import Callable

import pytest

from evals.metrics import (
    bootstrap_ci,
    ndcg_at_k,
    precision_at_k,
    recall_at_k,
    reciprocal_rank,
)

# Relevant: a (answers it), b and c (partly). The search returned x and y wrongly, and missed c.
GRADES = {"a": 2, "b": 1, "c": 1}
RANKED = ["b", "x", "a", "y"]


def test_worked_example() -> None:
    assert precision_at_k(RANKED, GRADES, 4) == 2 / 4  # b, a out of 4 places
    assert recall_at_k(RANKED, GRADES, 4) == 2 / 3  # b, a out of a, b, c
    assert recall_at_k(RANKED, GRADES, 2) == 1 / 3  # only b so far
    assert reciprocal_rank(["x", "b"], GRADES, 10) == 1 / 2
    # gains: b=1 at rank 1 (log2 2 = 1), a=3 at rank 3 (log2 4 = 2)  ->  1 + 1.5 = 2.5
    # ideal: 3/1 + 1/log2(3) + 1/2 = 3 + 0.63093 + 0.5 = 4.13093      ->  0.60519
    assert ndcg_at_k(RANKED, GRADES, 4) == pytest.approx(0.60519, abs=1e-5)


def test_relevant_note_at_rank_1_is_perfect() -> None:
    for metric in (recall_at_k, reciprocal_rank, ndcg_at_k):
        assert metric(["a"], {"a": 2}, 5) == 1.0


def test_fewer_than_k_results() -> None:
    assert precision_at_k(["a"], GRADES, 5) == 1 / 5  # still divided by k
    assert recall_at_k(["a"], GRADES, 5) == 1 / 3


def test_nothing_returned_scores_zero() -> None:
    for metric in (precision_at_k, recall_at_k, reciprocal_rank, ndcg_at_k):
        assert metric([], GRADES, 5) == 0.0


def test_a_hit_below_k_does_not_count() -> None:
    assert recall_at_k(["x", "y", "a"], {"a": 2}, 2) == 0.0
    assert reciprocal_rank(["x", "y", "a"], {"a": 2}, 2) == 0.0
    assert ndcg_at_k(["x", "y", "a"], {"a": 2}, 2) == 0.0


def test_ndcg_uses_the_grade_not_just_relevance() -> None:
    # best note second: (1 + 3/log2(3)) / (3 + 1/log2(3)) = 2.89279 / 3.63093 = 0.79671
    grades = {"a": 2, "b": 1}
    assert ndcg_at_k(["a", "b"], grades, 10) == pytest.approx(1.0)
    assert ndcg_at_k(["b", "a"], grades, 10) == pytest.approx(0.79671, abs=1e-5)


def test_ideal_order_is_cut_at_k_too() -> None:
    """With k=1 only one note fits, so finding the best one is already perfect."""
    assert ndcg_at_k(["a"], GRADES, 1) == 1.0


Metric = Callable[[list[str], dict[str, int], int], float]


@pytest.mark.parametrize(
    "metric", [precision_at_k, recall_at_k, reciprocal_rank, ndcg_at_k]
)
def test_invalid_input_is_refused(metric: Metric) -> None:
    with pytest.raises(ValueError, match="no relevant"):
        metric(["a"], {}, 5)
    with pytest.raises(ValueError, match="no relevant"):
        metric(["a"], {"a": 0}, 5)
    with pytest.raises(ValueError, match="at least 1"):
        metric(["a"], {"a": 2}, 0)
    with pytest.raises(ValueError, match="twice"):
        metric(["a", "a"], {"a": 2}, 5)


# ---------- bootstrap ----------


def test_bootstrap_matches_theory() -> None:
    """50 zeros and 50 ones: standard error = 0.5 / sqrt(100) = 0.05, so the interval is
    about 0.5 +/- 1.96 * 0.05 = 0.402 to 0.598."""
    ci = bootstrap_ci([0.0, 1.0] * 50, seed=1)
    assert (ci.mean, ci.n) == (0.5, 100)
    assert ci.low == pytest.approx(0.402, abs=0.015)
    assert ci.high == pytest.approx(0.598, abs=0.015)


def test_bootstrap_is_repeatable() -> None:
    values = [0.0, 0.2, 0.5, 1.0, 1.0]
    assert bootstrap_ci(values, seed=7) == bootstrap_ci(values, seed=7)


def test_identical_values_have_no_spread() -> None:
    ci = bootstrap_ci([0.25] * 10, seed=1)
    assert (ci.low, ci.mean, ci.high) == (0.25, 0.25, 0.25)


def test_paired_difference_is_tighter_than_two_separate_intervals() -> None:
    """B beats A by 0.1 on every question. Separately the intervals overlap; paired, it is clear."""
    a = [0.0, 0.1, 0.3, 0.5, 0.7, 0.9]
    b = [v + 0.1 for v in a]
    assert bootstrap_ci(a, seed=1).high > bootstrap_ci(b, seed=1).low
    diff = bootstrap_ci([y - x for x, y in zip(a, b, strict=True)], seed=1)
    assert diff.excludes_zero()
    assert not bootstrap_ci([-0.1, 0.1], seed=1).excludes_zero()


def test_bootstrap_refuses_bad_input() -> None:
    with pytest.raises(ValueError, match="no values"):
        bootstrap_ci([], seed=1)
    with pytest.raises(ValueError, match="finite"):
        bootstrap_ci([math.nan], seed=1)
    with pytest.raises(ValueError, match="confidence"):
        bootstrap_ci([1.0], seed=1, confidence=95)
    with pytest.raises(ValueError, match="resamples"):
        bootstrap_ci([1.0], seed=1, resamples=0)
