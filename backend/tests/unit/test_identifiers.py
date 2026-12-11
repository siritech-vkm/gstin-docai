import pytest

from app.gst.identifiers import IdKind, check_char, is_valid_gstin, is_valid_gstr1_recipient, kind_of


def make(body14: str) -> str:
    return body14 + check_char(body14)


# Synthetic, fictitious identifiers (bodies invented for tests; check chars computed).
GSTIN_KA = make("29AAAAA0000A1Z")
GSTIN_MH = make("27BBBBB1111B1Z")
UIN = make("0123UNO45678UN")
NRTP = make("1234ABC56789NR")
TDS = make("29AAAA00000A1D")


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        # verified by hand against checkGstn(): sum 146, 146 % 36 = 2, 36 - 2 = 34 -> 'Y'
        ("29AAAAA0000A1Z", "Y"),
        ("27BBBBB1111B1Z", "N"),
        ("0123UNO45678UN", "G"),
        ("1234ABC56789NR", "M"),
        ("29AAAA00000A1D", "H"),
    ],
)
def test_check_char_pinned(body, expected):
    assert check_char(body) == expected


@pytest.mark.parametrize(
    ("value", "kind"),
    [
        (GSTIN_KA, IdKind.GSTIN),
        (GSTIN_MH, IdKind.GSTIN),
        (UIN, IdKind.UIN),
        (NRTP, IdKind.NRTP),
        (TDS, IdKind.TDS),
    ],
)
def test_valid_identifiers(value, kind):
    assert kind_of(value) is kind
    assert is_valid_gstr1_recipient(value)


def test_lowercase_and_whitespace_normalised():
    assert is_valid_gstin(f"  {GSTIN_KA.lower()} ")


def test_wrong_check_char_rejected():
    bad = GSTIN_KA[:14] + ("A" if GSTIN_KA[14] != "A" else "B")
    assert kind_of(bad) is None


@pytest.mark.parametrize(
    "value", ["", "29AAAAA0000A1Z", GSTIN_KA + "X", "29AAAAA0000A0ZX", "2*AAAAA0000A1Z5"]
)
def test_malformed_rejected(value):
    assert kind_of(value) is None


def test_gstin_only_check_excludes_other_kinds():
    assert not is_valid_gstin(NRTP)


def test_check_char_rejects_bad_input():
    with pytest.raises(ValueError):
        check_char("SHORT")
    with pytest.raises(ValueError):
        check_char("29AAAAA0000A1*")
