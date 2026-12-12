"""Job queue semantics: SKIP LOCKED, leases, lease takeover, give-up, tenancy; and upload races."""

import re
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from app.core.db import bind_tenant, new_session
from app.documents.pipeline import PREPARE_MAX_ATTEMPTS
from app.jobs import service as jobs
from app.worker import Handler, run_once
from tests import docs
from tests.integration.conftest import APP_URL
from tests.integration.test_documents import API, doc, drain, make_period, upload


def _enqueue(firm_id: uuid.UUID, n: int, kind: str = "test.noop") -> None:
    with new_session() as db:
        bind_tenant(db, firm_id)
        for i in range(n):
            jobs.enqueue(db, firm_id=firm_id, kind=kind, idempotency_key=f"k{i}", payload={"i": i})
        db.commit()


def _claim(db: Session, worker: str, lease: int = 60, kinds: tuple[str, ...] = ("test.noop",)):
    return db.execute(text("select id, firm_id from jobs_claim(:w, :l, :k)"),
                      {"w": worker, "l": lease, "k": list(kinds)}).first()  # fmt: skip


@pytest.fixture
def firm(world):
    return world.firm("queue")


def test_enqueue_is_idempotent_per_key(firm, owner):
    _enqueue(firm, 3)
    _enqueue(firm, 3)
    assert owner.scalar(text("select count(*) from jobs")) == 3


def test_skip_locked_gives_concurrent_claimers_different_jobs(firm):
    _enqueue(firm, 2)
    eng = create_engine(APP_URL)
    with eng.connect() as a, eng.connect() as b:
        ja = _claim(a, "A")  # transaction left open: the row stays locked
        jb = _claim(b, "B")  # must not block, must not get the same job
        assert ja and jb and ja.id != jb.id
        assert _claim(b, "B") is None  # nothing left
        a.rollback()
        b.rollback()
    eng.dispose()


def test_claim_returns_ids_only_and_respects_kinds_and_run_after(firm, owner):
    _enqueue(firm, 1)
    with new_session() as db:
        assert jobs.claim(db, worker_id="w", lease_seconds=60, kinds=["other.kind"]) is None
    owner.execute(text("update jobs set run_after = now() + interval '1 hour'"))
    owner.commit()
    with new_session() as db:
        assert jobs.claim(db, worker_id="w", lease_seconds=60, kinds=["test.noop"]) is None
    owner.execute(text("update jobs set run_after = now()"))
    owner.commit()
    with new_session() as db:
        c = jobs.claim(db, worker_id="w", lease_seconds=60, kinds=["test.noop"])
    assert c is not None and c.firm_id == firm
    row = owner.execute(text("select status, attempts, locked_by from jobs")).one()
    assert tuple(row) == ("running", 1, "w")


def test_expired_lease_is_taken_over_and_the_old_owner_cannot_finish(firm, owner):
    _enqueue(firm, 1)
    with new_session() as db:
        first = jobs.claim(db, worker_id="old", lease_seconds=60, kinds=["test.noop"])
    with new_session() as db:  # lease still valid: nobody else gets it
        assert jobs.claim(db, worker_id="new", lease_seconds=60, kinds=["test.noop"]) is None
    owner.execute(text("update jobs set locked_until = now() - interval '1 second'"))
    owner.commit()
    with new_session() as db:
        second = jobs.claim(db, worker_id="new", lease_seconds=60, kinds=["test.noop"])
    assert second.job_id == first.job_id
    with new_session() as db:
        bind_tenant(db, firm)
        assert jobs.mark_succeeded(db, first.job_id, "old") is False
        assert jobs.mark_succeeded(db, first.job_id, "new") is True
        db.commit()
    assert owner.scalar(text("select attempts from jobs")) == 2


def test_inactive_firms_jobs_are_not_claimed(firm, owner):
    _enqueue(firm, 1)
    owner.execute(text("update firms set is_active = false"))
    owner.commit()
    with new_session() as db:
        assert jobs.claim(db, worker_id="w", lease_seconds=60, kinds=["test.noop"]) is None


def test_app_role_cannot_read_jobs_without_a_tenant(firm):
    _enqueue(firm, 2)
    eng = create_engine(APP_URL)
    with eng.connect() as c:
        for t in ("jobs", "documents", "upload_batches"):
            assert c.scalar(text(f"select count(*) from {t}")) == 0
        c.execute(text("select set_config('app.firm_id', :f, true)"), {"f": str(uuid.uuid4())})
        assert c.scalar(text("select count(*) from jobs")) == 0
        c.rollback()
        c.execute(text("select set_config('app.firm_id', :f, true)"), {"f": str(firm)})
        assert c.scalar(text("select count(*) from jobs")) == 2
        with pytest.raises(Exception, match="permission denied"):
            c.execute(text("delete from jobs"))
    eng.dispose()


