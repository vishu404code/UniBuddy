"""Editing a sent question replaces it and everything after it in the same conversation, nothing else."""
from uuid import uuid4

import pytest

from app.services.chat import _drop_from_message
from app.services.documents import DocumentNotFound
from tests.fakes import FakeDataClient


def _msg(conv, role, ts, text="x"):
    return {"id": str(uuid4()), "conversation_id": str(conv), "role": role, "content": text,
            "created_at": f"2026-12-04T10:00:{ts:02d}+00:00"}


@pytest.mark.asyncio
async def test_edit_drops_the_question_and_later_messages_only():
    conv, other = uuid4(), uuid4()
    sb = FakeDataClient()
    first_q, first_a = _msg(conv, "user", 1), _msg(conv, "assistant", 2)
    edited_q, edited_a = _msg(conv, "user", 3), _msg(conv, "assistant", 4)
    elsewhere = _msg(other, "user", 5)
    sb.tables["messages"] += [first_q, first_a, edited_q, edited_a, elsewhere]

    await _drop_from_message(sb, conv, edited_q["id"])

    assert [m["id"] for m in sb.tables["messages"]] == [first_q["id"], first_a["id"], elsewhere["id"]]


@pytest.mark.asyncio
async def test_edit_refuses_an_answer_or_a_message_from_another_conversation():
    conv, other = uuid4(), uuid4()
    sb = FakeDataClient()
    answer, foreign = _msg(conv, "assistant", 2), _msg(other, "user", 1)
    sb.tables["messages"] += [answer, foreign]

    with pytest.raises(DocumentNotFound):
        await _drop_from_message(sb, conv, answer["id"])
    with pytest.raises(DocumentNotFound):
        await _drop_from_message(sb, conv, foreign["id"])
    assert len(sb.tables["messages"]) == 2
