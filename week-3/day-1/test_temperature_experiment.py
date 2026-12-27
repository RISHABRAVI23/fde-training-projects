import numpy as np
import pytest
from temperature_experiment import run_temperature

LOGITS = [2.0, 1.0, 0.1, -1.0]
N = 10_000

# Sampling noise: for a position with probability p, the fraction from N draws
# has a standard error of sqrt(p * (1 - p) / N), at most 0.5 / sqrt(N) = 0.005.
# A tolerance of 0.02 is four of those at worst, so it is generous but would
# still catch a sampler that ignores the probabilities.
TOLERANCE = 0.02


def test_observed_fractions_sum_to_one():
    _, observed = run_temperature(LOGITS, 1.0, N, seed=1)
    assert observed.sum() == pytest.approx(1.0)


def test_same_seed_gives_identical_results():
    _, first = run_temperature(LOGITS, 1.0, N, seed=7)
    _, second = run_temperature(LOGITS, 1.0, N, seed=7)
    assert np.array_equal(first, second)


def test_different_seed_changes_the_samples():
    _, first = run_temperature(LOGITS, 1.0, N, seed=7)
    _, second = run_temperature(LOGITS, 1.0, N, seed=8)
    assert not np.array_equal(first, second)


@pytest.mark.parametrize("temperature", [0.2, 1.0, 1.5])
def test_observed_fractions_match_exact_probabilities(temperature):
    exact, observed = run_temperature(LOGITS, temperature, N, seed=42)
    assert np.allclose(observed, exact, atol=TOLERANCE)


def test_lower_temperature_makes_top_token_more_likely():
    top = [run_temperature(LOGITS, t, N, seed=42)[0][0] for t in (0.2, 1.0, 1.5)]
    assert top[0] > top[1] > top[2]


@pytest.mark.parametrize("temperature", [0, -1.0])
def test_non_positive_temperature_raises(temperature):
    with pytest.raises(ValueError):
        run_temperature(LOGITS, temperature, N, seed=42)
