"""Upload intake → job queue → worker → prepared pages, through the real API and Postgres (RLS on)."""

import hashlib
import io

import pytest
from sqlalchemy import text

from app.documents import pipeline
from app.documents import scanner as scanner_mod
from app.documents.pipeline import KIND_PREPARE
from app.documents.scanner import ScannerUnavailable, ScanResult
from app.worker import default_handlers, new_worker_id, run_once
from tests import docs
from tests.integration.conftest import gstin, reset_caches

API = "/api/v1"
PDF = "application/pdf"


def drain(limit: int = 1000, kinds: tuple[str, ...] = (KIND_PREPARE,)) -> int:
    """Run the worker until nothing runnable of `kinds` is left. Returns the number of jobs run.

    Intake tests run only page preparation; extraction has its own tests (test_extraction.py).
    """
    worker, n = new_worker_id(), 0
    handlers = {k: h for k, h in default_handlers().items() if k in kinds}
    while run_once(worker, handlers):
        n += 1
        assert n < limit, "queue did not drain"
    return n


@pytest.fixture
def preparer(world):
    firm = world.firm("acme")
    return world.login(firm, "preparer")


def make_period(actor, gstin_body: str = "29AAAAA0000A1Z", month: int = 5) -> dict:
    client = actor.post(f"{API}/clients", json={"legal_name": f"Client {gstin_body}"}).json()
    reg = actor.post(
        f"{API}/clients/{client['id']}/registrations",
        json={"gstin": gstin(gstin_body), "registration_type": "regular", "filing_frequency": "monthly"},
    ).json()
    period = actor.post(
        f"{API}/registrations/{reg['id']}/periods", json={"year": 2025, "month": month}
    ).json()
    return period


@pytest.fixture
def batch(preparer) -> dict:
    period = make_period(preparer)
    r = preparer.post(f"{API}/periods/{period['id']}/batches")
    assert r.status_code == 201, r.text
    return r.json()


def upload(actor, batch_id: str, data: bytes, name: str = "invoice.pdf", ctype: str = PDF):
    return actor.post(f"{API}/batches/{batch_id}/files", files={"file": (name, data, ctype)})


def doc(actor, doc_id: str) -> dict:
    return actor.get(f"{API}/documents/{doc_id}").json()


# --- happy path ---


def test_upload_pdf_then_worker_prepares_pages(preparer, batch, owner):
    data = docs.pdf("Invoice INV-1 page 1", "page 2")
    r = upload(preparer, batch["id"], data)
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["created"] is True and len(body["documents"]) == 1
    d = body["documents"][0]
    assert (d["status"], d["mime"], d["size_bytes"], d["original_filename"]) == (
        "uploaded",
        PDF,
        len(data),
        "invoice.pdf",
    )
    assert owner.scalar(text("select count(*) from jobs where status = 'queued'")) == 1

    assert drain() == 1
    d = doc(preparer, d["id"])
    assert (d["status"], d["page_count"], d["failure_code"]) == ("queued", 2, None)
    assert d["pages"][0]["text_chars"] > 10

    page = preparer.get(f"{API}/documents/{d['id']}/pages/2")
    assert page.status_code == 200 and page.headers["content-type"] == "image/png"
    assert page.content.startswith(b"\x89PNG")
    assert preparer.get(f"{API}/documents/{d['id']}/pages/3").status_code == 404
    assert preparer.get(f"{API}/documents/{d['id']}/pages/0").status_code == 404

    content = preparer.get(f"{API}/documents/{d['id']}/content")
    assert content.status_code == 200 and content.content == data
    assert content.headers["content-type"] == "application/octet-stream"
    assert content.headers["content-disposition"].startswith("attachment;")
    assert content.headers["x-content-type-options"] == "nosniff"

    actions = owner.scalars(text("select action from audit_events order by id")).all()
    for a in ("batch.created", "document.uploaded", "document.prepared", "document.downloaded"):
        assert a in actions
    assert owner.scalar(text("select status from jobs where kind = 'document.prepare'")) == "succeeded"
    assert owner.scalar(text("select status from jobs where kind = 'document.extract'")) == "queued"

    b = preparer.get(f"{API}/batches/{batch['id']}").json()
    assert b["counts"] == {"queued": 1} and b["total_bytes"] == len(data)


def test_images_are_prepared_as_one_page(preparer, batch):
    jpg = upload(preparer, batch["id"], docs.image("JPEG"), "photo.jpg", "image/jpeg").json()["documents"][0]
    png = upload(preparer, batch["id"], docs.image("PNG", size=(800, 600)), "s.png", "image/png").json()[
        "documents"
    ][0]
    drain()
    assert doc(preparer, jpg["id"])["page_count"] == 1
    assert doc(preparer, png["id"])["status"] == "queued"


