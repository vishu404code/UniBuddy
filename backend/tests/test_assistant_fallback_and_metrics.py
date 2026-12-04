"""Regression tests for the 4 Dec 2026 audit.

* Every question failed with "could not check the documents" because Gemini's embedding call returned HTTP 400.
  Documents can now still answer by exact words; the honest error is kept when nothing matches.
* Announcements are searched and cited (only when clearly about the question).
* Each question's outcome and each Gemini call's result are recorded as metadata only, without text, and tokens are
  never counted for failed calls.
* Gemini calls retry once on temporary errors (429/5xx) and never on request/key errors (400).
"""

from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.ai import gemini_client
from app.ai.gemini_client import AIServiceError, GeminiClient
from app.ai.rag import QUOTED_INTRO, Evidence, quoted_answer, word_coverage
from app.schemas.auth import CurrentUser
from app.services.ai_usage import drain
from app.services.chat import UNAVAILABLE_MESSAGE, ask_question
from tests.fakes import FakeAI, FakeDataClient, add_ready_document

QUESTION = "How many days of leave of absence are allowed?"
LEAVE_TEXT = "Students may take a leave of absence of up to 30 days per semester with approval."


def _student():
    return CurrentUser(id=uuid4(), email="s@example.test", full_name="S", role="student",
                       campus_id=uuid4(), department_id=None)


class _BrokenEmbeddingAI(FakeAI):
    async def embed_query(self, text):
        raise AIServiceError("Gemini embedding returned HTTP 400 (INVALID_ARGUMENT/API_KEY_INVALID)",
                             status=400, reason="INVALID_ARGUMENT/API_KEY_INVALID")


class _UsageAI(FakeAI):
    """Answers with token counts, like the real client."""

    _chat_model = "chat-model"

    async def complete_with_usage(self, system, user):
        self.completions.append((system, user))
        return self.reply, gemini_client.GenerationUsage(model="chat-model", input_tokens=50, output_tokens=9)


class _FailingAnswerAI(FakeAI):
    _chat_model = "chat-model"
    last_attempts = 2

    async def complete_with_usage(self, system, user):
        raise AIServiceError("Gemini answer returned HTTP 503", status=503, reason="UNAVAILABLE")


def _chunk(content=LEAVE_TEXT, keyword_hit=False):
    return {"chunk_id": str(uuid4()), "document_id": str(uuid4()), "title": "Leave of absence policy",
            "page_number": 2, "content": content, "similarity": 0.0, "keyword_hit": keyword_hit, "score": 1.5}


async def _ask(sb, ai, question=QUESTION):
    result = await ask_question(sb=sb, ai=ai, user=_student(), access_token="student-token", question=question,
                                conversation_id=None, top_k=5, min_similarity=0.3)
    await drain()
    return result


@pytest.mark.asyncio
async def test_failed_embedding_still_answers_from_documents_by_exact_words():
    sb = FakeDataClient()
    add_ready_document(sb)
    sb.rpc_responses["search_document_chunks_text"] = [_chunk()]
    ai = _BrokenEmbeddingAI(reply="Up to 30 days of leave of absence per semester are allowed [1].")

    result = await _ask(sb, ai)

    assert result.answer.abstained is False
    assert result.answer.text != UNAVAILABLE_MESSAGE
    assert [c.title for c in result.answer.citations] == ["Leave of absence policy"]
    assert [call[1] for call in sb.rpc_calls] == ["search_document_chunks_text"]
    [event] = sb.tables["assistant_question_events"]
    assert event["outcome"] == "answered" and event["search_mode"] == "keyword"
    assert event["error_code"] == "HTTP 400 INVALID_ARGUMENT/API_KEY_INVALID"


@pytest.mark.asyncio
async def test_failed_embedding_with_no_exact_word_match_says_it_could_not_check():
    sb = FakeDataClient()
    add_ready_document(sb)
    sb.rpc_responses["search_document_chunks_text"] = [_chunk(content="Library opening hours are 9 to 5.")]
    ai = _BrokenEmbeddingAI(reply="should not be used")

    result = await _ask(sb, ai)

    assert result.answer.text == UNAVAILABLE_MESSAGE and result.answer.abstained is True
    assert ai.completions == []  # the unrelated passage was not sent to the model
    [event] = sb.tables["assistant_question_events"]
    assert event["outcome"] == "ai_error"
    failed = [r for r in sb.tables["ai_usage_events"] if r["outcome"] == "failure"]
    assert [r["operation"] for r in failed] == ["query_embedding"]
    assert failed[0]["input_tokens"] is None and failed[0]["output_tokens"] is None


