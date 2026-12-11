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

Not measured yet.

## Did the cache earn its added complexity?
