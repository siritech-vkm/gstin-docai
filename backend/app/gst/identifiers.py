"""GSTIN / UIN / TDS / NRTP identifier validation.

Source: GSTN Returns Offline Tool V3.2.4, utility/returnStructure.js
  - checkGstn()       L330  check-character algorithm (mod-36, factors 2,1 from the right)
  - gstin/uin/tds/nrtp L357-397 format patterns
  - validateGSTIN()   L406  for GSTR-1, a recipient may be any of GSTIN, UIN, TDS or NRTP
See docs/gstn/SOURCES.md.
"""

import re
from enum import StrEnum

_CHARSET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
_MOD = len(_CHARSET)


class IdKind(StrEnum):
    GSTIN = "GSTIN"
    UIN = "UIN"
    TDS = "TDS"
    NRTP = "NRTP"


# The official patterns are unanchored in JS; we anchor them and require uppercase (we normalise input).
_PATTERNS: dict[IdKind, re.Pattern[str]] = {
    IdKind.GSTIN: re.compile(r"^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z][Z1-9A-J][0-9A-Z]$"),
    IdKind.UIN: re.compile(r"^[0-9]{4}[A-Z]{3}[0-9]{5}[UO]N[A-Z0-9]$"),
    IdKind.TDS: re.compile(r"^[0-9]{2}[A-Z]{4}[A-Z0-9][0-9]{4}[A-Z][1-9A-Z]D[0-9A-Z]$"),
    IdKind.NRTP: re.compile(r"^[0-9]{4}[A-Z]{3}[0-9]{5}NR[0-9A-Z]$"),
}


def normalize(value: str) -> str:
    return value.strip().upper()


def check_char(first14: str) -> str:
    """Return the 15th (check) character for a 14-character identifier body."""
    if len(first14) != 14:
        raise ValueError("identifier body must be 14 characters")
    total = 0
    factor = 2
    for ch in reversed(first14.upper()):
        point = _CHARSET.find(ch)
        if point < 0:
            raise ValueError(f"invalid character {ch!r}")
        digit = factor * point
        total += digit // _MOD + digit % _MOD
        factor = 1 if factor == 2 else 2
    return _CHARSET[(_MOD - total % _MOD) % _MOD]


def kind_of(value: str) -> IdKind | None:
    """Return the identifier kind if `value` is a valid identifier (format + check char), else None."""
    v = normalize(value)
    if len(v) != 15:
        return None
    for kind, pattern in _PATTERNS.items():
        if pattern.match(v) and check_char(v[:14]) == v[14]:
            return kind
    return None


def is_valid_gstin(value: str) -> bool:
    return kind_of(value) is IdKind.GSTIN


def is_valid_gstr1_recipient(value: str) -> bool:
    """GSTR-1 accepts GSTIN, UIN, TDS and NRTP registrations as recipient (validateGSTIN, L406)."""
    return kind_of(value) is not None


def state_code(gstin: str) -> str:
    """First two digits of a GSTIN are the state code."""
    return normalize(gstin)[:2]
