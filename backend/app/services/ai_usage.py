"""Usage metadata for model calls: one row per call.

A row holds when the call happened, which operation it was, the model name, the request count, and the token
counts the model returned (NULL when it did not return them). It never holds a question, an answer, a
transcript, a user id or an email. A failure to record never fails the caller.
"""

import asyncio
import logging
from typing import Any
from uuid import uuid4

logger = logging.getLogger("unibuddy.ai_usage")

OPERATIONS = frozenset({"answer", "summary", "query_embedding", "document_embedding"})


async def record_usage(
    sb: Any,
    *,
    operation: str,
    model: str,
    request_count: int = 1,
    input_tokens: int | None = None,
    output_tokens: int | None = None,
    outcome: str = "success",
    latency_ms: float | None = None,
    error_code: str | None = None,
) -> None:
    if operation not in OPERATIONS:
        raise ValueError(f"unknown AI usage operation: {operation}")
    if outcome not in ("success", "failure"):
        raise ValueError(f"unknown AI usage outcome: {outcome}")
    row = {
        "id": str(uuid4()),
        "operation": operation,
        "model": model or "unknown",
        "request_count": request_count,
        # Tokens are counted from successful calls only; a failed call has none to count.
        "input_tokens": input_tokens if outcome == "success" else None,
        "output_tokens": output_tokens if outcome == "success" else None,
    }
    # The columns below come with migration 20261205100000. Before it, the row is written without them.
    if _extended_columns:
        row |= {"outcome": outcome, "latency_ms": round(latency_ms) if latency_ms is not None else None,
                "error_code": (error_code or None) and error_code[:80]}
    elif outcome != "success":
        return  # the old table cannot tell a failure from a success, so a failure is not written as one
    try:
        await sb.insert_service("ai_usage_events", [row])
    except Exception:  # noqa: BLE001 - metering must never fail the answer, summary or embedding it describes
        if _extended_columns and outcome == "success":
            # Probably a database without migration 20261205100000: write the basic row so usage is not lost.
            basic = {k: row[k] for k in ("id", "operation", "model", "request_count", "input_tokens", "output_tokens")}
            try:
                await sb.insert_service("ai_usage_events", [basic])
                return
            except Exception:  # noqa: BLE001
                pass
        logger.warning("AI usage metadata could not be recorded (%s)", operation)


_extended_columns = True
_pending: set[asyncio.Task] = set()


def in_background(awaitable) -> None:
    """Runs a metering write without making the student wait for it. A reference is kept until it finishes."""
    task = asyncio.ensure_future(awaitable)
    _pending.add(task)
    task.add_done_callback(_pending.discard)


async def drain() -> None:
    """Waits for metering writes still running (used at shutdown and by tests)."""
    while _pending:
        await asyncio.gather(*list(_pending), return_exceptions=True)


async def record_question(sb: Any, **fields: Any) -> None:
    """One row per student question: outcome, duration and counts only. Never the text, user or conversation."""
    row = {"id": str(uuid4())} | {k: v for k, v in fields.items() if v is not None}
    if "latency_ms" in row:
        row["latency_ms"] = round(row["latency_ms"])
    if row.get("error_code"):
        row["error_code"] = str(row["error_code"])[:80]
    try:
        await sb.insert_service("assistant_question_events", [row])
    except Exception:  # noqa: BLE001 - metering must never fail the answer it describes
        logger.warning("question outcome could not be recorded")


def embedding_model_name(ai: Any) -> str:
    return str(getattr(ai, "_embedding_model", "") or "unknown")
