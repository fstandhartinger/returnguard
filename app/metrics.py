from __future__ import annotations

import os
import sqlite3
import threading
import time
from collections import defaultdict, deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import Request


class MetricsAndRateLimiter:
    """Zero-PII daily aggregate funnel counters + in-memory sliding-window rate limiter."""

    def __init__(self, data_dir: str) -> None:
        self._lock = threading.Lock()
        self._buckets: dict[str, deque[float]] = defaultdict(deque)
        base = Path(data_dir)
        try:
            base.mkdir(parents=True, exist_ok=True)
            db_path = base / "metrics.sqlite"
        except OSError:
            db_path = Path("/tmp/returnguard-metrics.sqlite")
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
                conn.commit()
            finally:
                conn.close()

    @staticmethod
    def is_internal_test(request: Request) -> bool:
        if request.query_params.get("test") in ("1", "true", "yes"):
            return True
        if request.headers.get("X-RG-Internal-Test") in ("1", "true", "yes"):
            return True
        if request.cookies.get("rg_internal") == "1":
            return True
        ua = (request.headers.get("user-agent") or "").lower()
        if any(tok in ua for tok in ("playwright", "headlesschrome", "returnguard-e2e", "pytest")):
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
        if self.is_internal_test(request):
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
        """Returns (allowed, remaining, retry_after_seconds)."""
        # Allow explicit rate-limit test key so automated QA can verify 429 cleanly without polluting real visitors
        test_rl_key = request.headers.get("X-RG-RateLimit-Bucket")
        if test_rl_key:
            key = f"{bucket}:test:{test_rl_key}"
        elif self.is_internal_test(request):
            return True, limit, 0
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
        if self.is_internal_test(request):
            return limit
        key = f"{bucket}:{self.client_ip(request)}"
        now = time.time()
        cutoff = now - window_seconds
        with self._lock:
            q = self._buckets[key]
            while q and q[0] < cutoff:
                q.popleft()
            return max(0, limit - len(q))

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