def test_handler_runs_under_the_jobs_firm_only(world, owner):
    a, b = world.firm("qa"), world.firm("qb")
    _enqueue(a, 1)
    _enqueue(b, 1)
    seen: list[tuple[uuid.UUID, int]] = []

    def run(db, job):
        visible = db.scalar(text("select count(*) from jobs"))
        seen.append((job.firm_id, visible))

    handlers = {"test.noop": Handler(run=run, give_up=lambda db, job, exc: None)}
    while run_once("w", handlers):
        pass
    assert sorted(f for f, _ in seen) == sorted([a, b])
    assert all(visible == 1 for _, visible in seen)  # each handler saw only its own firm's job


def test_unexpected_errors_are_not_retried(firm, owner):
    """A bug or bad data fails the same way every time: give up at once, store only the type."""
    _enqueue(firm, 1)
    gave_up: list[str] = []

    def boom(db, job):
        raise RuntimeError("supplier ACME 12,345.00")  # stands in for a message carrying document data

    handlers = {
        "test.noop": Handler(run=boom, give_up=lambda db, job, exc: gave_up.append(type(exc).__name__))
    }
    assert run_once("w", handlers)
    assert not run_once("w", handlers)
    row = owner.execute(text("select status, attempts, last_error from jobs")).one()
    assert (row.status, row.attempts, row.last_error) == ("failed", 1, "RuntimeError")
    assert gave_up == ["RuntimeError"]


def test_transient_errors_retry_then_give_up_once(firm, owner):
    from app.documents.pipeline import TransientError

    _enqueue(firm, 1)
    gave_up: list[str] = []

    def flaky(db, job):
        raise TransientError("storage read failed")

    handlers = {"test.noop": Handler(run=flaky, give_up=lambda db, job, exc: gave_up.append(str(exc)))}
    for _ in range(5):
        assert run_once("w", handlers)
        owner.execute(text("update jobs set run_after = now()"))
        owner.commit()
    assert not run_once("w", handlers)
    row = owner.execute(text("select status, attempts, last_error from jobs")).one()
    assert (row.status, row.attempts) == ("failed", 5)
    assert row.last_error == "TransientError: storage read failed"
    assert gave_up == ["storage read failed"]


def test_heartbeat_keeps_a_long_job_from_being_taken_over(firm, owner, monkeypatch):
    import time

    from app.core.config import get_settings

    monkeypatch.setattr(get_settings(), "job_lease_seconds", 3)
    _enqueue(firm, 1)
    seen: list[str] = []

    def slow(db, job):
        time.sleep(4.5)  # longer than the lease: only renewals keep it ours
        with new_session() as other:
            seen.append("stolen" if jobs.claim(other, worker_id="thief", lease_seconds=60, kinds=["test.noop"])
                        else "kept")  # fmt: skip

    handlers = {"test.noop": Handler(run=slow, give_up=lambda *a: None)}
    assert run_once("w", handlers)
    assert seen == ["kept"]
    assert owner.scalar(text("select status from jobs")) == "succeeded"


def test_backoff_grows_and_is_capped():
    assert [jobs.backoff(n).total_seconds() for n in (1, 2, 3, 4, 10)] == [10, 20, 40, 80, 600]


def test_job_whose_worker_keeps_dying_is_given_up(world, owner):
    """Simulate a worker killed mid-job on every attempt: the lease expires each time."""
    firm = world.firm("crash")
    p = world.login(firm, "preparer")
    period = make_period(p)
    batch = p.post(f"{API}/periods/{period['id']}/batches").json()
    d = upload(p, batch["id"], docs.pdf("crashy")).json()["documents"][0]
    for _ in range(PREPARE_MAX_ATTEMPTS):
        with new_session() as db:
            assert jobs.claim(db, worker_id="dies", lease_seconds=60, kinds=["document.prepare"])
        owner.execute(text("update jobs set locked_until = now() - interval '1 second'"))
        owner.commit()
    assert drain() == 1  # one claim beyond max_attempts: give up
    assert owner.scalar(text("select status from jobs")) == "failed"
    d = doc(p, d["id"])
    assert (d["status"], d["failure_code"]) == ("failed", "PROCESSING_FAILED")


def test_stale_job_after_retry_is_a_no_op(world, owner):
    """A job for an older attempt (version) must not touch the document."""
    firm = world.firm("stale")
    p = world.login(firm, "preparer")
    batch = p.post(f"{API}/periods/{make_period(p)['id']}/batches").json()
    d = upload(p, batch["id"], docs.pdf("stale")).json()["documents"][0]
    owner.execute(text("update documents set version = 7"))
    owner.commit()
    assert drain() == 1
    assert doc(p, d["id"])["status"] == "uploaded"  # untouched
    assert owner.scalar(text("select status from jobs")) == "succeeded"


