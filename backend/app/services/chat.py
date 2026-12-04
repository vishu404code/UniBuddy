import asyncio
import logging
import re
import time
from dataclasses import dataclass
from uuid import UUID, uuid4

from app.ai.gemini_client import AIServiceError, GeminiClient
from app.ai.rag import (
    MULTI_PART_EVIDENCE,
    Answer,
    Evidence,
    answer_question,
    merge_part_evidence,
    quoted_answer,
    select_evidence,
    split_question_parts,
    word_coverage,
)
from app.schemas.auth import CurrentUser
from app.services.documents import DocumentConflict, DocumentError, DocumentNotFound
from app.services.postgres_client import PostgresClient
from app.services.errors import DataServiceError
from app.services.ai_usage import embedding_model_name, in_background, record_question, record_usage

MAX_TITLE_LENGTH = 60
# Saved as the answer when the AI service fails. It has no citations, so the student can
# still send the question to faculty. The question itself is never lost.
UNAVAILABLE_MESSAGE = (
    "UniBuddy could not check the documents just now. Try again later, "
    "or send this question to faculty."
)
logger = logging.getLogger("unibuddy.chat")

# Bounds. A model call that stalls becomes the visible "could not check" reply after this long, and
# a whole answer that stalls on the database is reported as an error after the deadline.
MODEL_CALL_TIMEOUT_SECONDS = 15.0
ASK_DEADLINE_SECONDS = 30.0

# Answered without searching or calling the model. Greetings and thanks are checked first, so "hello" never waits.
GREETING_MESSAGE = (
    "Hello! Ask me about your courses, university documents, announcements, or student life. "
    "I answer only from approved university documents and show the page I used."
)
THANKS_MESSAGE = "You're welcome. Ask another question any time."
NO_DOCUMENTS_MESSAGE = (
    "No approved university documents are available for your account yet, so I can't answer this from them. "
    "You can send this question to the relevant faculty."
)
GREETINGS = frozenset({
    "hi", "hello", "hey", "hiya", "yo", "hi there", "hello there", "hey there",
    "good morning", "good afternoon", "good evening", "namaste",
})
THANKS = frozenset({"thanks", "thank you", "thanks a lot", "thank you so much", "thx", "ty"})


class AskTimedOut(Exception):
    """The answer did not finish within ASK_DEADLINE_SECONDS. Nothing was answered; the student should retry."""


@dataclass(frozen=True)
class AskResult:
    conversation_id: UUID
    user_message_id: UUID
    assistant_message_id: UUID
    answer: Answer


def _vector_literal(vector: list[float]) -> str:
    return "[" + ",".join(repr(value) for value in vector) + "]"


class _UsageRecordingGenerator:
    """Passes the answer call through and records its usage metadata only: model, outcome, time and token
    counts. No question, answer, user or email is stored. Recording runs in the background and never fails
    or delays the answer."""

    def __init__(self, generator, sb: PostgresClient):
        self._generator = generator
        self._sb = sb

    async def complete(self, system: str, user: str) -> str:
        complete_with_usage = getattr(self._generator, "complete_with_usage", None)
        if complete_with_usage is None:
            return await self._generator.complete(system, user)
        begin = time.perf_counter()
        model = str(getattr(self._generator, "_chat_model", "") or "unknown")
        try:
            text, usage = await complete_with_usage(system, user)
        except AIServiceError as exc:
            in_background(record_usage(
                self._sb, operation="answer", model=model, outcome="failure",
                request_count=max(1, getattr(self._generator, "last_attempts", 1) or 1),
                latency_ms=(time.perf_counter() - begin) * 1000, error_code=_error_code(exc),
            ))
            raise
        in_background(record_usage(
            self._sb,
            operation="answer",
            model=usage.model,
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            latency_ms=(time.perf_counter() - begin) * 1000,
        ))
        return text


def _error_code(exc: Exception) -> str:
    """A short, key-free label for a failed AI call, for example 'HTTP 400 INVALID_ARGUMENT/API_KEY_INVALID'."""
    status = getattr(exc, "status", None)
    reason = getattr(exc, "reason", None)
    if status is None and reason is None:
        return "timeout" if "timed out" in str(exc) else "request_failed"
    return " ".join(str(p) for p in (f"HTTP {status}" if status else None, reason) if p)[:80]


