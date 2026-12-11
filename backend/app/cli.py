"""Operator CLI. Runs as the owner role (DATABASE_MIGRATION_URL): only for one-off bootstrap tasks.

  python -m app.cli create-firm --name "Demo CA Firm" --slug demo \
      --admin-email admin@example.com --admin-name "Demo Admin"

The admin password is read from BOOTSTRAP_ADMIN_PASSWORD, or prompted. The admin must change it
and enrol MFA at first login.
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
from app.identity.models import Firm, Role, User


def create_firm(url: str, *, name: str, slug: str, admin_email: str, admin_name: str, password: str) -> None:
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{1,61}[a-z0-9]", slug):
        raise SystemExit("slug must be 3-63 chars: lowercase letters, digits and hyphens")
    admin_email = admin_email.strip().lower()
    problem = security.password_problem(password, admin_email)
    if problem:
        raise SystemExit(problem)
    with Session(create_engine(url)) as db:
        if db.scalar(select(Firm.id).where(Firm.slug == slug)):
            raise SystemExit(f"firm '{slug}' already exists")
        if db.scalar(select(User.id).where(User.email == admin_email)):
            raise SystemExit("a user with that email already exists")
        firm = Firm(name=name.strip(), slug=slug, is_active=True)
        db.add(firm)
        db.flush()
        admin = User(
            firm_id=firm.id, email=admin_email, name=admin_name.strip(), role=Role.ADMIN.value,
            password_hash=security.hash_password(password), must_change_password=True, is_active=True,
            mfa_enabled=False, failed_logins=0, version=1,
        )  # fmt: skip
        db.add(admin)
        db.flush()
        audit.record(db, firm_id=firm.id, actor_user_id=None, action="firm.created", entity_type="firm",
                     entity_id=firm.id, meta={"admin_user_id": str(admin.id), "via": "cli"})  # fmt: skip
        db.commit()
        print(f"created firm {slug} ({firm.id}) with admin {admin_email}")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="app.cli")
    sub = parser.add_subparsers(dest="cmd", required=True)
    cf = sub.add_parser("create-firm", help="create a firm and its first administrator")
    cf.add_argument("--name", required=True)
    cf.add_argument("--slug", required=True)
    cf.add_argument("--admin-email", required=True)
    cf.add_argument("--admin-name", required=True)
    args = parser.parse_args(argv)

    url = os.environ.get("DATABASE_MIGRATION_URL")
    if not url:
        sys.exit("DATABASE_MIGRATION_URL is not set")
    password = os.environ.get("BOOTSTRAP_ADMIN_PASSWORD") or getpass.getpass("Initial admin password: ")
    create_firm(url, name=args.name, slug=args.slug, admin_email=args.admin_email,
                admin_name=args.admin_name, password=password)  # fmt: skip


if __name__ == "__main__":
    main()
