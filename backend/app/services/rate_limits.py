"""Per-person limits for student questions and tickets, enforced on the server.

Each signed-in person has their own budget, so one person (or a script using their session) cannot flood
the AI or the ticket queues, while everyone else is unaffected. Limits come from settings. Counters live in
this process: with one backend instance (the current hosting) they are exact; with several, each instance
counts separately, so the effective limit is higher but still bounded.
"""

import math
import threading
import time
from collections import deque
from uuid import UUID

from fastapi import HTTPException, status

from app.config import settings

_lock = threading.Lock()
_hits: dict[tuple[str, str, int], deque[float]] = {}


def _rules(kind: str) -> list[tuple[int, int, str]]:
    """(window seconds, allowed requests, wording) for each limit of this kind."""
    if kind == "question":
        return [(60, settings.limit_questions_per_minute, "a minute"),
                (3600, settings.limit_questions_per_hour, "an hour")]
    if kind == "ticket":
        return [(600, settings.limit_tickets_per_10_minutes, "10 minutes"),
                (86400, settings.limit_tickets_per_day, "a day")]
    if kind == "similar":
        return [(60, 30, "a minute")]
    return []


def limit_user(kind: str, user_id: UUID | str) -> None:
    """Counts one request for this person, or refuses it with 429 when a limit is reached."""
    now = time.monotonic()
    who = str(user_id)
    with _lock:
        if len(_hits) > 50000:
            _hits.clear()
        windows = []
        for window, allowed, wording in _rules(kind):
            if allowed <= 0:
                continue
            q = _hits.setdefault((kind, who, window), deque())
            while q and q[0] <= now - window:
                q.popleft()
            if len(q) >= allowed:
                retry = max(1, math.ceil(q[0] + window - now))
                noun = "questions" if kind == "question" else "tickets" if kind == "ticket" else "searches"
                raise HTTPException(
                    status.HTTP_429_TOO_MANY_REQUESTS,
                    {"code": "rate_limited",
                     "message": f"You have sent the most {noun} allowed in {wording}. "
                                f"Please try again in {_human(retry)}."},
                    headers={"Retry-After": str(retry)},
                )
            windows.append(q)
        for q in windows:
            q.append(now)


def reset() -> None:
    with _lock:
        _hits.clear()


def _human(seconds: int) -> str:
    if seconds < 60:
        return f"{seconds} seconds"
    minutes = math.ceil(seconds / 60)
    return f"{minutes} minute{'s' if minutes != 1 else ''}" if minutes < 120 else f"{math.ceil(minutes / 60)} hours"
