"""Malware scanning seam (architecture doc §6.1 step 2).

`ClamdScanner` speaks clamd's INSTREAM protocol over TCP (documented in clamd(8)): the command
`zINSTREAM\\0`, then chunks each prefixed with a 4-byte big-endian length, then a zero-length chunk. The
reply is `stream: OK`, `stream: <signature> FOUND` or `... ERROR`, terminated by NUL.

clamd's `StreamMaxLength` must be at least the upload file limit, or clamd answers
"INSTREAM size limit exceeded" and the document is retried, then failed.

`DisabledScanner` exists for local development and tests. Settings refuse it in production.
"""

import socket
import struct
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Protocol

from app.core.config import get_settings

CHUNK = 64 * 1024


class ScannerUnavailable(Exception):
    """The scanner could not give a verdict. Transient: the job is retried."""


@dataclass(frozen=True)
class ScanResult:
    scanner: str
    clean: bool
    signature: str | None = None


class Scanner(Protocol):
    name: str

    def scan(self, path: Path) -> ScanResult: ...


class DisabledScanner:
    name = "disabled"

    def scan(self, path: Path) -> ScanResult:
        return ScanResult(scanner=self.name, clean=True)


class ClamdScanner:
    name = "clamd"

    def __init__(self, host: str, port: int, timeout: float) -> None:
        self.host, self.port, self.timeout = host, port, timeout

    def scan(self, path: Path) -> ScanResult:
        try:
            with socket.create_connection((self.host, self.port), timeout=self.timeout) as sock:
                sock.sendall(b"zINSTREAM\0")
                with path.open("rb") as f:
                    while chunk := f.read(CHUNK):
                        sock.sendall(struct.pack(">I", len(chunk)) + chunk)
                sock.sendall(struct.pack(">I", 0))
                reply = _read_reply(sock)
        except OSError as exc:
            raise ScannerUnavailable(f"clamd unreachable: {type(exc).__name__}") from exc
        return parse_reply(reply)


def _read_reply(sock: socket.socket) -> bytes:
    buf = b""
    while b"\0" not in buf:
        part = sock.recv(4096)
        if not part:
            break
        buf += part
        if len(buf) > 64 * 1024:
            raise ScannerUnavailable("clamd reply too long")
    return buf.split(b"\0", 1)[0]


def parse_reply(reply: bytes) -> ScanResult:
    text = reply.decode("utf-8", "replace").strip()
    body = text.split(":", 1)[1].strip() if ":" in text else text
    if body == "OK":
        return ScanResult(scanner=ClamdScanner.name, clean=True)
    if body.endswith(" FOUND"):
        return ScanResult(scanner=ClamdScanner.name, clean=False, signature=body[: -len(" FOUND")][:200])
    # "INSTREAM size limit exceeded. ERROR", "... ERROR", empty reply: no verdict.
    raise ScannerUnavailable(f"clamd gave no verdict: {body[:200]}")


@lru_cache
def get_scanner() -> Scanner:
    s = get_settings()
    if s.scanner == "disabled":
        return DisabledScanner()
    return ClamdScanner(s.clamd_host, s.clamd_port, s.clamd_timeout_seconds)
