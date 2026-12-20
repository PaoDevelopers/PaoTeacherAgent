"""PaoTeacherAgent: per-request switch between full context and retrieval.

Normally an agent's documents go into the prompt whole when they fit ("full"
mode). With retrieval forced, Onyx treats them as too big to fit, the same way
it would for a large document set:

- vector DB off (Lite mode, DISABLE_VECTOR_DB=true): the model opens files
  itself with the read_file tool ("agentic").
- vector DB on (the `rag` compose profile): the search tool retrieves chunks of
  the agent's files ("rag").

The evaluation runner uses this to time and count tokens for each mode on the
same questions.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

_force_retrieval: ContextVar[bool] = ContextVar("pao_force_retrieval", default=False)


@contextmanager
def forced_retrieval(enabled: bool) -> Iterator[None]:
    token = _force_retrieval.set(enabled)
    try:
        yield
    finally:
        _force_retrieval.reset(token)


def retrieval_forced() -> bool:
    return _force_retrieval.get()
