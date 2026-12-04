from uuid import uuid4

import pytest

from app.ai.rag import (
    ABSTAIN_MESSAGE,
    INSUFFICIENT_MARKER,
    answer_question,
    build_user_prompt,
    select_evidence,
)
from tests.fakes import FakeAI

DOC_A = str(uuid4())
DOC_B = str(uuid4())


def _row(doc_id, title, page, similarity, content="policy text"):
    return {
        "chunk_id": str(uuid4()),
        "document_id": doc_id,
        "title": title,
        "page_number": page,
        "content": content,
        "similarity": similarity,
    }


def test_select_evidence_drops_weak_matches_and_sorts_strongest_first():
    rows = [
        _row(DOC_A, "Fee Policy", 2, 0.41),
        _row(DOC_B, "Calendar", 1, 0.12),
        _row(DOC_A, "Fee Policy", 4, 0.66),
    ]

    evidence = select_evidence(rows, min_similarity=0.3, limit=5)

    assert [e.page_number for e in evidence] == [4, 2]


def test_select_evidence_respects_limit():
    rows = [_row(DOC_A, "Fee Policy", i, 0.9 - i * 0.01) for i in range(10)]

    assert len(select_evidence(rows, min_similarity=0.3, limit=3)) == 3


@pytest.mark.asyncio
async def test_no_evidence_abstains_without_calling_the_model():
    generator = FakeAI(reply="should not be used")

    answer = await answer_question("When is the fee deadline?", [], generator)

    assert answer.abstained is True
    assert answer.text == ABSTAIN_MESSAGE
    assert answer.citations == []
    assert generator.completions == []


@pytest.mark.asyncio
async def test_model_reporting_insufficient_evidence_abstains():
    evidence = select_evidence([_row(DOC_A, "Fee Policy", 3, 0.8)], min_similarity=0.3, limit=5)
    generator = FakeAI(reply=INSUFFICIENT_MARKER)

    answer = await answer_question("What is the hostel curfew?", evidence, generator)

    assert answer.abstained is True
    assert answer.citations == []


@pytest.mark.asyncio
async def test_answer_without_citation_markers_abstains():
    evidence = select_evidence([_row(DOC_A, "Fee Policy", 3, 0.8)], min_similarity=0.3, limit=5)
    generator = FakeAI(reply="The fee is due in week two.")

    answer = await answer_question("When is the fee due?", evidence, generator)

    assert answer.abstained is True


@pytest.mark.asyncio
async def test_citations_come_from_retrieved_metadata_only():
    evidence = select_evidence(
        [
            _row(DOC_A, "Fee Policy", 3, 0.8, content="Pay the fee in week two of term."),
            _row(DOC_B, "Calendar", 1, 0.7, content="The calendar lists exams in December."),
        ],
        min_similarity=0.3,
        limit=5,
    )
    generator = FakeAI(reply="Pay in week two [1]. The calendar lists exams [2] and [9].")

    answer = await answer_question("When is the fee due?", evidence, generator)

    assert answer.abstained is False
    assert [(c.title, c.page) for c in answer.citations] == [("Fee Policy", 3), ("Calendar", 1)]
    assert str(answer.citations[0].document_id) == DOC_A


@pytest.mark.asyncio
async def test_prompt_contains_numbered_sources_and_question():
    evidence = select_evidence([_row(DOC_A, "Fee Policy", 3, 0.8, content="Pay by week two.")], 0.3, 5)

    prompt = build_user_prompt("When?", evidence)

    assert "[1] Fee Policy, page 3" in prompt
    assert "Pay by week two." in prompt
    assert prompt.endswith("QUESTION: When?")


# --- Grounding: a claim is shown only when its cited source supports it ----------------------------------

@pytest.mark.asyncio
async def test_a_cited_claim_the_cited_source_does_not_support_is_dropped():
    evidence = select_evidence([_row(DOC_A, "Fee Policy", 3, 0.8, content="Hostel rooms are allocated by lottery.")],
                               min_similarity=0.3, limit=5)
    generator = FakeAI(reply="The fee is due on the first Monday of September [1].")

    answer = await answer_question("When is the fee due?", evidence, generator)

    assert answer.abstained is True
    assert answer.citations == []


