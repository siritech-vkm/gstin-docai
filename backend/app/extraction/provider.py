"""The extraction provider seam (architecture doc §6.2).

A provider takes the pages of one document and returns the model's raw JSON reply plus usage. It does not
interpret the reply: parsing and checks live in `schema.py` and `checks.py`, so every provider is held to
the same rules.

- `AnthropicProvider`: the Claude API through the official SDK, structured output with a JSON schema.
- `FakeProvider`: deterministic, no network. Used by tests, CI and local development without credentials.

Calls are synchronous: the worker runs one job at a time. The SDK's own retries are off, because the job
queue retries with backoff and the lease must not expire while the SDK waits.
"""

import base64
import io
import json
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal, Protocol

from app.core.config import get_settings
from app.extraction import schema
from app.extraction.pricing import Usage

PROMPT_VERSION = "extract_v1"
PROMPT_FILE = Path(__file__).parent / "prompts" / f"{PROMPT_VERSION}.md"
FALLBACK_BETA = "server-side-fallback-2026-07-01"
# Models that accept server-side refusal fallbacks (`fallbacks: "default"`). Claude Haiku 5.5 has none.
FALLBACK_MODELS = frozenset({"claude-opus-5-5", "claude-sonnet-5-5", "claude-fable-5-2", "claude-fable-5-1",
                             "claude-opus-5"})  # fmt: skip
VISION_JPEG_QUALITY = 90

Mode = Literal["text", "vision"]


@dataclass(frozen=True)
class Page:
    n: int
    text: str | None
    image: Path


@dataclass(frozen=True)
class ExtractionRequest:
    model: str
    mode: Mode
    pages: list[Page]


@dataclass(frozen=True)
class ExtractionResult:
    raw_text: str
    model_served: str
    usage: list[Usage]
    latency_ms: int
    request_id: str | None = None


class ProviderTransient(Exception):
    """Network trouble, rate limits, overload, credentials being fixed: retry later."""


