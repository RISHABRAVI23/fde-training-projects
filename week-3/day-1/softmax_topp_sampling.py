import numpy as np


def softmax(logits, temperature):
    if temperature <= 0:
        raise ValueError("Invalid Temperature")
    logits = np.array(logits)
    logits = logits / temperature
    logits = logits - max(logits)
    den = np.sum(np.exp(logits))
    return np.exp(logits) / den


def top_p_filter(probs, p):  # returns new probabilities, same length
    probs = np.array(probs)
    sorted_probs_idx = np.argsort(probs, descending=True)
    cumsum = 0
    for i, prob_idx in enumerate(sorted_probs_idx):
        cumsum += probs[prob_idx]
        if cumsum >= p:
            sorted_probs_idx = sorted_probs_idx[: i + 1]
            break

    res = np.zeros_like(probs)
    res[sorted_probs_idx] = probs[sorted_probs_idx]
    res = res / cumsum
    return res


def sample(probs, rng, n):  # returns n token positions
    return rng.choice(len(probs), size=n, p=probs)


# print(softmax([2.0, 1.0, 0.1], 1.0))
# print(softmax([1000.0, 1001.0], 1.0))


if __name__ == "__main__":
    print(top_p_filter([0.15, 0.5, 0.05, 0.3], 0.9))
    print(top_p_filter([0.15, 0.5, 0.05, 0.3], 0.7))

    rng = np.random.default_rng(42)
