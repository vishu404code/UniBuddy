from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field, model_validator


class TicketCreate(BaseModel):
    subject: str = Field(min_length=1, max_length=120)
    question: str = Field(min_length=1, max_length=5000)
    department_id: UUID | None = None
    priority: Literal["low", "medium", "high"] = "medium"
    description: str | None = Field(default=None, max_length=2000)
    # Set once per submit attempt by the page. A retried or double-clicked submit with the same id
    # returns the ticket created the first time instead of a second one.
    client_request_id: UUID | None = None

    @model_validator(mode="after")
    def not_blank(self):
        if not self.subject.strip() or not self.question.strip():
            raise ValueError("Subject and question cannot be blank")
        return self


class TicketOut(BaseModel):
    id: UUID
    ticket_number: str
    subject: str
    question: str
    description: str | None
    priority: Literal["low", "medium", "high"]
    status: Literal["submitted", "assigned", "in_progress", "resolved"]
    campus_id: UUID
    # None for a question sent without a department (the campus queue).
    department_id: UUID | None
    student_id: UUID
    assigned_faculty_id: UUID | None
    source_message_id: UUID | None
    created_at: datetime
    updated_at: datetime
    # When faculty first responded and when the ticket was resolved (None until it happens).
    first_response_at: datetime | None = None
    resolved_at: datetime | None = None
    share_answer: bool = False


class TicketEventOut(BaseModel):
    id: UUID
    event_type: Literal["submission", "status_change", "reply", "assignment"]
    note: str | None
    actor_id: UUID | None
    created_at: datetime


class TicketDetailOut(BaseModel):
    ticket: TicketOut
    events: list[TicketEventOut]
    # True when this submit repeated an earlier one and no new ticket was created.
    duplicate: bool = False


class TicketUpdateRequest(BaseModel):
    status: Literal["assigned", "in_progress", "resolved"] | None = None
    reply: str | None = Field(default=None, max_length=4000)
    take_ticket: bool = False
    # With status=resolved: let students who later ask a similar question see this answer (no names shown).
    share_answer: bool = False

    @model_validator(mode="after")
    def at_least_one_change(self):
        if self.reply is not None:
            self.reply = self.reply.strip() or None
        if self.status is None and self.reply is None and not self.take_ticket:
            raise ValueError("Provide a status, a reply, or take_ticket")
        return self


class SimilarAnswerOut(BaseModel):
    """A faculty answer that was shared for reuse. No student or ticket-owner details."""

    subject: str
    answer: str
    answered_at: datetime
    score: float
