from collections.abc import Iterator
from datetime import date, datetime
from decimal import Decimal
from typing import Any

import pytest

from dsl_engine.dates import parse_date
from dsl_engine.display import format_value, print_report
from dsl_engine.formats import parse_usage
from dsl_engine.planner import Column


@pytest.mark.parametrize(
    ("value", "usage", "expected"),
    [
        (1234567, "I9", "1234567"),
        (1234567, "I9C", "1,234,567"),
        (-1234, "I9C", "-1,234"),
        (Decimal("1234.5"), "P12.2", "1234.50"),
        (Decimal("1234.5"), "P12.2CM", "$1,234.50"),
        (Decimal("-1234.5"), "P12.2CM", "-$1,234.50"),
        (Decimal("-1234.5"), "P12.2CB", "(1,234.50)"),
        (Decimal("-1234.5"), "P12.2CR", "1,234.50 CR"),
        (1234.5, "D12.2", "1,234.50"),
        (1234.5, "F12.2", "1234.50"),
        (12.25, "D6.1%", "12.3%"),
        (5432, "I7N", "$  5,432"),
        (42, "I5L", "00042"),
        (0, "I5S", ""),
        (12345.678, "D12.3E", "1.235E+4"),
        # Halves round away from zero, and nothing is shown as -0.
        (Decimal("0.125"), "P6.2", "0.13"),
        (2.675, "D6.2", "2.68"),
        (-0.001, "D6.2", "0.00"),
        # Never cut or starred out, even when wider than the format.
        (123456, "I3", "123456"),
        (10**30, "P12.2", "1" + "0" * 30 + ".00"),
        (float("nan"), "D6.2", "nan"),
        (None, "I9", "."),
        (None, "YYMD", "."),
        ("ONLINE", "A10", "ONLINE"),
        ("ONLINE", "A3", "ONL"),
        ("two\nlines\x1b[31m", "A30", "two lines [31m"),
        (date(2024, 3, 9), "YYMD", "2024/03/09"),
        (date(2024, 3, 9), "MDYY", "03/09/2024"),
        (date(2024, 3, 9), "DMY", "09/03/24"),
        (date(2024, 3, 9), "YYM", "2024/03"),
        (date(2024, 3, 9), "YYQ", "2024 Q1"),
        (date(2024, 3, 9), "YY", "2024"),
        (date(2024, 3, 9), "YYJUL", "2024/069"),
        (date(2024, 3, 9), "W", "6"),
        (datetime(2024, 3, 9, 15, 4, 5, 678901), "HYYMD", "2024/03/09"),
        (datetime(2024, 3, 9, 15, 4, 5, 678901), "HYYMDI", "2024/03/09 15:04"),
        (datetime(2024, 3, 9, 15, 4, 5, 678901), "HYYMDS", "2024/03/09 15:04:05"),
        (datetime(2024, 3, 9, 15, 4, 5, 678901), "HMDYYs", "03/09/2024 15:04:05.678"),
        (datetime(2024, 3, 9, 15, 4, 5, 678901), "HYYMDIA", "2024/03/09 03:04PM"),
    ],
)
def test_format_value(value: Any, usage: str, expected: str) -> None:
    assert format_value(value, parse_usage(usage)) == expected


@pytest.mark.parametrize(
    ("text", "usage", "expected"),
    [
        ("2024-12-31", "MDYY", date(2024, 12, 31)),
        ("2024/12/31", "YYMD", date(2024, 12, 31)),
        ("20241231", "YYMD", date(2024, 12, 31)),
        ("12/31/2024", "MDYY", date(2024, 12, 31)),
        ("31.12.24", "DMY", date(2024, 12, 31)),
        ("2024/11", "YYM", date(2024, 11, 1)),
        ("2024-11-20", "YYM", date(2024, 11, 1)),
        ("2024 Q3", "YYQ", date(2024, 7, 1)),
        ("2024Q3", "YYQ", date(2024, 7, 1)),
        ("Q3 2024", "QYY", date(2024, 7, 1)),
        ("2024-08-20", "YYQ", date(2024, 7, 1)),
        ("2024", "YY", date(2024, 1, 1)),
    ],
)
def test_parse_date(text: str, usage: str, expected: date) -> None:
    assert parse_date(text, parse_usage(usage)) == expected


@pytest.mark.parametrize(
    ("text", "usage"),
    [
        ("2024/13/01", "YYMD"),
        ("2023-02-29", "YYMD"),
        ("2024", "YYMD"),
        ("yesterday", "YYMD"),
        ("2024 Q5", "YYQ"),
        ("", "YY"),
    ],
)
def test_parse_date_refuses(text: str, usage: str) -> None:
    with pytest.raises(ValueError):
        parse_date(text, parse_usage(usage))


def column(title: str, usage: str, **options: bool) -> Column:
    return Column(tuple(title.split(",")), parse_usage(usage), **options)


def test_report_layout() -> None:
    columns = [
        column("Year", "YY", sort=True),
        column("Channel", "A8", sort=True),
        column("Secret", "I5", hidden=True),
        column("Net,Amount", "P12.2C"),
    ]
    rows = [
        (date(2024, 1, 1), "ONLINE", 1, Decimal("1000.00")),
        (date(2024, 1, 1), "STORE", 2, Decimal("5.50")),
        # STORE again, but it belongs to another year now, so it is printed.
        (date(2025, 1, 1), "STORE", 3, None),
        (date(2025, 1, 1), "STORE", 4, Decimal("-1.00")),
    ]
    assert list(print_report(columns, rows)) == [
        "                    Net",
        "Year  Channel    Amount",
        "----  -------  --------",
        "2024  ONLINE   1,000.00",
        "      STORE        5.50",
        "2025  STORE           .",
        "                  -1.00",
    ]


def test_report_without_rows_prints_nothing() -> None:
    assert list(print_report([column("A", "I5")], [])) == []


def test_long_reports_are_not_collected_in_memory() -> None:
    taken = 0

    def rows() -> Iterator[tuple[int]]:
        nonlocal taken
        for number in range(1_000_000):
            taken += 1
            yield (number,)

    lines = print_report([column("N", "I7C")], rows())
    assert [next(lines) for _ in range(3)] == ["        N", "---------", "        0"]
    assert taken < 2_000
