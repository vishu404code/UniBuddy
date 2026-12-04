"""Security and integration fixes from the Dec 2026 audit: request limits, response headers, CORS,
locked-down diagnostics, pre-authorized accounts from settings, the Google certificate cache, and
the document restore / scope / file routes the web page already calls."""

from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.auth import google_identity
from app.config import settings
from app.main import app
from app.middleware.auth import get_profile_repository, get_token_verifier
from app.middleware.rate_limit import SlidingWindowLimiter
from app.services.google_sign_in import load_preauthorized_accounts
from app.services.providers import get_data_client
from tests.conftest import FakeProfileRepository, make_profile
from tests.fakes import FakeDataClient

API = settings.api_v1_prefix
CAMPUS = str(uuid4())
OTHER_CAMPUS = str(uuid4())
STUDENT = str(uuid4())
FACULTY = str(uuid4())
AUTHORITY = str(uuid4())
MANAGER = str(uuid4())


class _Verifier:
    def verify(self, token):
        import uuid

        return uuid.UUID(token)


def _auth(user_id):
    return {"Authorization": f"Bearer {user_id}"}


@pytest.fixture
def harness():
    profiles = {
        STUDENT: make_profile(STUDENT, role="student", campus_id=CAMPUS),
        FACULTY: make_profile(FACULTY, role="faculty", campus_id=CAMPUS),
        AUTHORITY: make_profile(AUTHORITY, role="authority", campus_id=CAMPUS),
        MANAGER: make_profile(MANAGER, role="management", campus_id=CAMPUS),
    }

    # Stand-in for the database row rules: students read only published student documents.
    def visible(token, table, row):
        if table != "documents" or token != STUDENT:
            return True
        return row.get("publication_status") == "published" and row.get("visibility") == "public_students"

    sb = FakeDataClient(visible=visible)
    app.dependency_overrides[get_token_verifier] = lambda: _Verifier()
    app.dependency_overrides[get_profile_repository] = lambda: FakeProfileRepository(profiles)
    app.dependency_overrides[get_data_client] = lambda: sb
    try:
        yield TestClient(app), sb
    finally:
        app.dependency_overrides.clear()


def _document(sb, **overrides):
    doc = {
        "id": str(uuid4()), "title": "Exam rules", "original_filename": "exam rules (v2).pdf",
        "mime_type": "application/pdf", "file_size_bytes": 10, "storage_path": f"{CAMPUS}/x.pdf",
        "uploaded_by": FACULTY, "campus_id": CAMPUS, "department_id": None, "scope": "campus",
        "visibility": "public_students", "processing_status": "ready", "publication_status": "published",
        "page_count": 1, "created_at": "2026-11-01T00:00:00Z", "updated_at": "2026-11-01T00:00:00Z",
        "item_type": "file", "category": "General", "tags": [],
    }
    doc.update(overrides)
    sb.tables["documents"].append(doc)
    return doc


# --- request limits ------------------------------------------------------------------------------

def test_sliding_window_limiter_refuses_past_the_limit_and_recovers_after_a_minute():
    now = [1000.0]
    limiter = SlidingWindowLimiter(clock=lambda: now[0])
    assert all(limiter.allow("k", 3)[0] for _ in range(3))
    allowed, retry_after = limiter.allow("k", 3)
    assert not allowed and 1 <= retry_after <= 61
    assert limiter.allow("other", 3)[0]  # keys are independent
    now[0] += 61
    assert limiter.allow("k", 3)[0]


def _limited_app(auth_limit=2, chat_limit=2):
    from fastapi import FastAPI

    from app.middleware.rate_limit import RateLimitMiddleware

    small = FastAPI()
    small.add_middleware(RateLimitMiddleware, api_prefix=API, auth_limit=auth_limit, chat_limit=chat_limit,
                         trust_forwarded_for=True)

    @small.post(f"{API}/auth/google")
    def sign_in():
        return {"ok": True}

    @small.post(f"{API}/chat/ask")
    def ask():
        return {"ok": True}

    @small.get(f"{API}/auth/me")
    def me():
        return {"ok": True}

    return TestClient(small)


def test_sign_in_returns_429_after_the_per_client_limit_with_retry_after():
    client = _limited_app()
    headers = {"X-Forwarded-For": "10.0.0.1, 203.0.113.9"}
    codes = [client.post(f"{API}/auth/google", headers=headers).status_code for _ in range(3)]
    assert codes == [200, 200, 429]
    blocked = client.post(f"{API}/auth/google", headers=headers)
    assert int(blocked.headers["Retry-After"]) >= 1
    assert blocked.json()["detail"]["code"] == "rate_limited"
    # Another client address, and read-only calls, are not affected.
    assert client.post(f"{API}/auth/google", headers={"X-Forwarded-For": "198.51.100.4"}).status_code == 200
    assert client.get(f"{API}/auth/me", headers=headers).status_code == 200


