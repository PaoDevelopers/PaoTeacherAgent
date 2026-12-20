"""PaoTeacherAgent: the OpenAI-compatible API, the usage meter, the retrieval
switch and the DeepSeek endpoint setting."""

import threading
import uuid
from contextvars import copy_context
from unittest.mock import MagicMock

import pytest

from onyx.chat.models import CreateChatSessionID, StreamingError
from onyx.chat.pao_retrieval import forced_retrieval, retrieval_forced
from onyx.context.search.models import SearchDoc
from onyx.error_handling.exceptions import OnyxError
from onyx.llm.models import Usage
from onyx.llm.pao_usage import metered_llm_usage, record_llm_usage
from onyx.seeding.pao_agents import deepseek_api_base
from onyx.server.pao_openai.api import (
    MODEL_TO_AGENT,
    ChatMessageIn,
    citations_from,
    model_id,
    split_messages,
)
from onyx.server.query_and_chat.placement import Placement
from onyx.server.query_and_chat.streaming_models import AgentResponseDelta, Packet


def _usage(prompt: int, completion: int, cached: int = 0) -> Usage:
    return Usage(
        prompt_tokens=prompt,
        completion_tokens=completion,
        total_tokens=prompt + completion,
        cache_creation_input_tokens=0,
        cache_read_input_tokens=cached,
    )


# ---------- DEEPSEEK_ENDPOINT ----------


@pytest.mark.parametrize(
    "endpoint, expected",
    [
        ("", "https://api.deepseek.com"),
        ("https://api.deepseek.com", "https://api.deepseek.com"),
        ("https://relay.example/v1", "https://relay.example/v1"),
        ("https://relay.example/v1/", "https://relay.example/v1"),
        ("https://relay.example/v1/chat/completions", "https://relay.example/v1"),
        (" https://relay.example/v1/chat/completions/ ", "https://relay.example/v1"),
    ],
)
def test_deepseek_api_base(endpoint: str, expected: str) -> None:
    assert deepseek_api_base(endpoint) == expected


# ---------- usage meter ----------


def test_meter_adds_up_calls() -> None:
    with metered_llm_usage() as meter:
        record_llm_usage(_usage(100, 10, cached=40))
        record_llm_usage(_usage(200, 20))
    assert meter.prompt_tokens == 300
    assert meter.completion_tokens == 30
    assert meter.total_tokens == 330
    assert meter.cache_read_input_tokens == 40
    assert meter.llm_calls == 2


