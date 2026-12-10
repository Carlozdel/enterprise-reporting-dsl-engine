"""How date formats such as YYMD, MDYY and YYQ are read and written."""

import re
from datetime import date, datetime

from .formats import Usage

# What a format keeps of a date: YYM shows the month, so it stands for the whole month.
_PERIODS = {
    "month": {"YYM", "MYY", "YM", "MY"},
    "quarter": {"YYQ", "QYY", "YQ", "QY"},
    "year": {"YY", "Y"},
}
_DAYS = {"YYMD", "MDYY", "DMYY", "YMD", "MDY", "DMY", "YYJUL", "JUL"}
_PARTS = re.compile(r"YY|Y|M|D|Q")


def period(usage: Usage) -> str | None:
    """month, quarter or year; day for whole dates; None for fragments like M or W."""
    if usage.text in _DAYS:
        return "day"
    return next((name for name, formats in _PERIODS.items() if usage.text in formats), None)


def format_date(value: date, usage: Usage) -> str:
    match usage.text:
        case "YYJUL":
            return f"{value.year:04d}/{value:%j}"
        case "JUL":
            return f"{value.year % 100:02d}/{value:%j}"
        case "W":
            return str(value.isoweekday())
    parts = {
        "YY": f"{value.year:04d}",
        "Y": f"{value.year % 100:02d}",
        "M": f"{value.month:02d}",
        "D": f"{value.day:02d}",
        "Q": f"Q{(value.month + 2) // 3}",
    }
    separator = " " if "Q" in usage.text else "/"
    return separator.join(parts[part] for part in _PARTS.findall(usage.text))


def format_datetime(value: datetime, usage: Usage) -> str:
    """HYYMDS and its relatives: H, the order of the date, how far the time goes, A for AM/PM."""
    text = usage.text[1:]
    layout = {"YYMD": "%Y/%m/%d", "MDYY": "%m/%d/%Y", "DMYY": "%d/%m/%Y"}[text[:4]]
    detail, twelve_hours = text[4:].removesuffix("A"), text.endswith("A")
    if not detail:
        return value.strftime(layout)
    hour = "%I" if twelve_hours else "%H"
    layout += {"H": f" {hour}", "I": f" {hour}:%M"}.get(detail, f" {hour}:%M:%S")
    result = value.strftime(layout)
    if detail in ("s", "m"):
        result += f".{value.microsecond:06d}"[: 4 if detail == "s" else 7]
    return result + value.strftime("%p") if twelve_hours else result


def parse_date(text: str, usage: Usage) -> date:
    """Read a date written as 2024-12-31, or in the order that `usage` displays.

    ValueError if it is neither. For YYM, YYQ and YY formats the result is the first day.
    """
    text = text.strip()
    if re.fullmatch(r"\d{4}-\d{1,2}-\d{1,2}", text):
        year, month, day = (int(part) for part in text.split("-"))
        return start_of_period(date(year, month, day), usage)

    names = _PARTS.findall(usage.text)
    if period(usage) is None or "JUL" in usage.text:
        raise ValueError(text)
    if text.isdecimal():
        widths = {"YY": 4, "Q": 1}
        if len(text) != sum(widths.get(name, 2) for name in names):
            raise ValueError(text)
        pieces = []
        for name in names:
            width = widths.get(name, 2)
            pieces.append(text[:width])
            text = text[width:]
    elif re.fullmatch(r"Q?\d+(?:[-/. ]?Q|[-/. ])\d+(?:[-/. ]\d+)?", text, re.IGNORECASE):
        pieces = re.findall(r"\d+", text)
        if len(pieces) != len(names):
            raise ValueError(text)
    else:
        raise ValueError(text)

    values = {name: int(piece) for name, piece in zip(names, pieces, strict=True)}
    year = values["YY"] if "YY" in values else 2000 + values["Y"]
    if "Q" in values:
        return date(year, values["Q"] * 3 - 2, 1)
    return date(year, values.get("M", 1), values.get("D", 1))


def start_of_period(value: date, usage: Usage) -> date:
    """The first day of the month, quarter or year, for formats that show no more than that."""
    match period(usage):
        case "month":
            return value.replace(day=1)
        case "quarter":
            return value.replace(month=(value.month - 1) // 3 * 3 + 1, day=1)
        case "year":
            return value.replace(month=1, day=1)
    return value
