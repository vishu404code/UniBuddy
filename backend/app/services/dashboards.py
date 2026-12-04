import asyncio
from datetime import datetime, timezone
from typing import Any

from app.services.postgres_client import PostgresClient
from app.services.errors import DataServiceError
from app.config import settings
from app.services import request_stats

TICKET_STATUSES = ["submitted", "assigned", "in_progress", "resolved"]


async def student_dashboard(sb: PostgresClient, access_token: str) -> dict[str, Any]:
    # Independent counts, run together instead of one after another.
    total_tickets, total_questions, *counts = await asyncio.gather(
        sb.count_as_user(access_token, "tickets", {}),
        sb.count_as_user(access_token, "messages", {"role": "eq.user"}),
        *(sb.count_as_user(access_token, "tickets", {"status": f"eq.{status}"}) for status in TICKET_STATUSES),
    )
    by_status = dict(zip(TICKET_STATUSES, counts))
    return {
        "total_questions": total_questions,
        "total_tickets": total_tickets,
        "tickets_by_status": by_status,
        "generated_at": datetime.now(timezone.utc),
    }


async def staff_dashboard(sb: PostgresClient, access_token: str) -> dict[str, Any]:
    stats = await sb.rpc_as_user(access_token, "staff_dashboard_stats", {})
    return {**stats, "generated_at": datetime.now(timezone.utc)}


async def management_stats(sb: PostgresClient) -> dict[str, Any]:
    """Aggregates computed in the database. Contains no ticket or student contents."""
    return await sb.rpc_service("management_ticket_stats", {})


async def management_analytics(sb: PostgresClient) -> dict[str, Any]:
    """Aggregates only: question and ticket counts by day, recorded Gemini usage, and ticket totals."""
    # Independent reads: run together, so the wait is one round trip instead of two.
    activity, tickets = await asyncio.gather(
        sb.rpc_service("management_activity_stats", {}),
        sb.rpc_service("management_ticket_stats", {}),
    )
    return {**activity, "ticket_totals": tickets}


CLUB_NAMES = ("Coding Club", "Robotics Club", "Cultural Society", "Literary Club", "Sports Council")


def _iso(value: Any) -> str:
    return value.isoformat() if hasattr(value, "isoformat") else str(value or "")


def _count_by(rows: list[dict[str, Any]], key: str, default: str) -> dict[str, int]:
    counts: dict[str, int] = {}
    for row in rows:
        label = str(row.get(key) or default)
        counts[label] = counts.get(label, 0) + 1
    return counts


async def management_platform_overview(sb: PostgresClient) -> dict[str, Any]:
    """University-wide statistics for the Management portal (role checked by the route).

    Computed in the database in one call (migration 20261204110000). Aggregates only: no student or
    faculty names or emails, no ticket text, no chat text. Ticket response and resolution times use the
    recorded timestamps (first faculty response, resolution), not estimates.
    """
    return await sb.rpc_service("management_overview", {})


async def management_operations(sb: PostgresClient, days: int) -> dict[str, Any]:
    """How well UniBuddy is working: question outcomes, Gemini calls and tokens, request errors per portal, and
    trends. Counts and durations only. Before migration 20261205100000 it says the figures are not recorded yet."""
    try:
        metrics = await sb.rpc_service("management_operations_metrics", {"p_days": days})
    except DataServiceError as exc:
        if exc.status_code != 501:
            raise
        metrics = None
    return {
        "recorded": metrics is not None,
        "metrics": metrics or {},
        "backend": {
            "started_at": request_stats.STARTED_AT.isoformat(),
            "uptime_seconds": request_stats.uptime_seconds(),
            "gemini_configured": bool(settings.gemini_api_key),
        },
    }
