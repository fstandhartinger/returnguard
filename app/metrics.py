from __future__ import annotations

import hashlib
import hmac
import logging
import sqlite3
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import Request

try:
    import psycopg
except ImportError:  # local SQLite runs do not need the driver
    psycopg = None

log = logging.getLogger("damagegate.store")
# Page views and the "checks left" hint must not take the site down with the database. Limits and quotas still fail closed.
_DB_ERRORS = (psycopg.Error,) if psycopg else ()


class _PgConnection:
    """Gives a psycopg connection the few sqlite3 calls used below; qmark placeholders become %s."""

    def __init__(self, url: str) -> None:
        # prepare_threshold=None: PgBouncer runs in transaction pooling mode
        self._c = psycopg.connect(url, connect_timeout=3, prepare_threshold=None)

    def execute(self, sql: str, params: tuple = ()):
        if sql == "BEGIN IMMEDIATE":  # one writer at a time, across workers and containers
            return self._c.execute("SELECT pg_advisory_xact_lock(7204951)")
        return self._c.execute(sql.replace("?", "%s"), params or None)

    def commit(self) -> None:
        self._c.commit()

    def rollback(self) -> None:
        self._c.rollback()

    def close(self) -> None:
        self._c.close()


class MetricsAndRateLimiter:
    """Zero-PII daily funnel counters, subscription quota metering and rate limits: Postgres in production, SQLite locally."""

    def __init__(self, data_dir: str, test_secret: str = "", hash_salt: str = "damagegate-rl", database_url: str = "") -> None:
        self._lock = threading.Lock()
        self._test_secret = test_secret.strip()
        self._hash_salt = (hash_salt or "damagegate-rl").encode("utf-8")
        self._database_url = database_url.strip()
        self.is_pg = bool(self._database_url)
        if self.is_pg:
            if psycopg is None:
                raise RuntimeError("DATABASE_URL is set but psycopg is not installed.")
            self._init_db()
            return
        base = Path(data_dir)
        try:
            base.mkdir(parents=True, exist_ok=True)
            db_path = base / "metrics.sqlite"
        except OSError:
            db_path = Path("/tmp/damagegate-metrics.sqlite")
        self._db_path = str(db_path)
        self._init_db()

    def _connect(self) -> Any:
        if self.is_pg:
            return _PgConnection(self._database_url)
        conn = sqlite3.connect(self._db_path, timeout=15.0)
        conn.execute("PRAGMA busy_timeout=15000")
        return conn

    def _init_db(self) -> None:
        with self._lock:
            for attempt in range(5):
                conn = self._connect()
                try:
                    if self.is_pg:
                        conn.execute("BEGIN IMMEDIATE")
                    else:
                        conn.execute("PRAGMA journal_mode=WAL")
                    conn.execute(
                        """
                        CREATE TABLE IF NOT EXISTS funnel_daily (
                            day TEXT NOT NULL,
                            event TEXT NOT NULL,
                            route TEXT NOT NULL,
                            count INTEGER NOT NULL DEFAULT 0,
                            PRIMARY KEY (day, event, route)
                        )
                        """
                    )
                    conn.execute(
                        """
                        CREATE TABLE IF NOT EXISTS subscription_usage (
                            subscription_id TEXT NOT NULL,
                            month TEXT NOT NULL,
                            checks_used INTEGER NOT NULL DEFAULT 0,
                            PRIMARY KEY (subscription_id, month)
                        )
                        """
                    )
                    row_id = "BIGSERIAL PRIMARY KEY" if self.is_pg else "INTEGER PRIMARY KEY AUTOINCREMENT"
                    conn.execute(
                        f"""
                        CREATE TABLE IF NOT EXISTS rate_limits (
                            id {row_id},
                            bucket_key TEXT NOT NULL,
                            ts DOUBLE PRECISION NOT NULL
                        )
                        """
                    )
                    conn.execute("CREATE INDEX IF NOT EXISTS idx_rl_key_ts ON rate_limits (bucket_key, ts)")
                    conn.execute("DELETE FROM rate_limits WHERE ts < ?", (time.time() - 86400,))
                    conn.commit()
                    break
                except sqlite3.OperationalError:
                    if attempt == 4:
                        raise
                    time.sleep(0.15 * (attempt + 1))
                finally:
                    conn.close()

    def has_valid_test_secret(self, request: Request) -> bool:
        if not self._test_secret:
            return False
        provided = (request.headers.get("X-DG-Test-Secret") or request.headers.get("X-RG-Test-Secret") or "").strip()
        if not provided:
            return False
        return hmac.compare_digest(provided, self._test_secret)

    def is_internal_analytics_excluded(self, request: Request) -> bool:
        """Excludes internal QA from analytics ONLY — never bypasses rate limits without secret."""
        if self.has_valid_test_secret(request):
            return True
        ua = (request.headers.get("user-agent") or "").lower()
        if any(tok in ua for tok in ("playwright", "headlesschrome", "pytest", "curl/", "damagegate-e2e")):
            return True
        return False

    @staticmethod
    def client_ip(request: Request) -> str:
        xff = request.headers.get("x-forwarded-for")
        if xff:
            return xff.split(",")[0].strip()
        xri = request.headers.get("x-real-ip")
        if xri:
            return xri.strip()
        return request.client.host if request.client else "unknown"

    def _hashed_bucket_key(self, bucket: str, raw_id: str) -> str:
        # Store only salted HMAC hash on disk — zero raw IPs written to the store (R2-1)
        digest = hmac.new(self._hash_salt, f"{bucket}:{raw_id}".encode("utf-8"), hashlib.sha256).hexdigest()[:32]
        return f"{bucket}:{digest}"

    def record(self, request: Request, event: str, route: str = "/") -> None:
        if self.is_internal_analytics_excluded(request):
            return
        try:
            self._record(event, route)
        except _DB_ERRORS as exc:
            log.warning("counter not written: %s", type(exc).__name__)

    def _record(self, event: str, route: str) -> None:
        day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        safe_event = event[:48]
        safe_route = route[:120]
        with self._lock:
            conn = self._connect()
            try:
                conn.execute(
                    """
                    INSERT INTO funnel_daily (day, event, route, count)
                    VALUES (?, ?, ?, 1)
                    ON CONFLICT(day, event, route) DO UPDATE SET count = funnel_daily.count + 1
                    """,
                    (day, safe_event, safe_route),
                )
                conn.commit()
            finally:
                conn.close()

    def check_rate_limit(self, request: Request, bucket: str, limit: int, window_seconds: int = 86400) -> tuple[bool, int, int, int | None]:
        """Atomic rate limit across workers. Returns (allowed, remaining, retry_after_seconds, row_id_for_refund)."""
        if self.has_valid_test_secret(request):
            test_rl_key = (request.headers.get("X-DG-RateLimit-Bucket") or request.headers.get("X-RG-RateLimit-Bucket") or "").strip()
            if not test_rl_key:
                return True, limit, 0, None
            key = self._hashed_bucket_key(bucket, f"test:{test_rl_key}")
        else:
            key = self._hashed_bucket_key(bucket, self.client_ip(request))

        now = time.time()
        cutoff = now - window_seconds
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute("DELETE FROM rate_limits WHERE ts < ?", (cutoff,))
                rows = conn.execute(
                    "SELECT ts FROM rate_limits WHERE bucket_key = ? ORDER BY ts ASC",
                    (key,),
                ).fetchall()
                if len(rows) >= limit:
                    oldest = float(rows[0][0])
                    retry_after = max(60, int(oldest + window_seconds - now))
                    conn.commit()
                    return False, 0, retry_after, None
                cur = conn.execute("INSERT INTO rate_limits (bucket_key, ts) VALUES (?, ?) RETURNING id", (key, now))
                row_id = int(cur.fetchone()[0])
                remaining = max(0, limit - (len(rows) + 1))
                conn.commit()
                return True, remaining, 0, row_id
            finally:
                conn.close()

    def refund_rate_limit(self, row_id: int | None) -> None:
        """Releases a free-tier check slot if input validation or upstream inference fails (Minor 6)."""
        if row_id is None:
            return
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("DELETE FROM rate_limits WHERE id = ?", (row_id,))
                conn.commit()
            finally:
                conn.close()

    def remaining_for(self, request: Request, bucket: str, limit: int, window_seconds: int = 86400) -> int:
        if self.has_valid_test_secret(request):
            return limit
        key = self._hashed_bucket_key(bucket, self.client_ip(request))
        try:
            return self._remaining(key, limit, time.time() - window_seconds)
        except _DB_ERRORS as exc:
            log.warning("remaining checks not readable: %s", type(exc).__name__)
            return limit

    def _remaining(self, key: str, limit: int, cutoff: float) -> int:
        with self._lock:
            conn = self._connect()
            try:
                row = conn.execute(
                    "SELECT COUNT(*) FROM rate_limits WHERE bucket_key = ? AND ts >= ?",
                    (key, cutoff),
                ).fetchone()
                used = int(row[0]) if row else 0
                return max(0, limit - used)
            finally:
                conn.close()

    @staticmethod
    def _current_month() -> str:
        return datetime.now(timezone.utc).strftime("%Y-%m")

    def get_subscription_usage(self, subscription_id: str, limit: int) -> dict[str, Any]:
        month = self._current_month()
        with self._lock:
            conn = self._connect()
            try:
                row = conn.execute(
                    "SELECT checks_used FROM subscription_usage WHERE subscription_id = ? AND month = ?",
                    (subscription_id, month),
                ).fetchone()
                used = int(row[0]) if row else 0
            finally:
                conn.close()
        return {
            "month": month,
            "used": used,
            "limit": limit,
            "remaining": max(0, limit - used),
        }

    def consume_subscription_quota(self, subscription_id: str, limit: int, units: int) -> tuple[bool, dict[str, Any]]:
        month = self._current_month()
        units = max(0, int(units))
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                row = conn.execute(
                    "SELECT checks_used FROM subscription_usage WHERE subscription_id = ? AND month = ?",
                    (subscription_id, month),
                ).fetchone()
                used = int(row[0]) if row else 0
                if used + units > limit:
                    conn.rollback()
                    return False, {
                        "month": month,
                        "used": used,
                        "limit": limit,
                        "remaining": max(0, limit - used),
                        "requested": units,
                    }
                new_used = used + units
                conn.execute(
                    """
                    INSERT INTO subscription_usage (subscription_id, month, checks_used)
                    VALUES (?, ?, ?)
                    ON CONFLICT(subscription_id, month) DO UPDATE SET checks_used = ?
                    """,
                    (subscription_id, month, new_used, new_used),
                )
                conn.commit()
                return True, {
                    "month": month,
                    "used": new_used,
                    "limit": limit,
                    "remaining": max(0, limit - new_used),
                }
            finally:
                conn.close()

    def refund_subscription_quota(self, subscription_id: str, units: int) -> None:
        month = self._current_month()
        units = max(0, int(units))
        if units == 0:
            return
        with self._lock:
            conn = self._connect()
            try:
                conn.execute(
                    """
                    UPDATE subscription_usage
                    SET checks_used = CASE WHEN checks_used > ? THEN checks_used - ? ELSE 0 END
                    WHERE subscription_id = ? AND month = ?
                    """,
                    (units, units, subscription_id, month),
                )
                conn.commit()
            finally:
                conn.close()

    def reset(self) -> None:
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("DELETE FROM funnel_daily")
                conn.commit()
            finally:
                conn.close()

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            conn = self._connect()
            try:
                cur = conn.execute(
                    "SELECT day, event, route, count FROM funnel_daily ORDER BY day DESC, event ASC, route ASC LIMIT 200"
                )
                rows = [{"day": r[0], "event": r[1], "route": r[2], "count": r[3]} for r in cur.fetchall()]
                totals_cur = conn.execute("SELECT event, SUM(count) FROM funnel_daily GROUP BY event ORDER BY event ASC")
                totals = {r[0]: int(r[1]) for r in totals_cur.fetchall()}
                return {"totals": totals, "daily": rows, "internal_tests_excluded": True}
            finally:
                conn.close()
