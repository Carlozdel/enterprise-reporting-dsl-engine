"""Turns values from a JSON API into values of the type that ACTUAL promises."""

from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from .formats import NUMERIC, Actual, Kind


def convert(value: Any, actual: Actual) -> Any:
    """ValueError if the value does not match. Numbers may also be written as text."""
    if value is None:
        return None
    if actual.kind in NUMERIC:
        return _number(value, actual)
    if not isinstance(value, str):
        raise ValueError(value)
    if actual.kind is Kind.DATE:
        return date.fromisoformat(value)
    if actual.kind is Kind.DATETIME:
        moment = datetime.fromisoformat(value)
        return moment.astimezone(UTC).replace(tzinfo=None) if moment.tzinfo else moment
    return value


def _number(value: Any, actual: Actual) -> int | float | Decimal:
    if isinstance(value, bool) or not isinstance(value, int | float | str):
        raise ValueError(value)
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        raise ValueError(value) from None
    if not number.is_finite():
        raise ValueError(value)
    if actual.kind is Kind.INTEGER:
        limit = 2 ** (8 * (actual.length or 0) - 1)
        if number != number.to_integral_value() or not -limit <= number < limit:
            raise ValueError(value)
        return int(number)
    return number if actual.kind is Kind.PACKED else float(number)
