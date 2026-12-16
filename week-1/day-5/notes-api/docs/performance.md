# Performance: before and after caching

Load test: `loadtest/locustfile.py`, 20 users, 2 minutes, one uvicorn process.
Times are in milliseconds.

## Before (no cache)

| Request | Count | p50 | p95 | p99 |
|---|---|---|---|---|
| `GET /notes/{id}` | 4479 | 36 | 130 | 210 |
| `GET /notes?q=` | 1271 | 43 | 140 | 200 |
| `GET /notes` | 794 | 40 | 130 | 190 |
| `PATCH /notes/{id}` | 403 | 57 | 200 | 260 |

Requests per second: 58.5 (6987 requests in total)
Failures: 0

What the flame graph shows (py-spy, 60 s under load, share of all samples):

| Where the time goes | Share |
|---|---|
| Looking up the logged-in user (`PgUserStore.get`), every request | 28% |
| ... of which opening NEW database connections | 17% |
| Reading one note from the database (`PgNoteStore.get`) | 11% |
| Listing and searching (`PgNoteStore.list`) | about 6% |

Conclusion: the biggest avoidable cost is opening connections, not any query. The engine uses
SQLAlchemy's default pool (5 kept open), too small for 20 simultaneous users.

## After the connection pool fix (`pool_size=20`, still no cache)

Same load test. 7175 requests, 38 ms p50 overall.

| Request | Count | p50 | p95 | p99 |
|---|---|---|---|---|
| `GET /notes/{id}` | 4584 | 34 (was 36) | 87 (was 130) | 120 (was 210) |
| `GET /notes?q=` | 1307 | 43 (was 43) | 96 (was 140) | 140 (was 200) |
| `GET /notes` | 813 | 41 (was 40) | 100 (was 130) | 150 (was 190) |
| `PATCH /notes/{id}` | 431 | 54 (was 57) | 120 (was 200) | 200 (was 260) |

The typical request barely changed; the slow ones got much faster, because they were the ones
that had to wait for a new connection.

## After the cache

Two runs back to back, same load test, changing only the cache (`NOTE_CACHE=off` turns it off).
One run each. Don't compare these with the tables above: the whole machine was much faster in
this session, including requests the cache never touches.

| Request | p50 off | p50 on | p95 off | p95 on | p99 off | p99 on |
|---|---|---|---|---|---|---|
| `GET /notes/{id}` (cached) | 17 | 16 | 36 | 44 | 55 | 73 |
| `GET /notes?q=` (not cached) | 21 | 20 | 39 | 53 | 54 | 76 |
| `GET /notes` (not cached) | 20 | 19 | 39 | 51 | 54 | 76 |
| `PATCH /notes/{id}` | 29 | 29 | 48 | 57 | 57 | 79 |
| All requests | 19 | 18 | 40 | 50 | 62 | 80 |

Requests in total: 7672 off, 7636 on.

The typical request (p50) differs by 1 ms. The slow requests were slower with the cache on, but
so were search and list, which don't use it, so that is probably variation between runs.
At this load the cache made no measurable difference.

## Did the cache earn its added complexity?
Not really. the improvement of p50 from cached to uncached runs is negligible and very less to switch to the more complext model. this is probably because the requests still have to connect to the postgres once to confirm the permissions of the user.


## After rate limiting

Every logged-in request now makes one extra trip to Redis. Timed directly (500 calls each):

| Operation | p50 | p95 |
|---|---|---|
| Redis `PING` (the trip alone) | 0.58 ms | 0.98 ms |
| One rate limit check | 0.64 ms | 1.35 ms |

A load test run afterwards had p50 54 ms and p95 170 ms (6496 requests, 0 failures). That is not
a fair comparison with the runs above: login, which is mostly password hashing, was also more than
twice as slow, and every endpoint had a stall of about 3.8 s. The cause of the slowness was not
investigated.

## Through the containers and the proxy (2026-12-16)

Same load test (20 users, 2 minutes), against `compose.yaml` through Caddy, rate limit raised.

| API processes | Requests | p50 | p95 | p99 | Failures |
|---|---|---|---|---|---|
| 1 | 4662 | 200 | 460 | 690 | 0 |
| 2 (run 1) | 7003 | 53 | 100 | 190 | 0 |
| 2 (run 2) | 7088 | 52 | 92 | 160 | 0 |

One process was the limit: it sat at about one full core while the database was mostly idle.
