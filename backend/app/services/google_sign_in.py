"""Google sign-in and sign-up for UniBuddy.

Google verifies the person and the email. The database decides access:
- A known Google account signs in to its existing profile, whatever its role.
- A verified Google person with no profile becomes a Student (open signup). A new Student gets the only existing campus when the database has exactly one;
  no department is assigned here.
- Faculty, Authority and Management are never created here, except for the server-side
  pre-authorized Faculty emails below. Those get a Faculty profile on first verified sign-in,
  never a Student profile first. Authority and Management still come only from authorized provisioning.
"""

import asyncio
import json
import logging
import time
from collections.abc import Callable
from typing import Any
from uuid import UUID, uuid4

from app.auth.google_identity import GoogleAuthError, GoogleIdentity, verify_google_id_token
from app.auth.linking import ProfileRecord, SignInOutcome, decide_sign_in
from app.auth.session import issue_session_token
from app.config import settings
from app.repositories.profiles import PROFILE_COLUMNS
from app.services.errors import DataServiceError

logger = logging.getLogger("unibuddy.auth")
ACCOUNT_COLUMNS = "id,email,google_subject"
Verifier = Callable[[str, str], dict[str, Any]]

_CAMPUS_CACHE_SECONDS = 300.0


async def _get_single_campus_id(sb) -> str | None:
    """The only campus's id, or None when there are none or several.

    Both answers are kept for a few minutes on the client, so a sign-in does not query the campus
    list every time (before, a Student without a campus paid for two campus queries per sign-in).
    """
    cached = getattr(sb, "_cached_single_campus", None)
    if cached is not None and cached[0] > time.monotonic():
        return cached[1]
    campuses = await sb.select_service("campuses", {"select": "id", "limit": "2"})
    cid = str(campuses[0]["id"]) if len(campuses) == 1 else None
    try:
        sb._cached_single_campus = (time.monotonic() + _CAMPUS_CACHE_SECONDS, cid)
    except Exception:
        pass
    return cid

# Pre-authorized roles, decided on the server. A verified Google email listed here gets that role on
# its first sign-in, before any default Student profile is created. Faculty needs a campus to see its
# campus records, so it is set by name. Management has no campus. No department is set here.
# The list comes from the PREAUTHORIZED_ACCOUNTS_JSON setting, never from the source code.
_PREAUTHORIZED_ROLES = frozenset({"faculty", "management"})


def load_preauthorized_accounts(raw: str | None) -> dict[str, tuple[str, str | None]]:
    """Parses the setting. Invalid entries are skipped with a warning, so a typo never grants a role."""
    if not raw or not raw.strip():
        return {}
    try:
        data = json.loads(raw)
    except ValueError:
        logger.warning("PREAUTHORIZED_ACCOUNTS_JSON is not valid JSON; no accounts are pre-authorized")
        return {}
    if not isinstance(data, dict):
        logger.warning("PREAUTHORIZED_ACCOUNTS_JSON must be a JSON object; no accounts are pre-authorized")
        return {}
    accounts: dict[str, tuple[str, str | None]] = {}
    for email, value in data.items():
        role, campus = (value + [None])[:2] if isinstance(value, list) else (None, None)
        if not isinstance(email, str) or "@" not in email or role not in _PREAUTHORIZED_ROLES:
            logger.warning("Skipping an invalid pre-authorized account entry")
            continue
        if role == "faculty" and not (isinstance(campus, str) and campus.strip()):
            logger.warning("Skipping a pre-authorized Faculty entry without a campus name")
            continue
        accounts[email.strip().lower()] = (role, campus.strip() if role == "faculty" else None)
    return accounts


PREAUTHORIZED_ACCOUNTS: dict[str, tuple[str, str | None]] = load_preauthorized_accounts(
    settings.preauthorized_accounts_json
)


class GoogleSignInError(Exception):
    def __init__(self, status_code: int, code: str, message: str):
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message


def _verify(id_token: str, client_id: str | None, verifier: Verifier | None) -> GoogleIdentity:
    if not client_id:
        raise GoogleSignInError(503, "not_configured", "Google sign-in is not configured")
    try:
        return verify_google_id_token(id_token, client_id, verifier=verifier)
    except GoogleAuthError as exc:
        raise GoogleSignInError(401, "google_unverified", "Google sign-in could not be verified") from exc


async def _candidates(sb, identity: GoogleIdentity) -> list[ProfileRecord]:
    # Both lookups are independent, so they run at the same time (one round trip of waiting, not two).
    by_subject, by_email = await asyncio.gather(
        sb.select_service("account_identities", {"select": ACCOUNT_COLUMNS, "google_subject": f"eq.{identity.subject}"}),
        sb.select_service("account_identities", {"select": ACCOUNT_COLUMNS, "email": f"eq.{identity.email}"}),
    )
    seen: dict[str, ProfileRecord] = {}
    for row in [*by_subject, *by_email]:
        seen[str(row["id"])] = ProfileRecord(
            id=UUID(str(row["id"])), email=(row["email"] or "").lower(), google_subject=row["google_subject"]
        )
    return list(seen.values())


async def load_profile(sb, account_id: UUID) -> dict[str, Any] | None:
    """The profile row the session will use: one query that serves the existence check, the campus
    healing check and the user returned to the page."""
    rows = await sb.select_service("profiles", {"select": PROFILE_COLUMNS, "id": f"eq.{account_id}"})
    return dict(rows[0]) if rows else None