def test_scanned_pdf_reports_no_text_layer(preparer, batch):
    d = upload(preparer, batch["id"], docs.scanned_pdf(), "scan.pdf").json()["documents"][0]
    drain()
    assert doc(preparer, d["id"])["pages"][0]["text_chars"] == 0


# --- intake refusals ---


@pytest.mark.parametrize(
    ("data", "name", "status", "code"),
    [
        (b"MZ\x90\x00 this is an exe", "invoice.pdf", 415, "UNSUPPORTED_TYPE"),  # spoofed extension
        (b"<script>alert(1)</script>", "x.html", 415, "UNSUPPORTED_TYPE"),
        (b"", "empty.pdf", 400, "EMPTY_FILE"),
        (b"PK\x03\x04 not really a zip", "a.zip", 422, "ZIP_CORRUPT"),
    ],
)
def test_upload_refusals(preparer, batch, owner, data, name, status, code):
    r = upload(preparer, batch["id"], data, name)
    assert r.status_code == status, r.text
    assert r.json()["error"]["code"] == code
    assert owner.scalar(text("select count(*) from documents")) == 0
    assert owner.scalar(text("select count(*) from jobs")) == 0


def test_type_comes_from_content_not_declared_type(preparer, batch):
    r = upload(preparer, batch["id"], docs.pdf("real pdf"), "photo.jpg", "image/jpeg")
    assert r.status_code == 201 and r.json()["documents"][0]["mime"] == PDF


def test_upload_requires_a_file(preparer, batch):
    r = preparer.post(f"{API}/batches/{batch['id']}/files")
    assert r.status_code == 400 and r.json()["error"]["code"] == "VALIDATION_ERROR"


@pytest.fixture
def small_limits(monkeypatch):
    monkeypatch.setenv("UPLOAD_MAX_FILE_MB", "1")
    monkeypatch.setenv("UPLOAD_MAX_BATCH_MB", "2")
    reset_caches()
    yield
    monkeypatch.undo()
    reset_caches()


def _blob(size: int, tag: str) -> bytes:
    """A PDF-sniffing blob of `size` bytes with unique content."""
    head = f"%PDF-1.4 {tag}\n".encode()
    return head + hashlib.sha256(tag.encode()).digest() * ((size - len(head)) // 32 + 1)


def test_file_over_the_limit_is_413(preparer, batch, small_limits, owner):
    r = upload(preparer, batch["id"], _blob(1024 * 1024 + 10, "big"))
    assert r.status_code == 413 and r.json()["error"]["code"] == "FILE_TOO_LARGE"
    assert owner.scalar(text("select count(*) from documents")) == 0


def test_body_over_the_hard_limit_is_refused_before_parsing(preparer, batch, small_limits):
    r = upload(preparer, batch["id"], _blob(3 * 1024 * 1024, "huge"))
    assert r.status_code == 413 and r.json()["error"]["code"] == "PAYLOAD_TOO_LARGE"


def test_chunked_body_without_length_is_counted(preparer, batch, small_limits):
    boundary = "b0undary"
    payload = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"x.pdf\"\r\n"
               f"Content-Type: application/pdf\r\n\r\n").encode() + _blob(3 * 1024 * 1024, "chunk") + \
              f"\r\n--{boundary}--\r\n".encode()  # fmt: skip

    def gen():
        for i in range(0, len(payload), 64 * 1024):
            yield payload[i : i + 64 * 1024]

    r = preparer.client.post(f"{API}/batches/{batch['id']}/files", content=gen(),
                             headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})  # fmt: skip
    assert r.status_code == 413, r.text
    assert r.json()["error"]["code"] == "PAYLOAD_TOO_LARGE"  # the streaming counter, not the later file check


def test_json_routes_have_a_small_body_limit(preparer):
    r = preparer.post(f"{API}/clients", content=b"{" + b" " * (2 * 1024 * 1024) + b"}",
                      headers={"Content-Type": "application/json"})  # fmt: skip
    assert r.status_code == 413


def test_batch_size_limit(preparer, batch, small_limits):
    for i in range(2):
        assert upload(preparer, batch["id"], _blob(900 * 1024, f"part{i}")).status_code == 201
    r = upload(preparer, batch["id"], _blob(900 * 1024, "part3"))
    assert r.status_code == 413 and r.json()["error"]["code"] == "BATCH_TOO_LARGE"


