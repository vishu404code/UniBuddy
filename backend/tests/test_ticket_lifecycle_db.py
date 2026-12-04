"""Ticket lifecycle on the real PostgreSQL functions (migration 20261204100000). Needs TEST_DATABASE_URL."""

import os
from uuid import uuid4

import psycopg
import pytest

from app.services.errors import DataServiceError
from app.services.postgres_client import PostgresClient

DSN = os.environ.get("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not DSN, reason="TEST_DATABASE_URL is not set")
SECRET = "ticket-lifecycle-test-secret-with-more-than-32-chars"


def _owner(sql, params=()):
    with psycopg.connect(DSN) as conn:
        row = conn.execute(sql, params).fetchone() if sql.strip().lower().startswith("select") else conn.execute(sql, params)
        conn.commit()
        return row


@pytest.fixture
def world():
    campus, dept = uuid4(), uuid4()
    _owner("insert into public.campuses (id, name, code) values (%s, %s, %s)", (campus, f"T {campus}", f"t-{campus.hex[:10]}"))
    _owner("insert into public.departments (id, campus_id, name) values (%s, %s, 'CS')", (dept, campus))
    people = {}
    for role in ("student", "faculty", "faculty2", "authority"):
        uid = uuid4()
        _owner("insert into public.account_identities (id, email) values (%s, %s)", (uid, f"{uid.hex}@example.test"))
        _owner("insert into public.profiles (id, email, role, campus_id, department_id) values (%s, %s, %s, %s, %s)",
               (uid, f"{uid.hex}@example.test", role.rstrip("2"), campus, dept if role.startswith("faculty") else None))
        people[role] = str(uid)
    return {"campus": str(campus), "dept": str(dept), **people}


async def _create(pg, w, request_id=None, dept=True, subject="Lab record date"):
    return await pg.rpc_service("create_ticket_once", {
        "p_student_id": w["student"], "p_campus_id": w["campus"], "p_department_id": w["dept"] if dept else None,
        "p_subject": subject, "p_question": "When is the last date to submit the lab record?",
        "p_description": None, "p_priority": "medium", "p_client_request_id": request_id})


async def _change(pg, ticket, actor, **kw):
    args = {"p_ticket_id": ticket["id"], "p_actor": actor, "p_expected_status": ticket["status"], "p_take": False,
            "p_status": None, "p_reply": None, "p_share_answer": False}
    args.update({f"p_{k}": v for k, v in kw.items()})
    return await pg.rpc_service("apply_ticket_change", args)


@pytest.mark.asyncio
async def test_a_new_ticket_is_submitted_with_its_event_and_notifies_department_faculty(world):
    pg = PostgresClient(DSN, SECRET)
    out = await _create(pg, world)
    assert out["ticket"]["status"] == "submitted"
    assert out["ticket"]["first_response_at"] is None and out["ticket"]["resolved_at"] is None
    assert [e["event_type"] for e in out["events"]] == ["submission"]
    notified = _owner("select array_agg(user_id::text order by user_id) from notifications where ticket_id = %s", (out["ticket"]["id"],))[0]
    assert sorted(notified) == sorted([world["student"], world["faculty"], world["faculty2"]])


@pytest.mark.asyncio
async def test_the_same_request_id_never_creates_a_second_ticket(world):
    pg = PostgresClient(DSN, SECRET)
    rid = str(uuid4())
    first = await _create(pg, world, request_id=rid)
    again = await _create(pg, world, request_id=rid)
    assert again["duplicate"] is True and again["ticket"]["id"] == first["ticket"]["id"]
    assert _owner("select count(*) from tickets where student_id = %s", (world["student"],))[0] == 1


@pytest.mark.asyncio
async def test_a_ticket_cannot_be_resolved_without_a_response(world):
    pg = PostgresClient(DSN, SECRET)
    t = (await _create(pg, world))["ticket"]
    t = (await _change(pg, t, world["faculty"], take=True))["ticket"]
    assert t["status"] == "assigned"
    with pytest.raises(DataServiceError) as err:
        await _change(pg, t, world["faculty"], status="resolved")
    assert "response_required" in str(err.value.detail)
    assert _owner("select status from tickets where id = %s", (t["id"],))[0] == "assigned"


@pytest.mark.asyncio
async def test_reply_and_resolve_together_keep_the_reply_and_record_times(world):
    pg = PostgresClient(DSN, SECRET)
    t = (await _create(pg, world))["ticket"]
    t = (await _change(pg, t, world["faculty"], take=True))["ticket"]
    out = await _change(pg, t, world["faculty"], reply="The last date is 12 December.", status="resolved", share_answer=True)
    assert out["ticket"]["status"] == "resolved"
    assert out["ticket"]["first_response_at"] and out["ticket"]["resolved_at"] and out["ticket"]["share_answer"]
    assert [e["note"] for e in out["events"] if e["event_type"] == "reply"] == ["The last date is 12 December."]


@pytest.mark.asyncio
async def test_a_reply_moves_the_ticket_to_in_progress_not_resolved(world):
    pg = PostgresClient(DSN, SECRET)
    t = (await _create(pg, world))["ticket"]
    t = (await _change(pg, t, world["faculty"], take=True))["ticket"]
    out = await _change(pg, t, world["faculty"], reply="Checking with the lab in-charge.")
    assert out["ticket"]["status"] == "in_progress" and out["ticket"]["resolved_at"] is None


@pytest.mark.asyncio
async def test_a_second_faculty_cannot_take_an_assigned_ticket(world):
    pg = PostgresClient(DSN, SECRET)
    t = (await _create(pg, world))["ticket"]
    _owner("update tickets set status = 'in_progress' where id = %s", (t["id"],))
    t["status"] = "in_progress"
    await _change(pg, t, world["faculty"], take=True)
    with pytest.raises(DataServiceError) as err:
        await _change(pg, t, world["faculty2"], take=True)
    assert "already_assigned" in str(err.value.detail)
    assert _owner("select assigned_faculty_id::text from tickets where id = %s", (t["id"],))[0] == world["faculty"]


@pytest.mark.asyncio
async def test_a_stale_reply_after_resolution_is_refused(world):
    pg = PostgresClient(DSN, SECRET)
    t = (await _create(pg, world))["ticket"]
    t = (await _change(pg, t, world["faculty"], take=True))["ticket"]
    stale = dict(t)
    await _change(pg, t, world["faculty"], reply="Done.", status="resolved")
    with pytest.raises(DataServiceError) as err:
        await _change(pg, stale, world["faculty"], reply="Late reply")
    assert "ticket_changed" in str(err.value.detail)


@pytest.mark.asyncio
async def test_shared_answers_show_only_subject_and_answer_for_the_same_campus(world):
    pg = PostgresClient(DSN, SECRET)
    t = (await _create(pg, world, subject="DBMS lab record submission deadline"))["ticket"]
    t = (await _change(pg, t, world["faculty"], take=True))["ticket"]
    await _change(pg, t, world["faculty"], reply="Submit it by 12 December in room 204.", status="resolved", share_answer=True)
    rows = await pg.rpc_service("similar_shared_answers", {"p_campus_id": world["campus"], "p_text": "lab record submission deadline DBMS", "p_limit": 3})
    assert rows and rows[0]["answer"] == "Submit it by 12 December in room 204."
    assert set(rows[0]) == {"ticket_id", "subject", "answer", "answered_at", "score"}
    other = await pg.rpc_service("similar_shared_answers", {"p_campus_id": str(uuid4()), "p_text": "lab record submission deadline DBMS", "p_limit": 3})
    assert other == []


@pytest.mark.asyncio
async def test_a_ticket_without_department_notifies_authority_not_faculty(world):
    pg = PostgresClient(DSN, SECRET)
    out = await _create(pg, world, dept=False)
    notified = _owner("select array_agg(user_id::text) from notifications where ticket_id = %s", (out["ticket"]["id"],))[0]
    assert sorted(notified) == sorted([world["student"], world["authority"]])
