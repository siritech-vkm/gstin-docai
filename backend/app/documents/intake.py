"""Upload intake checks (architecture doc §6.1 step 1). Pure functions over local temp files.

- The type comes from the file's leading bytes, never from its name or the client's Content-Type.
- Sizes are measured while reading. Declared sizes, including zip headers, are never trusted.
- Zip archives are expanded with limits on entries, total size and compression ratio. Nested archives
  and encrypted archives are refused. Entry names are only ever used as display names: nothing is
  written to disk under a name taken from the archive.
- Nothing uploaded is ever executed.
"""

import hashlib
import re
import unicodedata
import zipfile
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

from app.core.errors import AppError

CHUNK = 1024 * 1024
PDF, JPEG, PNG, ZIP = "application/pdf", "image/jpeg", "image/png", "application/zip"
DOCUMENT_TYPES = frozenset({PDF, JPEG, PNG})
SUPPORTED_HINT = "PDF, JPEG, PNG, or a ZIP of those"
# Small archives compress well legitimately; the ratio rule applies beyond this many bytes.
_RATIO_FLOOR = 1024 * 1024


def sniff(head: bytes) -> str | None:
    """Content type from magic bytes. `head` should be the first 1024 bytes of the file."""
    if head.startswith(b"\xff\xd8\xff"):
        return JPEG
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return PNG
    if head.startswith(b"PK\x03\x04") or head.startswith(b"PK\x05\x06"):  # local header / empty archive
        return ZIP
    # The PDF header may follow a few bytes of junk; readers accept it anywhere in the first 1024 bytes.
    if b"%PDF-" in head[:1024]:
        return PDF
    return None


_UNSAFE_CHARS = re.compile(r'[\x00-\x1f\x7f<>:"|?*\\]')


def clean_component(part: str) -> str:
    part = unicodedata.normalize("NFC", part)
    part = _UNSAFE_CHARS.sub("_", part).strip().strip(".")
    return part


def clean_filename(name: str | None, *, keep_dirs: bool = False) -> str:
    """A safe display name. Drops drive letters, `..`, control characters and leading separators."""
    raw = (name or "").replace("\\", "/")
    parts = [clean_component(p) for p in raw.split("/")]
    parts = [p for p in parts if p and p not in (".", "..") and not re.fullmatch(r"[A-Za-z]:", p)]
    if not parts:
        return "unnamed"
    joined = "/".join(parts) if keep_dirs else parts[-1]
    if len(joined) > 255:  # keep the extension visible
        stem, dot, ext = joined.rpartition(".")
        joined = (stem[: 250 - len(ext)] + "…" + dot + ext) if dot and len(ext) <= 10 else joined[:255]
    return joined


@dataclass(frozen=True)
class Spooled:
    path: Path
    size: int
    sha256: str
    head: bytes


def spool(src: BinaryIO, dest: Path, *, max_bytes: int, too_large: AppError) -> Spooled:
    """Copy `src` to `dest`, hashing as it goes; raise `too_large` past `max_bytes`."""
    h, size, head = hashlib.sha256(), 0, b""
    with dest.open("wb") as out:
        while chunk := src.read(CHUNK):
            size += len(chunk)
            if size > max_bytes:
                raise too_large
            if len(head) < 1024:
                head += chunk[: 1024 - len(head)]
            h.update(chunk)
            out.write(chunk)
    return Spooled(dest, size, h.hexdigest(), head)


@dataclass(frozen=True)
class ZipLimits:
    max_entries: int
    max_total_bytes: int
    max_entry_bytes: int
    max_ratio: int


@dataclass(frozen=True)
class ZipEntry:
    name: str
    spooled: Spooled | None  # None when the entry was refused before or while reading it
    mime: str | None
    reject_code: str | None = None
    reject_message: str | None = None


def _zip_error(code: str, message: str) -> AppError:
    return AppError(422, code, message)