@pytest.mark.asyncio
async def test_a_relevant_announcement_is_cited_as_an_announcement():
    sb = FakeDataClient()
    add_ready_document(sb)
    sb.rpc_rows = []  # no document passage matches
    announcement_id = uuid4()
    sb.rpc_responses["search_announcements"] = [
        {"announcement_id": str(announcement_id), "title": "Mid-semester exam schedule",
         "body": "Mid-semester exams start on 12 December in the main hall.", "category": "Exams",
         "keyword_hit": True, "score": 0.9},
    ]
    ai = _UsageAI(reply="Mid-semester exams start on 12 December in the main hall [1].")

    result = await _ask(sb, ai, "When do the mid-semester exams start?")

    assert result.answer.abstained is False
    [citation] = result.answer.citations
    assert citation.kind == "announcement" and citation.document_id == announcement_id
    [saved] = [m for m in sb.tables["messages"] if m["role"] == "assistant"]
    assert saved["citations"] == [{"announcement_id": str(announcement_id), "title": "Mid-semester exam schedule",
                                   "page": None, "kind": "announcement"}]
    assert "Announcement: Mid-semester exam schedule" in ai.completions[0][1]


@pytest.mark.asyncio
async def test_an_unrelated_announcement_is_not_used():
    sb = FakeDataClient()
    add_ready_document(sb)
    sb.rpc_rows = []
    sb.rpc_responses["search_announcements"] = [
        {"announcement_id": str(uuid4()), "title": "Sports day notice", "body": "Sports day is on Friday.",
         "category": "Notice", "keyword_hit": False, "score": 0.4},
    ]
    ai = _UsageAI(reply="should not be used")

    result = await _ask(sb, ai, "What is the notice period for hostel withdrawal fees?")

    assert result.answer.abstained is True
    assert ai.completions == []
    [event] = sb.tables["assistant_question_events"]
    assert event["outcome"] == "refused" and event["evidence_count"] == 0


@pytest.mark.asyncio
async def test_question_metrics_hold_no_text_and_answer_tokens_come_from_successes_only():
    sb = FakeDataClient()
    add_ready_document(sb)
    sb.rpc_rows = [dict(_chunk(), similarity=0.8)]
    await _ask(sb, _UsageAI(reply="Up to 30 days of leave of absence per semester are allowed [1]."))

    [event] = sb.tables["assistant_question_events"]
    assert "leave" not in repr(event).lower() and "days" not in repr(event).lower()
    assert set(event) <= {"id", "outcome", "search_mode", "latency_ms", "evidence_count", "citation_count",
                          "announcement_sources", "error_code", "created_at"}
    [answer_usage] = [r for r in sb.tables["ai_usage_events"] if r["operation"] == "answer"]
    assert answer_usage["outcome"] == "success" and answer_usage["input_tokens"] == 50


@pytest.mark.asyncio
async def test_a_failed_answer_call_is_recorded_as_a_failure_without_tokens():
    sb = FakeDataClient()
    add_ready_document(sb)
    sb.rpc_rows = [dict(_chunk(), similarity=0.8)]

    result = await _ask(sb, _FailingAnswerAI())

    # The passage was already found, so it is quoted with its citation instead of "could not check".
    assert result.answer.abstained is False
    assert result.answer.text.startswith(QUOTED_INTRO) and LEAVE_TEXT in result.answer.text
    [event] = sb.tables["assistant_question_events"]
    assert event["outcome"] == "answered" and event["error_code"] == "quoted after HTTP 503 UNAVAILABLE"
    [usage] = [r for r in sb.tables["ai_usage_events"] if r["operation"] == "answer"]
    assert usage["outcome"] == "failure" and usage["request_count"] == 2  # the first try and the retry
    assert usage["input_tokens"] is None and usage["output_tokens"] is None
    assert usage["error_code"] == "HTTP 503 UNAVAILABLE"


def test_word_coverage_matches_word_forms_and_ignores_stopwords():
    assert word_coverage("leave of absence policies", "The leave of absence policy says") == 1.0
    assert word_coverage("hostel withdrawal fees", "Sports day is on Friday") == 0.0


class _APIError(gemini_client.genai_errors.APIError):
    def __init__(self, code, status):
        Exception.__init__(self, f"{code} {status}")
        self.code = code
        self.status = status
        self.details = {"error": {"details": [{"reason": "API_KEY_INVALID"}]}} if code == 400 else {}


