import threading
import time
from uuid import UUID

from app.config import settings
from app.schemas.auth import CurrentUser

PROFILE_COLUMNS = "id,email,full_name,role,campus_id,department_id,cross_campus_record_access"

# Every API request needs the caller's profile (role, campus). Reading it from Neon costs a full network
# round trip per request, so a profile read in the last few seconds is reused. The window is short and
# changes made through this backend clear the entry at once (forget_profile), so a changed role or campus
# applies on the next request; a change made directly in the database applies within the window.
_cache: dict[str, tuple[float, CurrentUser]] = {}
_lock = threading.Lock()
_MAX_ENTRIES = 5000


def remember_profile(user: CurrentUser) -> None:
    ttl = settings.profile_cache_seconds
    if ttl <= 0:
        return
    with _lock:
        if len(_cache) >= _MAX_ENTRIES:
            _cache.clear()
        _cache[str(user.id)] = (time.monotonic() + ttl, user)


def forget_profile(user_id: UUID | str | None = None) -> None:
    """Drops one cached profile, or all of them when no id is given."""
    with _lock:
        if user_id is None:
            _cache.clear()
        else:
            _cache.pop(str(user_id), None)


def _cached(user_id: UUID) -> CurrentUser | None:
    with _lock:
        entry = _cache.get(str(user_id))
        if entry is None:
            return None
        if entry[0] < time.monotonic():
            _cache.pop(str(user_id), None)
            return None
        return entry[1]


class ProfileLookupError(Exception):
    """The profiles table could not be read."""


class ProfileRepository:
    """Profile lookup through the data client. Server-side only: pass only a user ID that came
    from a verified session token. The role and campus come from this row, never from a token."""

    def __init__(self, client):
        self._client = client

    async def get_by_id(self, user_id: UUID) -> CurrentUser | None:
        cached = _cached(user_id)
        if cached is not None:
            return cached
        try:
            rows = await self._client.select_service("profiles", {"select": PROFILE_COLUMNS, "id": f"eq.{user_id}"})
        except Exception as exc:
            raise ProfileLookupError("Profile lookup request failed") from exc
        if not rows:
            return None
        user = CurrentUser(**rows[0])
        remember_profile(user)
        return user
