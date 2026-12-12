"""Operator CLI. Runs as the owner role (DATABASE_MIGRATION_URL): only for one-off bootstrap tasks.

  python -m app.cli create-firm --name "Demo CA Firm" --slug demo \
      --admin-login admin --admin-email admin@example.com --admin-name "Demo Admin"
  python -m app.cli create-platform-admin --login ops --email ops@example.com --name "Platform Ops"

The password is read from BOOTSTRAP_ADMIN_PASSWORD, or prompted. The user must change it and enrol
two-factor authentication at first login. Platform super-admins sign in with the firm code `platform`.
"""

import argparse
import getpass
import os
import re
import sys

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.audit import service as audit
from app.core import security
from app.identity.models import FIRM_CODE_PATTERN, LOGIN_PATTERN, Firm, Role, User

PLATFORM_CODE = "platform"


def _check(slug: str, login: str, email: str, password: str) -> None:
    if not re.fullmatch(FIRM_CODE_PATTERN, slug):
        raise SystemExit("slug must be 3-63 chars: lowercase letters, digits and hyphens")
    if not re.fullmatch(LOGIN_PATTERN, login):
        raise SystemExit("login must be 3-64 chars: lowercase letters, digits, dot, hyphen, underscore")
    problem = security.password_problem(password, email)
    if problem:
        raise SystemExit(problem)


def _user(firm_id, *, login: str, email: str, name: str, role: Role, password: str) -> User:
    return User(
        firm_id=firm_id, login=login, email=email, name=name.strip(), role=role.value,
        password_hash=security.hash_password(password), must_change_password=True, is_active=True,
        mfa_enabled=False, failed_logins=0, version=1,
    )  # fmt: skip


def create_firm(
    url: str, *, name: str, slug: str, admin_login: str, admin_email: str, admin_name: str, password: str
) -> None:
    admin_login, admin_email = admin_login.strip().lower(), admin_email.strip().lower()
    _check(slug, admin_login, admin_email, password)
    with Session(create_engine(url)) as db:
        if db.scalar(select(Firm.id).where(Firm.slug == slug)):
            raise SystemExit(f"firm '{slug}' already exists")
        firm = Firm(name=name.strip(), slug=slug, is_active=True)
        db.add(firm)
        db.flush()
        admin = _user(firm.id, login=admin_login, email=admin_email, name=admin_name, role=Role.ADMIN,
                      password=password)  # fmt: skip
        db.add(admin)
        db.flush()
        audit.record(db, firm_id=firm.id, actor_user_id=None, action="firm.created", entity_type="firm",
                     entity_id=firm.id, meta={"admin_user_id": str(admin.id), "via": "cli"})  # fmt: skip
        db.commit()
        print(f"created firm {slug} ({firm.id}) with admin login {admin_login}")


def create_platform_admin(url: str, *, login: str, email: str, name: str, password: str) -> None:
    """A platform super-admin, in the operator firm (created on first use, firm code `platform`)."""
    login, email = login.strip().lower(), email.strip().lower()
    _check(PLATFORM_CODE, login, email, password)
    with Session(create_engine(url)) as db:
        firm = db.scalar(select(Firm).where(Firm.is_platform.is_(True)))
        if firm is None:
            if db.scalar(select(Firm.id).where(Firm.slug == PLATFORM_CODE)):
                raise SystemExit(f"a customer firm already uses the code '{PLATFORM_CODE}'")
            firm = Firm(name="Platform operations", slug=PLATFORM_CODE, is_active=True, is_platform=True,
                        mfa_method="app", mfa_other_roles="required")  # fmt: skip
            db.add(firm)
            db.flush()
        if db.scalar(select(User.id).where(User.firm_id == firm.id, User.login == login)):
            raise SystemExit(f"login '{login}' already exists")
        user = _user(firm.id, login=login, email=email, name=name, role=Role.SUPERADMIN, password=password)
        db.add(user)
        db.flush()
        audit.record(db, firm_id=firm.id, actor_user_id=None, action="user.created", entity_type="user",
                     entity_id=user.id, meta={"role": Role.SUPERADMIN.value, "login": login, "via": "cli"})  # fmt: skip
        db.commit()
        print(f"created platform super-admin {login}; sign in with firm code '{firm.slug}'")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="app.cli")
    sub = parser.add_subparsers(dest="cmd", required=True)
    cf = sub.add_parser("create-firm", help="create a firm and its first administrator")
    cf.add_argument("--name", required=True)
    cf.add_argument("--slug", required=True)
    cf.add_argument("--admin-login", required=True)
    cf.add_argument("--admin-email", required=True)
    cf.add_argument("--admin-name", required=True)
    pa = sub.add_parser("create-platform-admin", help="create a platform super-admin")
    pa.add_argument("--login", required=True)
    pa.add_argument("--email", required=True)
    pa.add_argument("--name", required=True)
    args = parser.parse_args(argv)

    url = os.environ.get("DATABASE_MIGRATION_URL")
    if not url:
        sys.exit("DATABASE_MIGRATION_URL is not set")
    password = os.environ.get("BOOTSTRAP_ADMIN_PASSWORD") or getpass.getpass("Initial admin password: ")
    if args.cmd == "create-firm":
        create_firm(url, name=args.name, slug=args.slug, admin_login=args.admin_login,
                    admin_email=args.admin_email, admin_name=args.admin_name, password=password)  # fmt: skip
    else:
        create_platform_admin(url, login=args.login, email=args.email, name=args.name, password=password)


if __name__ == "__main__":
    main()