class ProviderFailed(Exception):
    """The call cannot succeed as sent. `code` is a user-visible failure code."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class ExtractionProvider(Protocol):
    name: str

    def extract(self, req: ExtractionRequest) -> ExtractionResult: ...


def system_prompt() -> str:
    return PROMPT_FILE.read_text()


# --- Anthropic ---


def _jpeg_b64(path: Path) -> str:
    from PIL import Image

    with Image.open(path) as im:
        buf = io.BytesIO()
        im.convert("RGB").save(buf, format="JPEG", quality=VISION_JPEG_QUALITY)
    return base64.standard_b64encode(buf.getvalue()).decode()


def build_content(req: ExtractionRequest) -> list[dict[str, Any]]:
    """Pages first, then the instruction (the documented order for long documents and images)."""
    blocks: list[dict[str, Any]] = []
    if req.mode == "text":
        body = "\n".join(f'<page n="{p.n}">\n{p.text or ""}\n</page>' for p in req.pages)
        blocks.append({"type": "text", "text": f"<document>\n{body}\n</document>"})
    else:
        for p in req.pages:
            blocks.append({"type": "text", "text": f"Page {p.n}:"})
            blocks.append({"type": "image",
                           "source": {"type": "base64", "media_type": "image/jpeg", "data": _jpeg_b64(p.image)}})  # fmt: skip
    blocks.append({"type": "text",
                   "text": f"The document has {len(req.pages)} page(s). Extract every invoice, credit note and "
                           "debit note into the required structure."})  # fmt: skip
    return blocks


class AnthropicProvider:
    name = "anthropic"

    def __init__(
        self, *, api_key: str | None, effort: str, max_output_tokens: int, timeout_seconds: float,
        deadline_seconds: float = 1200,
    ) -> None:  # fmt: skip
        import anthropic

        self._anthropic = anthropic
        # max_retries=0: the job queue owns retries (see the module docstring).
        self._client = anthropic.Anthropic(api_key=api_key, max_retries=0, timeout=timeout_seconds)
        self._effort = effort
        self._max_tokens = max_output_tokens
        # The HTTP timeout bounds the gap between streamed chunks, not the whole call; this bounds the whole call.
        self._deadline = deadline_seconds

    def extract(self, req: ExtractionRequest) -> ExtractionResult:
        a = self._anthropic
        params: dict[str, Any] = {
            "model": req.model,
            "max_tokens": self._max_tokens,
            "system": system_prompt(),
            "messages": [{"role": "user", "content": build_content(req)}],
            "output_config": {
                "effort": self._effort,
                "format": {"type": "json_schema", "schema": schema.json_schema()},
            },
        }
        if req.model in FALLBACK_MODELS:
            # On a safety refusal the API re-runs the request on a fallback model inside the same call.
            params |= {"betas": [FALLBACK_BETA], "fallbacks": "default"}
        started = time.monotonic()
        try:
            # Streaming: long outputs (many invoices in one file) would otherwise hit HTTP timeouts.
            with self._client.beta.messages.stream(**params) as stream:
                for _ in stream:
                    if time.monotonic() - started > self._deadline:
                        raise ProviderTransient(f"no complete answer within {int(self._deadline)} s")
                msg = stream.get_final_message()
        except (a.RateLimitError, a.InternalServerError, a.APIConnectionError, a.AuthenticationError,
                a.PermissionDeniedError) as exc:  # fmt: skip
            raise ProviderTransient(type(exc).__name__) from exc
        except a.APIStatusError as exc:
            if exc.status_code >= 500 or exc.status_code in (408, 409, 429):
                raise ProviderTransient(f"HTTP {exc.status_code}") from exc
            raise ProviderFailed(
                "EXTRACTION_REJECTED", f"The AI service rejected the request (HTTP {exc.status_code})"
            ) from exc
        latency = int((time.monotonic() - started) * 1000)

        if msg.stop_reason == "refusal":
            raise ProviderFailed("EXTRACTION_REFUSED", "The AI service declined to read this document")
        if msg.stop_reason == "max_tokens":
            raise ProviderFailed("EXTRACTION_TRUNCATED",
                                 "The document has too much content for one pass. Split it into smaller files")  # fmt: skip
        text = "".join(b.text for b in msg.content if b.type == "text")
        return ExtractionResult(raw_text=text, model_served=msg.model, usage=_usage(msg, req.model),
                                latency_ms=latency, request_id=getattr(msg, "_request_id", None))  # fmt: skip


def _usage(msg: Any, requested: str) -> list[Usage]:
    """One entry per model that ran. A refusal fallback bills the declined hop and the serving hop separately."""
    its = getattr(msg.usage, "iterations", None) or []
    if its:
        return [Usage(model=getattr(it, "model", None) or requested, input_tokens=it.input_tokens or 0,
                      output_tokens=getattr(it, "output_tokens", 0) or 0,
                      cache_read_tokens=it.cache_read_input_tokens or 0,
                      cache_write_tokens=it.cache_creation_input_tokens or 0) for it in its]  # fmt: skip
    u = msg.usage
    return [Usage(model=msg.model, input_tokens=u.input_tokens, output_tokens=u.output_tokens,
                  cache_read_tokens=u.cache_read_input_tokens or 0,
                  cache_write_tokens=u.cache_creation_input_tokens or 0)]  # fmt: skip


# --- Fake ---


def blank_reply(page_count: int) -> dict[str, Any]:
    """One invoice over all pages with every value null: what the fake returns by default."""
    empty = {"value": None, "confidence": "low", "page": None, "quote": None}
    return {"invoices": [{"first_page": 1, "last_page": page_count,
                          "fields": {f: dict(empty) for f in schema.INVOICE_FIELDS}, "line_items": []}]}  # fmt: skip


@dataclass
class FakeProvider:
    """Replies come from `respond(request)`; by default a blank invoice. Records every request it saw."""

    respond: Callable[[ExtractionRequest], dict[str, Any] | str | Exception] | None = None
    calls: list[ExtractionRequest] = field(default_factory=list)
    name: str = "fake"

    def extract(self, req: ExtractionRequest) -> ExtractionResult:
        self.calls.append(req)
        reply = self.respond(req) if self.respond else blank_reply(len(req.pages))
        if isinstance(reply, Exception):
            raise reply
        text = reply if isinstance(reply, str) else json.dumps(reply)
        return ExtractionResult(raw_text=text, model_served=req.model,
                                usage=[Usage(req.model, input_tokens=1000 * len(req.pages), output_tokens=500)],
                                latency_ms=1)  # fmt: skip


@lru_cache
def get_provider() -> ExtractionProvider:
    s = get_settings()
    if s.extraction_provider == "fake":
        return FakeProvider()
    key = s.anthropic_api_key.get_secret_value() if s.anthropic_api_key else None
    # The worker renews the job lease while this runs, so these bound only a stalled or runaway call.
    return AnthropicProvider(api_key=key, effort=s.extraction_effort,
                             max_output_tokens=s.extraction_max_output_tokens,
                             timeout_seconds=s.extraction_stall_seconds,
                             deadline_seconds=s.extraction_call_deadline_seconds)  # fmt: skip
