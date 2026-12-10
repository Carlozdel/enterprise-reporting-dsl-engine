import pytest

from dsl_engine.catalog.formats import (
    FormatError,
    Kind,
    check_compatible,
    parse_actual,
    parse_usage,
)


@pytest.mark.parametrize(
    ("text", "kind", "length", "decimals", "options"),
    [
        ("I9", Kind.INTEGER, 9, 0, ""),
        ("i9c", Kind.INTEGER, 9, 0, "C"),
        ("P12.2CM", Kind.PACKED, 12, 2, "CM"),
        ("D8.1%", Kind.DOUBLE, 8, 1, "%"),
        ("F7.3", Kind.FLOAT, 7, 3, ""),
        ("A30", Kind.ALPHA, 30, 0, ""),
        ("A30V", Kind.ALPHA, 30, 0, ""),
        ("TX50", Kind.TEXT, 50, 0, ""),
        ("YYMD", Kind.DATE, None, 0, ""),
        ("MDYY", Kind.DATE, None, 0, ""),
        ("YYQ", Kind.DATE, None, 0, ""),
        ("HYYMDS", Kind.DATETIME, None, 0, ""),
    ],
)
def test_usage(text: str, kind: Kind, length: int | None, decimals: int, options: str) -> None:
    usage = parse_usage(text)
    assert (usage.kind, usage.length, usage.decimals, usage.options) == (
        kind,
        length,
        decimals,
        options,
    )


def test_datetime_keeps_the_case_that_tells_seconds_from_milliseconds() -> None:
    assert parse_usage("HYYMDS") != parse_usage("HYYMDs")


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("I9.2", "integers cannot have decimal places"),
        ("P2.2", "total width"),
        ("P12.2Z", "unknown display option 'Z'"),
        ("P12.2CC", "repeated"),
        ("A0", "at least 1"),
        ("I0", "at least 1"),
        ("VARCHAR", "not a supported format"),
        ("A30X", "not a supported format"),
    ],
)
def test_bad_usage(text: str, message: str) -> None:
    with pytest.raises(FormatError, match=message):
        parse_usage(text)


@pytest.mark.parametrize(
    ("text", "kind", "length"),
    [
        ("I4", Kind.INTEGER, 4),
        ("I8", Kind.INTEGER, 8),
        ("D8", Kind.DOUBLE, 8),
        ("P7", Kind.PACKED, 7),
        ("A30V", Kind.ALPHA, 30),
        ("DATE", Kind.DATE, None),
        ("HYYMDS", Kind.DATETIME, None),
        ("TX", Kind.TEXT, None),
    ],
)
def test_actual(text: str, kind: Kind, length: int | None) -> None:
    actual = parse_actual(text)
    assert (actual.kind, actual.length) == (kind, length)


@pytest.mark.parametrize(
    ("text", "message"),
    [("I9", "must be I1, I2, I4, I8"), ("P21", "must be P1 to P20"), ("YYMD", "not a supported")],
)
def test_bad_actual(text: str, message: str) -> None:
    with pytest.raises(FormatError, match=message):
        parse_actual(text)


def test_packed_digits() -> None:
    assert parse_actual("P7").digits == 13
    assert parse_actual("I4").digits is None


@pytest.mark.parametrize(
    ("usage", "actual"), [("P12.2", "I4"), ("I9", "P5"), ("A10", "A10V"), ("YYMD", "HYYMDS")]
)
def test_compatible(usage: str, actual: str) -> None:
    check_compatible(parse_usage(usage), parse_actual(actual))


@pytest.mark.parametrize(("usage", "actual"), [("A10", "I4"), ("I9", "A9"), ("HYYMD", "DATE")])
def test_incompatible(usage: str, actual: str) -> None:
    with pytest.raises(FormatError, match="cannot display"):
        check_compatible(parse_usage(usage), parse_actual(actual))
