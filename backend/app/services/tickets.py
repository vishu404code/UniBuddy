import asyncio
from typing import Any
from uuid import UUID

from app.schemas.auth import CurrentUser
from app.schemas.tickets import TicketUpdateRequest
from app.services.documents import DocumentConflict, DocumentError, DocumentForbidden, DocumentNotFound
from app.services.errors import DataServiceError
from app.services.postgres_client import PostgresClient

STATUS_ORDER = {"submitted": 0, "assigned": 1, "in_progress": 2, "resolved": 3}
STATUS_LABELS = {
    "submitted": "Submitted",
    "assigned": "Assigned",
    "in_progress": "In Progress",
    "resolved": "Resolved",
}


async def get_ticket_detail(sb: PostgresClient, access_token: str, ticket_id: UUID) -> dict[str, Any]:
    # Both reads run as the signed-in person (row rules apply to each) and at the same time.
    rows, events = await asyncio.gather(
        sb.select_as_user(access_token, "tickets", {"select": "*", "id": f"eq.{ticket_id}"}),
        sb.select_as_user(
            access_token,
            "ticket_events",
            {"select": "id,event_type,note,actor_id,created_at", "ticket_id": f"eq.{ticket_id}", "order": "created_at.asc"},
        ),
    )
    if not rows:
        raise DocumentNotFound("Ticket not found")
    return {"ticket": rows[0], "events": sorted(events, key=_event_order)}


# Events written in one transaction share a timestamp; this keeps them in the order they happen
# (same order as the database function ticket_with_events).
_EVENT_RANK = {"submission": 0, "assignment": 1, "reply": 2}


def _event_order(event: dict[str, Any]) -> tuple:
    return (str(event.get("created_at") or ""), _EVENT_RANK.get(event.get("event_type"), 3))


_CHANGE_ERRORS = {
    "ticket_not_found": (DocumentNotFound, "Ticket not found"),
    "ticket_changed": (DocumentConflict, "Ticket was changed by someone else; reload and try again"),
    "already_assigned": (DocumentConflict, "Ticket is already assigned to another faculty member"),
    "ticket_resolved": (DocumentConflict, "Resolved tickets cannot be changed"),
    "bad_transition": (DocumentError, "A ticket's status can only move forward"),
    "response_required": (DocumentError, "Write a response before resolving this ticket"),
    "department_not_in_campus": (DocumentError, "Department does not belong to your campus"),
}


def _raise_known(exc: DataServiceError) -> None:
    detail = str(exc.detail)
    for code, (error, message) in _CHANGE_ERRORS.items():
        if code in detail:
            raise error(message) from exc
    raise exc


async def update_ticket(
    *,
    sb: PostgresClient,
    user: CurrentUser,
    access_token: str,
    ticket_id: UUID,
    body: TicketUpdateRequest,
) -> dict[str, Any]:
    """One staff action. The ticket is read as the signed-in person (row rules decide who may see it), then
    the change, its timeline events and the student's notification are applied in one database call that
    locks the row and re-checks status and assignee."""
    rows = await sb.select_as_user(
        access_token, "tickets", {"select": "id,status,assigned_faculty_id", "id": f"eq.{ticket_id}"}
    )
    if not rows:
        raise DocumentNotFound("Ticket not found")
    ticket = rows[0]
    me = str(user.id)
    assigned_to = str(ticket["assigned_faculty_id"]) if ticket["assigned_faculty_id"] else None

    if body.take_ticket:
        if user.role != "faculty":
            raise DocumentForbidden("Only faculty can take a ticket")
        if assigned_to not in (None, me):
            raise DocumentConflict("Ticket is already assigned to another faculty member")
    if ticket["status"] == "resolved":
        raise DocumentConflict("Resolved tickets cannot be changed")
    if body.status is not None or body.reply is not None:
        is_assignee = assigned_to == me or (body.take_ticket and assigned_to is None)
        if user.role == "faculty" and not is_assignee:
            raise DocumentForbidden("Take this ticket before changing its status or replying")
    if body.status is not None and STATUS_ORDER[body.status] < STATUS_ORDER[ticket["status"]]:
        raise DocumentError(f"Ticket cannot move from {STATUS_LABELS[ticket['status']]} to {STATUS_LABELS[body.status]}")

    try:
        result = await sb.rpc_service(
            "apply_ticket_change",
            {
                "p_ticket_id": str(ticket_id),
                "p_actor": me,
                "p_expected_status": ticket["status"],
                "p_take": body.take_ticket,
                "p_status": body.status,
                "p_reply": body.reply,
                "p_share_answer": body.share_answer,
            },
        )
    except DataServiceError as exc:
        _raise_known(exc)
    return result


async def create_ticket(
    *,
    sb: PostgresClient,
    user: CurrentUser,
    access_token: str,
    subject: str,
    question: str,
    department_id: UUID | None = None,
    priority: str = "medium",
    description: str | None = None,
    client_request_id: UUID | None = None,
) -> dict[str, Any]:
    """Creates the ticket, its submission event and the notifications in one database call."""
    if user.campus_id is None:
        # A ticket needs a campus to be routed. Refuse clearly instead of writing a made-up campus.
        raise DocumentError("Your account has no campus assigned yet, so this question cannot be sent. "
                            "Ask Authority to assign your campus, then try again.")
    if not subject.strip() or not question.strip():
        raise DocumentError("Subject and question cannot be blank")
    try:
        return await sb.rpc_service(
            "create_ticket_once",
            {
                "p_student_id": str(user.id),
                "p_campus_id": str(user.campus_id),
                "p_department_id": str(department_id) if department_id is not None else None,
                "p_subject": subject,
                "p_question": question,
                "p_description": description,
                "p_priority": priority,
                "p_client_request_id": str(client_request_id) if client_request_id else None,
            },
        )
    except DataServiceError as exc:
        _raise_known(exc)


async def similar_answers(*, sb: PostgresClient, user: CurrentUser, text: str) -> list[dict[str, Any]]:
    """Shared faculty answers from the caller's campus that match this text (subject and answer only)."""
    if user.campus_id is None or len(text.strip()) < 8:
        return []
    rows = await sb.rpc_service(
        "similar_shared_answers", {"p_campus_id": str(user.campus_id), "p_text": text.strip()[:500], "p_limit": 3}
    )
    return [
        {"subject": r["subject"], "answer": r["answer"], "answered_at": r["answered_at"], "score": float(r["score"])}
        for r in rows or []
    ]
