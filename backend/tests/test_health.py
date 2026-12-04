from pathlib import Path

from fastapi.testclient import TestClient
from opentelemetry import _logs

from app.config import settings
from app.main import app

client = TestClient(app)


def test_root_returns_ok():
    response = client.get("/")

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["app"] == settings.app_name


def test_health_check_returns_ok():
    response = client.get(f"{settings.api_v1_prefix}/health")

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["app"] == settings.app_name


def test_requests_do_not_fail_with_opentelemetry_146_get_logger_signature(monkeypatch):
    """Regression test for opentelemetry-api 1.46.0 changing get_logger() to keyword-only args and moving
    ProxyLoggerProvider, which caused fastapi/telemetry/_asgi.py to raise TypeError on every request."""

    class _Provider146:
        pass

    def _get_logger_146(name, *, version=None, schema_url=None, attributes=None, logger_provider=None):
        return object()

    monkeypatch.setattr(_logs, "get_logger_provider", lambda: _Provider146())
    monkeypatch.setattr(_logs, "get_logger", _get_logger_146)

    # Rebuild the ASGI middleware stack under the simulated 1.46.0 environment.
    app.middleware_stack = app.build_middleware_stack()
    test_client = TestClient(app)

    assert test_client.get("/").status_code == 200
    assert test_client.get(f"{settings.api_v1_prefix}/health").status_code == 200


def test_requirements_pins_compatible_opentelemetry_api():
    reqs = (Path(__file__).resolve().parents[1] / "requirements.txt").read_text()
    assert "opentelemetry-api==1.45.2" in reqs