async def _conversation_for_user(sb: PostgresClient, user: CurrentUser, conversation_id: UUID) -> dict:
    rows = await sb.select_service(
        "conversations",
        {"select": "id,user_id", "id": f"eq.{conversation_id}", "user_id": f"eq.{user.id}"},
    )
    if not rows:
        raise DocumentNotFound("Conversation not found")
    return rows[0]


def _normalized_words(question: str) -> str:
    return " ".join(re.findall(r"[a-z]+", question.lower()))


def _greeting(question: str) -> Answer | None:
    phrase = _normalized_words(question)
    if phrase and len(phrase.split()) <= 4:
        if phrase in GREETINGS:
            return Answer(text=GREETING_MESSAGE, citations=[], abstained=False)
        if phrase in THANKS:
            return Answer(text=THANKS_MESSAGE, citations=[], abstained=False)
    return None


async def _has_visible_documents(sb: PostgresClient, access_token: str) -> bool:
    # Row-level security applies: only documents this student may read are returned.
    visible = await sb.select_as_user(
        access_token,
        "documents",
        {"select": "id", "publication_status": "eq.published", "processing_status": "eq.ready", "limit": "1"},
    )
    return bool(visible)


async def _timed(timings: dict[str, float], name: str, awaitable):
    begin = time.perf_counter()
    try:
        return await awaitable
    finally:
        timings[name] = (time.perf_counter() - begin) * 1000


async def _model_call(label: str, awaitable):
    """Bounds one model call. A stalled call is reported as an AI failure, which gets the visible reply."""
    try:
        return await asyncio.wait_for(awaitable, timeout=MODEL_CALL_TIMEOUT_SECONDS)
    except TimeoutError as exc:
        raise AIServiceError(f"Gemini {label} timed out after {MODEL_CALL_TIMEOUT_SECONDS:.0f}s") from exc


# Passages found by exact words only (no meaning score) and announcements are used only when they contain at least
# this share of the question's content words, so a single shared word ("notice", "exam") does not bring in an
# unrelated source.
MIN_WORD_COVERAGE = 0.5
KEYWORD_CANDIDATES = 20
MAX_ANNOUNCEMENT_SOURCES = 2
ANNOUNCEMENT_CHARS = 1500


async def _embed_parts(sb: PostgresClient, ai: GeminiClient, parts: list[str], timings: dict[str, float], meta: dict):
    """Embeds each part of the question. On an AI failure returns None, so the caller searches by exact words."""
    begin = time.perf_counter()
    model = embedding_model_name(ai)
    try:
        vectors = await _timed(timings, "embed_ms", _model_call(
            "embedding", asyncio.gather(*(ai.embed_query(part) for part in parts)),
        ))
    except AIServiceError as exc:
        meta["error_code"] = _error_code(exc)
        logger.warning("Question embedding failed (%s); searching by exact words", meta["error_code"])
        in_background(record_usage(sb, operation="query_embedding", model=model, outcome="failure",
                                   request_count=len(parts), latency_ms=(time.perf_counter() - begin) * 1000,
                                   error_code=meta["error_code"]))
        return None
    in_background(record_usage(sb, operation="query_embedding", model=model, request_count=len(parts),
                               latency_ms=(time.perf_counter() - begin) * 1000))
    return vectors


async def _search_announcements(sb: PostgresClient, access_token: str, question: str) -> list[Evidence]:
    """Announcements the student may read (row rules apply) that are clearly about the question."""
    global _announcement_search_available
    if not _announcement_search_available:
        return []
    try:
        rows = await sb.rpc_as_user(access_token, "search_announcements", {"query_text": question, "match_count": 5})
    except DataServiceError as exc:
        if exc.status_code != 501:
            raise
        logger.warning("announcement search unavailable: apply migration 20261205100000")
        _announcement_search_available = False
        return []
    evidence = []
    for row in rows or []:
        text = f"{row['title']}\n{row.get('body') or ''}"
        if not (row.get("keyword_hit") or word_coverage(question, text) >= MIN_WORD_COVERAGE):
            continue
        evidence.append(Evidence(
            chunk_id=_uuid(row["announcement_id"]), document_id=_uuid(row["announcement_id"]),
            title=row["title"], page_number=None, content=text[:ANNOUNCEMENT_CHARS], similarity=0.0,
            kind="announcement",
        ))
        if len(evidence) >= MAX_ANNOUNCEMENT_SOURCES:
            break
    return evidence


