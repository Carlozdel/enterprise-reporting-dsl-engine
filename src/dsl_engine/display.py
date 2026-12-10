"""Prints a report as text, showing each value the way its USAGE format says."""

import math
from collections.abc import Callable, Iterable, Iterator, Sequence
from decimal import Decimal
from functools import lru_cache, partial
from itertools import chain, islice
from typing import Any

from .dates import format_date, format_datetime
from .formats import NUMERIC, Kind, Usage
from .planner import Column
from .rounding import rounder

_MISSING = "."
_SAMPLE = 1_000

Formatter = Callable[[Any], str]


def format_value(value: Any, usage: Usage) -> str:
    return formatter(usage)(value)


def formatter(usage: Usage) -> Formatter:
    """A function that shows values in this format. Settling the rules once makes it fast."""
    if usage.kind in NUMERIC:
        show = _number_formatter(usage)
    elif usage.kind is Kind.DATE:
        # Reports repeat the same few thousand dates over and over.
        show = lru_cache(maxsize=20_000)(lambda value: format_date(value, usage))
    elif usage.kind is Kind.DATETIME:
        show = partial(format_datetime, usage=usage)
    else:
        show = partial(_format_text, length=usage.length if usage.kind is Kind.ALPHA else None)
    return lambda value: _MISSING if value is None else show(value)


def _format_text(value: Any, length: int | None) -> str:
    text = str(value)
    if not text.isprintable():  # a stray line break or escape code would spoil the page
        text = "".join(c if c.isprintable() else " " for c in text)
    return text[:length]


def _number_formatter(usage: Usage) -> Formatter:
    options = set(usage.options)
    # D formats have commas by convention, without asking.
    layout = ",f" if usage.kind is Kind.DOUBLE or options & set("CMN") else "f"
    dollar = "$" if "M" in options else ""
    round_off = rounder(usage.decimals)

    def plain(value: int | float | Decimal) -> str:
        number = round_off(value)
        # copy_abs() also turns -0.00 into 0.00. Unlike abs(), it never rounds.
        digits = f"{dollar}{number.copy_abs():{layout}}"
        return f"-{digits}" if number < 0 else digits

    def fancy(value: int | float | Decimal) -> str:
        number = round_off(value)
        if number == 0 and "S" in options:
            return ""
        if "E" in options:
            digits = f"{Decimal(str(value)).copy_abs():.{usage.decimals}E}"
        else:
            digits = f"{number.copy_abs():{layout}}"
        if "L" in options:
            digits = digits.zfill(usage.length or 0)
        if "N" in options:
            digits = "$" + digits.rjust(usage.length or 0)
        digits = dollar + digits + ("%" if "%" in options else "")
        if number >= 0:
            return digits
        if "B" in options:
            return f"({digits})"
        return f"{digits} CR" if "R" in options else f"-{digits}"

    show = plain if options <= {"C", "M"} else fancy

    def checked(value: int | float | Decimal) -> str:
        if isinstance(value, float) and not math.isfinite(value):
            return str(value)
        return show(value)

    return checked


def print_report(columns: Sequence[Column], rows: Iterable[Sequence[Any]]) -> Iterator[str]:
    """The lines of the report: headings, a rule, then the rows.

    Rows are printed as they arrive, so a report of any length fits in memory. Column widths come
    from the first thousand rows; if there are more, also from the widest number the format allows.
    Nothing is ever cut or replaced by asterisks to make it fit.
    """
    lines = _blank_repeats(columns, rows)
    sample = list(islice(lines, _SAMPLE + 1))
    shown = [i for i, column in enumerate(columns) if not column.hidden]
    if not sample or not shown:
        return

    widths = {}
    for i in shown:
        usage = columns[i].usage
        longest = max(len(text) for text in (*columns[i].title, *(line[i] for line in sample)))
        if len(sample) > _SAMPLE:
            longest = max(longest, _full_width(usage))
        widths[i] = longest

    template = "  ".join(
        f"{{{i}:{'>' if columns[i].usage.kind in NUMERIC else '<'}{widths[i]}}}" for i in shown
    )

    def layout(texts: Sequence[str]) -> str:
        return template.format(*texts).rstrip()

    height = max(len(columns[i].title) for i in shown)
    for row in range(height):
        # Short headings sit at the bottom, next to their values.
        yield layout([([""] * (height - len(c.title)) + list(c.title))[row] for c in columns])
    yield "  ".join("-" * widths[i] for i in shown)
    for line in chain(sample, lines):
        yield layout(line)


def _blank_repeats(columns: Sequence[Column], rows: Iterable[Sequence[Any]]) -> Iterator[list[str]]:
    """Format the rows. A BY value is printed only when it, or a BY value before it, changes."""
    sorts = [i for i, column in enumerate(columns) if column.sort]
    formatters = [formatter(column.usage) for column in columns]
    previous: Sequence[Any] | None = None
    for row in rows:
        line = [show(value) for show, value in zip(formatters, row, strict=True)]
        if previous is not None:
            for i in sorts:
                if row[i] != previous[i]:
                    break
                line[i] = ""
        previous = row
        yield line


def _full_width(usage: Usage) -> int:
    if usage.kind in NUMERIC and "E" not in usage.options:
        places = usage.decimals
        whole = (usage.length or 1) - (places + 1 if places else 0)
        return len(format_value(Decimal(10) ** whole - 1, usage))
    return usage.length or 0