@pytest.mark.asyncio
async def test_mixed_answer_keeps_only_supported_claims_and_their_citations():
    evidence = select_evidence(
        [
            _row(DOC_A, "Fee Policy", 3, 0.8, content="Pay the fee in week two of term."),
            _row(DOC_B, "Hostel", 7, 0.7, content="Hostel rooms are allocated by lottery."),
        ],
        min_similarity=0.3,
        limit=5,
    )
    generator = FakeAI(reply="Pay the fee in week two [1]. The hostel fee is a dragon's gold [2].")

    answer = await answer_question("When is the fee due?", evidence, generator)

    assert answer.abstained is False
    assert answer.text == "Pay the fee in week two [1]."
    assert [(c.title, c.page) for c in answer.citations] == [("Fee Policy", 3)]


@pytest.mark.asyncio
async def test_a_long_uncited_claim_is_never_shown():
    evidence = select_evidence([_row(DOC_A, "Fee Policy", 3, 0.8, content="Pay the fee in week two of term.")],
                               min_similarity=0.3, limit=5)
    generator = FakeAI(reply="Pay the fee in week two [1].\nAdditionally the library is open all night without fines.")

    answer = await answer_question("When is the fee due?", evidence, generator)

    assert answer.abstained is False
    assert "library" not in answer.text
    assert [(c.title, c.page) for c in answer.citations] == [("Fee Policy", 3)]



def _leave_evidence():
    from app.ai.rag import Evidence

    doc = uuid4()
    return doc, [
        Evidence(chunk_id=uuid4(), document_id=doc, title="Leave of absence policy", page_number=4,
                 content="Length: A Leave of Absence is granted for one academic term (semester) at a time, "
                         "not exceeding six months.", similarity=0.8),
        Evidence(chunk_id=uuid4(), document_id=doc, title="Library rules", page_number=1,
                 content="Books are issued for fourteen days.", similarity=0.4),
    ]


@pytest.mark.asyncio
async def test_an_empty_model_reply_quotes_only_the_passages_about_the_question():
    """Gemini can stop with no text (finish reason RECITATION) when the answer would repeat a source closely."""
    from app.ai.rag import MATCHED_INTRO

    doc, evidence = _leave_evidence()
    answer = await answer_question("How long can a leave of absence be granted for?", evidence, FakeAI(reply=""))

    assert answer.abstained is False and answer.quoted is True
    assert answer.text.startswith(MATCHED_INTRO)
    assert "not exceeding six months." in answer.text and "fourteen days" not in answer.text
    assert [(c.document_id, c.page) for c in answer.citations] == [(doc, 4)]


@pytest.mark.asyncio
async def test_an_empty_model_reply_with_no_passage_about_the_question_still_abstains():
    _, evidence = _leave_evidence()
    answer = await answer_question("What is the hostel wifi password?", evidence, FakeAI(reply=""))
    assert answer.abstained is True and answer.text == ABSTAIN_MESSAGE


@pytest.mark.asyncio
async def test_insufficient_evidence_still_abstains_even_when_passages_match():
    _, evidence = _leave_evidence()
    answer = await answer_question("How long can a leave of absence be granted for?", evidence,
                                   FakeAI(reply=INSUFFICIENT_MARKER))
    assert answer.abstained is True and answer.quoted is False


@pytest.mark.asyncio
async def test_a_citation_written_after_the_full_stop_stays_with_its_sentence():
    doc, evidence = _leave_evidence()
    reply = "A Leave of Absence is granted for one academic term at a time, not exceeding six months. [1]"
    answer = await answer_question("How long can a leave of absence be granted for?", evidence, FakeAI(reply=reply))

    assert answer.abstained is False and answer.quoted is False
    assert answer.text == "A Leave of Absence is granted for one academic term at a time, not exceeding six months. [1]"
    assert [(c.document_id, c.page) for c in answer.citations] == [(doc, 4)]
