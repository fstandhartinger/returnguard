"""Store behaviour on SQLite and, with TEST_DATABASE_URL set, on a real Postgres (use an empty database: rows are deleted)."""
from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor

import pytest
from starlette.requests import Request

from app.metrics import MetricsAndRateLimiter

PG_URL = os.getenv("TEST_DATABASE_URL", "")


def _req(ip: str = "198.51.100.7") -> Request:
    return Request({"type": "http", "headers": [(b"x-forwarded-for", ip.encode()), (b"user-agent", b"Mozilla/5.0")], "query_string": b""})


@pytest.fixture(params=["sqlite", "postgres"])
def make(request, tmp_path):
    if request.param == "postgres" and not PG_URL:
        pytest.skip("TEST_DATABASE_URL not set")
    url = PG_URL if request.param == "postgres" else ""

    def _make() -> MetricsAndRateLimiter:
        return MetricsAndRateLimiter(str(tmp_path), hash_salt="salt", database_url=url)

    def clean() -> None:
        conn = _make()._connect()
        for table in ("funnel_daily", "subscription_usage", "rate_limits"):
            conn.execute(f"DELETE FROM {table}")
        conn.commit()
        conn.close()

    clean()
    yield _make
    clean()


def test_usage_and_counters_survive_a_new_container(make):
    old = make()
    assert old.consume_subscription_quota("sub_a", 10, 7)[1]["used"] == 7
    old.record(_req(), "page_view", "/")
    new = make()
    new.record(_req(), "page_view", "/")
    assert new.get_subscription_usage("sub_a", 10)["used"] == 7
    assert new.consume_subscription_quota("sub_a", 10, 4)[0] is False
    assert new.consume_subscription_quota("sub_a", 10, 3)[1]["remaining"] == 0
    assert new.snapshot()["totals"] == {"page_view": 2}


def test_refunds(make):
    m = make()
    m.consume_subscription_quota("sub_a", 10, 2)
    m.refund_subscription_quota("sub_a", 1)
    assert m.get_subscription_usage("sub_a", 10)["used"] == 1
    m.refund_subscription_quota("sub_a", 5)
    assert m.get_subscription_usage("sub_a", 10)["used"] == 0
    _, _, _, row = m.check_rate_limit(_req(), "photo_demo", 1)
    assert m.check_rate_limit(_req(), "photo_demo", 1)[0] is False
    m.refund_rate_limit(row)
    assert m.remaining_for(_req(), "photo_demo", 1) == 1


def test_quota_and_rate_limit_hold_under_parallel_calls(make):
    stores = [make(), make()]
    with ThreadPoolExecutor(8) as ex:
        ok = list(ex.map(lambda i: stores[i % 2].consume_subscription_quota("sub_p", 10, 1)[0], range(24)))
        rl = list(ex.map(lambda i: stores[i % 2].check_rate_limit(_req(), "csv_demo", 3)[0], range(12)))
    assert sum(ok) == 10
    assert sum(rl) == 3


def test_pages_stay_up_without_the_database():
    pytest.importorskip("psycopg")
    m = MetricsAndRateLimiter.__new__(MetricsAndRateLimiter)
    import threading
    m._lock, m._test_secret, m._hash_salt = threading.Lock(), "", b"salt"
    m.is_pg, m._database_url = True, "postgresql://x:x@127.0.0.1:1/x"
    m.record(_req(), "page_view", "/")
    assert m.remaining_for(_req(), "photo_demo", 3) == 3
    with pytest.raises(Exception):
        m.consume_subscription_quota("sub_a", 10, 1)
