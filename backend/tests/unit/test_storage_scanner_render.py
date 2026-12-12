import socket
import struct
import threading
import uuid
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.core.config import Settings
from app.documents import pipeline, render
from app.documents.scanner import ClamdScanner, ScannerUnavailable, parse_reply
from app.documents.storage import LocalStorage, StorageError, key_for
from tests import docs

F, D = uuid.uuid4(), uuid.uuid4()

# --- storage ---


def test_local_storage_round_trip_and_atomic_overwrite(tmp_path):
    st = LocalStorage(tmp_path / "root")
    key = key_for(F, D, "original")
    st.put_bytes(key, b"one")
    st.put_bytes(key, b"two")
    with st.open(key) as f:
        assert f.read() == b"two"
    assert st.exists(key)
    assert not [p for p in (tmp_path / "root").rglob(".tmp-*")]  # no temp files left behind
    st.delete(key)
    assert not st.exists(key)
    with pytest.raises(StorageError):
        st.open(key)


@pytest.mark.parametrize(
    "key",
    [
        "../etc/passwd",
        f"firms/{F}/documents/{D}/../../../x",
        f"firms/{F}/documents/{D}//x",
        "/etc/passwd",
        f"firms/{F}/other/{D}/x",
        f"firms/not-a-uuid/documents/{D}/x",
        f"firms/{F}/documents/{D}/UPPER",
    ],
)
def test_local_storage_refuses_bad_keys(tmp_path, key):
    st = LocalStorage(tmp_path)
    with pytest.raises(StorageError):
        st.put_bytes(key, b"x")


def test_key_for_rejects_unsafe_names():
    with pytest.raises(StorageError):
        key_for(F, D, "../x")
    assert key_for(F, D, "pages/3.png").endswith("/pages/3.png")


# --- clamd protocol ---


class FakeClamd:
    """Speaks the INSTREAM protocol; replies with a fixed verdict and records what it received."""

    def __init__(self, reply: bytes, *, close_early: bool = False) -> None:
        self.reply, self.close_early, self.received = reply, close_early, b""
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(1)
        self.port = self.sock.getsockname()[1]
        threading.Thread(target=self._serve, daemon=True).start()

    def _recv_exact(self, conn: socket.socket, n: int) -> bytes:
        buf = b""
        while len(buf) < n:
            part = conn.recv(n - len(buf))
            if not part:
                raise ConnectionError
            buf += part
        return buf

    def _serve(self) -> None:
        conn, _ = self.sock.accept()
        with conn:
            assert self._recv_exact(conn, 10) == b"zINSTREAM\0"
            if self.close_early:
                return
            while True:
                (n,) = struct.unpack(">I", self._recv_exact(conn, 4))
                if n == 0:
                    break
                self.received += self._recv_exact(conn, n)
            conn.sendall(self.reply)


@pytest.mark.parametrize(
    ("reply", "clean", "signature"),
    [(b"stream: OK\0", True, None), (b"stream: Win.Test.EICAR_HDB-1 FOUND\0", False, "Win.Test.EICAR_HDB-1")],
)
def test_clamd_verdicts(tmp_path, reply, clean, signature):
    data = docs.pdf("scan me") * 50  # several chunks
    f = tmp_path / "f"
    f.write_bytes(data)
    server = FakeClamd(reply)
    result = ClamdScanner("127.0.0.1", server.port, 5).scan(f)
    assert (result.clean, result.signature, result.scanner) == (clean, signature, "clamd")
    assert server.received == data


@pytest.mark.parametrize("reply", [b"INSTREAM size limit exceeded. ERROR\0", b"\0", b"stream: weird\0"])
def test_clamd_without_verdict_is_unavailable(tmp_path, reply):
    f = tmp_path / "f"
    f.write_bytes(b"x")
    with pytest.raises(ScannerUnavailable):
        ClamdScanner("127.0.0.1", FakeClamd(reply).port, 5).scan(f)


def test_clamd_unreachable_or_hanging_up_is_unavailable(tmp_path):
    f = tmp_path / "f"
    f.write_bytes(b"x" * 10)
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()  # nothing listens here now
    with pytest.raises(ScannerUnavailable):
        ClamdScanner("127.0.0.1", port, 2).scan(f)
    with pytest.raises(ScannerUnavailable):
        ClamdScanner("127.0.0.1", FakeClamd(b"", close_early=True).port, 2).scan(f)


def test_parse_reply_without_stream_prefix():
    assert parse_reply(b"OK").clean


# --- settings ---


def _settings(**kw):
    # Explicit values: the integration conftest sets SCANNER and EXTRACTION_PROVIDER in the environment.
    kw.setdefault("extraction_provider", "anthropic")
    kw.setdefault("sms_provider", "disabled")
    return Settings(database_url="postgresql://x", mfa_encryption_key="k", **kw)


def test_disabled_scanner_is_refused_in_production():
    with pytest.raises(ValidationError, match="SCANNER=disabled"):
        _settings(env="production", scanner="disabled", storage_dir="/srv/docs")
    assert _settings(env="local", scanner="disabled").scanner == "disabled"
    assert _settings(env="production", scanner="clamd", storage_dir="/srv/docs").scanner == "clamd"