def test_chat_limit_is_per_signed_in_person_not_per_shared_campus_address():
    client = _limited_app()
    campus = {"X-Forwarded-For": "203.0.113.50"}
    a = {**campus, "Authorization": "Bearer person-a"}
    b = {**campus, "Authorization": "Bearer person-b"}
    assert [client.post(f"{API}/chat/ask", headers=a).status_code for _ in range(3)] == [200, 200, 429]
    assert client.post(f"{API}/chat/ask", headers=b).status_code == 200


def test_the_app_installs_the_request_limits():
    from app.middleware.rate_limit import RateLimitMiddleware, SecurityHeadersMiddleware

    installed = {m.cls for m in app.user_middleware}
    assert RateLimitMiddleware in installed and SecurityHeadersMiddleware in installed


# --- headers and CORS ----------------------------------------------------------------------------

def test_api_responses_carry_security_headers(harness):
    client, _ = harness
    res = client.get(f"{API}/health")
    assert res.headers["X-Content-Type-Options"] == "nosniff"
    assert res.headers["X-Frame-Options"] == "DENY"
    assert res.headers["Cache-Control"] == "no-store"


def test_cors_does_not_allow_credentials_or_unknown_origins(harness):
    client, _ = harness
    allowed = client.options(f"{API}/auth/me", headers={
        "Origin": "http://localhost:3000", "Access-Control-Request-Method": "GET",
        "Access-Control-Request-Headers": "authorization"})
    assert allowed.headers.get("access-control-allow-origin") == "http://localhost:3000"
    assert "access-control-allow-credentials" not in allowed.headers
    evil = client.options(f"{API}/auth/me", headers={
        "Origin": "https://evil.example", "Access-Control-Request-Method": "GET"})
    assert "access-control-allow-origin" not in evil.headers


# --- diagnostics -----------------------------------------------------------------------------------

def test_service_diagnostics_need_management_or_super_admin(harness, monkeypatch):
    client, _ = harness
    assert client.get(f"{API}/health/services").status_code == 401
    assert client.get(f"{API}/health/services", headers=_auth(STUDENT)).status_code == 403
    assert client.post(f"{API}/health/diagnose-gemini").status_code == 401
    assert client.post(f"{API}/health/diagnose-gemini", headers=_auth(FACULTY)).status_code == 403
    assert client.get(f"{API}/health/services", headers=_auth(MANAGER)).status_code == 200
    assert client.get(f"{API}/health").status_code == 200  # uptime ping stays public

    class _DiagAI:
        def __init__(self, payload):
            self.payload = payload

        async def test_connection(self):
            return self.payload

    from app import main as app_main
    monkeypatch.setattr(settings, "gemini_api_key", "fake-diag-key")
    monkeypatch.setattr(app_main, "get_ai_client", lambda: _DiagAI({"status": "connected", "embedding_dimensions": 1536}))
    ok_res = client.post(f"{API}/health/diagnose-gemini", headers=_auth(MANAGER))
    assert ok_res.status_code == 200 and ok_res.json()["status"] == "connected"

    monkeypatch.setattr(app_main, "get_ai_client", lambda: _DiagAI({"status": "error", "error": "Gemini embedding returned HTTP 400"}))
    err_res = client.post(f"{API}/health/diagnose-gemini", headers=_auth(MANAGER))
    assert err_res.status_code == 502 and err_res.json()["status"] == "error"


# --- pre-authorized accounts -----------------------------------------------------------------------

def test_preauthorized_accounts_are_read_from_settings_and_bad_entries_grant_nothing():
    raw = (
        '{"Teacher@Example.edu": ["faculty", "Main Campus"], "dean@example.edu": ["management", null],'
        ' "root@example.edu": ["super_admin", null], "nocampus@example.edu": ["faculty"],'
        ' "student@example.edu": ["student", null]}'
    )
    accounts = load_preauthorized_accounts(raw)
    assert accounts == {
        "teacher@example.edu": ("faculty", "Main Campus"),
        "dean@example.edu": ("management", None),
    }
    assert load_preauthorized_accounts("") == {}
    assert load_preauthorized_accounts("not json") == {}
    assert load_preauthorized_accounts('["a@b.c"]') == {}


