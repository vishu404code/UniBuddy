import ipaddress

from fastapi import APIRouter, Depends, Request

from app.config import settings
from app.middleware.auth import get_current_user
from app.schemas.auth import CurrentUser
from app.schemas.registration import RegistrationReceiptOut, RegistrationRequestIn
from app.schemas.auth import DevLoginIn, GoogleTokenIn, SessionOut
from app.services.google_sign_in import GoogleSignInError, load_profile, request_student_access, session_for, sign_in
from app.services.providers import get_google_verifier, get_data_client
from app.services.registrations import submit_registration
from app.services.postgres_client import PostgresClient
from fastapi import HTTPException

router = APIRouter(prefix="/auth", tags=["auth"])


@router.get("/me", response_model=CurrentUser)
async def read_current_user(user: CurrentUser = Depends(get_current_user)) -> CurrentUser:
    return user


@router.post("/registrations", response_model=RegistrationReceiptOut, status_code=202)
async def register_student(
    body: RegistrationRequestIn,
    sb: PostgresClient = Depends(get_data_client),
):
    """Public. Queues a student registration for review. Grants nothing."""
    receipt = await submit_registration(
        sb=sb, body=body
    )
    return RegistrationReceiptOut(**receipt)


@router.post("/google", response_model=SessionOut)
async def google_sign_in(
    body: GoogleTokenIn,
    sb: PostgresClient = Depends(get_data_client),
    verifier=Depends(get_google_verifier),
):
    """Signs in a person whose Google identity matches an existing UniBuddy account."""
    try:
        session = await sign_in(
            sb=sb, id_token=body.id_token, client_id=settings.google_client_id,
            session_secret=settings.session_secret, verifier=verifier,
        )
    except GoogleSignInError as exc:
        raise HTTPException(exc.status_code, {"code": exc.code, "message": exc.message}) from exc
    return SessionOut(**session)


DEV_LOGIN_DOMAIN = "@unibuddy.demo"


def dev_login_allowed(request: Request) -> bool:
    """Local testing only: the setting is on, the app runs as development, and the request comes from
    this machine itself (not through a proxy). Every other case answers 404, as if the route did not exist."""
    if not settings.dev_login_enabled or settings.app_env != "development":
        return False
    if request.headers.get("x-forwarded-for"):
        return False
    host = request.client.host if request.client else ""
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


@router.post("/dev-login", response_model=SessionOut, include_in_schema=False)
async def dev_login(body: DevLoginIn, request: Request, sb: PostgresClient = Depends(get_data_client)):
    """LOCAL TESTING ONLY. Signs in to a fictional @unibuddy.demo account seeded in a local database."""
    if not dev_login_allowed(request):
        raise HTTPException(404, "Not Found")
    email = body.email.strip().lower()
    if not email.endswith(DEV_LOGIN_DOMAIN):
        raise HTTPException(404, "Not Found")
    rows = await sb.select_service("account_identities", {"select": "id", "email": f"eq.{email}"})
    if not rows:
        raise HTTPException(404, "No local test account has this email")
    profile = await load_profile(sb, rows[0]["id"])
    if profile is None:
        raise HTTPException(404, "No local test account has this email")
    return SessionOut(**session_for(rows[0]["id"], profile, settings.session_secret))


@router.post("/google/access-request", status_code=202)
async def google_access_request(
    body: GoogleTokenIn,
    sb: PostgresClient = Depends(get_data_client),
    verifier=Depends(get_google_verifier),
):
    """Files a pending Student request for a Google-verified person. Grants nothing."""
    try:
        return await request_student_access(
            sb=sb, id_token=body.id_token, client_id=settings.google_client_id, verifier=verifier,
        )
    except GoogleSignInError as exc:
        raise HTTPException(exc.status_code, {"code": exc.code, "message": exc.message}) from exc

