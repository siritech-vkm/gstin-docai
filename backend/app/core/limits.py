"""Request body size limits, enforced while the body streams in (ASGI middleware).

Content-Length is checked first. Chunked bodies without one are counted as they arrive, so a client
cannot stream past the limit. The upload route gets the file limit plus multipart overhead; every other
route gets a small JSON limit.
"""

import json
import re
from typing import Any

from starlette.exceptions import HTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.config import get_settings
from app.core.context import request_id

JSON_LIMIT = 1024 * 1024
MULTIPART_OVERHEAD = 1024 * 1024


class BodyTooLarge(HTTPException):
    def __init__(self) -> None:
        super().__init__(413, "The request body is too large")


class BodyLimit:
    def __init__(self, app: ASGIApp, *, upload_path: str) -> None:
        self.app = app
        self.upload_path = re.compile(upload_path)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        if self.upload_path.fullmatch(scope["path"]):
            limit = get_settings().upload_max_file_bytes + MULTIPART_OVERHEAD
        else:
            limit = JSON_LIMIT
        declared = dict(scope.get("headers") or []).get(b"content-length")
        if declared is not None:
            try:
                too_big = int(declared) > limit
            except ValueError:
                too_big = True
            if too_big:
                await _reject(send)
                return

        received = 0

        async def limited() -> Message:
            nonlocal received
            msg = await receive()
            if msg["type"] == "http.request":
                received += len(msg.get("body", b""))
                if received > limit:
                    raise BodyTooLarge
            return msg

        await self.app(scope, limited, send)


async def _reject(send: Send) -> None:
    body: dict[str, Any] = {"error": {"code": "PAYLOAD_TOO_LARGE", "message": "The request body is too large",
                                      "details": None, "request_id": request_id()}}  # fmt: skip
    payload = json.dumps(body).encode()
    await send({"type": "http.response.start", "status": 413,
                "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(payload)).encode()),
                            (b"connection", b"close")]})  # fmt: skip
    await send({"type": "http.response.body", "body": payload})
