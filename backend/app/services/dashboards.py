from datetime import datetime, timezone
from typing import Any

from app.services.postgres_client import PostgresClient

TICKET_STATUSES = ["submitted", "assigned", "in_progress", "resolved"]


async def student_dashboard(sb: PostgresClient, access_token: str) -> dict[str, Any]:
    total_tickets = await sb.count_as_user(access_token, "tickets", {})
    by_status = {}
    for status in TICKET_STATUSES:
        by_status[status] = await sb.count_as_user(access_token, "tickets", {"status": f"eq.{status}"})
    total_questions = await sb.count_as_user(access_token, "messages", {"role": "eq.user"})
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
    activity = await sb.rpc_service("management_activity_stats", {})
    tickets = await sb.rpc_service("management_ticket_stats", {})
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
