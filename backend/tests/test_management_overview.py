"""Management overview: aggregates computed in the database, management-only, and no personal data."""
import json
import os
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.middleware.auth import get_profile_repository
from app.services.postgres_client import PostgresClient
from app.services.providers import get_data_client
from tests.fakes import FakeDataClient

CAMPUS = str(uuid4())
DSN = os.environ.get("TEST_DATABASE_URL")


def test_route_is_management_only_and_returns_the_database_aggregate():
    from tests.test_routes import FACULTY_ID, MANAGER_ID, make_profile, _Verifier, FakeProfileRepository
    from app.middleware.auth import get_token_verifier

    sb = FakeDataClient()
    sb.rpc_responses["management_overview"] = {"students": {"total": 2}, "tickets": {"total": 0}}
    profiles = {
        MANAGER_ID: make_profile(MANAGER_ID, role="management", campus_id=CAMPUS),
        FACULTY_ID: make_profile(FACULTY_ID, role="faculty", campus_id=CAMPUS),
    }
    app.dependency_overrides[get_token_verifier] = lambda: _Verifier()
    app.dependency_overrides[get_profile_repository] = lambda: FakeProfileRepository(profiles)
    app.dependency_overrides[get_data_client] = lambda: sb
    try:
        client = TestClient(app)
        ok = client.get("/api/v1/management/overview", headers={"Authorization": f"Bearer {MANAGER_ID}"})
        denied = client.get("/api/v1/management/overview", headers={"Authorization": f"Bearer {FACULTY_ID}"})
    finally:
        app.dependency_overrides.clear()
    assert ok.status_code == 200 and ok.json()["students"]["total"] == 2
    assert denied.status_code == 403
    assert "total;dur=" in ok.headers["Server-Timing"]


@pytest.mark.skipif(not DSN, reason="TEST_DATABASE_URL is not set")
@pytest.mark.asyncio
async def test_overview_counts_real_rows_and_contains_no_names_emails_or_ticket_text():
    campus, student = uuid4(), uuid4()
    marker = f"zz{uuid4().hex[:8]}"
    with psycopg.connect(DSN) as conn:
        conn.execute("insert into campuses (id, name, code) values (%s, %s, %s)", (campus, f"C {marker}", marker))
        conn.execute("insert into account_identities (id, email) values (%s, %s)", (student, f"{marker}@example.test"))
        conn.execute("insert into profiles (id, email, full_name, role, campus_id) values (%s, %s, %s, 'student', %s)",
                     (student, f"{marker}@example.test", f"Name {marker}", campus))
        conn.execute("insert into tickets (student_id, campus_id, subject, question) values (%s, %s, %s, %s)",
                     (student, campus, f"Subject {marker}", f"Private question {marker}"))
        before = conn.execute("select count(*) from tickets").fetchone()[0]
        conn.commit()
    out = await PostgresClient(DSN, "overview-test-secret-with-more-than-32-characters").rpc_service("management_overview", {})
    text = json.dumps(out, default=str)
    assert out["tickets"]["total"] == before
    assert marker not in text  # no name, email, ticket subject or question
    assert "email" not in text and "full_name" not in text and "sample" not in text