def test_fake_extraction_provider_is_refused_in_production():
    with pytest.raises(ValidationError, match="EXTRACTION_PROVIDER=fake"):
        _settings(env="production", scanner="clamd", storage_dir="/srv/docs", extraction_provider="fake")
    assert _settings(env="test", extraction_provider="fake").extraction_provider == "fake"


def test_fake_sms_is_refused_in_production_and_template_needs_code():
    with pytest.raises(ValidationError, match="SMS_PROVIDER=fake"):
        _settings(env="production", scanner="clamd", storage_dir="/srv/docs", sms_provider="fake")
    with pytest.raises(ValidationError, match="must contain"):
        _settings(env="test", sms_otp_template="Your code is ready")


def test_storage_dir_is_required_in_production():
    with pytest.raises(ValidationError, match="STORAGE_DIR"):
        _settings(env="production", scanner="clamd", storage_dir=None)


# --- page preparation (child process) ---


@pytest.fixture
def cfg(tmp_path):
    return _settings(env="test", scanner="disabled", storage_dir=tmp_path, max_pages_per_document=5,
                     render_long_edge_px=1000, render_timeout_seconds=30)  # fmt: skip


def _render(tmp_path: Path, data: bytes, mime: str, cfg: Settings) -> pipeline.RenderResult:
    src, out = tmp_path / "src", tmp_path / "out"
    src.write_bytes(data)
    out.mkdir(exist_ok=True)
    return pipeline.run_render(src, mime, out, cfg)


def test_render_text_pdf(tmp_path, cfg):
    r = _render(tmp_path, docs.pdf("Invoice INV-001 total 1180.00", "Page two"), "application/pdf", cfg)
    assert r.ok, r
    assert [p["n"] for p in r.pages] == [1, 2]
    assert r.pages[0]["text_chars"] > 15
    assert max(r.pages[0]["width"], r.pages[0]["height"]) == 1000
    assert "INV-001" in (tmp_path / "out" / "1.txt").read_text()
    assert (tmp_path / "out" / "2.png").read_bytes().startswith(b"\x89PNG")


def test_render_scanned_pdf_has_no_text(tmp_path, cfg):
    r = _render(tmp_path, docs.scanned_pdf(), "application/pdf", cfg)
    assert r.ok and r.pages[0]["text_chars"] == 0


@pytest.mark.parametrize(
    ("data", "mime", "code"),
    [
        (docs.encrypted_pdf(), "application/pdf", "PDF_ENCRYPTED"),
        (b"%PDF-1.4\nthis is not a pdf", "application/pdf", "PDF_CORRUPT"),
        (docs.pdf(*[str(i) for i in range(6)]), "application/pdf", "TOO_MANY_PAGES"),
        (docs.image("JPEG")[:500], "image/jpeg", "IMAGE_CORRUPT"),
        (docs.image("PNG"), "image/jpeg", "IMAGE_CORRUPT"),  # content does not match the sniffed type
    ],
)
def test_render_refusals(tmp_path, cfg, data, mime, code):
    r = _render(tmp_path, data, mime, cfg)
    assert (r.ok, r.code) == (False, code)
    assert r.message


def test_render_image_is_downscaled_and_exif_rotated(tmp_path, cfg):
    # 1200x1600 portrait stored with EXIF orientation 6 (rotate 90): displayed as 1600x1200 landscape.
    r = _render(tmp_path, docs.image("JPEG", size=(1200, 1600), exif_orientation=6), "image/jpeg", cfg)
    assert r.ok
    assert (r.pages[0]["width"], r.pages[0]["height"]) == (1000, 750)


def test_render_refuses_decompression_bombs(tmp_path, cfg, monkeypatch):
    monkeypatch.setattr(pipeline, "RENDER_MAX_PIXELS", 1000 * 1000)
    r = _render(tmp_path, docs.image("PNG", size=(1500, 1500)), "image/png", cfg)
    assert (r.ok, r.code) == (False, "IMAGE_TOO_LARGE")


def test_render_timeout_kills_the_child(tmp_path, cfg, monkeypatch):
    slow = tmp_path / "slow.py"
    slow.write_text("import time; time.sleep(30)")
    monkeypatch.setattr(render, "__file__", str(slow))
    cfg = cfg.model_copy(update={"render_timeout_seconds": 1})
    r = _render(tmp_path, docs.pdf("x"), "application/pdf", cfg)
    assert (r.ok, r.code) == (False, "PROCESSING_TIMEOUT")


@pytest.mark.parametrize(
    "script",
    ["import os; os.abort()", "print('not json')", 'print(\'{"ok": true, "pages": [{"n": 1}]}\')'],
)
def test_render_crash_or_garbage_output(tmp_path, cfg, monkeypatch, script):
    bad = tmp_path / "bad.py"
    bad.write_text(script)
    monkeypatch.setattr(render, "__file__", str(bad))
    r = _render(tmp_path, docs.pdf("x"), "application/pdf", cfg)
    assert (r.ok, r.code) == (False, "PROCESSING_CRASHED")


def test_render_script_imports_nothing_from_app():
    """It runs with `python -I` from its own folder, so an `app` import would fail in production."""
    source = Path(render.__file__).read_text()
    assert "from app" not in source and "import app" not in source