def _uuid(value) -> UUID:
    return value if isinstance(value, UUID) else UUID(str(value))


async def _answer(
    *,
    sb: PostgresClient,
    ai: GeminiClient,
    user: CurrentUser,
    access_token: str,
    question: str,
    conversation_id: UUID,
    user_message_id: UUID,
    top_k: int,
    min_similarity: float,
    timings: dict[str, float],
    started: float,
    meta: dict,
) -> Answer:
    save_question = sb.insert_service(
        "messages",
        [{"id": str(user_message_id), "conversation_id": str(conversation_id), "role": "user", "content": question}],
    )
    quick = _greeting(question)
    if quick is not None:
        await save_question
        meta.update(outcome="quick", search_mode="none")
        return quick

    # The question is saved while it is embedded and the visible documents are checked, so the waits overlap.
    parts = split_question_parts(question)
    save_task = asyncio.ensure_future(save_question)
    try:
        has_docs, vectors = await asyncio.gather(
            _has_visible_documents(sb, access_token),
            _embed_parts(sb, ai, parts, timings, meta),
        )
        await save_task  # the question is always stored before its answer
    except BaseException:
        save_task.cancel()
        raise

    if has_docs:
        mode = "keyword" if vectors is None else ("hybrid" if _hybrid_search_available else "vector")
        chunk_searches = [
            _search_chunks(sb, access_token, None if vectors is None else vectors[i], part, top_k, min_similarity)
            for i, part in enumerate(parts)
        ]
    else:
        mode, chunk_searches = "none", []
    results = await _timed(timings, "match_ms", asyncio.gather(
        _search_announcements(sb, access_token, question), *chunk_searches,
    ))
    announcements, match_rows = results[0], results[1:]
    meta["search_mode"] = mode

    if vectors is None:
        # Exact-word passages carry no meaning score: check both title and content, keep those clearly about their
        # part of the question, and rank higher-coverage matches first before slicing to top_k.
        filtered_parts = []
        for part, rows in zip(parts, match_rows):
            scored = []
            for r in rows:
                content_cov = word_coverage(part, r["content"])
                searchable = f"{r.get('title') or ''} {r['content']}"
                cov = word_coverage(part, searchable)
                if r.get("keyword_hit") or (content_cov > 0 and cov >= MIN_WORD_COVERAGE):
                    scored.append(((bool(r.get("keyword_hit")), content_cov, cov, float(r.get("score") or 0.0)), r))
            scored.sort(key=lambda item: item[0], reverse=True)
            filtered_parts.append([r for _, r in scored])
        per_part = [select_evidence(rows, min_similarity=-1.0, limit=top_k) for rows in filtered_parts]
    else:
        per_part = [select_evidence(rows, min_similarity=min_similarity, limit=top_k) for rows in match_rows]
    if not per_part:
        documents = []
    elif len(per_part) == 1:
        documents = per_part[0]
    else:
        documents = merge_part_evidence(per_part, limit=MULTI_PART_EVIDENCE)
    evidence = documents + announcements
    meta.update(evidence_count=len(evidence), announcement_sources=len(announcements))

    if not evidence:
        if not has_docs:
            meta["outcome"] = "no_documents"
            return Answer(text=NO_DOCUMENTS_MESSAGE, citations=[], abstained=True)
        if vectors is None:
            # Nothing found by exact words, and the meaning search could not run: an honest "could not check".
            raise AIServiceError(f"embedding failed and no exact-word match ({meta.get('error_code')})")

    try:
        answer = await _timed(timings, "answer_ms", _model_call(
            "answer", answer_question(question, evidence, _UsageRecordingGenerator(ai, sb)),
        ))
    except AIServiceError as exc:
        if not evidence:
            raise
        # The passages were found without the model, so the student still gets them, quoted and cited. The failure
        # stays visible: it is logged, the answer call is recorded as a failure, and the event's error_code says so.
        logger.warning("Answer model failed; quoting %d matching passages instead: %s", len(evidence), exc)
        meta["error_code"] = f"quoted after {_error_code(exc)}"[:80]
        answer = quoted_answer(evidence)
    if answer.quoted and "error_code" not in meta:
        meta["error_code"] = "quoted: model reply not usable"
    meta.update(outcome="refused" if answer.abstained else "answered", citation_count=len(answer.citations))
    # Counts and durations only, never the question or the answer.
    logger.info(
        "answer: mode=%s evidence=%d announcements=%d citations=%d abstained=%s total_ms=%d embed_ms=%d match_ms=%d answer_ms=%d",
        mode, len(evidence), len(announcements), len(answer.citations), answer.abstained,
        (time.perf_counter() - started) * 1000, timings.get("embed_ms", 0), timings.get("match_ms", 0),
        timings.get("answer_ms", 0),
    )
    return answer


