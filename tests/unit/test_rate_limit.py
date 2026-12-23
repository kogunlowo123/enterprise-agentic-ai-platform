from __future__ import annotations

from api_service.middleware.rate_limit import RateLimiter


def test_limit_applies_per_key_and_resets_each_window() -> None:
    now = [100.0]
    limiter = RateLimiter(limit=2, window_seconds=60, clock=lambda: now[0])
    assert limiter.check("acme:alice") is None
    assert limiter.check("acme:alice") is None
    retry_after = limiter.check("acme:alice")
    assert retry_after is not None and 1 <= retry_after <= 60
    assert limiter.check("acme:bob") is None
    now[0] = 121.0
    assert limiter.check("acme:alice") is None
