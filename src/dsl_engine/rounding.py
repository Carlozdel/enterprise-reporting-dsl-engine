"""Exact decimal arithmetic, with room for more digits than any database column."""

from collections.abc import Callable
from decimal import ROUND_HALF_UP, Context, Decimal
from typing import Any

EXACT = Context(prec=60, rounding=ROUND_HALF_UP)


def rounder(places: int) -> Callable[[Any], Decimal]:
    """A function that rounds any number to a Decimal, halves away from zero."""
    step = Decimal(1).scaleb(-places)
    quantize = EXACT.quantize

    def round_off(value: Any) -> Decimal:
        return quantize(value if isinstance(value, Decimal) else Decimal(str(value)), step)

    return round_off