def test_refused_upload_leaves_no_stored_files(preparer, batch, small_limits):
    from app.core.config import get_settings

    for i in range(2):
        upload(preparer, batch["id"], _blob(900 * 1024, f"keep{i}"))
    before = {p for p in get_settings().storage_dir.rglob("*") if p.is_file()}
    assert upload(preparer, batch["id"], _blob(900 * 1024, "over")).status_code == 413
    after = {p for p in get_settings().storage_dir.rglob("*") if p.is_file()}
    assert after == before


# --- idempotency and duplicates ---


def test_same_file_twice_in_a_batch_is_idempotent(preparer, batch, owner):
    data = docs.pdf("dup")
    first = upload(preparer, batch["id"], data)
    second = upload(preparer, batch["id"], data, "renamed.pdf")
    assert (first.status_code, second.status_code) == (201, 200)
    assert second.json()["created"] is False
    assert second.json()["documents"][0]["id"] == first.json()["documents"][0]["id"]
    assert owner.scalar(text("select count(*) from documents")) == 1
    assert owner.scalar(text("select count(*) from jobs")) == 1


def test_same_content_in_another_batch_is_a_linked_duplicate(preparer, batch, owner):
    data = docs.pdf("again")
    original = upload(preparer, batch["id"], data).json()["documents"][0]
    other = preparer.post(f"{API}/periods/{batch['return_period_id']}/batches").json()
    dup = upload(preparer, other["id"], data).json()["documents"][0]
    assert (dup["status"], dup["duplicate_of_id"]) == ("duplicate", original["id"])
    assert owner.scalar(text("select count(*) from jobs")) == 1  # duplicates are not processed

    # A different registration is not a duplicate, even with the same content.
    p2 = make_period(preparer, "29BBBBB1111B1Z")
    b2 = preparer.post(f"{API}/periods/{p2['id']}/batches").json()
    assert upload(preparer, b2["id"], data).json()["documents"][0]["status"] == "uploaded"

    # The preparer may process a duplicate anyway.
    r = preparer.post(f"{API}/documents/{dup['id']}/retry")
    assert r.status_code == 200 and r.json()["status"] == "uploaded"
    drain()
    d = doc(preparer, dup["id"])
    assert d["status"] == "queued" and d["duplicate_of_id"] == original["id"]


# --- zip ---


def test_zip_is_expanded_into_documents(preparer, batch, owner):
    inner_pdf = docs.pdf("from zip")
    data = docs.zip_of({
        "May/a.pdf": inner_pdf, "May/b.jpg": docs.image("JPEG"), "readme.txt": b"hello",
        "nested.zip": docs.zip_of({"x.pdf": docs.pdf("x")}), "__MACOSX/._a.pdf": b"junk",
        "copy-of-a.pdf": inner_pdf,
    })  # fmt: skip
    r = upload(preparer, batch["id"], data, "may.zip", "application/zip")
    assert r.status_code == 201, r.text
    top, *children = r.json()["documents"]
    assert top["status"] == "expanded" and top["mime"] == "application/zip"
    by_name = {c["original_filename"]: c for c in children}
    assert set(by_name) == {"May/a.pdf", "May/b.jpg", "readme.txt", "nested.zip", "copy-of-a.pdf"}
    assert all(c["parent_document_id"] == top["id"] for c in children)
    assert (
        by_name["readme.txt"]["status"] == "rejected"
        and by_name["readme.txt"]["failure_code"] == "UNSUPPORTED_TYPE"
    )
    assert by_name["nested.zip"]["failure_code"] == "NESTED_ARCHIVE"
    assert by_name["copy-of-a.pdf"]["status"] == "duplicate"
    assert by_name["copy-of-a.pdf"]["duplicate_of_id"] == by_name["May/a.pdf"]["id"]

    assert drain() == 2
    assert doc(preparer, by_name["May/a.pdf"]["id"])["status"] == "queued"
    assert doc(preparer, by_name["May/b.jpg"]["id"])["status"] == "queued"
    # A rejected entry has no content to download.
    assert preparer.get(f"{API}/documents/{by_name['readme.txt']['id']}/content").status_code == 404
    # Batch counts exclude the ZIP container itself.
    assert preparer.get(f"{API}/batches/{batch['id']}").json()["counts"] == {
        "queued": 2,
        "rejected": 2,
        "duplicate": 1,
    }

    # Re-uploading the same zip is idempotent and returns the same documents.
    again = upload(preparer, batch["id"], data, "may.zip", "application/zip")
    assert again.status_code == 200
    assert {d["id"] for d in again.json()["documents"]} == {top["id"], *(c["id"] for c in children)}