def _skip(info: zipfile.ZipInfo) -> bool:
    """OS noise that users never meant to upload."""
    name = info.filename.replace("\\", "/")
    base = name.rstrip("/").rsplit("/", 1)[-1]
    return info.is_dir() or name.startswith("__MACOSX/") or base.startswith(".") or base == "Thumbs.db"


class _EntryTooLarge(Exception):
    pass


def _capped(src: BinaryIO, *, cap: int, ratio_cap: int, on_ratio: AppError) -> Iterator[bytes]:
    total = 0
    while chunk := src.read(CHUNK):
        total += len(chunk)
        if total > ratio_cap:
            raise on_ratio
        if total > cap:
            raise _EntryTooLarge
        yield chunk


def expand_zip(archive: Path, workdir: Path, limits: ZipLimits) -> list[ZipEntry]:
    """Expand an archive into numbered files in `workdir`. Archive-level problems raise 422."""
    try:
        zf = zipfile.ZipFile(archive)
    except (zipfile.BadZipFile, OSError) as exc:
        raise _zip_error("ZIP_CORRUPT", "The ZIP file is damaged or not a ZIP file") from exc
    with zf:
        infos = [i for i in zf.infolist() if not _skip(i)]
        if not infos:
            raise _zip_error("ZIP_EMPTY", "The ZIP file contains no documents")
        if len(infos) > limits.max_entries:
            raise _zip_error("ZIP_TOO_MANY_ENTRIES", f"A ZIP may contain at most {limits.max_entries} files")
        if any(i.flag_bits & 0x1 for i in infos):
            raise _zip_error("ZIP_ENCRYPTED", "Password-protected ZIP files are not supported")
        if sum(i.file_size for i in infos) > limits.max_total_bytes:
            raise _zip_error("ZIP_TOO_LARGE", "The ZIP file expands beyond the allowed size")

        bomb = _zip_error("ZIP_BOMB_SUSPECTED", "The ZIP file's compression ratio is not plausible")
        entries: list[ZipEntry] = []
        total = 0
        for n, info in enumerate(infos):
            name = clean_filename(info.filename, keep_dirs=True)
            dest = workdir / f"entry-{n:05d}"
            ratio_cap = max(info.compress_size * limits.max_ratio, _RATIO_FLOOR)
            h, size, head = hashlib.sha256(), 0, b""
            try:
                with zf.open(info) as src, dest.open("wb") as out:
                    for chunk in _capped(src, cap=limits.max_entry_bytes, ratio_cap=ratio_cap, on_ratio=bomb):
                        size += len(chunk)
                        total += len(chunk)
                        if total > limits.max_total_bytes:
                            raise _zip_error("ZIP_TOO_LARGE", "The ZIP file expands beyond the allowed size")
                        if len(head) < 1024:
                            head += chunk[: 1024 - len(head)]
                        h.update(chunk)
                        out.write(chunk)
            except _EntryTooLarge:
                dest.unlink(missing_ok=True)
                entries.append(
                    ZipEntry(name, None, None, "FILE_TOO_LARGE", "This file is larger than allowed")
                )
                continue
            except (zipfile.BadZipFile, EOFError, OSError, NotImplementedError) as exc:
                # CRC mismatch, truncated data, unsupported compression method.
                raise _zip_error(
                    "ZIP_CORRUPT", "The ZIP file is damaged or uses an unsupported format"
                ) from exc

            spooled = Spooled(dest, size, h.hexdigest(), head)
            mime = sniff(head)
            if size == 0:
                entries.append(ZipEntry(name, None, None, "EMPTY_FILE", "This file is empty"))
            elif mime == ZIP:
                entries.append(ZipEntry(name, None, ZIP, "NESTED_ARCHIVE", "ZIP files inside a ZIP are not supported"))  # fmt: skip
            elif mime is None:
                entries.append(ZipEntry(name, None, None, "UNSUPPORTED_TYPE", f"Supported types: {SUPPORTED_HINT}"))  # fmt: skip
            else:
                entries.append(ZipEntry(name, spooled, mime))
            if entries[-1].spooled is None:
                dest.unlink(missing_ok=True)
        return entries
