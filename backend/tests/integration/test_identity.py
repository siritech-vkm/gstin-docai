"""Login names per firm, the firm's 2FA policy, SMS codes, the platform super-admin, and created_by."""

import re
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.identity import sms
from tests.integration.conftest import PASSWORD

API = "/api/v1"
LOGIN = f"{API}/auth/login"
PHONE = "+919876543210"


def _login(app, firm: str, login: str, **extra):
    c = TestClient(app)
    r = c.post(LOGIN, json={"firm_code": firm, "login": login, "password": PASSWORD, **extra})
    return c, r


def _last_code() -> str:
    phone, msg = sms.get_sender().sent[-1]  # type: ignore[union-attr]
    assert phone == PHONE
    m = re.search(r"\b(\d{6})\b", msg)
    assert m
    return m.group(1)


# --- login names ---


def test_same_login_in_two_firms_and_shared_email_within_a_firm(world):
    a, b = world.firm("firm-a"), world.firm("firm-b")
    admin = world.login(a, "admin")
    body = {"login": "ravi", "email": "Shared@Example.com", "name": "Ravi", "role": "preparer",
            "initial_password": "Initial-Strong-Pass-1"}  # fmt: skip
    assert admin.post(f"{API}/users", json=body).status_code == 201
    r = admin.post(f"{API}/users", json={**body, "login": "ravi.k"})  # same email, another login: allowed
    assert r.status_code == 201 and r.json()["email"] == "shared@example.com"
    r = admin.post(f"{API}/users", json={**body, "login": "RAVI"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "LOGIN_TAKEN"
    assert admin.post(f"{API}/users", json={**body, "login": "a b"}).status_code == 400
    assert admin.post(f"{API}/users", json={**body, "login": "x123", "role": "superadmin"}).status_code == 422

    other = world.login(b, "admin")
    assert other.post(f"{API}/users", json=body).status_code == 201  # "ravi" again, in another firm
    _, r = _login(world.app, "firm-a", "ravi", password="Initial-Strong-Pass-1")
    assert r.status_code == 200 and r.json()["stage"] == "change_password"
    _, r = _login(world.app, "firm-c", "ravi", password="Initial-Strong-Pass-1")
    assert r.status_code == 401 and r.json()["error"]["code"] == "INVALID_CREDENTIALS"


def test_created_by_and_directory(world):
    prep = world.login(world.firm("acme"), "preparer")
    c = prep.post(f"{API}/clients", json={"legal_name": "Some Client"}).json()
    assert c["created_by"] == str(prep.user_id)
    d = prep.get(f"{API}/users/directory").json()
    assert {"id": str(prep.user_id), "login": prep.login, "name": "Preparer User"} in d


# --- SMS codes ---


def test_sms_code_login_flow(world, owner):
    firm = world.firm("acme", mfa_method="sms", mfa_other_roles="required")
    _, login, _ = world.user(firm, "preparer", phone=PHONE)

    _, r = _login(world.app, "acme", login)
    assert r.status_code == 401
    err = r.json()["error"]
    assert err["code"] == "MFA_REQUIRED" and err["details"]["methods"] == ["sms"]
    assert err["details"]["phone_hint"].endswith("3210") and PHONE not in r.text

    _, r = _login(world.app, "acme", login, send_sms=True)
    assert r.status_code == 401 and r.json()["error"]["details"]["sms_sent"] is True
    code = _last_code()
    _, r = _login(world.app, "acme", login, send_sms=True)
    assert r.status_code == 429 and r.json()["error"]["code"] == "OTP_TOO_SOON"

    wrong = "000000" if code != "000000" else "111111"
    _, r = _login(world.app, "acme", login, sms_code=wrong)
    assert r.status_code == 401 and r.json()["error"]["code"] == "INVALID_CREDENTIALS"
    _, r = _login(world.app, "acme", login, sms_code=code)
    assert r.status_code == 200 and r.json()["stage"] == "full"
    _, r = _login(world.app, "acme", login, sms_code=code)  # used once only
    assert r.status_code == 401

    stored = owner.execute(text("select code_hash from otp_challenges")).scalars().all()
    assert stored and all(code.encode() not in h for h in stored)


def test_expired_sms_code_is_refused(world, owner):
    firm = world.firm("acme", mfa_method="sms")
    _, login, _ = world.user(firm, "preparer", phone=PHONE)  # optional role, but has a phone: opted in
    _login(world.app, "acme", login, send_sms=True)
    code = _last_code()
    owner.execute(text("update otp_challenges set expires_at = now() - interval '1 second'"))
    owner.commit()
    _, r = _login(world.app, "acme", login, sms_code=code)
    assert r.status_code == 401


def test_too_many_codes_per_hour(world, owner):
    firm = world.firm("acme", mfa_method="sms")
    uid, login, _ = world.user(firm, "preparer", phone=PHONE)
    old = datetime.now(UTC) - timedelta(minutes=10)
    for _ in range(5):
        owner.execute(
            text("insert into otp_challenges (id, firm_id, user_id, code_hash, created_at, expires_at, attempts)"
                 " values (gen_random_uuid(), :f, :u, :h, :t, :t, 0)"),
            {"f": firm, "u": uid, "h": b"x" * 32, "t": old},
        )  # fmt: skip
    owner.commit()
    _, r = _login(world.app, "acme", login, send_sms=True)
    assert r.status_code == 429 and r.json()["error"]["code"] == "OTP_LIMIT"


def test_required_sms_without_phone_cannot_sign_in(world):
    firm = world.firm("acme", mfa_method="sms", mfa_other_roles="required")
    _, login, _ = world.user(firm, "preparer")
    _, r = _login(world.app, "acme", login)
    assert r.status_code == 401 and r.json()["error"]["code"] == "MFA_NOT_AVAILABLE"


@pytest.mark.parametrize(("policy", "stage"), [("optional", "full"), ("required", "mfa_setup")])
def test_other_roles_policy(world, policy, stage):
    firm = world.firm("acme", mfa_other_roles=policy)
    _, login, _ = world.user(firm, "preparer")
    _, r = _login(world.app, "acme", login)
    assert r.status_code == 200 and r.json()["stage"] == stage


def test_firm_security_settings(world):
    firm = world.firm("acme")
    admin = world.login(firm, "admin")
    assert admin.get(f"{API}/firm/security").json() == {
        "mfa_method": "app", "mfa_other_roles": "optional", "sms_available": True}  # fmt: skip
    r = admin.put(f"{API}/firm/security", json={"mfa_method": "sms", "mfa_other_roles": "optional"})
    assert r.status_code == 422 and r.json()["error"]["code"] == "PHONES_MISSING"
    assert admin.login in r.json()["error"]["details"]["logins"]
    r = admin.put(f"{API}/firm/security", json={"mfa_method": "either", "mfa_other_roles": "required"})
    assert r.status_code == 200 and r.json()["mfa_other_roles"] == "required"
    reviewer = world.login(firm, "reviewer")
    assert reviewer.get(f"{API}/firm/security").status_code == 403


def test_changing_phone_ends_sessions(world):
    firm = world.firm("acme")
    admin = world.login(firm, "admin")
    prep = world.login(firm, "preparer")
    u = {x["id"]: x for x in admin.get(f"{API}/users").json()}[str(prep.user_id)]
    r = admin.patch(f"{API}/users/{prep.user_id}", json={"version": u["version"], "phone": PHONE})
    assert r.status_code == 200 and r.json()["phone"] == PHONE
    assert prep.get(f"{API}/auth/me").status_code == 401
    bad = admin.patch(f"{API}/users/{prep.user_id}", json={"version": u["version"] + 1, "phone": "98765"})
    assert bad.status_code == 400


# --- platform super-admin ---


@pytest.fixture
def platform(world):
    return world.login(world.firm("platform", platform=True), "superadmin")


def test_superadmin_creates_firm_and_manages_its_logins(world, platform, owner):
    assert platform.get(f"{API}/clients").status_code == 403  # no business data
    assert platform.get(f"{API}/platform/firms").json() == []  # the platform firm itself is not listed

    body = {"name": "Iyer & Co", "code": "iyer", "admin_login": "admin", "admin_email": "a@example.com",
            "admin_name": "Iyer Admin", "admin_password": "Initial-Strong-Pass-1"}  # fmt: skip
    r = platform.post(f"{API}/platform/firms", json=body)
    assert r.status_code == 201, r.text
    fid = r.json()["id"]
    assert r.json()["users"] == 1
    assert platform.post(f"{API}/platform/firms", json=body).status_code == 409
    assert platform.post(f"{API}/platform/firms", json={**body, "code": "platform"}).status_code == 409

    c = TestClient(world.app)
    r = c.post(LOGIN, json={"firm_code": "iyer", "login": "admin", "password": "Initial-Strong-Pass-1"})
    assert r.status_code == 200 and r.json()["stage"] == "change_password"

    r = platform.post(f"{API}/platform/firms/{fid}/users", json={
        "login": "meena", "email": "m@example.com", "phone": PHONE, "name": "Meena", "role": "preparer",
        "initial_password": "Initial-Strong-Pass-1"})  # fmt: skip
    assert r.status_code == 201, r.text
    uid = r.json()["id"]
    users = platform.get(f"{API}/platform/firms/{fid}/users").json()
    assert {u["login"] for u in users} == {"admin", "meena"}
    r = platform.patch(f"{API}/platform/firms/{fid}/users/{uid}", json={"version": 1, "clear_phone": True})
    assert r.status_code == 200 and r.json()["phone"] is None
    r = platform.put(f"{API}/platform/firms/{fid}/security", json={"mfa_method": "either",
                                                                   "mfa_other_roles": "required"})  # fmt: skip
    assert r.status_code == 200

    actors = (
        owner.execute(
            text(
                "select distinct actor_user_id from audit_events where firm_id = :f and action like 'user.%'"
            ),
            {"f": fid},
        )
        .scalars()
        .all()
    )
    assert actors == [platform.user_id]  # the firm's own log shows the platform admin did it


def test_platform_routes_are_closed_to_firm_users_and_bounded(world, platform):
    a = world.firm("firm-a")
    admin = world.login(a, "admin")
    b = world.firm("firm-b")
    b_admin = world.login(b, "admin")
    assert admin.get(f"{API}/platform/firms").status_code == 403
    assert admin.get(f"{API}/platform/firms/{a}/users").status_code == 403

    plat_firm = next(f for f, code in world.codes.items() if code == "platform")
    assert platform.get(f"{API}/platform/firms/{plat_firm}/users").status_code == 404
    assert platform.get(f"{API}/platform/firms/00000000-0000-0000-0000-000000000000/users").status_code == 404
    # firm B's user addressed through firm A: not found
    r = platform.post(f"{API}/platform/firms/{a}/users/{b_admin.user_id}/reset-mfa")
    assert r.status_code == 404


def test_login_derivation_for_existing_users():
    import importlib.util
    from pathlib import Path

    path = Path(__file__).parents[2] / "alembic" / "versions" / "0004_identity.py"
    spec = importlib.util.spec_from_file_location("m0004", path)
    m = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    spec.loader.exec_module(m)  # type: ignore[union-attr]
    pattern = re.compile(m.LOGIN_RE)
    for email, want in [("Ravi.Kumar@x.in", "ravi.kumar"), ("ab@x.in", "ab-user"), ("+++@x.in", "user"),
                        ("_x__y@x.in", "x__y")]:  # fmt: skip
        got = m._login_from_email(email)
        assert got == want and pattern.match(got), (email, got)


def test_parallel_wrong_passwords_all_count(world, owner):
    """Lost updates would let a burst of guesses cost a single strike."""
    from concurrent.futures import ThreadPoolExecutor

    firm = world.firm("acme")
    uid, login, _ = world.user(firm, "preparer")
    with ThreadPoolExecutor(5) as pool:
        codes = list(pool.map(lambda _: _login(world.app, "acme", login, password="Wrong-Password-123")[1]
                              .status_code, range(5)))  # fmt: skip
    assert codes == [401] * 5
    locked = owner.scalar(text("select locked_until is not null from users where id = :u"), {"u": uid})
    assert locked  # five failures, even in parallel, lock the account


def test_sms_only_firm_keeps_phones_on_logins_that_need_2fa(world, owner):
    firm = world.firm("acme")
    admin = world.login(firm, "admin", phone=PHONE)  # signs in with the app, then the firm moves to SMS only
    owner.execute(text("update firms set mfa_method = 'sms' where id = :f"), {"f": firm})
    owner.commit()
    body = {"login": "rev1", "email": "r@example.com", "name": "R", "role": "reviewer",
            "initial_password": "Initial-Strong-Pass-1"}  # fmt: skip
    r = admin.post(f"{API}/users", json=body)
    assert r.status_code == 422 and r.json()["error"]["code"] == "PHONE_REQUIRED"
    assert admin.post(f"{API}/users", json={**body, "phone": PHONE}).status_code == 201
    me = {u["id"]: u for u in admin.get(f"{API}/users").json()}[str(admin.user_id)]
    r = admin.patch(f"{API}/users/{admin.user_id}", json={"version": me["version"], "clear_phone": True})
    assert r.status_code == 422 and r.json()["error"]["code"] == "PHONE_REQUIRED"


def test_policy_change_signs_out_sessions_without_a_second_factor(world):
    firm = world.firm("acme")
    admin = world.login(firm, "admin")
    prep = world.login(firm, "preparer")  # optional 2FA, signed in without it
    assert prep.get(f"{API}/auth/me").status_code == 200
    r = admin.put(f"{API}/firm/security", json={"mfa_method": "app", "mfa_other_roles": "required"})
    assert r.status_code == 200
    assert prep.get(f"{API}/auth/me").status_code == 401
    assert admin.get(f"{API}/auth/me").status_code == 200
