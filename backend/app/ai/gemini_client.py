"""Gemini embeddings and answers through Google's GenAI SDK. Server-side only.

Document chunks and questions use the same embedding model and dimension, so their
vectors live in one space. Documents use the RETRIEVAL_DOCUMENT task type and questions
use RETRIEVAL_QUERY, which is how Gemini's retrieval embeddings are meant to be used.
"""

import asyncio
import logging
import random
import re
from dataclasses import dataclass
from typing import Any

from google import genai
from google.genai import errors as genai_errors
from google.genai import types

# Must match the vector(1536) column in document_chunks.
EMBEDDING_DIMENSIONS = 1536
EMBEDDING_BATCH_SIZE = 100
DOCUMENT_TASK = "RETRIEVAL_DOCUMENT"
QUERY_TASK = "RETRIEVAL_QUERY"
# A short, cited answer. Longer answers were slow to read and often ran past the sources.
ANSWER_MAX_OUTPUT_TOKENS = 450
# Every model request is bounded, so a stalled connection cannot hold a student's chat open indefinitely.
MODEL_HTTP_TIMEOUT_MS = 15_000
# Temporary failures (rate limit, server error) are retried once after a short wait. A 4xx other than 429 is a
# request or key problem: retrying cannot fix it, so it fails at once.
RETRY_STATUS = frozenset({429, 500, 502, 503, 504})
RETRY_DELAY_SECONDS = 0.8
# At most this many Gemini calls run at the same time in this process. Extra calls wait (bounded by the caller's
# timeout) instead of all hitting the API together, which protects the quota during bursts.
MAX_CONCURRENT_CALLS = 8

logger = logging.getLogger("unibuddy.gemini")


class AIServiceError(Exception):
    """A safe, key-free reason an AI call failed. It never contains the API key or request content."""

    def __init__(self, message: str, *, status: int | None = None, reason: str | None = None):
        super().__init__(message)
        self.status = status
        self.reason = reason