async def _create_profile(sb, account_id: UUID, identity: GoogleIdentity) -> None:
    """The pre-authorized check runs first, so a listed email never gets a Student profile."""
    preauthorized = PREAUTHORIZED_ACCOUNTS.get(identity.email.strip().lower())
    if preauthorized is None:
        await _create_student_profile(sb, account_id, identity)
    else:
        role, campus_name = preauthorized
        await _create_preauthorized_profile(sb, account_id, identity, role, campus_name)


async def _create_preauthorized_profile(
    sb, account_id: UUID, identity: GoogleIdentity, role: str, campus_name: str | None
) -> None:
    campus_id = None
    if campus_name is not None:
        campuses = await sb.select_service("campuses", {"select": "id", "name": f"eq.{campus_name}"})
        if len(campuses) != 1:
            raise GoogleSignInError(503, "signup_failed", "Your account could not be created. Try again.")
        campus_id = str(campuses[0]["id"])
    function = "open_preauthorized_faculty_signup" if role == "faculty" else "open_preauthorized_management_signup"
    payload = {"p_account": str(account_id), "p_email": identity.email, "p_full_name": identity.full_name}
    if role == "faculty":
        payload["p_campus"] = campus_id
    try:
        await sb.rpc_service(function, payload)
    except DataServiceError as exc:
        raise GoogleSignInError(503, "signup_failed", "Your account could not be created. Try again.") from exc


async def _create_student_profile(sb, account_id: UUID, identity: GoogleIdentity) -> None:
    try:
        await sb.rpc_service(
            "open_student_signup",
            {"p_account": str(account_id), "p_email": identity.email, "p_full_name": identity.full_name},
        )
    except DataServiceError as exc:
        raise GoogleSignInError(503, "signup_failed", "Your account could not be created. Try again.") from exc
    await _assign_existing_campus(sb, account_id)


async def _assign_existing_campus(sb, account_id: UUID) -> str | None:
    """A Student gets the campus only when exactly one campus exists in the database, so no campus is
    invented or guessed. With several campuses the Student stays unassigned for an authorized person.

    The database function sets the campus only for a Student who has none. A failure here never blocks
    sign-in: the Student can still use the app, and the next sign-in tries again."""
    campus_id = await _get_single_campus_id(sb)
    if not campus_id:
        return None
    try:
        await sb.rpc_service(
            "assign_campus_to_student",
            {"p_account": str(account_id), "p_campus": campus_id},
        )
    except DataServiceError:
        logger.warning("Campus could not be assigned to a new Student; sign-in continues")
        return None
    return campus_id


async def _resolve_account(sb, identity: GoogleIdentity) -> tuple[UUID, dict[str, Any] | None]:
    """Returns the account ID the verified person signs in to, creating a Student if needed, and the
    profile row when it was already read (None when the profile was just created)."""
    decision = decide_sign_in(identity, await _candidates(sb, identity))
    if decision.outcome is SignInOutcome.CONFLICT:
        raise GoogleSignInError(409, "conflict", "This email is linked to a different Google account")

    if decision.outcome is SignInOutcome.NO_PROFILE or decision.profile_id is None:
        account_id = uuid4()
        try:
            await sb.insert_service(
                "account_identities",
                [{"id": str(account_id), "email": identity.email, "google_subject": identity.subject}],
            )
        except DataServiceError as exc:
            if exc.status_code == 409:
                raise GoogleSignInError(409, "conflict", "This Google account was just linked. Try again.") from exc
            raise GoogleSignInError(503, "signup_failed", "Your account could not be created. Try again.") from exc
        await _create_profile(sb, account_id, identity)
        return account_id, None

    account_id = decision.profile_id
    profile = await load_profile(sb, account_id)
    if profile is None:
        await _create_profile(sb, account_id, identity)
    elif profile.get("role") == "student" and profile.get("campus_id") is None:
        # A Student who signed in before the campus could be set is given it now.
        campus_id = await _assign_existing_campus(sb, account_id)
        if campus_id:
            profile["campus_id"] = campus_id

    if decision.outcome is SignInOutcome.LINK:
        linked = await sb.update_service(
            "account_identities",
            {"id": f"eq.{account_id}", "google_subject": "is.null"},
            {"google_subject": identity.subject},
        )
        if not linked:
            raise GoogleSignInError(409, "conflict", "This account was linked just now. Try signing in again.")
    return account_id, profile


async def sign_in(*, sb, id_token: str, client_id: str | None, session_secret: str | None,
                  verifier: Verifier | None = None) -> dict[str, Any]:
    identity = _verify(id_token, client_id, verifier)
    if not session_secret:
        raise GoogleSignInError(503, "not_configured", "Sign-in is not configured")
    account_id, profile = await _resolve_account(sb, identity)
    if profile is None:
        profile = await load_profile(sb, account_id)
    return session_for(account_id, profile, session_secret)


def session_for(account_id: UUID, profile: dict[str, Any] | None, session_secret: str) -> dict[str, Any]:
    """The session token plus the profile, so the page opens the right portal without asking /auth/me."""
    from app.repositories.profiles import remember_profile
    from app.schemas.auth import CurrentUser

    user = CurrentUser(**profile) if profile else None
    if user is not None:
        remember_profile(user)
    token = issue_session_token(account_id, session_secret)
    return {"access_token": token, "token_type": "bearer", "user": user}


async def request_student_access(*, sb, id_token: str, client_id: str | None,
                                 verifier: Verifier | None = None) -> dict[str, Any]:
    """Kept for the existing contract. Creates the Student account if needed. Grants nothing privileged.

    Returns 'has_account' with a message; the person then signs in with Google.
    """
    identity = _verify(id_token, client_id, verifier)
    await _resolve_account(sb, identity)
    return {"status": "has_account", "message": "Your UniBuddy Student account is ready. Sign in to continue."}