# --- upload races ---


def _clone(actor) -> TestClient:
    c = TestClient(actor.client.app)
    c.cookies = actor.client.cookies
    c.headers.update(actor.client.headers)
    return c


def test_concurrent_identical_uploads_create_one_document(world, owner):
    firm = world.firm("race")
    p = world.login(firm, "preparer")
    batch = p.post(f"{API}/periods/{make_period(p)['id']}/batches").json()
    data = docs.pdf("race")
    clients = [_clone(p) for _ in range(8)]
    barrier = threading.Barrier(len(clients))

    def go(c):
        barrier.wait()
        return c.post(
            f"{API}/batches/{batch['id']}/files", files={"file": ("r.pdf", data, "application/pdf")}
        )

    with ThreadPoolExecutor(len(clients)) as ex:
        results = list(ex.map(go, clients))
    assert all(r.status_code in (200, 201) for r in results), [r.text for r in results]
    assert sum(r.status_code == 201 for r in results) == 1
    assert len({r.json()["documents"][0]["id"] for r in results}) == 1
    assert owner.scalar(text("select count(*) from documents")) == 1
    assert owner.scalar(text("select count(*) from jobs")) == 1
    from app.core.config import get_settings

    stored = [f for f in get_settings().storage_dir.rglob(f"firms/{firm}/**/original") if f.is_file()]
    assert len(stored) == 1  # losers cleaned up their objects


def test_concurrent_same_content_into_two_batches_yields_one_original(world, owner):
    firm = world.firm("race2")
    p = world.login(firm, "preparer")
    period = make_period(p)
    batches = [p.post(f"{API}/periods/{period['id']}/batches").json() for _ in range(6)]
    data = docs.pdf("two batches")
    clients = [_clone(p) for _ in batches]
    barrier = threading.Barrier(len(clients))

    def go(pair):
        c, b = pair
        barrier.wait()
        return c.post(f"{API}/batches/{b['id']}/files", files={"file": ("r.pdf", data, "application/pdf")})

    with ThreadPoolExecutor(len(clients)) as ex:
        results = list(ex.map(go, zip(clients, batches, strict=True)))
    assert all(r.status_code == 201 for r in results)
    statuses = sorted(r.json()["documents"][0]["status"] for r in results)
    assert statuses == ["duplicate"] * 5 + ["uploaded"]


def test_real_worker_process_prepares_a_document_and_stops_on_sigterm(world, owner):
    """`python -m app.worker` in a fresh interpreter (its own imports, its own settings),
    exactly as deployed. Catches problems in-process tests hide, such as a missing model import."""
    import os
    import signal
    import subprocess
    import sys
    import time

    firm = world.firm("proc")
    p = world.login(firm, "preparer")
    batch = p.post(f"{API}/periods/{make_period(p)['id']}/batches").json()
    d = upload(p, batch["id"], docs.pdf("real worker")).json()["documents"][0]

    env = {**os.environ, "WORKER_POLL_SECONDS": "0.2"}
    proc = subprocess.Popen([sys.executable, "-m", "app.worker"], env=env, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT)  # fmt: skip
    try:
        deadline = time.monotonic() + 30
        while doc(p, d["id"])["status"] in ("uploaded", "queued", "processing"):
            assert proc.poll() is None, proc.stdout.read().decode()
            assert time.monotonic() < deadline, "worker did not process the document"
            time.sleep(0.2)
        # Preparation, then extraction (fake provider in tests).
        assert doc(p, d["id"])["status"] == "extracted"
    finally:
        proc.send_signal(signal.SIGTERM)
        out = proc.communicate(timeout=15)[0].decode()
    assert proc.returncode == 0, out
    assert re.search(r"worker \S+ stopped", out), out
    assert "Traceback" not in out, out
    jobs = dict(owner.execute(text("select kind, status from jobs")).all())
    assert jobs == {"document.prepare": "succeeded", "document.extract": "succeeded"}
    assert owner.scalar(text("select count(*) from invoices")) == 1


def test_worker_kinds_selects_handlers():
    from app.worker import Handler, select_handlers

    h = Handler(run=lambda db, job: None, give_up=lambda db, job, e: None)
    allh = {"document.prepare": h, "document.extract": h}
    assert set(select_handlers(allh, "")) == set(allh)
    assert set(select_handlers(allh, " document.extract ")) == {"document.extract"}
    with pytest.raises(SystemExit, match="unknown"):
        select_handlers(allh, "document.extract,nope")