def _client_failing_with(codes, monkeypatch):
    monkeypatch.setattr(gemini_client, "RETRY_DELAY_SECONDS", 0)
    calls = []

    async def embed_content(**kwargs):
        calls.append(kwargs["model"])
        code, status = codes[min(len(calls) - 1, len(codes) - 1)]
        if code is None:
            return SimpleNamespace(embeddings=[SimpleNamespace(values=[0.1] * gemini_client.EMBEDDING_DIMENSIONS)])
        raise _APIError(code, status)

    fake = SimpleNamespace(aio=SimpleNamespace(models=SimpleNamespace(embed_content=embed_content)))
    return GeminiClient(api_key="unused", embedding_model="emb", chat_model="chat", client=fake), calls


@pytest.mark.asyncio
async def test_gemini_retries_once_on_a_temporary_error(monkeypatch):
    client, calls = _client_failing_with([(503, "UNAVAILABLE"), (None, None)], monkeypatch)
    vector = await client.embed_query("q")
    assert len(vector) == gemini_client.EMBEDDING_DIMENSIONS and len(calls) == 2


@pytest.mark.asyncio
async def test_gemini_does_not_retry_a_key_or_request_error_and_names_it(monkeypatch):
    client, calls = _client_failing_with([(400, "INVALID_ARGUMENT")], monkeypatch)
    with pytest.raises(AIServiceError) as raised:
        await client.embed_query("q")
    assert len(calls) == 1
    assert raised.value.status == 400 and raised.value.reason == "INVALID_ARGUMENT/API_KEY_INVALID"
    assert "unused" not in str(raised.value)  # the key never appears in the error


@pytest.mark.asyncio
async def test_keyword_fallback_ignores_filler_words_matches_title_and_uses_broad_candidate_window():
    sb = FakeDataClient()
    add_ready_document(sb)
    noisy = [
        {"chunk_id": str(uuid4()), "document_id": str(uuid4()), "title": "General Notice",
         "page_number": 1, "content": "Please explain university rules and student information.",
         "similarity": 0.0, "keyword_hit": False, "score": 2.0}
        for _ in range(5)
    ]
    target_doc_id = str(uuid4())
    target = {
        "chunk_id": str(uuid4()), "document_id": target_doc_id, "title": "Buildguard AI.",
        "page_number": 1, "content": "Buildguard detects structural defects automatically using computer vision.",
        "similarity": 0.0, "keyword_hit": False, "score": 0.5,
    }
    sb.rpc_responses["search_document_chunks_text"] = [*noisy, target]
    ai = _BrokenEmbeddingAI(reply="Buildguard AI detects structural defects automatically [1].")

    result = await _ask(sb, ai, "Please explain how Buildguard AI works")

    assert result.answer.abstained is False
    assert [c.title for c in result.answer.citations] == ["Buildguard AI."]
    assert sb.rpc_calls[0][2]["match_count"] >= 20


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("raw_message", "expected_reason"),
    [
        ("User location is not supported for the API use.", "FAILED_PRECONDITION/LOCATION_UNSUPPORTED"),
        ("Gemini API free tier is not available in your country. Please enable billing.", "FAILED_PRECONDITION/BILLING_OR_FREE_TIER"),
        ("Project terms of service not accepted for key AIzaSySecretKeyValue1234567890", "FAILED_PRECONDITION/Project terms of service not accepted for key <redacted>"),
    ],
)
async def test_failed_precondition_message_is_classified_safely(raw_message, expected_reason):
    class _PrecondError(gemini_client.genai_errors.APIError):
        def __init__(self, msg):
            Exception.__init__(self, msg)
            self.code = 400
            self.status = "FAILED_PRECONDITION"
            self.message = msg
            self.details = {"error": {"message": msg, "status": "FAILED_PRECONDITION"}}

    async def embed_content(**_kwargs):
        raise _PrecondError(raw_message)

    fake = SimpleNamespace(aio=SimpleNamespace(models=SimpleNamespace(embed_content=embed_content)))
    client = GeminiClient(api_key="secret-should-not-appear", embedding_model="emb", chat_model="chat", client=fake)
    with pytest.raises(AIServiceError) as raised:
        await client.embed_query("q")
    assert raised.value.reason == expected_reason
    assert "secret-should-not-appear" not in str(raised.value)


