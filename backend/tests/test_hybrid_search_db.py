"""Hybrid document search on the real PostgreSQL function (migration 20261204120000). Needs TEST_DATABASE_URL."""

import math
import os
from uuid import uuid4

import psycopg
import pytest

from app.auth.session import issue_session_token
from app.services.postgres_client import PostgresClient

DSN = os.environ.get("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not DSN, reason="TEST_DATABASE_URL is not set")
SECRET = "hybrid-search-test-secret-with-more-than-32-chars"
DIM = 1536


def _vec(**weights):
    """A unit vector with the given weights on axes a (0) and b (1)."""
    v = [0.0] * DIM
    v[0], v[1] = weights.get("a", 0.0), weights.get("b", 0.0)
    norm = math.sqrt(sum(x * x for x in v)) or 1.0
    return "[" + ",".join(f"{x / norm:.6f}" for x in v) + "]"


def _owner(sql, params=()):
    with psycopg.connect(DSN) as conn:
        conn.execute(sql, params)
        conn.commit()


@pytest.fixture
def world():
    campus, other_campus = uuid4(), uuid4()
    for c in (campus, other_campus):
        _owner("insert into public.campuses (id, name, code) values (%s, %s, %s)", (c, f"T {c}", f"t-{c.hex[:10]}"))
    people = {}
    for name, role, c in (("author", "authority", campus), ("student", "student", campus),
                          ("outsider", "student", other_campus)):
        uid = uuid4()
        _owner("insert into public.account_identities (id, email) values (%s, %s)", (uid, f"{uid.hex}@example.test"))
        _owner("insert into public.profiles (id, email, role, campus_id) values (%s, %s, %s, %s)",
               (uid, f"{uid.hex}@example.test", role, c))
        people[name] = uid
    doc = uuid4()
    _owner("""insert into public.documents (id, title, storage_path, uploaded_by, scope, visibility, campus_id,
                                            processing_status, publication_status)
              values (%s, 'Exam Rules', %s, %s, 'campus', 'public_students', %s, 'ready', 'published')""",
           (doc, f"{campus}/{doc}.pdf", people["author"], campus))
    chunks = {
        # Close in meaning, no shared words.
        "meaning": ("Students sit their end-term papers in the main hall.", _vec(a=1.0)),
        # Contains the exact words, a little below the meaning bar (similarity 0.25 with min 0.3).
        "words": ("Form CS-301 must be handed to the registrar before the exam.", _vec(a=0.25, b=math.sqrt(1 - 0.0625))),
        # Contains the words but unrelated in meaning (similarity 0): must not be used as evidence.
        "noise": ("Registrar form CS-301 appears in the canteen menu list.", _vec(b=1.0)),
    }
    for index, (text, emb) in enumerate(chunks.values()):
        _owner("insert into public.document_chunks (document_id, chunk_index, page_number, content, embedding) "
               "values (%s, %s, %s, %s, %s::vector)", (doc, index, index + 1, text, emb))
    return {"people": people, "chunks": chunks}


async def _search(user_id, text, min_similarity=0.3):
    pg = PostgresClient(DSN, SECRET)
    token = issue_session_token(user_id, SECRET)
    return await pg.rpc_as_user(token, "search_document_chunks", {
        "query_embedding": _vec(a=1.0), "query_text": text, "match_count": 5, "min_similarity": min_similarity})


@pytest.mark.asyncio
async def test_exact_words_find_a_passage_that_vector_search_alone_drops(world):
    rows = await _search(world["people"]["student"], "registrar form CS-301")
    texts = [r["content"] for r in rows]
    assert world["chunks"]["meaning"][0] in texts
    assert world["chunks"]["words"][0] in texts
    words = next(r for r in rows if r["content"] == world["chunks"]["words"][0])
    assert words["keyword_hit"] is True and words["similarity"] < 0.3
    # A passage that only shares words, with no closeness in meaning, is never evidence.
    assert world["chunks"]["noise"][0] not in texts


@pytest.mark.asyncio
async def test_without_matching_words_only_close_passages_are_returned(world):
    rows = await _search(world["people"]["student"], "where are exams held")
    assert [r["content"] for r in rows] == [world["chunks"]["meaning"][0]]


@pytest.mark.asyncio
async def test_hybrid_search_keeps_campus_access_rules(world):
    assert await _search(world["people"]["outsider"], "registrar form CS-301") == []


@pytest.mark.asyncio
async def test_sharing_some_words_ranks_a_close_passage_higher_but_does_not_lower_the_bar(world):
    # "registrar" appears in the words passage only; the bar is not lowered because "timetable" is missing.
    rows = await _search(world["people"]["student"], "registrar timetable")
    assert [r["content"] for r in rows] == [world["chunks"]["meaning"][0]]
    assert all(r["keyword_hit"] is False for r in rows)
