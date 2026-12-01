"""Small in-process request limits for public and costly endpoints.

Sign-in and registration are public, and each chat question calls Gemini, which costs money. Without
a limit, one client could flood them. The limit is a sliding one-minute window kept in memory, so it
applies per server process; that fits the single Render instance this app runs on. A multi-instance
deployment should move this to a shared store (Redis) or the hosting provider's edge.
"""

import hashlib
import threading
import time
from collections import deque
from collections.abc import Callable

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse

WINDOW_SECONDS = 60.0
_MAX_KEYS = 50_000


class SlidingWindowLimiter:
    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self._clock = clock
        self._hits: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def allow(self, key: str, limit: int) -> tuple[bool, int]:
        """Returns (allowed, seconds until the next request would be allowed)."""
        now = self._clock()
        with self._lock:
            if len(self._hits) > _MAX_KEYS:
                self._hits.clear()  # bounded memory under a flood of distinct keys
            hits = self._hits.setdefault(key, deque())
            while hits and hits[0] <= now - WINDOW_SECONDS:
                hits.popleft()
            if len(hits) >= limit:
                return False, max(1, int(hits[0] + WINDOW_SECONDS - now) + 1)
            hits.append(now)
            return True, 0


def client_address(request: Request, trust_forwarded_for: bool) -> str:
    if trust_forwarded_for:
        forwarded = request.headers.get("x-forwarded-for", "")
        # The hosting proxy appends the address it saw, so the last hop is the one a client cannot forge.
        hops = [hop.strip() for hop in forwarded.split(",") if hop.strip()]
        if hops:
            return hops[-1]
    return request.client.host if request.client else "unknown"


class RateLimitMiddleware(BaseHTTPMiddleware):
    def __init__(self, app, *, api_prefix: str, auth_limit: int, chat_limit: int, trust_forwarded_for: bool,
                 limiter: SlidingWindowLimiter | None = None):
        super().__init__(app)
        self._auth_prefix = f"{api_prefix}/auth/"
        self._chat_path = f"{api_prefix}/chat/ask"
        self._auth_limit = auth_limit
        self._chat_limit = chat_limit
        self._trust = trust_forwarded_for
        self._limiter = limiter or SlidingWindowLimiter()

    def _rule(self, request: Request) -> tuple[str, int] | None:
        path = request.url.path
        if request.method == "POST" and path.startswith(self._auth_prefix) and self._auth_limit > 0:
            return f"auth:{client_address(request, self._trust)}", self._auth_limit
        if request.method == "POST" and path == self._chat_path and self._chat_limit > 0:
            # Per signed-in person when a token is sent (a campus shares one public address), else per address.
            token = request.headers.get("authorization", "")
            who = hashlib.sha256(token.encode()).hexdigest()[:32] if token else client_address(request, self._trust)
            return f"chat:{who}", self._chat_limit
        return None

    async def dispatch(self, request: Request, call_next):
        rule = self._rule(request)
        if rule is not None:
            allowed, retry_after = self._limiter.allow(*rule)
            if not allowed:
                return JSONResponse(
                    status_code=429,
                    content={"detail": {"code": "rate_limited", "message": "Too many requests. Wait a moment and try again."}},
                    headers={"Retry-After": str(retry_after)},
                )
        return await call_next(request)


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    """Headers that stop API responses from being sniffed as another type, framed, or cached."""

    async def dispatch(self, request: Request, call_next):
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        if request.url.path.startswith("/api/") and "cache-control" not in response.headers:
            response.headers["Cache-Control"] = "no-store"
        return response
