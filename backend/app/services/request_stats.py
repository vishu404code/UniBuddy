"""Hourly request counts for Management: per portal (the caller's role) and route group.

Each API request adds to an in-memory counter: one request, whether it ended in a 4xx or 5xx, and its duration.
Every FLUSH_SECONDS the counters are written in one database call (record_api_request_stats) and cleared. Nothing
identifies a person: no user id, no path parameters, no query text. A failed flush keeps the counts for the next
try, up to MAX_KEYS keys, so a database outage cannot grow memory without bound.
"""

import asyncio
import json
import logging
import time
from datetime import datetime, timezone

logger = logging.getLogger("unibuddy.request_stats")

FLUSH_SECONDS = 60
MAX_KEYS = 2000
PORTALS = frozenset({"student", "faculty", "authority", "management"})
STARTED_AT = datetime.now(timezone.utc)
_started_monotonic = time.monotonic()

_counts: dict[tuple[str, str, str], list[int]] = {}  # key -> [requests, 4xx, 5xx, total_ms, max_ms]


def route_group(path_template: str, api_prefix: str) -> str:
    """'/api/v1/tickets/{ticket_id}' -> 'tickets'; '/api/v1/chat/ask' -> 'chat/ask'. Parameters are never kept."""
    path = path_template[len(api_prefix):] if path_template.startswith(api_prefix) else path_template
    parts = [p for p in path.split("/") if p and not p.startswith("{")][:2]
    return ("/".join(parts) or "root")[:40]


def add(*, group: str, portal: str | None, status: int, ms: float) -> None:
    hour = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0).isoformat()
    key = (hour, portal if portal in PORTALS else "anonymous", group)
    row = _counts.get(key)
    if row is None:
        if len(_counts) >= MAX_KEYS:
            return
        row = _counts[key] = [0, 0, 0, 0, 0]
    row[0] += 1
    row[1] += 1 if 400 <= status < 500 else 0
    row[2] += 1 if status >= 500 else 0
    row[3] += int(ms)
    row[4] = max(row[4], int(ms))


async def flush(sb) -> None:
    if not _counts:
        return
    snapshot = dict(_counts)
    _counts.clear()
    rows = [{"hour": h, "portal": p, "route_group": g, "requests": c[0], "errors_4xx": c[1], "errors_5xx": c[2],
             "total_ms": c[3], "max_ms": c[4]} for (h, p, g), c in snapshot.items()]
    try:
        await sb.rpc_service("record_api_request_stats", {"p_rows": json.dumps(rows)})
    except Exception:  # noqa: BLE001 - statistics must never affect requests
        logger.warning("request statistics could not be written; keeping them for the next try")
        for key, c in snapshot.items():
            if key in _counts:
                cur = _counts[key]
                _counts[key] = [cur[0] + c[0], cur[1] + c[1], cur[2] + c[2], cur[3] + c[3], max(cur[4], c[4])]
            elif len(_counts) < MAX_KEYS:
                _counts[key] = c


async def flush_forever(sb) -> None:
    try:
        while True:
            await asyncio.sleep(FLUSH_SECONDS)
            await flush(sb)
    except asyncio.CancelledError:
        await flush(sb)  # keep the last minute's counts on shutdown
        raise


def uptime_seconds() -> int:
    return int(time.monotonic() - _started_monotonic)
