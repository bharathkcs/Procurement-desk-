"""12.8 / 19.1: bid links are rate limited to 30 requests per minute per token and IP (token brute force)."""
from fastapi.testclient import TestClient

from app import ratelimit
from app.main import app


def test_bid_link_rate_limit_per_token_and_ip():
    ratelimit.reset()
    with TestClient(app) as c:
        tok = "x" * 43
        codes = [c.get(f"/api/v1/portal/{tok}").status_code for _ in range(31)]
        assert 429 not in codes[:30] and codes[30] == 429
        r = c.get(f"/b/{tok}")
        assert r.status_code == 429 and int(r.headers["Retry-After"]) >= 1
        assert r.headers["content-type"].startswith("application/problem+json")
        assert c.get(f"/api/v1/portal/{'y' * 43}").status_code != 429      # another token is unaffected
    ratelimit.reset()


def test_window_resets():
    ratelimit.reset()
    for _ in range(30):
        assert ratelimit.hit("k", 30, now=120.0)[0]
    assert not ratelimit.hit("k", 30, now=121.0)[0]
    assert ratelimit.hit("k", 30, now=180.5)[0]                            # next minute
    ratelimit.reset()
