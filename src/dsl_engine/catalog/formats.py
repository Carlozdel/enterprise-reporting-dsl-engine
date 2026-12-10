"""USAGE (display) and ACTUAL (storage) formats.

USAGE says how a value is shown: I9, P12.2CM, A30, YYMD. ACTUAL says how the source stores it:
I4 (4-byte integer), P7 (7-byte packed decimal), A30, DATE.
"""

import re
from dataclasses import dataclass
from enum import StrEnum


class FormatError(ValueError):
    """The text is not a format this engine supports."""


class Kind(StrEnum):
    INTEGER = "integer"
    FLOAT = "float"
    DOUBLE = "double"
    PACKED = "packed decimal"
    ALPHA = "alphanumeric"
    TEXT = "text"
    DATE = "date"
    DATETIME = "date-time"


NUMERIC = frozenset({Kind.INTEGER, Kind.FLOAT, Kind.DOUBLE, Kind.PACKED})

_NUMERIC_LETTERS = {"I": Kind.INTEGER, "F": Kind.FLOAT, "D": Kind.DOUBLE, "P": Kind.PACKED}

# C comma, M floating $, N fixed $, B brackets for negatives, R credit (CR), S blank when zero,
# L leading zeros, E scientific, % percent sign.
_NUMERIC_OPTIONS = "CMNBRSLE%"

_DATE_USAGES = frozenset(
    "YYMD MDYY DMYY YMD MDY DMY YYM MYY YM MY YYQ QYY YQ QY YY Y Q M W D YYJUL JUL".split()
)

_NUMERIC_USAGE = re.compile(r"([IFDP])(\d+)(?:\.(\d+))?([A-Z%]*)")
_ALPHA = re.compile(r"A(\d+)(V?)")
_TEXT = re.compile(r"TX(\d*)")
# The last letters are case-sensitive: S seconds, s milliseconds, m microseconds.
_DATETIME = re.compile(r"[Hh]((?:YYMD|MDYY|DMYY)|(?:yymd|mdyy|dmyy))([HISsm]?)(A?)")
_NUMERIC_ACTUAL = re.compile(r"([IFDP])(\d+)")

_ACTUAL_SIZES = {
    Kind.INTEGER: (1, 2, 4, 8),
    Kind.FLOAT: (4,),
    Kind.DOUBLE: (8,),
    Kind.PACKED: range(1, 21),
}


@dataclass(frozen=True)
class Usage:
    text: str
    kind: Kind
    length: int | None = None
    decimals: int = 0
    options: str = ""

    def __str__(self) -> str:
        return self.text


@dataclass(frozen=True)
class Actual:
    text: str
    kind: Kind
    length: int | None = None
    """Characters for alphanumeric, bytes for numeric."""

    @property
    def digits(self) -> int | None:
        """How many digits a packed decimal holds: two per byte, less one half-byte for the sign."""
        if self.kind is Kind.PACKED and self.length:
            return 2 * self.length - 1
        return None

    def __str__(self) -> str:
        return self.text


def parse_usage(text: str) -> Usage:
    upper = text.upper()

    if upper in _DATE_USAGES:
        return Usage(upper, Kind.DATE)

    if match := _NUMERIC_USAGE.fullmatch(upper):
        letter, length_text, decimals_text, options = match.groups()
        kind, length, decimals = _NUMERIC_LETTERS[letter], int(length_text), int(decimals_text or 0)
        if length == 0:
            raise FormatError(f"USAGE {text}: length must be at least 1")
        if decimals_text and kind is Kind.INTEGER:
            raise FormatError(f"USAGE {text}: integers cannot have decimal places; use P or D")
        if decimals_text and decimals >= length:
            raise FormatError(
                f"USAGE {text}: length {length} is the total width, so it must be larger than"
                f" the {decimals} decimal places"
            )
        for option in options:
            if option not in _NUMERIC_OPTIONS:
                raise FormatError(
                    f"USAGE {text}: unknown display option '{option}'"
                    f" (supported: {' '.join(_NUMERIC_OPTIONS)})"
                )
        if len(set(options)) != len(options):
            raise FormatError(f"USAGE {text}: a display option is repeated")
        return Usage(upper, kind, length, decimals, options)

    if shared := _parse_shared(text):
        kind, length_or_none = shared
        return Usage(_canonical(text, kind), kind, length_or_none)

    raise FormatError(
        f"USAGE {text} is not a supported format"
        " (examples: I9, P12.2C, D12.2, A30, YYMD, HYYMDS, TX50)"
    )


def parse_actual(text: str) -> Actual:
    upper = text.upper()

    if upper == "DATE":
        return Actual(upper, Kind.DATE)

    if match := _NUMERIC_ACTUAL.fullmatch(upper):
        kind, length = _NUMERIC_LETTERS[match[1]], int(match[2])
        sizes = _ACTUAL_SIZES[kind]
        if length not in sizes:
            allowed = (
                f"{match[1]}{sizes[0]} to {match[1]}{sizes[-1]}"
                if isinstance(sizes, range)
                else ", ".join(f"{match[1]}{size}" for size in sizes)
            )
            raise FormatError(
                f"ACTUAL {text}: the number is the size in bytes, and must be {allowed}"
            )
        return Actual(upper, kind, length)

    if shared := _parse_shared(text):
        kind, length_or_none = shared
        return Actual(_canonical(text, kind), kind, length_or_none)

    raise FormatError(
        f"ACTUAL {text} is not a supported format"
        " (examples: I4, I8, D8, P7, A30, A30V, DATE, HYYMDS, TX)"
    )


def check_compatible(usage: Usage, actual: Actual) -> None:
    """Raise FormatError if a value stored as `actual` cannot be shown as `usage`."""
    allowed = {
        Kind.ALPHA: {Kind.ALPHA, Kind.TEXT},
        Kind.TEXT: {Kind.TEXT, Kind.ALPHA},
        Kind.DATE: {Kind.DATE},
        Kind.DATETIME: {Kind.DATETIME, Kind.DATE},
    }.get(actual.kind, NUMERIC)
    if usage.kind not in allowed:
        raise FormatError(
            f"USAGE {usage} ({usage.kind}) cannot display ACTUAL {actual} ({actual.kind})"
        )


def _parse_shared(text: str) -> tuple[Kind, int | None] | None:
    """Formats written the same way in USAGE and ACTUAL."""
    if match := _ALPHA.fullmatch(text.upper()):
        length = int(match[1])
        if length == 0:
            raise FormatError(f"{text}: length must be at least 1")
        return Kind.ALPHA, length
    if match := _TEXT.fullmatch(text.upper()):
        return Kind.TEXT, int(match[1]) if match[1] else None
    if _DATETIME.fullmatch(text):
        return Kind.DATETIME, None
    return None


def _canonical(text: str, kind: Kind) -> str:
    if kind is not Kind.DATETIME:
        return text.upper()
    return text[:5].upper() + text[5:]