def _sanitize_error_text(message: Any, limit: int = 60) -> str | None:
    """Redacts keys, tokens, emails, and URLs from an SDK error message before logging or returning."""
    raw = " ".join(str(message or "").split())
    if not raw:
        return None
    cleaned = re.sub(r"AIza[0-9A-Za-z_-]+", "<redacted>", raw)
    cleaned = re.sub(r"(?i)(key|token|secret|password)=[^\s&]+", r"\1=<redacted>", cleaned)
    cleaned = re.sub(r"(?i)bearer\s+\S+", "Bearer <redacted>", cleaned)
    cleaned = re.sub(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", "<email>", cleaned)
    cleaned = re.sub(r"[A-Za-z0-9_-]{24,}", "<redacted>", cleaned)
    return cleaned[:limit] or None


def _classify_message(message: Any) -> str | None:
    """Maps known Gemini API error messages to short, secret-free diagnostic labels, falling back to a
    sanitized snippet so unexpected FAILED_PRECONDITION reasons remain diagnosable."""
    text = str(message or "").lower()
    if not text:
        return None
    if "free tier" in text or "billing" in text:
        return "BILLING_OR_FREE_TIER"
    if "location is not supported" in text or "country" in text:
        return "LOCATION_UNSUPPORTED"
    if "api key" in text and ("invalid" in text or "expired" in text or "not valid" in text):
        return "API_KEY_INVALID"
    if "quota" in text or "rate limit" in text:
        return "QUOTA_EXCEEDED"
    if "not found" in text or "not supported for" in text:
        return "MODEL_UNAVAILABLE"
    return _sanitize_error_text(message)


def _reason(exc: Exception) -> str | None:
    """Gemini's error status word (for example INVALID_ARGUMENT or FAILED_PRECONDITION) and, when present, a
    safe machine-readable sub-reason (for example API_KEY_INVALID or LOCATION_UNSUPPORTED). Never echoes the key
    or request text."""
    status = getattr(exc, "status", None)
    detail = None
    details = getattr(exc, "details", None)
    try:
        for item in (details or {}).get("error", {}).get("details", []) or []:
            if isinstance(item, dict) and item.get("reason"):
                detail = str(item["reason"])
                break
    except AttributeError:
        pass
    if not detail:
        msg = getattr(exc, "message", None) or (details or {}).get("error", {}).get("message") if isinstance(details, dict) else getattr(exc, "message", None)
        detail = _classify_message(msg)
    parts = [str(p) for p in (status, detail) if p]
    return "/".join(parts)[:80] or None


@dataclass(frozen=True)
class GenerationUsage:
    """Usage metadata for one successful answer call. Counts are None when Gemini did not return them."""

    model: str
    input_tokens: int | None
    output_tokens: int | None


def _count(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


class GeminiClient:
    def __init__(
        self,
        api_key: str,
        embedding_model: str,
        chat_model: str,
        client: Any | None = None,
    ):
        self._embedding_model = embedding_model
        self._chat_model = chat_model
        # `client` lets tests inject a fake; production builds the SDK client from the key.
        self._client = client if client is not None else genai.Client(
            api_key=api_key,
            http_options=types.HttpOptions(timeout=MODEL_HTTP_TIMEOUT_MS),
        )
        self._slots = asyncio.Semaphore(MAX_CONCURRENT_CALLS)
        # Attempts made by the last call (1, or 2 after a retry). Read by metering; never affects behaviour.
        self.last_attempts = 0

    async def _call(self, label: str, request) -> Any:
        self.last_attempts = 0
        for attempt in (1, 2):
            self.last_attempts = attempt
            try:
                async with self._slots:
                    return await request()
            except genai_errors.APIError as exc:
                code = getattr(exc, "code", None)
                reason = _reason(exc)
                if attempt == 1 and code in RETRY_STATUS:
                    logger.warning("Gemini %s returned HTTP %s (%s); retrying once", label, code, reason or "no reason")
                    await asyncio.sleep(RETRY_DELAY_SECONDS + random.random() * 0.4)
                    continue
                suffix = f" ({reason})" if reason else ""
                # Google's own short message (for example "User location is not supported for the API use."),
                # with keys, tokens, emails and long ids removed. Logged only; never returned to users.
                google_text = _sanitize_error_text(getattr(exc, "message", None), limit=160)
                if google_text:
                    logger.warning("Gemini %s returned HTTP %s; Google says: %s", label, code, google_text)
                raise AIServiceError(f"Gemini {label} returned HTTP {code}{suffix}", status=code, reason=reason) from exc
            except Exception as exc:
                raise AIServiceError(f"Gemini {label} request failed ({type(exc).__name__})") from exc
        raise AIServiceError(f"Gemini {label} request failed")  # not reached: the loop returns or raises

    async def _embed(self, texts: list[str], task_type: str) -> list[list[float]]:
        vectors: list[list[float]] = []
        for start in range(0, len(texts), EMBEDDING_BATCH_SIZE):
            batch = texts[start : start + EMBEDDING_BATCH_SIZE]

            async def request(batch=batch):
                return await self._client.aio.models.embed_content(
                    model=self._embedding_model,
                    contents=batch,
                    config=types.EmbedContentConfig(
                        task_type=task_type,
                        output_dimensionality=EMBEDDING_DIMENSIONS,
                    ),
                )

            response = await self._call("embedding", request)
            embeddings = list(response.embeddings or [])
            if len(embeddings) != len(batch):
                raise AIServiceError("Embedding count does not match input count")
            for item in embeddings:
                values = [float(v) for v in (item.values or [])]
                if len(values) != EMBEDDING_DIMENSIONS:
                    raise AIServiceError(
                        f"Embedding has {len(values)} dimensions, expected {EMBEDDING_DIMENSIONS}"
                    )
                vectors.append(values)
        return vectors

    async def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return await self._embed(texts, DOCUMENT_TASK)

    async def embed_query(self, text: str) -> list[float]:
        [vector] = await self._embed([text], QUERY_TASK)
        return vector

    async def complete_with_usage(self, system: str, user: str) -> tuple[str, GenerationUsage]:
        async def request():
            return await self._client.aio.models.generate_content(
                model=self._chat_model,
                contents=user,
                config=types.GenerateContentConfig(
                    system_instruction=system, temperature=0, max_output_tokens=ANSWER_MAX_OUTPUT_TOKENS
                ),
            )

        response = await self._call("answer", request)
        meta = getattr(response, "usage_metadata", None)
        usage = GenerationUsage(
            model=self._chat_model,
            input_tokens=_count(getattr(meta, "prompt_token_count", None)),
            output_tokens=_count(getattr(meta, "candidates_token_count", None)),
        )
        text = (response.text or "").strip()
        candidates = getattr(response, "candidates", None) or []
        finish = getattr(candidates[0], "finish_reason", None) if candidates else None
        finish_name = str(getattr(finish, "name", finish) or "")
        if not text or (finish_name and finish_name not in ("STOP", "FINISH_REASON_UNSPECIFIED")):
            # Metadata only (never the text): explains an empty or cut-off answer, for example RECITATION.
            logger.warning("Gemini answer finished with %s (text %s, output tokens %s)", finish_name or "no reason",
                           "empty" if not text else "present", usage.output_tokens)
        return text, usage

    async def complete(self, system: str, user: str) -> str:
        text, _ = await self.complete_with_usage(system, user)
        return text

    async def _probe(self, label: str, awaitable) -> tuple[bool, dict[str, Any]]:
        try:
            value = await awaitable
            return True, {"ok": True, "value": value}
        except AIServiceError as exc:
            return False, {"ok": False, "error": str(exc), "status": exc.status, "reason": exc.reason}
        except Exception as exc:
            return False, {"ok": False, "error": f"Gemini {label} check failed ({type(exc).__name__})", "status": None, "reason": None}

    async def test_connection(self) -> dict[str, Any]:
        """Diagnostic to verify Gemini embedding and chat connectivity without exposing the API key."""
        embed_ok, embed_info = await self._probe("embedding", self.embed_query("test connectivity"))
        chat_ok, chat_info = await self._probe(
            "answer",
            self.complete("You are a test system.", "Reply with 'PONG'"),
        )
        if embed_ok and chat_ok:
            return {
                "status": "connected",
                "embedding_model": self._embedding_model,
                "embedding_dimensions": len(embed_info["value"]),
                "chat_model": self._chat_model,
                "sample_response": str(chat_info["value"])[:50],
            }
        embed_detail = {"ok": embed_ok} if embed_ok else embed_info
        chat_detail = {"ok": chat_ok} if chat_ok else chat_info
        return {
            "status": "error",
            "embedding_model": self._embedding_model,
            "chat_model": self._chat_model,
            "embedding": embed_detail,
            "chat": chat_detail,
            "error": embed_info.get("error") or chat_info.get("error"),
        }
