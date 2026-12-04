import asyncio
import logging
from contextlib import asynccontextmanager

from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.ai.gemini_client import AIServiceError
from app.config import settings
from app.middleware.auth import CurrentSession, session_with_roles
from app.middleware.rate_limit import BodySizeLimitMiddleware, RateLimitMiddleware, SecurityHeadersMiddleware
from app.routes.admin import router as admin_router
from app.routes.announcements import router as announcements_router
from app.routes.auth import router as auth_router
from app.routes.chat import router as chat_router
from app.routes.courses import router as courses_router
from app.routes.departments import router as departments_router
from app.routes.options import router as options_router
from app.routes.people import router as people_router
from app.routes.dashboards import router as dashboards_router
from app.routes.documents import router as documents_router
from app.routes.notifications import router as notifications_router
from app.routes.provisioning import router as provisioning_router
from app.routes.tickets import router as tickets_router
from app.services.chat_retention import tidy_forever
from app.services.document_worker import run_forever
from app.services.documents import DocumentError
from app.services.errors import DataServiceError
from app.services import request_stats, request_timing
from app.services.providers import get_ai_client, get_data_client, storage_configured

logger = logging.getLogger("unibuddy")
# Uvicorn configures only its own loggers. Without a handler here, every INFO line from the app's loggers
# (request timings, chat stage timings, worker progress) is dropped in production.
if not logger.handlers:
    _handler = logging.StreamHandler()
    _handler.setFormatter(logging.Formatter("%(levelname)s %(name)s: %(message)s"))
    logger.addHandler(_handler)
    logger.setLevel(logging.INFO)
    logger.propagate = False
timing_logger = logging.getLogger("unibuddy.timing")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    worker_task = None
    tidy_task = None
    stats_task = None
    if settings.database_url and settings.session_secret:
        # Open the database pool before the first request, so the first sign-in after a deploy or
        # restart does not wait for a new TLS connection. A failure here is logged, not fatal.
        try:
            await asyncio.to_thread(get_data_client().warm_up)
        except Exception as exc:  # noqa: BLE001 - startup must not fail on a slow database
            logger.warning("Database pool warm-up did not finish: %s", type(exc).__name__)
    if settings.document_worker_enabled and settings.database_url and settings.session_secret and storage_configured():
        try:
            ai = get_ai_client() if settings.gemini_api_key else None
            worker_task = asyncio.create_task(run_forever(get_data_client(), ai))
            if ai is not None:
                # Old student chats are summarized and removed here, not on a student's request.
                tidy_task = asyncio.create_task(tidy_forever(sb=get_data_client(), ai=ai))
            logger.info("Document worker started in this process")
        except HTTPException as exc:
            # Keep the API up (health checks, sign-in, read routes) when storage is not configured yet.
            # Uploads still fail with a clear 503 until the missing settings are added.
            logger.warning("Document worker not started: %s", exc.detail)
    if settings.database_url and settings.session_secret:
        stats_task = asyncio.create_task(request_stats.flush_forever(get_data_client()))
    try:
        yield
    finally:
        for task in (worker_task, tidy_task, stats_task):
            if task is not None:
                task.cancel()


if settings.dev_login_enabled and settings.app_env != "development":
    # The local test sign-in must never be reachable on a hosted backend.
    raise RuntimeError("DEV_LOGIN_ENABLED is only allowed when APP_ENV=development")

app = FastAPI(
    title=settings.app_name,
    lifespan=lifespan,
    # UniBuddy uses its own request timing/stats and does not configure OpenTelemetry exporters.
    # Disabling FastAPI's native OTel wrapper also prevents opentelemetry-api _logs.get_logger mismatches.
    telemetry={"tracing": False, "metrics": False, "logs": False, "operation_spans": False},
)


@app.middleware("http")
async def request_timing_middleware(request: Request, call_next):
    """One line per API request: total, authentication, profile lookup and database time (durations only)."""
    timing, token = request_timing.start()
    status_code = 500
    try:
        response = await call_next(request)
        status_code = response.status_code
        total = timing.total_ms()
        response.headers["Server-Timing"] = timing.server_timing(total)
        return response
    finally:
        total = timing.total_ms()
        request_timing.finish(token)
        if request.method != "OPTIONS" and request.url.path != f"{settings.api_v1_prefix}/health":
            route = request.scope.get("route")
            path = getattr(route, "path", None) or "unmatched"
            parts = " ".join(f"{name}_ms={ms:.0f}" for name, ms in timing.parts_ms.items())
            request_stats.add(group=request_stats.route_group(path, settings.api_v1_prefix), portal=timing.portal,
                              status=status_code, ms=total)
            timing_logger.info(
                "request %s %s status=%s total_ms=%.0f db_calls=%d %s",
                request.method, path, status_code, total, timing.db_calls, parts,
            )

app.add_middleware(
    RateLimitMiddleware,
    api_prefix=settings.api_v1_prefix,
    auth_limit=settings.rate_limit_auth_per_minute,
    chat_limit=settings.rate_limit_chat_per_minute,
    trust_forwarded_for=settings.trust_forwarded_for,
    general_limit=settings.rate_limit_general_per_minute,
    anonymous_limit=settings.rate_limit_anonymous_per_minute,
)
app.add_middleware(SecurityHeadersMiddleware)
# Outermost: an oversized body is refused before anything reads it. Uploads (PDFs) get their own larger limit.
app.add_middleware(
    BodySizeLimitMiddleware,
    max_bytes=settings.max_json_body_bytes,
    upload_max_bytes=settings.max_upload_bytes + 1024 * 1024,  # room for the multipart form fields
    upload_paths=(f"{settings.api_v1_prefix}/documents",),
)

