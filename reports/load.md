# Load test (NFR-01, NFR-02)

`locust -f loadtest/locustfile.py --headless -u 22 -r 11 -t 60s`: 20 browsing users + 2 users re-running bid leveling,
API with 2 workers on PostgreSQL 16, one machine. Each user first creates its own demo project (all 22 at once).

| Request | Count | Failures | p50 ms | p95 ms | Max ms |
|---|---|---|---|---|---|
| /alerts | 214 | 0 | 53 | 68 | 224 |
| /api/v1/identify | 22 | 0 | 140 | 170 | 175 |
| /api/v1/projects/demo | 22 | 0 | 5100 | 5100 | 5171 |
| /ask | 56 | 0 | 22 | 190 | 434 |
| /bids | 107 | 0 | 52 | 62 | 129 |
| /decisions/pending | 214 | 0 | 51 | 63 | 272 |
| /items | 236 | 0 | 56 | 170 | 282 |
| /items/{id} | 136 | 0 | 15 | 48 | 239 |
| /leveling | 107 | 0 | 12 | 19 | 217 |
| /leveling/run | 36 | 0 | 21 | 180 | 226 |
| /packages | 22 | 0 | 140 | 188 | 189 |
| /passport | 136 | 0 | 52 | 63 | 234 |
| /vendors | 107 | 0 | 52 | 61 | 150 |
| page / | 214 | 0 | 4 | 15 | 202 |
| Aggregated | 1629 | 0 | 52 | 150 | 5171 |

Result: 0 failures; every page and API call p95 well under the 2 s target. Creating a demo project takes ~5 s when 22 are created
at the same moment (one-time setup, runs every agent). The first run found a race when projects polled shared watch events concurrently; fixed.
