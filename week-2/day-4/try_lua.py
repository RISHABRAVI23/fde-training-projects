from pathlib import Path

import redis

script = Path(__file__).with_name("token_bucket.lua").read_text()

r = redis.Redis()
r.delete("bucket:test")  # start with a fresh bucket

for _ in range(7):
    print(r.eval(script, 1, "bucket:test", 5))
