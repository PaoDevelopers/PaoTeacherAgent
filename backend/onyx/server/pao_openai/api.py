"""PaoTeacherAgent: OpenAI-compatible API for the school's Pao AI platform.

    GET  /v1/models            the built-in agents, as models
    POST /v1/chat/completions  ask an agent; streaming or not

Through the web server the paths are /api/v1/... . Authenticate with an Onyx
API key (Admin Panel -> API Keys) as `Authorization: Bearer <key>`.

Each request is stateless, like the OpenAI API. The caller sends the whole
conversation in `messages`. The last message must be the teacher's question.
Earlier turns and any system messages go to the agent as extra context. The
agent's own system prompt always applies, and a caller's system message cannot
replace it.

Nothing is kept: each request runs in a temporary chat session that is
hard-deleted afterwards, and memory is off for the API key's account (it is
shared by every teacher using Pao AI).

Beyond the OpenAI format:
- every response carries `usage`, summed over all LLM calls of the answer
  (the streaming response sends it in its last chunk, as OpenAI does with
  stream_options.include_usage)
- `citations`: the documents behind the [n] markers in the answer (Onyx's
  "[[n]](url)" links are turned into plain [n])
- request field `pao_retrieval`: "auto" (default) or "retrieval", which makes
  the agent retrieve from its documents instead of reading them all; used by
  tools/eval to compare modes
"""

import json
import queue
import re
import threading
import time
import uuid
from collections.abc import Generator, Iterator
from contextvars import copy_context
from typing import Any, Literal

from fastapi import APIRouter, Depends
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from onyx.auth.permissions import require_permission
from onyx.chat.chat_state import ChatStateContainer
from onyx.chat.models import CreateChatSessionID, StreamingError
from onyx.chat.pao_retrieval import forced_retrieval
from onyx.chat.process_message import handle_stream_message_objects
from onyx.context.search.models import SearchDoc
from onyx.db.chat import delete_chat_session
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import Permission
from onyx.db.models import User
from onyx.db.pao import get_persona_id_by_name
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.llm.pao_usage import UsageMeter, metered_llm_usage
from onyx.seeding.pao_agents import AGENTS
from onyx.server.query_and_chat.models import (
    ChatSessionCreationRequest,
    MessageOrigin,
    SendMessageRequest,
)
from onyx.server.query_and_chat.streaming_models import AgentResponseDelta, Packet
from onyx.server.query_and_chat.token_limit import check_token_rate_limits
from onyx.utils.logger import setup_logger

logger = setup_logger()

router = APIRouter(prefix="/v1")

CREATED = 1_765_000_000  # fixed "created" time for the model list


def model_id(agent_name: str) -> str:
    """'Policy Assistant' -> 'policy-assistant'."""
    return re.sub(r"[^a-z0-9]+", "-", agent_name.lower()).strip("-")


MODEL_TO_AGENT: dict[str, str] = {model_id(a["name"]): a["name"] for a in AGENTS}


# ---------- request and response models ----------


class ChatMessageIn(BaseModel):
    role: Literal["system", "developer", "user", "assistant", "tool"]
    # OpenAI also allows a list of content parts; only text parts are used.
    content: str | list[dict[str, Any]] | None = None

    def text(self) -> str:
        if isinstance(self.content, str):
            return self.content
        if not self.content:
            return ""
        return "\n".join(
            str(p.get("text", "")) for p in self.content if p.get("type") == "text"
        )


class ChatCompletionRequest(BaseModel):
    model: str
    messages: list[ChatMessageIn] = Field(min_length=1)
    stream: bool = False
    # Accepted for compatibility; the agent's provider settings apply.
    temperature: float | None = None
    max_tokens: int | None = None
    user: str | None = None
    pao_retrieval: Literal["auto", "retrieval"] = "auto"


class Citation(BaseModel):
    number: int
    title: str
    link: str | None = None
    document_id: str


class Usage(BaseModel):
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    # Not in OpenAI's format: how many LLM calls the answer took, and how many
    # prompt tokens the provider served from its cache.
    llm_calls: int
    cached_prompt_tokens: int


def usage_from_meter(meter: UsageMeter) -> Usage:
    return Usage(
        prompt_tokens=meter.prompt_tokens,
        completion_tokens=meter.completion_tokens,
        total_tokens=meter.total_tokens,
        llm_calls=meter.llm_calls,
        cached_prompt_tokens=meter.cache_read_input_tokens,
    )