def test_zip_bomb_is_refused(preparer, batch, owner):
    r = upload(preparer, batch["id"], docs.zip_of({"z.pdf": b"%PDF-" + b"\0" * 5_000_000}), "b.zip")
    assert r.status_code == 422 and r.json()["error"]["code"] == "ZIP_BOMB_SUSPECTED"
    assert owner.scalar(text("select count(*) from documents")) == 0


# --- processing failures ---


def test_encrypted_and_corrupt_pdfs_fail_with_clear_codes(preparer, batch, owner):
    enc = upload(preparer, batch["id"], docs.encrypted_pdf(), "locked.pdf").json()["documents"][0]
    bad = upload(preparer, batch["id"], b"%PDF-1.4\nnot really", "bad.pdf").json()["documents"][0]
    drain()
    assert (doc(preparer, enc["id"])["status"], doc(preparer, enc["id"])["failure_code"]) == (
        "failed",
        "PDF_ENCRYPTED",
    )
    assert doc(preparer, bad["id"])["failure_code"] == "PDF_CORRUPT"
    # A permanent processing outcome is a successful job: no pointless retries.
    assert set(owner.scalars(text("select status from jobs where kind = 'document.prepare'")).all()) == {
        "succeeded"
    }


class FlagEverything:
    name = "clamd"

    def scan(self, path):
        return ScanResult(scanner="clamd", clean=False, signature="Eicar-Test-Signature")


class Down:
    name = "clamd"

    def scan(self, path):
        raise ScannerUnavailable("clamd unreachable: ConnectionRefusedError")


def test_malware_is_rejected_and_not_retryable(preparer, batch, monkeypatch, owner):
    monkeypatch.setattr(scanner_mod, "get_scanner", lambda: FlagEverything())
    monkeypatch.setattr("app.worker.get_scanner", lambda: FlagEverything())
    d = upload(preparer, batch["id"], docs.pdf("X5O!P%@AP")).json()["documents"][0]
    drain()
    d = doc(preparer, d["id"])
    assert (d["status"], d["failure_code"], d["page_count"]) == ("rejected", "MALWARE_DETECTED", None)
    assert owner.scalar(text("select scan_result->>'signature' from documents")) == "Eicar-Test-Signature"
    r = preparer.post(f"{API}/documents/{d['id']}/retry")
    assert r.status_code == 409 and r.json()["error"]["code"] == "DOCUMENT_NOT_RETRYABLE"
    # No page images were stored for a flagged file.
    assert preparer.get(f"{API}/documents/{d['id']}/pages/1").status_code == 404
    # Nor can the flagged original be downloaded.
    assert d["downloadable"] is False
    r = preparer.get(f"{API}/documents/{d['id']}/content")
    assert r.status_code == 409 and r.json()["error"]["code"] == "NOT_DOWNLOADABLE"


def test_only_scanned_clean_files_are_downloadable(preparer, batch, owner):
    z = upload(
        preparer,
        batch["id"],
        docs.zip_of({"a.pdf": docs.pdf("inside a zip")}),
        name="b.zip",
        ctype="application/zip",
    ).json()
    by_status = {d["status"]: d for d in z["documents"]}
    container, child = by_status["expanded"], by_status["uploaded"]
    for d in (container, child):  # nothing scanned yet; a container is never scanned
        assert preparer.get(f"{API}/documents/{d['id']}/content").status_code == 409
    drain()
    assert doc(preparer, child["id"])["downloadable"] is True
    assert preparer.get(f"{API}/documents/{child['id']}/content").status_code == 200
    assert doc(preparer, container["id"])["downloadable"] is False


def test_scanner_outage_retries_with_backoff_then_fails_then_user_retry_works(
    preparer, batch, monkeypatch, owner
):
    monkeypatch.setattr("app.worker.get_scanner", lambda: Down())
    d = upload(preparer, batch["id"], docs.pdf("wait for clamd")).json()["documents"][0]

    max_attempts = pipeline.PREPARE_MAX_ATTEMPTS
    for attempt in range(1, max_attempts + 1):
        assert drain() == 1
        job = owner.execute(
            text("select status, attempts, run_after > now() as later, last_error from jobs")
        ).one()
        owner.commit()
        if attempt < max_attempts:
            assert (job.status, job.attempts, job.later) == ("queued", attempt, True)
            assert "ScannerUnavailable" in job.last_error
            assert doc(preparer, d["id"])["status"] == "uploaded"
            owner.execute(text("update jobs set run_after = now()"))  # skip the backoff wait
            owner.commit()
    assert job.status == "failed"
    d = doc(preparer, d["id"])
    assert (d["status"], d["failure_code"]) == ("failed", "SCANNER_UNAVAILABLE")

    monkeypatch.setattr("app.worker.get_scanner", lambda: scanner_mod.DisabledScanner())
    r = preparer.post(f"{API}/documents/{d['id']}/retry")
    assert r.status_code == 200 and r.json()["version"] == 2
    assert preparer.post(f"{API}/documents/{d['id']}/retry").status_code == 409  # double click
    assert drain() == 1
    assert doc(preparer, d["id"])["status"] == "queued"


