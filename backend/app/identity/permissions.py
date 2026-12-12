"""Role → permission matrix. The backend is the only place permissions are enforced."""

from enum import StrEnum

from app.identity.models import Role


class Perm(StrEnum):
    READ = "read"  # read firm business data (clients, registrations, periods)
    CLIENTS_WRITE = "clients.write"
    DOCUMENTS_WRITE = "documents.write"  # create batches, upload, retry
    USERS_MANAGE = "users.manage"
    AUDIT_READ = "audit.read"
    PLATFORM_MANAGE = "platform.manage"  # create firms, manage any firm's logins and 2FA policy


ROLE_PERMS: dict[Role, frozenset[Perm]] = {
    Role.ADMIN: frozenset(Perm) - {Perm.PLATFORM_MANAGE},
    Role.PREPARER: frozenset({Perm.READ, Perm.CLIENTS_WRITE, Perm.DOCUMENTS_WRITE}),
    Role.REVIEWER: frozenset({Perm.READ}),
    Role.AUDITOR: frozenset({Perm.READ, Perm.AUDIT_READ}),
    # Platform operators see no firm's business data: only firms, logins and security settings.
    Role.SUPERADMIN: frozenset({Perm.PLATFORM_MANAGE}),
}


def perms_for(role: str) -> frozenset[Perm]:
    return ROLE_PERMS[Role(role)]
