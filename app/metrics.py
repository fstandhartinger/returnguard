from __future__ import annotations

import hmac
import sqlite3
import threading
import time
from collections import defaultdict, deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import Request


class MetricsAndRateLimiter:
    """Zero-PII daily aggregate funnel counters, subscription quota metering, and IP rate limiting."""

    def __init__(self, data_dir: str, test_secret: str = "") -> None:
        self._lock = threading.Lock()
        self._buckets: dict[str, deque[float]] = defaultdict(deque)
        self._test_secret = test_secret.strip()
        base = Path(data_dir)
        try:
            base.mkdir(parents=True, exist_ok=True)
            db_path = base / "metrics.sqlite"
        except OSError:
            db_path = Path("/tmp/damagegate-metrics.sqlite")
        self._db_path = str(db_path)
        self._init_db()

    def _init_db(self) -> None:
        with self._lock:
            conn = sqlite3.connect(self._db_path)
            try:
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
                conn.commit()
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

    def record(self, request: Request, event: str, route: str = "/") -> None:
        if self.is_internal_analytics_excluded(request):
            return
        day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        safe_event = event[:48]
        safe_route = route[:120]
        with self._lock:
            conn = sqlite3.connect(self._db_path)
            try:
                conn.execute(
                    """
                    INSERT INTO funnel_daily (day, event, route, count)
                    VALUES (?, ?, ?, 1)
                    ON CONFLICT(day, event, route) DO UPDATE SET count = count + 1
                    """,
                    (day, safe_event, safe_route),
                )
                conn.commit()
            finally:
                conn.close()

    def check_rate_limit(self, request: Request, bucket: str, limit: int, window_seconds: int = 86400) -> tuple[bool, int, int]:
        """Returns (allowed, remaining, retry_after_seconds). Only valid secret can bypass or isolate test buckets."""
        if self.has_valid_test_secret(request):
            test_rl_key = (request.headers.get("X-DG-RateLimit-Bucket") or request.headers.get("X-RG-RateLimit-Bucket") or "").strip()
            if not test_rl_key:
                return True, limit, 0
            key = f"{bucket}:test:{test_rl_key}"
        else:
            key = f"{bucket}:{self.client_ip(request)}"

        now = time.time()
        cutoff = now - window_seconds
        with self._lock:
            q = self._buckets[key]
            while q and q[0] < cutoff:
                q.popleft()
            if len(q) >= limit:
                retry_after = max(60, int(q[0] + window_seconds - now))
                return False, 0, retry_after
            q.append(now)
            remaining = max(0, limit - len(q))
            return True, remaining, 0

    def remaining_for(self, request: Request, bucket: str, limit: int, window_seconds: int = 86400) -> int:
        if self.has_valid_test_secret(request):
            return limit
        key = f"{bucket}:{self.client_ip(request)}"
        now = time.time()
        cutoff = now - window_seconds
        with self._lock:
            q = self._buckets[key]
            while q and q[0] < cutoff:
                q.popleft()
            return max(0, limit - len(q))

    # Monthly paid subscription quota enforcement (M2)
    @staticmethod
    def _current_month() -> str:
        return datetime.now(timezone.utc).strftime("%Y-%m")

    def get_subscription_usage(self, subscription_id: str, limit: int) -> dict[str, Any]:
        month = self._current_month()
        with self._lock:
            conn = sqlite3.connect(self._db_path)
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
        """Atomically checks and reserves monthly check units for a paid subscription."""
        month = self._current_month()
        units = max(0, int(units))
        with self._lock:
            conn = sqlite3.connect(self._db_path)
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
        """Releases reserved units if upstream inference fails."""
        month = self._current_month()
        units = max(0, int(units))
        if units == 0:
            return
        with self._lock:
            conn = sqlite3.connect(self._db_path)
            try:
                conn.execute(
                    """
                    UPDATE subscription_usage
                    SET checks_used = MAX(0, checks_used - ?)
                    WHERE subscription_id = ? AND month = ?
                    """,
                    (units, subscription_id, month),
                )
                conn.commit()
            finally:
                conn.close()

    def reset(self) -> None:
        with self._lock:
            conn = sqlite3.connect(self._db_path)
            try:
                conn.execute("DELETE FROM funnel_daily")
                conn.commit()
            finally:
                conn.close()

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            conn = sqlite3.connect(self._db_path)
            try:
                cur = conn.execute(
                    "SELECT day, event, route, count FROM funnel_daily ORDER BY day DESC, event ASC, route ASC LIMIT 200"
                )
                rows = [{"day": r[0], "event": r[1], "route": r[2], "count": r[3]} for r in cur.fetchall()]
                totals_cur = conn.execute("SELECT event, SUM(count) FROM funnel_daily GROUP BY event ORDER BY event ASC")
                totals = {r[0]: r[1] for r in totals_cur.fetchall()}
                return {"totals": totals, "daily": rows, "internal_tests_excluded": True}
            finally:
                conn.close()
