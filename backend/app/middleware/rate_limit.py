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
                 limiter: SlidingWindowLimiter | None = None, general_limit: int = 0, anonymous_limit: int = 0):
        super().__init__(app)
        self._api_prefix = api_prefix
        self._health_path = f"{api_prefix}/health"
        self._auth_prefix = f"{api_prefix}/auth/"
        self._chat_path = f"{api_prefix}/chat/ask"
        self._auth_limit = auth_limit
        self._chat_limit = chat_limit
        self._general_limit = general_limit
        self._anonymous_limit = anonymous_limit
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

    def _general_rule(self, request: Request) -> tuple[str, int] | None:
        """Every other API request: per signed-in session, or per address without one. It stops one client from
        flooding the backend and its database connections; normal use stays far below it."""
        path = request.url.path
        if request.method == "OPTIONS" or path == self._health_path or not path.startswith(self._api_prefix):
            return None
        token = request.headers.get("authorization", "")
        if token and self._general_limit > 0:
            return f"all:{hashlib.sha256(token.encode()).hexdigest()[:32]}", self._general_limit
        if not token and self._anonymous_limit > 0:
            return f"anon:{client_address(request, self._trust)}", self._anonymous_limit
        return None

    async def dispatch(self, request: Request, call_next):
        for rule in (self._rule(request), self._general_rule(request)):
            if rule is None:
                continue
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


class BodySizeLimitMiddleware:
    """Refuses request bodies over a size limit before the app reads them (413). A declared Content-Length is
    checked at once; a body sent without one is counted as it arrives and cut off at the limit. Uploads have their
    own, larger limit. Pure ASGI, so the body is never buffered here."""

    def __init__(self, app, *, max_bytes: int, upload_max_bytes: int, upload_paths: tuple[str, ...]):
        self.app = app
        self._max = max_bytes
        self._upload_max = upload_max_bytes
        self._upload_paths = upload_paths

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] in ("GET", "HEAD", "OPTIONS"):
            return await self.app(scope, receive, send)
        path = scope.get("path", "")
        limit = self._upload_max if path.startswith(self._upload_paths) else self._max
        declared = dict(scope.get("headers") or []).get(b"content-length")
        if declared is not None:
            try:
                if int(declared) > limit:
                    return await _too_large(send)
            except ValueError:
                return await _too_large(send)
        seen = 0
        over = False
        started = False

        async def counted_receive():
            # Past the limit the app is told the client went away, so it stops reading. Raising here instead would
            # be wrapped by the inner middleware layers and turn into a 500.
            nonlocal seen, over
            if over:
                return {"type": "http.disconnect"}
            message = await receive()
            if message["type"] == "http.request":
                seen += len(message.get("body", b""))
                if seen > limit:
                    over = True
                    return {"type": "http.disconnect"}
            return message

        async def guarded_send(message):
            nonlocal started
            if over and not started:
                return  # the 413 below replaces whatever the app answers
            started = True
            await send(message)

        try:
            await self.app(scope, counted_receive, guarded_send)
        except Exception:
            if not over:
                raise
        if over and not started:
            await _too_large(send)


async def _too_large(send) -> None:
    body = b'{"detail":{"code":"too_large","message":"The request is too large."}}'
    await send({"type": "http.response.start", "status": 413,
                "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]})
    await send({"type": "http.response.body", "body": body})
