"""Per-request context (request id, client ip, user agent) for logs and audit events."""

from contextvars import ContextVar
from dataclasses import dataclass


@dataclass(frozen=True)
class RequestContext:
    request_id: str
    ip: str | None = None
    user_agent: str | None = None


_ctx: ContextVar[RequestContext | None] = ContextVar("request_ctx", default=None)


def set_context(ctx: RequestContext) -> None:
    _ctx.set(ctx)


def current() -> RequestContext | None:
    return _ctx.get()


def request_id() -> str | None:
    ctx = _ctx.get()
    return ctx.request_id if ctx else None