_hybrid_search_available = True
_announcement_search_available = True
_text_search_available = True


async def _search_chunks(sb: PostgresClient, access_token: str, vector, text: str, top_k: int, min_similarity: float):
    """Hybrid search (meaning + exact words) when the database has it, else vector-only search. Without a vector
    (the question could not be embedded) the search uses exact words only. Row rules apply in every case."""
    global _hybrid_search_available, _text_search_available
    if vector is None:
        if not _text_search_available:
            return []
        try:
            # Request a broader candidate window (capped at 20 by SQL) so generic-word matches don't crowd out
            # high-coverage chunks before Python filters and ranks them.
            return await sb.rpc_as_user(access_token, "search_document_chunks_text",
                                        {"query_text": text, "match_count": max(top_k, KEYWORD_CANDIDATES)})
        except DataServiceError as exc:
            if exc.status_code != 501:
                raise
            logger.warning("exact-word search unavailable: apply migration 20261205100000")
            _text_search_available = False
            return []
    if _hybrid_search_available:
        try:
            return await sb.rpc_as_user(
                access_token,
                "search_document_chunks",
                {"query_embedding": _vector_literal(vector), "query_text": text,
                 "match_count": top_k, "min_similarity": min_similarity},
            )
        except DataServiceError as exc:
            if exc.status_code != 501:
                raise
            logger.warning("hybrid search unavailable, using vector search: apply migration 20261204120000")
            _hybrid_search_available = False
    return await sb.rpc_as_user(
        access_token,
        "match_document_chunks",
        {"query_embedding": _vector_literal(vector), "match_count": top_k, "min_similarity": min_similarity},
    )


async def ask_question(
    *,
    sb: PostgresClient,
    ai: GeminiClient,
    user: CurrentUser,
    access_token: str,
    question: str,
    conversation_id: UUID | None,
    top_k: int,
    min_similarity: float,
    replace_message_id: UUID | None = None,
) -> AskResult:
    question = question.strip()
    if not question:
        raise DocumentError("Question must not be empty")

    if replace_message_id is not None:
        if conversation_id is None:
            raise DocumentError("An edited question needs its conversation")
        await _conversation_for_user(sb, user, conversation_id)
        await _drop_from_message(sb, conversation_id, replace_message_id)
    elif conversation_id is None:
        conversation_id = uuid4()
        await sb.insert_service(
            "conversations",
            [{"id": str(conversation_id), "user_id": str(user.id), "title": question[:MAX_TITLE_LENGTH]}],
        )
    else:
        await _conversation_for_user(sb, user, conversation_id)

    user_message_id = uuid4()
    timings: dict[str, float] = {}
    meta: dict = {}
    started = time.perf_counter()

    def record(outcome: str) -> None:
        in_background(record_question(
            sb, outcome=outcome, search_mode=meta.get("search_mode"),
            latency_ms=(time.perf_counter() - started) * 1000, evidence_count=meta.get("evidence_count"),
            citation_count=meta.get("citation_count"), announcement_sources=meta.get("announcement_sources"),
            error_code=meta.get("error_code"),
        ))

    try:
        async with asyncio.timeout(ASK_DEADLINE_SECONDS):
            try:
                answer = await _answer(
                    sb=sb, ai=ai, user=user, access_token=access_token, question=question,
                    conversation_id=conversation_id, user_message_id=user_message_id,
                    top_k=top_k, min_similarity=min_similarity, timings=timings, started=started, meta=meta,
                )
            except AIServiceError as exc:
                logger.warning("Question %s could not be answered: %s", user_message_id, exc)
                meta.setdefault("error_code", _error_code(exc))
                meta["outcome"] = "ai_error"
                answer = Answer(text=UNAVAILABLE_MESSAGE, citations=[], abstained=True)
    except TimeoutError as exc:
        logger.warning("Question %s passed the %.0fs answer deadline", user_message_id, ASK_DEADLINE_SECONDS)
        meta["error_code"] = "deadline"
        record("timeout")
        raise AskTimedOut("The answer took too long. Please try again.") from exc

    assistant_message_id = uuid4()
    await sb.insert_service(
        "messages",
        [
            {
                "id": str(assistant_message_id),
                "conversation_id": str(conversation_id),
                "role": "assistant",
                "content": answer.text,
                "citations": [_citation_json(c) for c in answer.citations],
            }
        ],
    )
    record(meta.get("outcome", "answered"))
    return AskResult(
        conversation_id=conversation_id,
        user_message_id=user_message_id,
        assistant_message_id=assistant_message_id,
        answer=answer,
    )