def test_meter_counts_calls_in_worker_threads() -> None:
    """Onyx runs tools and model calls in threads started with copy_context()."""
    with metered_llm_usage() as meter:
        threads = [
            threading.Thread(
                target=copy_context().run, args=(record_llm_usage, _usage(10, 1))
            )
            for _ in range(8)
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
    assert meter.llm_calls == 8
    assert meter.prompt_tokens == 80


def test_usage_outside_a_meter_is_ignored() -> None:
    record_llm_usage(_usage(5, 5))  # must not raise


def test_meters_do_not_leak_between_answers() -> None:
    with metered_llm_usage() as first:
        record_llm_usage(_usage(1, 1))
    with metered_llm_usage() as second:
        record_llm_usage(_usage(2, 2))
    assert first.prompt_tokens == 1
    assert second.prompt_tokens == 2


# ---------- retrieval switch ----------


def test_forced_retrieval_is_scoped() -> None:
    assert not retrieval_forced()
    with forced_retrieval(True):
        assert retrieval_forced()
        seen: list[bool] = []
        t = threading.Thread(
            target=copy_context().run, args=(lambda: seen.append(retrieval_forced()),)
        )
        t.start()
        t.join()
        assert seen == [True]
    assert not retrieval_forced()


# ---------- API helpers ----------


def test_model_ids() -> None:
    assert model_id("Policy Assistant") == "policy-assistant"
    assert MODEL_TO_AGENT == {
        "policy-assistant": "Policy Assistant",
        "behaviour-assistant": "Behaviour Assistant",
    }


def test_single_question() -> None:
    question, context = split_messages([ChatMessageIn(role="user", content="Hi?")])
    assert question == "Hi?"
    assert context is None


def test_history_and_system_notes_become_context() -> None:
    question, context = split_messages(
        [
            ChatMessageIn(role="system", content="Teacher is in Year 7."),
            ChatMessageIn(role="user", content="Phones in class?"),
            ChatMessageIn(role="assistant", content="Confiscate until the end."),
            ChatMessageIn(
                role="user",
                content=[
                    {"type": "text", "text": "And if it happens again?"},
                    {"type": "image_url", "image_url": {"url": "x"}},
                ],
            ),
        ]
    )
    assert question == "And if it happens again?"
    assert context is not None
    assert "Notes from the platform:\nTeacher is in Year 7." in context
    assert "Teacher: Phones in class?" in context
    assert "Assistant: Confiscate until the end." in context
    assert "again" not in context


@pytest.mark.parametrize(
    "messages",
    [
        [ChatMessageIn(role="assistant", content="Hello")],
        [ChatMessageIn(role="user", content="   ")],
    ],
)
def test_last_message_must_be_a_question(messages: list[ChatMessageIn]) -> None:
    with pytest.raises(OnyxError):
        split_messages(messages)


def test_citations_in_number_order() -> None:
    def doc(doc_id: str, title: str) -> SearchDoc:
        return SearchDoc.model_construct(
            document_id=doc_id, semantic_identifier=title, link=None
        )

    cites = citations_from({2: doc("b", "Uniform.pdf"), 1: doc("a", "Phones.pdf")})
    assert [(c.number, c.title, c.document_id) for c in cites] == [
        (1, "Phones.pdf", "a"),
        (2, "Uniform.pdf", "b"),
    ]


# ---------- one answer, end to end with Onyx mocked ----------


def _fake_stream(session_id: uuid.UUID, seen: dict[str, object]):  # type: ignore[no-untyped-def]
    def handle_stream_message_objects(**kwargs):  # type: ignore[no-untyped-def]
        seen["forced"] = retrieval_forced()
        seen["context"] = kwargs["additional_context"]
        yield CreateChatSessionID(chat_session_id=session_id)
        record_llm_usage(_usage(1000, 0))  # e.g. a read_file tool call
        yield Packet(
            placement=Placement(turn_index=0),
            obj=AgentResponseDelta(content="Confiscate "),
        )
        yield Packet(
            placement=Placement(turn_index=0), obj=AgentResponseDelta(content="it [1].")
        )
        record_llm_usage(_usage(1200, 30))

    return handle_stream_message_objects


def test_answer_run_streams_counts_and_deletes(monkeypatch: pytest.MonkeyPatch) -> None:
    from onyx.server.pao_openai import api

    session_id = uuid.uuid4()
    seen: dict[str, object] = {}
    deleted: list[uuid.UUID] = []
    monkeypatch.setattr(
        api, "handle_stream_message_objects", _fake_stream(session_id, seen)
    )
    monkeypatch.setattr(
        api.AnswerRun,
        "_delete_session",
        lambda self: deleted.append(self.chat_session_id),
    )

    user = MagicMock(id=uuid.uuid4())
    run = api.AnswerRun(
        user=user,
        persona_id=7,
        question="Phones?",
        additional_context="Earlier in this conversation: ...",
        force_retrieval=True,
    )
    assert "".join(run.deltas()) == "Confiscate it [1]."
    usage = run.usage()
    assert (usage.prompt_tokens, usage.completion_tokens, usage.llm_calls) == (
        2200,
        30,
        2,
    )
    assert usage.total_tokens == 2230
    assert seen == {"forced": True, "context": "Earlier in this conversation: ..."}
    assert deleted == [session_id]
    assert run.error is None
    assert not retrieval_forced()  # the switch stayed inside the worker


def test_answer_run_reports_failures(monkeypatch: pytest.MonkeyPatch) -> None:
    from onyx.server.pao_openai import api

    def broken(**_kwargs):  # type: ignore[no-untyped-def]
        yield StreamingError(error="provider down")
        raise RuntimeError("boom")

    monkeypatch.setattr(api, "handle_stream_message_objects", broken)
    monkeypatch.setattr(api.AnswerRun, "_delete_session", lambda _self: None)
    run = api.AnswerRun(
        user=MagicMock(id=uuid.uuid4()),
        persona_id=7,
        question="Phones?",
        additional_context=None,
        force_retrieval=False,
    )
    assert list(run.deltas()) == []
    assert run.error == "boom"


def test_onyx_citation_links_become_plain_markers() -> None:
    from onyx.server.pao_openai.api import plain_citations

    assert plain_citations("Confiscate it [[2]]() (Section 2).") == (
        "Confiscate it [2] (Section 2)."
    )
    assert plain_citations("See [[1]](https://x/y.pdf) and [[3]]().") == (
        "See [1] and [3]."
    )
    assert plain_citations("A list [1] stays.") == "A list [1] stays."


def test_only_cited_documents_are_listed() -> None:
    docs = {
        n: SearchDoc.model_construct(
            document_id=str(n), semantic_identifier=f"{n}.pdf", link=None
        )
        for n in (1, 2, 3)
    }
    assert [c.number for c in citations_from(docs, emitted={2})] == [2]
