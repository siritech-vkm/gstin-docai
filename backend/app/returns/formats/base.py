"""ReturnFormat adapter seam (architecture doc §7.5).

One adapter per (return type, official schema version). Adapters are pure: model in, bytes out.
They never fetch data, never write files and never "repair" values. Anything they can't represent
faithfully is reported as an Issue, and the caller decides.
"""

from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

from app.returns.period import Period


class Severity(StrEnum):
    ERROR = "error"  # output must not be used
    WARNING = "warning"  # output is usable; a human should look


@dataclass(frozen=True)
class Issue:
    severity: Severity
    code: str  # stable identifier, e.g. "B2CL_BELOW_THRESHOLD"
    message: str
    ref: str | None = None  # document number / row reference, never invoice amounts or names


@dataclass(frozen=True)
class RenderedFile:
    filename: str
    media_type: str
    content: bytes


@dataclass(frozen=True)
class Rendered:
    files: tuple[RenderedFile, ...]
    issues: tuple[Issue, ...]

    @property
    def ok(self) -> bool:
        return not any(i.severity is Severity.ERROR for i in self.issues)


class ReturnFormat[M](Protocol):
    id: str  # e.g. "gstr1-offline-json/GST3.2.4"
    return_type: str  # e.g. "GSTR1"

    def supports(self, period: Period) -> bool: ...

    def render(self, model: M) -> Rendered: ...


class NoFormatError(LookupError):
    pass


def select[M](formats: list[ReturnFormat[M]], return_type: str, period: Period) -> ReturnFormat[M]:
    """Pick the single adapter for a return type and period. Ambiguity is a configuration bug."""
    matches = [f for f in formats if f.return_type == return_type and f.supports(period)]
    if len(matches) != 1:
        raise NoFormatError(f"{len(matches)} formats match {return_type} {period}")
    return matches[0]
