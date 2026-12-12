import hashlib
import io
import zipfile
from pathlib import Path

import pytest

from app.core.errors import AppError
from app.documents import intake
from tests import docs

LIMITS = intake.ZipLimits(max_entries=10, max_total_bytes=5_000_000, max_entry_bytes=2_000_000, max_ratio=100)


# --- sniffing ---


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        (docs.pdf("x"), intake.PDF),
        (b"\xef\xbb\xbf  %PDF-1.7\n", intake.PDF),  # junk before the header is tolerated
        (docs.image("JPEG"), intake.JPEG),
        (docs.image("PNG"), intake.PNG),
        (docs.zip_of({"a.pdf": docs.pdf("a")}), intake.ZIP),
        (b"MZ\x90\x00" + b"\0" * 100, None),  # a Windows executable
        (b"<html><script>alert(1)</script>", None),
        (b"GIF89a....", None),
        (b"II*\x00", None),  # TIFF is not supported
        (b"", None),
    ],
)
def test_sniff_uses_content_not_name(data, expected):
    assert intake.sniff(data[:1024]) == expected


def test_pdf_header_beyond_1024_bytes_is_not_a_pdf():
    assert intake.sniff((b"x" * 1024 + b"%PDF-1.7")[:1024]) is None


# --- filenames ---


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("invoice.pdf", "invoice.pdf"),
        ("../../etc/passwd", "passwd"),
        ("C:\\Users\\me\\Desktop\\bill.pdf", "bill.pdf"),
        ("/abs/path/x.pdf", "x.pdf"),
        ("evil\x00name\r\n.pdf", "evil_name__.pdf"),
        ('a<b>c:"d|e?f*.pdf', "a_b_c__d_e_f_.pdf"),
        ("", "unnamed"),
        (None, "unnamed"),
        ("..", "unnamed"),
        ("e\u0301.pdf", "\u00e9.pdf"),  # NFC-normalised
    ],
)
def test_clean_filename(raw, expected):
    assert intake.clean_filename(raw) == expected


def test_clean_filename_keeps_safe_dirs_for_zip_entries():
    assert intake.clean_filename("../May/./inv 1.pdf", keep_dirs=True) == "May/inv 1.pdf"


def test_clean_filename_truncates_but_keeps_extension():
    out = intake.clean_filename("a" * 400 + ".pdf")
    assert len(out) <= 255 and out.endswith(".pdf")


# --- spooling ---


def test_spool_hashes_and_measures(tmp_path):
    data = docs.pdf("spool")
    s = intake.spool(io.BytesIO(data), tmp_path / "f", max_bytes=10**6, too_large=AppError(413, "X", "x"))
    assert (s.size, s.sha256) == (len(data), hashlib.sha256(data).hexdigest())
    assert s.head == data[:1024] and (tmp_path / "f").read_bytes() == data


def test_spool_stops_at_the_limit(tmp_path):
    with pytest.raises(AppError) as e:
        intake.spool(
            io.BytesIO(b"x" * 101), tmp_path / "f", max_bytes=100, too_large=AppError(413, "BIG", "x")
        )
    assert e.value.code == "BIG"


# --- zip expansion ---


def _expand(tmp_path: Path, data: bytes, limits: intake.ZipLimits = LIMITS) -> list[intake.ZipEntry]:
    archive = tmp_path / "a.zip"
    archive.write_bytes(data)
    work = tmp_path / "work"
    work.mkdir()
    return intake.expand_zip(archive, work, limits)


def _code(tmp_path: Path, data: bytes, limits: intake.ZipLimits = LIMITS) -> str:
    with pytest.raises(AppError) as e:
        _expand(tmp_path, data, limits)
    assert e.value.status == 422
    return e.value.code


def test_zip_expands_supported_files_and_marks_others(tmp_path):
    entries = _expand(
        tmp_path,
        docs.zip_of({
            "May/inv1.pdf": docs.pdf("one"), "photo.jpg": docs.image("JPEG"), "notes.txt": b"hello",
            "inner.zip": docs.zip_of({"x.pdf": docs.pdf("x")}), "empty.pdf": b"",
            "__MACOSX/._inv1.pdf": b"junk", ".DS_Store": b"junk", "folder/": b"",
        }),
    )  # fmt: skip
    by_name = {e.name: e for e in entries}
    assert set(by_name) == {"May/inv1.pdf", "photo.jpg", "notes.txt", "inner.zip", "empty.pdf"}
    assert by_name["May/inv1.pdf"].mime == intake.PDF and by_name["May/inv1.pdf"].spooled
    assert by_name["photo.jpg"].mime == intake.JPEG
    assert by_name["notes.txt"].reject_code == "UNSUPPORTED_TYPE" and by_name["notes.txt"].spooled is None
    assert by_name["inner.zip"].reject_code == "NESTED_ARCHIVE"
    assert by_name["empty.pdf"].reject_code == "EMPTY_FILE"
    spooled = by_name["May/inv1.pdf"].spooled
    assert spooled.path.read_bytes() == docs.pdf("one")
    # Files land under generated names only, never under names from the archive.
    assert all(p.name.startswith("entry-") for p in (tmp_path / "work").iterdir())


