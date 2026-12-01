"""Google ID-token verification.

Google proves who the person is and that the email is theirs. It never decides a
UniBuddy role, campus or department. Those come only from UniBuddy's own records.
"""

import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from google.auth.transport import requests as google_requests
from google.oauth2 import id_token as google_id_token

GOOGLE_ISSUERS = frozenset({"accounts.google.com", "https://accounts.google.com"})

Verifier = Callable[[str, str], dict[str, Any]]


class GoogleAuthError(Exception):
    """The token is missing, invalid, expired, for another app, or lacks a verified email."""


@dataclass(frozen=True)
class GoogleIdentity:
    subject: str
    email: str
    full_name: str | None


_MAX_AGE = re.compile(r"max-age=(\d+)")
_DEFAULT_CERT_TTL = 3600.0
_MAX_CERT_TTL = 6 * 3600.0


class _CertCachingRequest(google_requests.Request):
    """google-auth transport that keeps Google's public signing certificates in memory.

    Without it every sign-in downloaded the certificates again (about 0.4 s per sign-in). Google
    publishes how long they may be cached in Cache-Control: max-age, and rotates keys well inside
    that window. Only successful GET responses are cached; everything else goes to the network.
    One requests.Session is reused, so the TLS connection to Google stays open between sign-ins.
    """

    def __init__(self) -> None:
        super().__init__()
        self._cache: dict[str, tuple[float, Any]] = {}
        self._lock = threading.Lock()

    def __call__(self, url, method="GET", body=None, headers=None, timeout=None, **kwargs):
        if method != "GET" or body is not None:
            return super().__call__(url, method=method, body=body, headers=headers, timeout=timeout, **kwargs)
        now = time.monotonic()
        with self._lock:
            hit = self._cache.get(url)
        if hit is not None and hit[0] > now:
            return hit[1]
        response = super().__call__(url, method=method, headers=headers, timeout=timeout or 10, **kwargs)
        if response.status == 200:
            match = _MAX_AGE.search(response.headers.get("cache-control", "") or "")
            ttl = min(float(match.group(1)), _MAX_CERT_TTL) if match else _DEFAULT_CERT_TTL
            with self._lock:
                self._cache[url] = (now + ttl, response)
        return response


_transport_instance: _CertCachingRequest | None = None
_transport_lock = threading.Lock()


def _transport() -> _CertCachingRequest:
    global _transport_instance
    with _transport_lock:
        if _transport_instance is None:
            _transport_instance = _CertCachingRequest()
        return _transport_instance


def _default_verifier(token: str, client_id: str) -> dict[str, Any]:
    # Checks the signature, the expiry, the issuer and that the token is for this client ID.
    # Only the certificate download is cached; every token is still fully verified.
    return google_id_token.verify_oauth2_token(token, _transport(), client_id)


def identity_from_claims(claims: dict[str, Any]) -> GoogleIdentity:
    if claims.get("iss") not in GOOGLE_ISSUERS:
        raise GoogleAuthError("token issuer is not Google")
    subject = claims.get("sub")
    email = claims.get("email")
    if not isinstance(subject, str) or not subject:
        raise GoogleAuthError("token has no subject")
    if not isinstance(email, str) or not email.strip():
        raise GoogleAuthError("token has no email")
    if claims.get("email_verified") is not True:
        raise GoogleAuthError("Google email is not verified")
    name = claims.get("name")
    return GoogleIdentity(
        subject=subject,
        email=email.strip().lower(),
        full_name=name.strip() if isinstance(name, str) and name.strip() else None,
    )


def verify_google_id_token(token: str, client_id: str, *, verifier: Verifier | None = None) -> GoogleIdentity:
    if not token or not client_id:
        raise GoogleAuthError("missing token or client ID")
    try:
        claims = (verifier or _default_verifier)(token, client_id)
    except GoogleAuthError:
        raise
    except Exception as exc:
        # Bad signature, wrong audience, expired, or a network problem. Don't leak which.
        raise GoogleAuthError("invalid Google token") from exc
    return identity_from_claims(claims)