def citations_from(
    citation_to_doc: dict[int, SearchDoc], emitted: set[int] | None = None
) -> list[Citation]:
    """The documents behind the markers in the answer, in number order.

    Onyx numbers every document the agent could cite; only the numbers that
    appear in the answer (``emitted``) are listed.
    """
    return [
        Citation(
            number=n,
            title=doc.semantic_identifier,
            link=doc.link,
            document_id=doc.document_id,
        )
        for n, doc in sorted(citation_to_doc.items())
        if emitted is None or n in emitted
    ]


# Onyx writes a citation as a markdown link, "[[2]](url)" or "[[2]]()".
_ONYX_CITATION = re.compile(r"\[\[(\d+)\]\]\([^)\s]*\)")


def plain_citations(text: str) -> str:
    """'[[2]](url)' -> '[2]'. The link is in the response's citations."""
    return _ONYX_CITATION.sub(r"[\1]", text)


# ---------- turning OpenAI messages into an Onyx message ----------


def split_messages(messages: list[ChatMessageIn]) -> tuple[str, str | None]:
    """Returns (the question, extra context from earlier turns and system notes)."""
    *earlier, last = messages
    if last.role != "user" or not last.text().strip():
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            "The last message must be a non-empty user message.",
        )
    notes = [m.text() for m in earlier if m.role in ("system", "developer")]
    turns = [m for m in earlier if m.role in ("user", "assistant") and m.text()]
    parts: list[str] = []
    if notes:
        parts.append("Notes from the platform:\n" + "\n".join(notes))
    if turns:
        lines = [
            f"{'Teacher' if m.role == 'user' else 'Assistant'}: {m.text()}"
            for m in turns
        ]
        parts.append("Earlier in this conversation:\n" + "\n".join(lines))
    return last.text(), "\n\n".join(parts) or None


def resolve_persona_id(model: str) -> int:
    agent_name = MODEL_TO_AGENT.get(model)
    if agent_name is None:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            f"Unknown model '{model}'. Use one of: {', '.join(MODEL_TO_AGENT)}.",
        )
    with get_session_with_current_tenant() as db_session:
        persona_id = get_persona_id_by_name(db_session, agent_name)
    if persona_id is None:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, f"{agent_name} is not set up yet.")
    return persona_id


def turn_off_memory(user: User) -> None:
    """The API key's account is shared by every teacher: never remember facts."""
    if not getattr(user, "enable_memory_tool", False):
        return
    with get_session_with_current_tenant() as db_session:
        db_user = db_session.get(User, user.id)
        if db_user is not None and db_user.enable_memory_tool:
            db_user.enable_memory_tool = False
            db_session.commit()
    user.enable_memory_tool = False


# ---------- running one answer in its own thread ----------


_DONE = object()