def test_zip_path_traversal_names_never_escape(tmp_path):
    entries = _expand(
        tmp_path, docs.zip_of({"../../../../tmp/evil.pdf": docs.pdf("e"), "/abs.pdf": docs.pdf("f")})
    )
    assert {e.name for e in entries} == {"tmp/evil.pdf", "abs.pdf"}
    assert not (tmp_path.parent / "tmp" / "evil.pdf").exists()
    assert {p.parent for p in (tmp_path / "work").iterdir()} == {tmp_path / "work"}


def test_zip_too_many_entries(tmp_path):
    files = {f"{i}.pdf": docs.pdf(str(i)) for i in range(11)}
    assert _code(tmp_path, docs.zip_of(files)) == "ZIP_TOO_MANY_ENTRIES"


def test_zip_bomb_by_ratio(tmp_path):
    # 3 MB of zeros compresses to a few KB: ratio far beyond 100.
    limits = intake.ZipLimits(
        max_entries=10, max_total_bytes=50_000_000, max_entry_bytes=20_000_000, max_ratio=100
    )
    assert (
        _code(tmp_path, docs.zip_of({"z.pdf": b"%PDF-" + b"\0" * 3_000_000}), limits) == "ZIP_BOMB_SUSPECTED"
    )


def test_zip_total_size_limit_from_headers(tmp_path):
    limits = intake.ZipLimits(max_entries=10, max_total_bytes=1000, max_entry_bytes=10_000, max_ratio=1000)
    data = docs.zip_of({"a.pdf": docs.pdf("a" * 600), "b.pdf": docs.pdf("b" * 600)})
    assert _code(tmp_path, data, limits) == "ZIP_TOO_LARGE"


def test_zip_lying_headers_are_caught_while_reading(tmp_path):
    """Declared sizes in the central directory are patched to look tiny; the real data is large."""
    big = b"%PDF-1.4\n" + bytes(range(256)) * 8000  # ~2 MB, poorly compressible
    raw = bytearray(docs.zip_of({"a.pdf": big}, method=zipfile.ZIP_STORED))
    # Patch the uncompressed size in the local header (offset 22) and central directory (offset 24).
    cd = raw.rfind(b"PK\x01\x02")
    raw[22:26] = (10).to_bytes(4, "little")
    raw[cd + 24 : cd + 28] = (10).to_bytes(4, "little")
    limits = intake.ZipLimits(
        max_entries=10, max_total_bytes=1_000_000, max_entry_bytes=500_000, max_ratio=1000
    )
    with pytest.raises(AppError) as e:
        _expand(tmp_path, bytes(raw), limits)
    # Either the reader notices the size mismatch (corrupt) or our cap fires; never a silent 2 MB write.
    assert e.value.code in {"ZIP_CORRUPT", "ZIP_TOO_LARGE"}


def test_zip_entry_too_large_is_rejected_individually(tmp_path):
    limits = intake.ZipLimits(
        max_entries=10, max_total_bytes=10_000_000, max_entry_bytes=1000, max_ratio=1000
    )
    entries = _expand(
        tmp_path, docs.zip_of({"big.pdf": docs.pdf("x" * 2000), "ok.pdf": docs.pdf("ok")}), limits
    )
    by_name = {e.name: e for e in entries}
    assert by_name["big.pdf"].reject_code == "FILE_TOO_LARGE"
    assert by_name["ok.pdf"].spooled is not None


def test_zip_encrypted(tmp_path):
    raw = bytearray(docs.zip_of({"a.pdf": docs.pdf("a")}, method=zipfile.ZIP_STORED))
    raw[6] |= 0x1  # general purpose flag bit 0 (encrypted), local header
    cd = raw.rfind(b"PK\x01\x02")
    raw[cd + 8] |= 0x1  # and central directory
    assert _code(tmp_path, bytes(raw)) == "ZIP_ENCRYPTED"


@pytest.mark.parametrize(
    ("data", "code"),
    [
        (b"PK\x03\x04garbage-not-a-zip", "ZIP_CORRUPT"),
        (docs.zip_of({}), "ZIP_EMPTY"),
        (docs.zip_of({"__MACOSX/x": b"1", ".hidden": b"2"}), "ZIP_EMPTY"),
    ],
)
def test_zip_archive_level_errors(tmp_path, data, code):
    assert _code(tmp_path, data) == code


def test_zip_crc_mismatch_is_corrupt(tmp_path):
    raw = bytearray(docs.zip_of({"a.pdf": docs.pdf("crc")}, method=zipfile.ZIP_STORED))
    i = raw.find(b"%PDF")
    raw[i + 20] ^= 0xFF  # flip a byte of the stored data
    assert _code(tmp_path, bytes(raw)) == "ZIP_CORRUPT"