def test_no_email_address_is_pre_authorized_in_the_source_code():
    import pathlib

    source = (pathlib.Path(__file__).resolve().parent.parent / "app" / "services" / "google_sign_in.py").read_text()
    assert "@gmail.com" not in source and ".edu.in" not in source


# --- Google certificate cache ----------------------------------------------------------------------

class _FakeResponse:
    def __init__(self, status=200, cache_control="public, max-age=100"):
        self.status = status
        self.headers = {"cache-control": cache_control}
        self.data = b"{}"


def test_google_certificates_are_downloaded_once_and_reused_until_max_age(monkeypatch):
    calls = []

    def fake_network(self, url, method="GET", body=None, headers=None, timeout=None, **kwargs):
        calls.append(url)
        return _FakeResponse()

    monkeypatch.setattr(google_identity.google_requests.Request, "__call__", fake_network)
    now = [500.0]
    monkeypatch.setattr(google_identity.time, "monotonic", lambda: now[0])
    transport = google_identity._CertCachingRequest()
    transport("https://certs.example/keys")
    transport("https://certs.example/keys")
    assert len(calls) == 1
    now[0] += 101
    transport("https://certs.example/keys")
    assert len(calls) == 2


def test_failed_certificate_downloads_and_posts_are_never_cached(monkeypatch):
    calls = []

    def fake_network(self, url, method="GET", body=None, headers=None, timeout=None, **kwargs):
        calls.append((url, method))
        return _FakeResponse(status=500)

    monkeypatch.setattr(google_identity.google_requests.Request, "__call__", fake_network)
    transport = google_identity._CertCachingRequest()
    transport("https://certs.example/keys")
    transport("https://certs.example/keys")
    transport("https://certs.example/keys", method="POST", body=b"x")
    assert len(calls) == 3


# --- document routes the page calls ----------------------------------------------------------------

def test_signed_in_reader_can_open_the_pdf_and_others_get_404(harness):
    client, sb = harness
    doc = _document(sb)
    sb.storage[f"{settings.r2_bucket}/{doc['storage_path']}"] = b"%PDF-1.4 test"
    res = client.get(f"{API}/documents/{doc['id']}/file", headers=_auth(STUDENT))
    assert res.status_code == 200
    assert res.content == b"%PDF-1.4 test"
    assert res.headers["content-type"] == "application/pdf"
    assert res.headers["content-disposition"].startswith('inline; filename="exam_rules_v2_.pdf"; filename*=UTF-8\'\'')
    # ?download=1 asks the browser to save it, under the original file name.
    saved = client.get(f"{API}/documents/{doc['id']}/file?download=1", headers=_auth(STUDENT))
    assert saved.status_code == 200
    assert saved.headers["content-disposition"].startswith('attachment; filename="exam_rules_v2_.pdf"')
    assert "filename*=UTF-8''" in saved.headers["content-disposition"]
    assert client.get(f"{API}/documents/{doc['id']}/file?download=1").status_code == 401
    assert client.get(f"{API}/documents/{doc['id']}/file").status_code == 401

    draft = _document(sb, publication_status="draft", storage_path=f"{CAMPUS}/d.pdf")
    sb.storage[f"{settings.r2_bucket}/{draft['storage_path']}"] = b"%PDF-1.4 draft"
    assert client.get(f"{API}/documents/{draft['id']}/file", headers=_auth(STUDENT)).status_code == 404


def test_restore_route_brings_an_archived_document_back_as_a_draft(harness):
    client, sb = harness
    doc = _document(sb, publication_status="archived")
    res = client.post(f"{API}/documents/{doc['id']}/restore", headers=_auth(AUTHORITY))
    assert res.status_code == 200, res.text
    assert res.json()["publication_status"] == "draft"
    assert client.post(f"{API}/documents/{doc['id']}/restore", headers=_auth(STUDENT)).status_code == 403


def test_scope_route_is_authority_only_and_changes_a_draft(harness):
    client, sb = harness
    doc = _document(sb, publication_status="draft")
    body = {"scope": "university_wide"}
    assert client.post(f"{API}/documents/{doc['id']}/scope", json=body, headers=_auth(FACULTY)).status_code == 403
    res = client.post(f"{API}/documents/{doc['id']}/scope", json=body, headers=_auth(AUTHORITY))
    assert res.status_code == 200, res.text
    assert res.json()["scope"] == "university_wide"
    bad = client.post(f"{API}/documents/{doc['id']}/scope", json={"scope": "everywhere"}, headers=_auth(AUTHORITY))
    assert bad.status_code == 422
