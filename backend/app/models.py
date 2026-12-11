"""Import every ORM model so Base.metadata is complete (used by Alembic and tests)."""

from app.audit.models import AuditEvent
from app.clients.models import Client, GstRegistration, ReturnPeriod
from app.identity.models import Firm, User, UserSession

__all__ = ["AuditEvent", "Client", "Firm", "GstRegistration", "ReturnPeriod", "User", "UserSession"]
