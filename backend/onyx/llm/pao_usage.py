"""PaoTeacherAgent: add up the tokens every LLM call of one answer uses.

One answer can make several LLM calls (tool calls such as read_file, the search
tool's query rewriting, the final answer). The OpenAI-compatible API reports the
total as `usage`, and the evaluation runner compares retrieval modes with it.

    with metered_llm_usage() as meter:
        ...run the chat...
    meter.prompt_tokens

The meter lives in a context variable. Onyx starts worker threads with a copy of
the caller's context, and the copy points at the same meter, so calls made in
those threads are counted too.
"""

import threading
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field

from onyx.llm.models import Usage


@dataclass
class UsageMeter:
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cache_read_input_tokens: int = 0
    llm_calls: int = 0
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def add(self, usage: Usage) -> None:
        with self._lock:
            self.prompt_tokens += usage.prompt_tokens
            self.completion_tokens += usage.completion_tokens
            self.cache_read_input_tokens += usage.cache_read_input_tokens
            self.llm_calls += 1

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens


_current_meter: ContextVar[UsageMeter | None] = ContextVar(
    "pao_usage_meter", default=None
)


@contextmanager
def metered_llm_usage() -> Iterator[UsageMeter]:
    meter = UsageMeter()
    token = _current_meter.set(meter)
    try:
        yield meter
    finally:
        _current_meter.reset(token)


def record_llm_usage(usage: Usage) -> None:
    """Called once per LLM call that reports usage. No-op outside a meter."""
    meter = _current_meter.get()
    if meter is not None:
        meter.add(usage)