def test_tampered_storage_is_detected(preparer, batch, owner):
    from app.core.config import get_settings

    d = upload(preparer, batch["id"], docs.pdf("tamper")).json()["documents"][0]
    key = owner.scalar(text("select storage_key from documents"))
    (get_settings().storage_dir / key).write_bytes(docs.pdf("something else"))
    drain()
    assert doc(preparer, d["id"])["failure_code"] == "STORAGE_INTEGRITY"


# --- permissions ---


def test_roles(world, preparer, batch):
    reviewer = world.login(preparer.firm_id, "reviewer")
    auditor = world.login(preparer.firm_id, "auditor")
    admin = world.login(preparer.firm_id, "admin")
    data = docs.pdf("roles")
    for who in (reviewer, auditor):
        assert upload(who, batch["id"], data).status_code == 403
        assert who.post(f"{API}/periods/{batch['return_period_id']}/batches").status_code == 403
    d = upload(admin, batch["id"], data).json()["documents"][0]
    drain()  # only scanned files can be downloaded
    for who in (reviewer, auditor):
        assert who.get(f"{API}/batches/{batch['id']}/documents").status_code == 200
        assert who.get(f"{API}/documents/{d['id']}/content").status_code == 200
        assert who.post(f"{API}/documents/{d['id']}/retry").status_code == 403


def test_csrf_required_for_upload(preparer, batch):
    del preparer.client.headers["X-CSRF-Token"]
    r = upload(preparer, batch["id"], docs.pdf("csrf"))
    assert r.status_code == 403


def test_batch_lists(preparer, batch):
    period_id = batch["return_period_id"]
    second = preparer.post(f"{API}/periods/{period_id}/batches").json()
    listed = preparer.get(f"{API}/periods/{period_id}/batches").json()
    assert [b["id"] for b in listed] == [second["id"], batch["id"]]  # newest first
    assert preparer.get(f"{API}/batches/{second['id']}/documents").json() == []


def test_document_listing_is_complete_and_ordered(preparer, batch):
    ids = [upload(preparer, batch["id"], docs.pdf(f"n{i}")).json()["documents"][0]["id"] for i in range(5)]
    listed = preparer.get(f"{API}/batches/{batch['id']}/documents").json()
    assert [d["id"] for d in listed] == ids


def test_download_filename_is_safe(preparer, batch):
    d = upload(preparer, batch["id"], docs.pdf("name"), '../../evil"; filename=x.exe').json()["documents"][0]
    drain()  # only scanned files can be downloaded
    cd = preparer.get(f"{API}/documents/{d['id']}/content").headers["content-disposition"]
    assert (
        cd.startswith("attachment; filename*=UTF-8''") and '"' not in cd and ";" not in cd.split("''", 1)[1]
    )


def test_upload_does_not_block_and_100_documents_process(preparer, batch, owner):
    """M3 exit criterion: a batch of 100 documents uploads quickly (no processing in the request)
    and the worker gets through all of them."""
    import time

    start = time.monotonic()
    for i in range(100):
        r = upload(preparer, batch["id"], docs.pdf(f"Synthetic invoice {i}"), f"inv-{i:03d}.pdf")
        assert r.status_code == 201
    upload_seconds = time.monotonic() - start
    assert owner.scalar(text("select count(*) from jobs where status = 'queued'")) == 100
    # The API stays responsive while the queue is full.
    assert preparer.get(f"{API}/batches/{batch['id']}").json()["counts"] == {"uploaded": 100}

    start = time.monotonic()
    assert drain() == 100
    process_seconds = time.monotonic() - start
    assert preparer.get(f"{API}/batches/{batch['id']}").json()["counts"] == {"queued": 100}
    print(f"\n100 uploads: {upload_seconds:.1f}s, processing: {process_seconds:.1f}s")


def test_content_streams_large_files(preparer, batch):
    data = _blob(5 * 1024 * 1024, "large")
    d = upload(preparer, batch["id"], data).json()["documents"][0]
    drain()  # only scanned files can be downloaded
    r = preparer.get(f"{API}/documents/{d['id']}/content")
    assert r.status_code == 200 and hashlib.sha256(r.content).digest() == hashlib.sha256(data).digest()
    assert io.BytesIO(r.content).read(5) == b"%PDF-"
