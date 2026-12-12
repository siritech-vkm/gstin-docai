"""Sending SMS one-time codes. A seam: the AWS SNS sender plugs in here once its India (DLT) message
attributes are confirmed from AWS documentation. Logs carry the user id, never the phone number or code."""

import logging
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Protocol

from app.core.config import get_settings

log = logging.getLogger(__name__)


class SmsUnavailable(Exception):
    """No SMS sender is configured, or the provider failed."""


class SmsSender(Protocol):
    def send(self, *, phone: str, text: str, user_ref: str) -> None: ...


@dataclass
class FakeSms:
    """Tests only: keeps messages in memory. Refused in production by the settings guard."""

    sent: list[tuple[str, str]] = field(default_factory=list)

    def send(self, *, phone: str, text: str, user_ref: str) -> None:
        self.sent.append((phone, text))
        log.info("sms.fake_sent", extra={"user_id": user_ref})


@lru_cache
def get_sender() -> SmsSender | None:
    """The configured sender, or None when SMS is disabled."""
    return FakeSms() if get_settings().sms_provider == "fake" else None
