"""Sliding-window rate limiting backed by SQLite (shared by all worker processes)."""
from __future__ import annotations

import math
import secrets
import sqlite3
import time
from dataclasses import dataclass
from typing import List, Optional

from .config import Limit
from .db import transaction


@dataclass
class Decision:
    allowed: bool
    retry_after: int = 0  # seconds until the next event would be allowed
    remaining: Optional[int] = None  # events left in the tightest window (None = unlimited)
    limit: Optional[int] = None
    window: Optional[int] = None


def _evaluate(conn: sqlite3.Connection, key: str, limits: List[Limit], now: float) -> Decision:
    remaining: Optional[int] = None
    tightest: Optional[Limit] = None
    for count, window in limits:
        since = now - window
        used = conn.execute("SELECT COUNT(*) FROM rate_events WHERE key=? AND ts>?", (key, since)).fetchone()[0]
        if used >= count:
            oldest = conn.execute(
                "SELECT ts FROM rate_events WHERE key=? AND ts>? ORDER BY ts LIMIT 1 OFFSET ?",
                (key, since, used - count),
            ).fetchone()
            wait = (oldest[0] + window - now) if oldest else window
            return Decision(False, retry_after=max(1, math.ceil(wait)), remaining=0, limit=count, window=window)
        left = count - used
        if remaining is None or left < remaining:
            remaining, tightest = left, (count, window)
    return Decision(True, remaining=remaining, limit=tightest[0] if tightest else None,
                    window=tightest[1] if tightest else None)


def hit(conn: sqlite3.Connection, key: str, limits: List[Limit]) -> Decision:
    """Check all windows and, if allowed, record one event atomically."""
    if not limits:
        return Decision(True)
    now = time.time()
    with transaction(conn):
        decision = _evaluate(conn, key, limits, now)
        if decision.allowed:
            conn.execute("INSERT INTO rate_events (key, ts) VALUES (?, ?)", (key, now))
            if decision.remaining is not None:
                decision.remaining -= 1
        if secrets.randbelow(200) == 0:
            horizon = max(w for _, w in limits)
            conn.execute("DELETE FROM rate_events WHERE ts < ?", (now - max(horizon, 86400) * 2,))
    return decision


def peek(conn: sqlite3.Connection, key: str, limits: List[Limit]) -> Decision:
    if not limits:
        return Decision(True)
    return _evaluate(conn, key, limits, time.time())


def reset(conn: sqlite3.Connection, key: str) -> None:
    conn.execute("DELETE FROM rate_events WHERE key=?", (key,))