class AnswerRun:
    """Runs one Onyx answer in a worker thread and hands its packets over.

    The worker holds the usage meter and the retrieval switch (both context
    variables) for the whole answer. A streaming response is iterated across
    several threads, so it could not hold them itself.
    """

    def __init__(
        self,
        user: User,
        persona_id: int,
        question: str,
        additional_context: str | None,
        force_retrieval: bool,
    ) -> None:
        self.state = ChatStateContainer()
        self.meter: UsageMeter | None = None
        self.chat_session_id: uuid.UUID | None = None
        self.error: str | None = None
        self._queue: queue.Queue[Any] = queue.Queue()
        self._user = user
        self._request = SendMessageRequest(
            message=question,
            chat_session_info=ChatSessionCreationRequest(persona_id=persona_id),
            origin=MessageOrigin.API,
            stream=True,
            additional_context=additional_context,
        )
        self._force_retrieval = force_retrieval
        self._thread = threading.Thread(
            target=copy_context().run, args=(self._work,), daemon=True
        )
        self._thread.start()

    def _work(self) -> None:
        try:
            with metered_llm_usage() as meter, forced_retrieval(self._force_retrieval):
                self.meter = meter
                for packet in handle_stream_message_objects(
                    new_msg_req=self._request,
                    user=self._user,
                    additional_context=self._request.additional_context,
                    external_state_container=self.state,
                ):
                    if isinstance(packet, CreateChatSessionID):
                        self.chat_session_id = packet.chat_session_id
                    elif isinstance(packet, StreamingError):
                        self.error = packet.error
                    elif (
                        isinstance(packet, Packet)
                        and isinstance(packet.obj, AgentResponseDelta)
                        and packet.obj.content
                    ):
                        # The citation processor emits each marker whole, in one
                        # delta, so converting delta by delta is safe.
                        self._queue.put(plain_citations(packet.obj.content))
        except Exception as e:  # reported to the caller, not raised in a thread
            logger.exception("PaoTeacherAgent API: answer failed")
            self.error = str(e)
        finally:
            # Here, not in deltas(): a caller that hangs up mid-stream never
            # reaches the end of deltas(), and the chat must still go.
            self._delete_session()
            self._queue.put(_DONE)

    def deltas(self) -> Iterator[str]:
        """Yields answer text as it arrives, then waits for the answer to end."""
        while True:
            item = self._queue.get()
            if item is _DONE:
                break
            yield item
        self._thread.join()

    def usage(self) -> Usage:
        return usage_from_meter(self.meter or UsageMeter())

    def citations(self) -> list[Citation]:
        return citations_from(
            self.state.get_citation_to_doc(), self.state.get_emitted_citations()
        )

    def _delete_session(self) -> None:
        if self.chat_session_id is None:
            return
        try:
            with get_session_with_current_tenant() as db_session:
                delete_chat_session(
                    user_id=self._user.id,
                    chat_session_id=self.chat_session_id,
                    db_session=db_session,
                    hard_delete=True,
                )
        except Exception:
            logger.exception("PaoTeacherAgent API: could not delete chat session")


# ---------- endpoints ----------


@router.get("/models")
def list_models(
    _user: User = Depends(require_permission(Permission.WRITE_CHAT)),
) -> dict[str, Any]:
    return {
        "object": "list",
        "data": [
            {"id": m, "object": "model", "created": CREATED, "owned_by": "ykpao"}
            for m in MODEL_TO_AGENT
        ],
    }


@router.post("/chat/completions", response_model=None)
def chat_completions(
    body: ChatCompletionRequest,
    user: User = Depends(require_permission(Permission.WRITE_CHAT)),
    _rate_limit_check: None = Depends(check_token_rate_limits),
) -> dict[str, Any] | StreamingResponse:
    persona_id = resolve_persona_id(body.model)
    question, additional_context = split_messages(body.messages)
    turn_off_memory(user)

    completion_id = f"chatcmpl-{uuid.uuid4().hex}"
    created = int(time.time())
    run = AnswerRun(
        user=user,
        persona_id=persona_id,
        question=question,
        additional_context=additional_context,
        force_retrieval=body.pao_retrieval == "retrieval",
    )

    if not body.stream:
        answer = "".join(run.deltas())
        if run.error and not answer:
            raise OnyxError(OnyxErrorCode.INTERNAL_ERROR, run.error)
        return {
            "id": completion_id,
            "object": "chat.completion",
            "created": created,
            "model": body.model,
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": answer},
                    "finish_reason": "stop",
                }
            ],
            "usage": run.usage().model_dump(),
            "citations": [c.model_dump() for c in run.citations()],
        }

    def chunk(delta: dict[str, Any], finish: str | None = None, **extra: Any) -> str:
        payload = {
            "id": completion_id,
            "object": "chat.completion.chunk",
            "created": created,
            "model": body.model,
            "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
            **extra,
        }
        return f"data: {json.dumps(payload)}\n\n"

    def sse() -> Generator[str, None, None]:
        yield chunk({"role": "assistant", "content": ""})
        for text in run.deltas():
            yield chunk({"content": text})
        if run.error:
            yield f"data: {json.dumps({'error': {'message': run.error}})}\n\n"
        yield chunk({}, finish="stop")
        # Usage and citations, in a last chunk with no choices (OpenAI's
        # stream_options.include_usage format).
        final = {
            "id": completion_id,
            "object": "chat.completion.chunk",
            "created": created,
            "model": body.model,
            "choices": [],
            "usage": run.usage().model_dump(),
            "citations": [c.model_dump() for c in run.citations()],
        }
        yield f"data: {json.dumps(final)}\n\n"
        yield "data: [DONE]\n\n"

    return StreamingResponse(sse(), media_type="text/event-stream")