# Added last, so it is the outermost layer: refusals from the limits above (429, 413) still carry CORS headers and
# the page can show their message.
# The browser sends the session as an Authorization header, never as a cookie, so credentialed
# cross-origin requests are not needed. Turning them off means a listed origin can never ride on
# cookies, and only the methods and headers the app uses are allowed.
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.allowed_origins_list,
    allow_credentials=False,
    allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type"],
    max_age=600,
)

# Service diagnostics reveal configuration and can start paid Gemini calls, so only Management and
# Super Admin may run them. The plain /health check stays public for uptime pings.
DIAGNOSTIC_ROLES = ("management", "super_admin")


@app.exception_handler(DocumentError)
async def document_error_handler(_request: Request, exc: DocumentError):
    return JSONResponse(status_code=exc.status_code, content={"detail": exc.message})


# Client-facing messages are generic. Database detail stays in the server log only.
_DATA_MESSAGES = {
    400: "The request could not be processed.",
    403: "You are not allowed to do that.",
    404: "Not found.",
    409: "This conflicts with existing data.",
    503: "The service is temporarily unavailable.",
}


@app.exception_handler(DataServiceError)
async def data_error_handler(_request: Request, exc: DataServiceError):
    logger.error("Data request failed with HTTP %s", exc.status_code)
    status_code = exc.status_code if exc.status_code in _DATA_MESSAGES else 502
    message = _DATA_MESSAGES.get(exc.status_code, "Database request failed.")
    return JSONResponse(status_code=status_code, content={"detail": message})


@app.exception_handler(AIServiceError)
async def ai_error_handler(_request: Request, exc: AIServiceError):
    logger.error("AI request failed: %s", exc)
    return JSONResponse(status_code=502, content={"detail": "AI service request failed"})


@app.get("/")
def root_health_check():
    return {"status": "ok", "app": settings.app_name}


@app.get(f"{settings.api_v1_prefix}/health")
def health_check():
    return {"status": "ok", "app": settings.app_name, "env": settings.app_env}


@app.get(f"{settings.api_v1_prefix}/health/services")
async def health_services(_session: Annotated[CurrentSession, Depends(session_with_roles(*DIAGNOSTIC_ROLES))]):
    """Separately tests connectivity to Database, AI, Storage and Auth."""
    results = {
        "database": {"status": "unconfigured", "details": None},
        "gemini_ai": {"status": "unconfigured", "details": None},
        "object_storage": {"status": "unconfigured", "details": None},
        "google_auth": {"status": "unconfigured", "details": None},
    }
    all_ok = True

    # 1. Database
    if settings.database_url:
        try:
            client = get_data_client()
            await client.select_service("campuses", {"limit": "1"})
            results["database"] = {"status": "connected", "details": "Neon PostgreSQL OK"}
        except Exception as exc:
            all_ok = False
            # The exception text can hold host names or user names; it stays in the server log.
            logger.warning("Database health check failed: %s", exc)
            results["database"] = {"status": "error", "details": type(exc).__name__}
    else:
        results["database"] = {
            "status": "unconfigured",
            "details": "DATABASE_URL not set in backend/.env",
        }

    # 2. Gemini AI
    if settings.gemini_api_key:
        results["gemini_ai"] = {
            "status": "configured",
            "chat_model": settings.gemini_chat_model,
            "embedding_model": settings.gemini_embedding_model,
        }
    else:
        results["gemini_ai"] = {
            "status": "unconfigured",
            "details": "GEMINI_API_KEY not set in backend/.env",
        }

    # 3. Object Storage
    if (
        settings.r2_account_id
        and settings.r2_access_key_id
        and settings.r2_secret_access_key
    ):
        results["object_storage"] = {
            "status": "configured",
            "bucket": settings.r2_bucket,
        }
    else:
        results["object_storage"] = {
            "status": "unconfigured",
            "details": "R2_ACCOUNT_ID or R2 credentials not set in backend/.env",
        }

    # 4. Google Auth
    if settings.google_client_id:
        results["google_auth"] = {"status": "configured"}
    else:
        results["google_auth"] = {
            "status": "unconfigured",
            "details": "GOOGLE_CLIENT_ID not set in backend/.env",
        }

    # Always 200: the body's "ready" flag says whether every configured service answered.
    return JSONResponse(content={"ready": all_ok, "services": results})


@app.post(f"{settings.api_v1_prefix}/health/diagnose-gemini")
async def diagnose_gemini_endpoint(_session: Annotated[CurrentSession, Depends(session_with_roles(*DIAGNOSTIC_ROLES))]):
    """Diagnostic endpoint to test live Gemini API connection without exposing secrets."""
    if not settings.gemini_api_key:
        return JSONResponse(
            status_code=503,
            content={
                "status": "unconfigured",
                "message": "GEMINI_API_KEY is not configured in backend/.env",
            },
        )
    ai = get_ai_client()
    diag = await ai.test_connection()
    status_code = 200 if diag.get("status") == "connected" else 502
    return JSONResponse(status_code=status_code, content=diag)


for router in (
    auth_router,
    documents_router,
    chat_router,
    tickets_router,
    announcements_router,
    notifications_router,
    dashboards_router,
    provisioning_router,
    admin_router,
    departments_router,
    courses_router,
    people_router,
    options_router,
):
    app.include_router(router, prefix=settings.api_v1_prefix)
