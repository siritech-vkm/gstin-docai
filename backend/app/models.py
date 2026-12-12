"""Import every ORM model so Base.metadata is complete (used by Alembic and tests)."""

from app.audit.models import AuditEvent
from app.clients.models import Client, GstRegistration, ReturnPeriod
from app.documents.models import Document, UploadBatch
from app.identity.models import Firm, User, UserSession
from app.jobs.models import Job

__all__ = [
    "AuditEvent",
    "Client",
    "Document",
    "Firm",
    "GstRegistration",
    "Job",
    "ReturnPeriod",
    "UploadBatch",
    "User",
    "UserSession",
]
