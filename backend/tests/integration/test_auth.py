from datetime import UTC, datetime, timedelta

import pyotp
from fastapi.testclient import TestClient
from sqlalchemy import text

from tests.integration.conftest import PASSWORD

LOGIN = "/api/v1/auth/login"
ME = "/api/v1/auth/me"


def _login(app, login, password=PASSWORD, code=None, firm="acme", **extra):
    c = TestClient(app)
    body = {"firm_code": firm, "login": login, "password": password, "totp_code": code, **extra}
    return c, c.post(LOGIN, json=body)


def test_login_sets_httponly_session_and_returns_profile(world):
    firm = world.firm("acme")
    _, email, _ = world.user(firm, "preparer")
    c, r = _login(world.app, email)
    assert r.status_code == 200
    body = r.json()
    assert body["stage"] == "full" and body["role"] == "preparer" and body["csrf_token"]
    set_cookie = r.headers.get_list("set-cookie")
    assert any(h.startswith("gstin_sid=") and "HttpOnly" in h for h in set_cookie)
    assert c.get(ME).json()["login"] == email and c.get(ME).json()["firm_code"] == "acme"


def test_unknown_login_and_wrong_password_look_identical(world):
    firm = world.firm("acme")
    _, email, _ = world.user(firm, "preparer")
    _, r1 = _login(world.app, "nobody")
    _, r2 = _login(world.app, email, "Wrong-Password-123")
    assert r1.status_code == r2.status_code == 401
    assert r1.json()["error"]["code"] == r2.json()["error"]["code"] == "INVALID_CREDENTIALS"


def test_lockout_after_repeated_failures(world, owner):
    firm = world.firm("acme")
    uid, email, _ = world.user(firm, "preparer")
    for _ in range(5):
        _login(world.app, email, "Wrong-Password-123")
    _, r = _login(world.app, email)  # correct password, but locked
    assert r.status_code == 401
    locked = owner.scalar(text("select locked_until from users where id = :i"), {"i": uid})
    assert locked is not None and locked > datetime.now(UTC)
    failures = owner.scalar(
        text("select count(*) from audit_events where action = 'auth.login_failed' and entity_id = :i"),
        {"i": uid},
    )
    assert failures == 5


def test_mfa_required_wrong_code_and_replay(world):
    firm = world.firm("acme")
    _, email, secret = world.user(firm, "admin")
    totp = pyotp.TOTP(secret)
    _, r = _login(world.app, email)
    assert r.status_code == 401 and r.json()["error"]["code"] == "MFA_REQUIRED"
    _, r = _login(world.app, email, code="000000" if totp.now() != "000000" else "111111")
    assert r.status_code == 401 and r.json()["error"]["code"] == "INVALID_CREDENTIALS"
    code = totp.now()
    _, r = _login(world.app, email, code=code)
    assert r.status_code == 200 and r.json()["stage"] == "full"
    _, r = _login(world.app, email, code=code)  # same code again: replay
    assert r.status_code == 401


def test_mfa_enrolment_gate_for_admin(world):
    firm = world.firm("acme")
    _, email, _ = world.user(firm, "admin", mfa=False)
    c, r = _login(world.app, email)
    assert r.json()["stage"] == "mfa_setup"
    c.headers["X-CSRF-Token"] = r.json()["csrf_token"]
    blocked = c.get("/api/v1/clients")
    assert blocked.status_code == 403 and blocked.json()["error"]["code"] == "SETUP_REQUIRED"
    setup = c.post("/api/v1/auth/mfa/setup").json()
    assert setup["otpauth_uri"].startswith("otpauth://totp/")
    assert c.post("/api/v1/auth/mfa/verify", json={"code": "123456"}).status_code in (204, 422)
    c.post("/api/v1/auth/mfa/setup")  # restart cleanly in case the guess above was right
    secret = c.post("/api/v1/auth/mfa/setup").json()["secret"]
    assert c.post("/api/v1/auth/mfa/verify", json={"code": pyotp.TOTP(secret).now()}).status_code == 204
    assert c.get(ME).json()["stage"] == "full"
    assert c.get("/api/v1/clients").status_code == 200


def test_forced_password_change(world):
    firm = world.firm("acme")
    _, email, _ = world.user(firm, "preparer", must_change=True)
    c, r = _login(world.app, email)
    c.headers["X-CSRF-Token"] = r.json()["csrf_token"]
    assert r.json()["stage"] == "change_password"
    other, _ = _login(world.app, email)  # a second session
    weak = c.post("/api/v1/auth/password", json={"current_password": PASSWORD, "new_password": "short"})
    assert weak.status_code == 422 and weak.json()["error"]["code"] == "WEAK_PASSWORD"
    wrong = c.post(
        "/api/v1/auth/password", json={"current_password": "nope", "new_password": "A-New-Pass-4567"}
    )
    assert wrong.status_code == 422
    ok = c.post(
        "/api/v1/auth/password", json={"current_password": PASSWORD, "new_password": "A-New-Pass-4567"}
    )
    assert ok.status_code == 204
    assert c.get(ME).json()["stage"] == "full"
    assert other.get(ME).status_code == 401  # other sessions revoked


def test_csrf_header_required_for_writes(world):
    a = world.login(world.firm("acme"), "preparer")
    del a.client.headers["X-CSRF-Token"]
    r = a.post("/api/v1/clients", json={"legal_name": "X"})
    assert r.status_code == 403 and r.json()["error"]["code"] == "CSRF_FAILED"


def test_cross_origin_write_refused(world):
    a = world.login(world.firm("acme"), "preparer")
    r = a.post("/api/v1/clients", json={"legal_name": "X"}, headers={"Origin": "https://evil.example"})
    assert r.status_code == 403 and r.json()["error"]["code"] == "BAD_ORIGIN"


def test_logout_revokes_session(world):
    a = world.login(world.firm("acme"), "preparer")
    assert a.post("/api/v1/auth/logout").status_code == 204
    assert a.get(ME).status_code == 401


def test_idle_timeout(world, owner):
    a = world.login(world.firm("acme"), "preparer")
    owner.execute(
        text("update sessions set last_seen_at = :t where user_id = :u"),
        {"t": datetime.now(UTC) - timedelta(minutes=31), "u": a.user_id},
    )
    owner.commit()
    r = a.get(ME)
    assert r.status_code == 401 and r.json()["error"]["code"] == "SESSION_EXPIRED"


def test_deactivated_user_loses_access_immediately(world):
    firm = world.firm("acme")
    admin = world.login(firm, "admin")
    prep = world.login(firm, "preparer")
    users = {u["id"]: u for u in admin.get("/api/v1/users").json()}
    version = users[str(prep.user_id)]["version"]
    r = admin.patch(f"/api/v1/users/{prep.user_id}", json={"version": version, "is_active": False})
    assert r.status_code == 200
    assert prep.get(ME).status_code == 401


def test_last_admin_cannot_be_demoted(world):
    firm = world.firm("acme")
    admin = world.login(firm, "admin")
    me = {u["id"]: u for u in admin.get("/api/v1/users").json()}[str(admin.user_id)]
    r = admin.patch(f"/api/v1/users/{admin.user_id}", json={"version": me["version"], "role": "preparer"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "LAST_ADMIN"
