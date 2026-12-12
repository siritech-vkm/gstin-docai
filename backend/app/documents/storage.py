"""Object storage for originals and prepared pages.

Keys are built only by `key_for` from ids we generated, never from user input. Every object of a firm
lives under `firms/{firm_id}/`, and callers look the key up from a tenant-scoped database row first
(architecture doc §8.1).

`LocalStorage` is the only backend today. An S3 backend with the same interface comes with the
infrastructure milestone.
"""

import os
import re
import shutil
import tempfile
import uuid
from collections.abc import Iterator
from functools import lru_cache
from pathlib import Path
from typing import BinaryIO, Protocol

from app.core.config import get_settings

_KEY = re.compile(r"^firms/[0-9a-f-]{36}/documents/[0-9a-f-]{36}/[a-z0-9_./-]{1,100}$")
CHUNK = 1024 * 1024


class StorageError(Exception):
    pass


class Storage(Protocol):
    def put_file(self, key: str, src: Path) -> None: ...
    def put_bytes(self, key: str, data: bytes) -> None: ...
    def open(self, key: str) -> BinaryIO: ...
    def exists(self, key: str) -> bool: ...
    def delete(self, key: str) -> None: ...


def key_for(firm_id: uuid.UUID, document_id: uuid.UUID, name: str) -> str:
    key = f"firms/{firm_id}/documents/{document_id}/{name}"
    _check(key)
    return key


def _check(key: str) -> None:
    if not _KEY.fullmatch(key) or ".." in key or "//" in key:
        raise StorageError("invalid storage key")


class LocalStorage:
    """A folder on a disk shared by the API and workers. Writes are atomic (temp file + rename)."""

    def __init__(self, root: Path) -> None:
        self.root = root.resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    def _path(self, key: str) -> Path:
        _check(key)
        p = (self.root / key).resolve()
        if not p.is_relative_to(self.root):
            raise StorageError("invalid storage key")
        return p

    def _write(self, key: str, chunks: Iterator[bytes]) -> None:
        dest = self._path(key)
        dest.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=dest.parent, prefix=".tmp-")
        try:
            with os.fdopen(fd, "wb") as f:
                for c in chunks:
                    f.write(c)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, dest)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise

    def put_file(self, key: str, src: Path) -> None:
        with src.open("rb") as f:
            self._write(key, iter(lambda: f.read(CHUNK), b""))

    def put_bytes(self, key: str, data: bytes) -> None:
        self._write(key, iter((data,)))

    def open(self, key: str) -> BinaryIO:
        try:
            return self._path(key).open("rb")
        except FileNotFoundError as exc:
            raise StorageError("object not found") from exc

    def exists(self, key: str) -> bool:
        return self._path(key).is_file()

    def delete(self, key: str) -> None:
        self._path(key).unlink(missing_ok=True)


def download(storage: Storage, key: str, dest: Path) -> None:
    with storage.open(key) as src, dest.open("wb") as out:
        shutil.copyfileobj(src, out, CHUNK)


@lru_cache
def get_storage() -> Storage:
    s = get_settings()
    if s.storage_dir is None:
        raise RuntimeError("STORAGE_DIR is not set")
    return LocalStorage(s.storage_dir)