def _citation_json(c) -> dict:
    if getattr(c, "kind", "document") == "announcement":
        return {"announcement_id": str(c.document_id), "title": c.title, "page": None, "kind": "announcement"}
    return {"document_id": str(c.document_id), "title": c.title, "page": c.page}


async def _drop_from_message(sb: PostgresClient, conversation_id: UUID, message_id: UUID) -> None:
    """Removes an edited question and everything after it in the same conversation, so the history the
    next answer sees (and the student sees) matches the edited question. The conversation's ownership is
    checked by the caller; the message must be a question in that conversation."""
    rows = await sb.select_service(
        "messages",
        {"select": "id,role,created_at", "id": f"eq.{message_id}", "conversation_id": f"eq.{conversation_id}"},
    )
    if not rows or rows[0]["role"] != "user":
        raise DocumentNotFound("The question to edit was not found in this conversation")
    created_at = rows[0]["created_at"]
    stamp = created_at.isoformat() if hasattr(created_at, "isoformat") else str(created_at)
    await sb.delete_service("messages", {"conversation_id": f"eq.{conversation_id}", "created_at": f"gte.{stamp}"})


async def forward_message_to_faculty(
    *,
    sb: PostgresClient,
    user: CurrentUser,
    message_id: UUID,
    department_id: UUID | None,
    priority: str,
    description: str | None,
) -> dict:
    if user.campus_id is None:
        raise DocumentError("Your account has no campus assigned")

    rows = await sb.select_service(
        "messages",
        {"select": "id,role,content,conversation_id", "id": f"eq.{message_id}"},
    )
    if not rows:
        raise DocumentNotFound("Message not found")
    message = rows[0]
    await _conversation_for_user(sb, user, UUID(str(message["conversation_id"])))

    if message["role"] != "user":
        raise DocumentError("Only a student question can be forwarded")

    existing = await sb.select_service(
        "tickets",
        {"select": "id,ticket_number", "source_message_id": f"eq.{message_id}"},
    )
    if existing:
        raise DocumentConflict(f"This question was already forwarded as {existing[0]['ticket_number']}")

    # No department is allowed. The ticket then goes to the campus queue, which Authority can see.
    if department_id is not None:
        department = await sb.select_service(
            "departments",
            {"select": "id", "id": f"eq.{department_id}", "campus_id": f"eq.{user.campus_id}"},
        )
        if not department:
            raise DocumentError("Department does not belong to your campus")

    question = message["content"]
    ticket_id = uuid4()
    try:
        await sb.insert_service(
            "tickets",
            [
                {
                    "id": str(ticket_id),
                    "student_id": str(user.id),
                    "campus_id": str(user.campus_id),
                    "department_id": str(department_id) if department_id is not None else None,
                    "subject": question[:120],
                    "question": question,
                    "description": description,
                    "priority": priority,
                    "status": "submitted",
                    "source_message_id": str(message_id),
                }
            ],
        )
    except DataServiceError as exc:
        if exc.status_code == 409:
            raise DocumentConflict("This question was already forwarded to faculty") from exc
        raise
    ticket = (await sb.select_service(
        "tickets",
        {"select": "id,ticket_number,status", "id": f"eq.{ticket_id}"},
    ))[0]
    await sb.insert_service(
        "notifications",
        [
            {
                "id": str(uuid4()),
                "user_id": str(user.id),
                "text": f"Your question was sent to faculty as ticket {ticket['ticket_number']}.",
                "ticket_id": str(ticket_id),
            }
        ],
    )
    return ticket