class _AllGeminiDownAI(_BrokenEmbeddingAI):
    """Both Gemini calls fail, as production saw on 4-5 Dec 2026 (HTTP 400 FAILED_PRECONDITION)."""

    _chat_model = "chat-model"

    async def complete_with_usage(self, system, user):
        raise AIServiceError("Gemini answer returned HTTP 400", status=400, reason="FAILED_PRECONDITION/LOCATION_UNSUPPORTED")


@pytest.mark.asyncio
async def test_with_gemini_fully_down_a_matching_passage_is_quoted_unaltered_with_its_page():
    sb = FakeDataClient()
    add_ready_document(sb)
    row = _chunk(keyword_hit=True)
    sb.rpc_responses["search_document_chunks_text"] = [row]

    result = await _ask(sb, _AllGeminiDownAI())

    assert result.answer.abstained is False
    assert result.answer.text == f'{QUOTED_INTRO}\n- "{LEAVE_TEXT}" [1]'
    [citation] = result.answer.citations
    assert (str(citation.document_id), citation.title, citation.page) == (row["document_id"], "Leave of absence policy", 2)
    [saved] = [m for m in sb.tables["messages"] if m["role"] == "assistant"]
    assert saved["content"] == result.answer.text and saved["citations"][0]["page"] == 2
    [event] = sb.tables["assistant_question_events"]
    assert event["search_mode"] == "keyword" and event["citation_count"] == 1
    assert event["error_code"] == "quoted after HTTP 400 FAILED_PRECONDITION/LOCATION_UNSUPPORTED"
    failed = sorted(r["operation"] for r in sb.tables["ai_usage_events"] if r["outcome"] == "failure")
    assert failed == ["answer", "query_embedding"]  # both Gemini failures are still counted


@pytest.mark.asyncio
async def test_with_gemini_fully_down_an_unrelated_passage_is_not_quoted():
    sb = FakeDataClient()
    add_ready_document(sb)
    sb.rpc_responses["search_document_chunks_text"] = [_chunk(content="Library opening hours are 9 to 5.")]

    result = await _ask(sb, _AllGeminiDownAI())

    assert result.answer.text == UNAVAILABLE_MESSAGE and result.answer.abstained is True
    assert result.answer.citations == []


@pytest.mark.asyncio
async def test_with_gemini_fully_down_a_relevant_announcement_is_quoted_as_an_announcement():
    sb = FakeDataClient()
    add_ready_document(sb)
    sb.rpc_responses["search_document_chunks_text"] = []
    announcement_id = uuid4()
    sb.rpc_responses["search_announcements"] = [
        {"announcement_id": str(announcement_id), "title": "Mid-semester exam schedule",
         "body": "Mid-semester exams start on 12 December in the main hall.", "category": "Exams",
         "keyword_hit": True, "score": 0.9},
    ]

    result = await _ask(sb, _AllGeminiDownAI(), "When do the mid-semester exams start?")

    assert "Mid-semester exams start on 12 December in the main hall." in result.answer.text
    [citation] = result.answer.citations
    assert citation.kind == "announcement" and citation.document_id == announcement_id


def test_quoted_answer_trims_long_passages_shares_a_citation_per_page_and_caps_at_three():
    doc = uuid4()

    def ev(text, page):
        return Evidence(chunk_id=uuid4(), document_id=doc, title="Policy", page_number=page, content=text,
                        similarity=0.0)

    answer = quoted_answer([ev("word " * 400, 1), ev("Second  passage\non page one.", 1), ev("Third.", 2),
                            ev("Fourth.", 3)])
    lines = answer.text.split("\n")
    assert lines[0] == QUOTED_INTRO and len(lines) == 4 and "Fourth." not in answer.text
    assert len(lines[1]) < 470 and lines[1].endswith(' …" [1]')
    assert lines[2] == '- "Second passage on page one." [1]'  # only whitespace is normalised
    assert lines[3] == '- "Third." [2]'
    assert [(c.title, c.page) for c in answer.citations] == [("Policy", 1), ("Policy", 2)]
    assert quoted_answer([]).abstained is True



@pytest.mark.asyncio
async def test_an_empty_model_reply_is_recorded_as_quoted_in_the_question_event():
    sb = FakeDataClient()
    add_ready_document(sb)
    sb.rpc_rows = [dict(_chunk(), similarity=0.8)]

    result = await _ask(sb, _UsageAI(reply=""))

    assert result.answer.quoted is True and LEAVE_TEXT in result.answer.text
    [event] = sb.tables["assistant_question_events"]
    assert event["outcome"] == "answered" and event["error_code"] == "quoted: model reply not usable"
