import numpy as np
from softmax_topp_sampling import sample, softmax


def run_temperature(logits, temperature, n, seed):
    """Sample n token positions at one temperature.

    Returns (exact, observed): the softmax probabilities, and the fraction of
    the n samples that landed on each position. Each call builds its own
    generator from `seed`, so temperatures never affect one another and the
    same arguments always give the same answer.
    """
    exact = softmax(logits, temperature)
    rng = np.random.default_rng(seed)
    samples = sample(exact, rng, n)
    counts = np.bincount(samples, minlength=len(exact))
    return exact, counts / n


LOGITS = [2.0, 1.0, 0.1, -1.0]
TEMPERATURES = [0.2, 1.0, 1.5]
N_SAMPLES = 10_000
SEED = 42


def main():
    print(f"logits: {LOGITS}, samples per temperature: {N_SAMPLES}, seed: {SEED}")
    for temperature in TEMPERATURES:
        exact, observed = run_temperature(LOGITS, temperature, N_SAMPLES, SEED)
        print(f"\nT = {temperature}")
        print("  exact probability :", np.round(exact, 4))
        print("  sampled fraction  :", np.round(observed, 4))


if __name__ == "__main__":
    main()
