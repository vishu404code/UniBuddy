"""Request-size cap, the general per-session and per-address limits, and CORS on refusals (audit 4 Dec 2026)."""

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.testclient import TestClient

from app.config import settings
from app.main import app
from app.middleware.rate_limit import BodySizeLimitMiddleware, RateLimitMiddleware

API = settings.api_v1_prefix
ORIGIN = "https://site.example"


def _small_app(general=3, anonymous=2, max_bytes=100, upload_max=1000):
    small = FastAPI()

    @small.post(f"{API}/tickets")
    async def create(request: Request):
        return {"size": len(await request.body())}

    @small.post(f"{API}/documents")
    async def upload(request: Request):
        return {"size": len(await request.body())}

    @small.get(f"{API}/tickets")
    def tickets():
        return []

    @small.get(f"{API}/health")
    def health():
        return {"status": "ok"}

    small.add_middleware(RateLimitMiddleware, api_prefix=API, auth_limit=0, chat_limit=0, trust_forwarded_for=True,
                         general_limit=general, anonymous_limit=anonymous)
    small.add_middleware(BodySizeLimitMiddleware, max_bytes=max_bytes, upload_max_bytes=upload_max,
                         upload_paths=(f"{API}/documents",))
    small.add_middleware(CORSMiddleware, allow_origins=[ORIGIN], allow_methods=["GET", "POST"],
                         allow_headers=["Authorization", "Content-Type"])
    return TestClient(small)


def test_a_json_body_over_the_cap_is_refused_with_413():
    client = _small_app(general=0, anonymous=0)
    assert client.post(f"{API}/tickets", content=b"x" * 100).json() == {"size": 100}
    refused = client.post(f"{API}/tickets", content=b"x" * 101)
    assert refused.status_code == 413 and refused.json()["detail"]["code"] == "too_large"


def test_a_body_without_content_length_is_counted_and_cut_off():
    client = _small_app(general=0, anonymous=0)

    def chunks():
        for _ in range(5):
            yield b"x" * 40

    assert client.post(f"{API}/tickets", content=chunks()).status_code == 413


def test_uploads_have_their_own_larger_cap():
    client = _small_app(general=0, anonymous=0)
    assert client.post(f"{API}/documents", content=b"x" * 900).status_code == 200
    assert client.post(f"{API}/documents", content=b"x" * 1001).status_code == 413


def test_general_limit_is_per_session_and_another_session_is_unaffected():
    client = _small_app()
    a = {"Authorization": "Bearer session-a", "X-Forwarded-For": "203.0.113.7"}
    b = {"Authorization": "Bearer session-b", "X-Forwarded-For": "203.0.113.7"}
    assert [client.get(f"{API}/tickets", headers=a).status_code for _ in range(4)] == [200, 200, 200, 429]
    assert client.get(f"{API}/tickets", headers=b).status_code == 200


def test_requests_without_a_session_are_limited_per_address_and_health_is_never_limited():
    client = _small_app()
    one = {"X-Forwarded-For": "198.51.100.1"}
    assert [client.get(f"{API}/tickets", headers=one).status_code for _ in range(3)] == [200, 200, 429]
    assert client.get(f"{API}/tickets", headers={"X-Forwarded-For": "198.51.100.2"}).status_code == 200
    assert all(client.get(f"{API}/health", headers=one).status_code == 200 for _ in range(5))


def test_refusals_carry_cors_headers_so_the_page_can_show_the_message():
    client = _small_app(general=1, anonymous=0)
    headers = {"Authorization": "Bearer s", "Origin": ORIGIN}
    client.get(f"{API}/tickets", headers=headers)
    limited = client.get(f"{API}/tickets", headers=headers)
    assert limited.status_code == 429 and limited.headers["access-control-allow-origin"] == ORIGIN
    too_big = client.post(f"{API}/tickets", content=b"x" * 500, headers={"Origin": ORIGIN})
    assert too_big.status_code == 413 and too_big.headers["access-control-allow-origin"] == ORIGIN


def test_the_real_app_installs_the_size_cap_and_cors_outermost():
    order = [m.cls for m in app.user_middleware]  # first entry is the outermost layer
    assert order[0] is CORSMiddleware and order[1] is BodySizeLimitMiddleware
    assert RateLimitMiddleware in order
    assert settings.max_json_body_bytes > 0 and settings.rate_limit_general_per_minute > 0
