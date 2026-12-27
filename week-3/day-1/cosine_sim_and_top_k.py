import heapq
import time

import numpy as np


def cosine(a, b) -> float:
    if len(a) != len(b):
        raise ValueError("Vectors not of same dimension")

    dp = 0
    a_norm = 0
    b_norm = 0
    for i in range(len(a)):
        dp += a[i] * b[i]
        a_norm += a[i] ** 2
        b_norm += b[i] ** 2
    a_norm = a_norm ** (0.5)
    b_norm = b_norm ** (0.5)
    if not a_norm or not b_norm:
        raise ValueError("Zero vector in query or store.")
    return dp / (a_norm * b_norm)


def topk(query, store, k) -> list[int]:
    if len(store) == 0:
        raise ValueError("Store empty")
    if k < 0:
        raise ValueError("Negative k not allowed.")
    elif k == 0:
        return []
    elif k > len(store):
        raise ValueError("k greater than documents available in store")
    heap = []
    for i, vec in enumerate(store):
        score = cosine(query, vec)

        heapq.heappush(heap, (score, i))
        if len(heap) > k:
            heapq.heappop(heap)

    heap.sort(reverse=True)
    # return list(map(lambda ls: ls[1], heap))
    return [i for _, i in heap]


def topk_numpy(query, store, k):
    if len(store) == 0:
        raise ValueError("Store empty")
    if k < 0:
        raise ValueError("Negative k not allowed.")
    elif k == 0:
        return []
    elif k > len(store):
        raise ValueError("k greater than documents available in store")
    query = np.array(query)
    store = np.array(store)
    store_norm = np.linalg.norm(store, axis=1)
    query_norm = np.linalg.norm(query)
    if not query_norm:
        raise ValueError("Query is zero vector.")
    if np.any(store_norm == 0):
        raise ValueError("Zero vector in store.")
    scores = (store @ query) / (store_norm * query_norm)
    top_idx = np.argpartition(scores, -k)[: -k - 1 : -1]
    sorted_top_idx = np.argsort(scores[top_idx], descending=True)
    return top_idx[sorted_top_idx]


q = [1, 0]
s = [[10, 10], [1, 0]]
print(topk(q, s, 2))
print(topk_numpy(q, s, 2))


rng = np.random.default_rng(42)
store = rng.random((100_000, 384), dtype="float32")  # 100,000 vectors, 384 dimensions
query = rng.random((384,), dtype="float32")  # one vector
k = 10

store_list = store.tolist()
query_list = query.tolist()

start = time.perf_counter()
result_py = topk(query_list, store_list, k)
py_seconds = time.perf_counter() - start

# now do the same for topk_numpy, with its own start and seconds
start2 = time.perf_counter()
result_py2 = topk_numpy(query, store, k).tolist()
py_seconds2 = time.perf_counter() - start2

print(f"python: {py_seconds:.4f} s")
print(f"numpy: {py_seconds2:.4f} s")
print(f"python/numpy: {py_seconds / py_seconds2:.4f}")
print(f"Results matching?: {result_py == result_py2}")

# print the NumPy time, the ratio between them, and whether the results match
