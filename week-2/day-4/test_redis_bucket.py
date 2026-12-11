from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import redis

SCRIPT = Path(__file__).with_name("token_bucket.lua").read_text()


def test_concurrent_requests_cannot_exceed_capacity() -> None:
    r = redis.Redis()
    r.delete("bucket:race")

    def request(_: int) -> int:
        # capacity 5, 12 seconds per token, time fixed at 0
        return r.eval(SCRIPT, 1, "bucket:race", 5, 12, 0)

    with ThreadPoolExecutor(max_workers=50) as pool:
        results = list(pool.map(request, range(50)))

    assert sum(results) == 5
