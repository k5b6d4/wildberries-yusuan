"""Per-call source metadata for the future shared WB API dispatcher.

The context is process-local metadata only. It does not contain credentials and
does not perform scheduling; the dispatcher will use it when phase-2 read
routing is explicitly enabled.
"""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Iterator

from wb.core.wb_api_dispatcher import RequestPriority


@dataclass(frozen=True)
class ApiRequestContext:
    source: str = "unknown"
    priority: RequestPriority | None = None


_CURRENT_CONTEXT: ContextVar[ApiRequestContext] = ContextVar(
    "wb_api_request_context",
    default=ApiRequestContext(),
)


def current_request_context() -> ApiRequestContext:
    return _CURRENT_CONTEXT.get()


@contextmanager
def api_request_context(
    source: str,
    priority: RequestPriority | None = None,
) -> Iterator[None]:
    context = ApiRequestContext(source=source.strip() or "unknown", priority=priority)
    token = _CURRENT_CONTEXT.set(context)
    try:
        yield
    finally:
        _CURRENT_CONTEXT.reset(token)


__all__ = ["ApiRequestContext", "api_request_context", "current_request_context"]
