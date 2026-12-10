"""COMPUTE: calculations on the finished lines of a report, one line after another.

The database has done its work by then. Going line by line is what makes LAST possible, including
a column that builds on its own value on the line above.

Everything else must mean exactly what it means in a DEFINE, which expressions.py translates to SQL.
That module checks the types here too, so this one can take them for granted. The tests run the same
calculations through both.
"""

import operator
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from typing import Any

from .dates import start_of_period
from .expressions import DEFAULT_USAGE, NUDGE, Compiler, Type, Value, read_moment, referenced
from .formats import Kind, Usage
from .language.syntax import (
    Arithmetic,
    Between,
    Compare,
    Conditional,
    Definition,
    Expression,
    IsMissing,
    Last,
    Logical,
    Name,
    Negative,
    Not,
    Number,
    String,
)
from .rounding import EXACT, rounder

Line = Sequence[Any]
Cell = Callable[[Line, Line | None], Any]
"""Calculates one value from this line and the line above, if there is one."""


class CalculationError(Exception):
    """A COMPUTE gave a result that cannot be kept."""


@dataclass(frozen=True)
class Slot:
    """Where a value is found on a line, and what it is."""

    position: int
    value: Value


@dataclass(frozen=True)
class Calculation:
    name: str
    position: int
    cell: Cell

    def run(self, line: Line, above: Line | None) -> Any:
        try:
            return self.cell(line, above)
        except (OverflowError, InvalidOperation, ValueError) as error:
            raise CalculationError(f"COMPUTE {self.name}: the result is too large") from error


class Calculator:
    """Turns expressions into functions. `find` says where a name is, and `find_last` where it is
    when it follows LAST."""

    def __init__(self, find: Callable[[Name], Slot], find_last: Callable[[Name], Slot]) -> None:
        self._find = find
        self._find_last = find_last
        self._checker = Compiler(
            lambda name: find(name).value, "duckdb", last=lambda name: find_last(name).value
        )

    def prepare(self, definition: Definition, usage: Usage | None) -> Cell:
        """Check a COMPUTE and make the function that calculates it."""
        tree, owner = definition.expression, f"COMPUTE {definition.name}"
        self._checker.store(self._checker.value(tree), usage, tree.line, owner)
        calculate, fit = self._cell(tree), _fitter(usage or DEFAULT_USAGE)
        used = [self._cell(name, raw=True) for name in referenced(tree)]

        def stored(line: Line, above: Line | None) -> Any:
            value = calculate(line, above)
            return None if value is None else fit(value)

        def stored_or_missing(line: Line, above: Line | None) -> Any:
            # Missing only when every field it uses is missing; otherwise they count as 0.
            if all(cell(line, above) is None for cell in used):
                return None
            return stored(line, above)

        return stored_or_missing if definition.missing and used else stored

    def _cell(self, node: Expression, raw: bool = False) -> Cell:
        """`raw` leaves missing values as they are, for IS MISSING."""
        match node:
            case Name():
                return _read(self._find(node), raw)
            case Last():
                return _read_above(self._find_last(node.name), raw)
            case Number():
                return _constant(_number(node.text))
            case String():
                return _constant(node.value)
            case Negative():
                operand = self._cell(node.operand, raw)
                return lambda line, above: _negative(operand(line, above))
            case Arithmetic():
                left, right = self._cell(node.left, raw), self._cell(node.right, raw)
                apply = _OPERATIONS[node.operator]
                return lambda line, above: apply(left(line, above), right(line, above))
            case Compare():
                return self._compare(node, raw)
            case IsMissing():
                operand, wanted = self._cell(node.operand, raw=True), not node.negated
                return lambda line, above: (operand(line, above) is None) is wanted
            case Between():
                operand, low, high = self._alike(raw, node.operand, node.low, node.high)

                def inside(line: Line, above: Line | None) -> bool | None:
                    value = operand(line, above)
                    above_low = _test(operator.ge, value, low(line, above))
                    return _both(above_low, _test(operator.le, value, high(line, above)))

                if not node.negated:
                    return inside
                return lambda line, above: _opposite(inside(line, above))
            case Logical():
                terms = [self._cell(term, raw) for term in node.terms]
                decisive = node.operator == "OR"
                return lambda line, above: _combine(terms, decisive, line, above)
            case Not():
                operand = self._cell(node.operand, raw)
                return lambda line, above: _opposite(operand(line, above))
            case Conditional():
                condition = self._cell(node.condition, raw)
                then, otherwise = self._alike(raw, node.then, node.otherwise)
                return lambda line, above: (
                    then(line, above) if condition(line, above) else otherwise(line, above)
                )
        raise AssertionError(f"the type check lets no {type(node).__name__} through")

    def _compare(self, node: Compare, raw: bool) -> Cell:
        left, *values = self._alike(raw, node.left, *node.values)
        test = _COMPARISONS[node.operator]
        negative = node.operator in ("NE", "OMITS", "NOT LIKE")

        def compare(line: Line, above: Line | None) -> bool | None:
            value = left(line, above)
            result: bool | None = False
            for other in values:
                match = _test(test, value, other(line, above))
                if match:
                    result = True
                    break
                if match is None:
                    result = None
            return _opposite(result) if negative else result

        return compare

    def _alike(self, raw: bool, *nodes: Expression) -> list[Cell]:
        """Values that are compared with each other. If one is a date, the constants are too."""
        moment = next((found for node in nodes if (found := self._moment(node))), None)
        return [
            _constant(read_moment(moment, node))
            if moment and isinstance(node, String | Number)
            else self._cell(node, raw)
            for node in nodes
        ]

    def _moment(self, node: Expression) -> Value | None:
        """The type and format of an expression that gives a date or date-time."""
        match node:
            case Name() | Last():
                slot = self._find(node) if isinstance(node, Name) else self._find_last(node.name)
                return slot.value if slot.value.type in (Type.DATE, Type.DATETIME) else None
            case Arithmetic(left=left, right=right):
                # A date minus a date is a number of days.
                return None if self._moment(right) else self._moment(left)
            case Conditional(then=then, otherwise=otherwise):
                return self._moment(then) or self._moment(otherwise)
        return None


# --- reading values ------------------------------------------------------------------------------


def _read(slot: Slot, raw: bool) -> Cell:
    position, default = slot.position, None if raw else _stand_in(slot.value)
    if default is None:
        return lambda line, above: line[position]
    return lambda line, above: default if (value := line[position]) is None else value


def _read_above(slot: Slot, raw: bool) -> Cell:
    position, default = slot.position, None if raw else _stand_in(slot.value)

    def read(line: Line, above: Line | None) -> Any:
        value = None if above is None else above[position]
        return default if value is None else value

    return read


def _stand_in(value: Value) -> Any:
    """What a missing value counts as. There is no date that could stand for a missing one."""
    return {Type.NUMBER: 0, Type.TEXT: ""}.get(value.type)


def _constant(value: Any) -> Cell:
    return lambda line, above: value


def _number(text: str) -> int | float | Decimal:
    if text.lstrip("-").isdecimal():
        return int(text)
    return float(text) if "E" in text.upper() else Decimal(text)


# --- arithmetic ----------------------------------------------------------------------------------


def _exact_or_float(
    on_whole: Callable[[Any, Any], Any], on_decimal: Callable[[Any, Any], Decimal]
) -> Callable[[Any, Any], Any]:
    """Whole numbers and decimals stay exact. With a floating-point number, so is the result."""

    def apply(left: Any, right: Any) -> Any:
        if left is None or right is None:
            return None
        if isinstance(left, float) or isinstance(right, float):
            return on_whole(float(left), float(right))
        if isinstance(left, int) and isinstance(right, int):
            return on_whole(left, right)
        return on_decimal(left, right)

    return apply


_multiply = _exact_or_float(operator.mul, EXACT.multiply)
_plain_add = _exact_or_float(operator.add, EXACT.add)
_plain_subtract = _exact_or_float(operator.sub, EXACT.subtract)


def _add(left: Any, right: Any) -> Any:
    if isinstance(left, date):
        return None if right is None else left + timedelta(days=right)
    return _plain_add(left, right)


def _subtract(left: Any, right: Any) -> Any:
    if isinstance(left, date) and right is not None:
        return (left - right).days if isinstance(right, date) else left - timedelta(days=right)
    return _plain_subtract(left, right)


def _divide(left: Any, right: Any) -> float | None:
    if left is None or right is None:
        return None
    return float(left) / float(right) if right else 0.0


def _negative(value: Any) -> Any:
    if value is None:
        return None
    return value.copy_negate() if isinstance(value, Decimal) else -value


_OPERATIONS: dict[str, Callable[[Any, Any], Any]] = {
    "+": _add,
    "-": _subtract,
    "*": _multiply,
    "/": _divide,
    "|": lambda left, right: left + right,
    "||": lambda left, right: left.rstrip(" ") + right,
}


# --- conditions: True, False, or None when a missing value leaves it open ------------------------


def _test(test: Callable[[Any, Any], bool], left: Any, right: Any) -> bool | None:
    if left is None or right is None:
        return None
    if isinstance(left, float) and isinstance(right, Decimal):
        right = float(right)  # as a database does: 0.1 equals 0.1, however it is stored
    elif isinstance(left, Decimal) and isinstance(right, float):
        left = float(left)
    return test(left, right)


def _opposite(value: bool | None) -> bool | None:
    return None if value is None else not value


def _both(left: bool | None, right: bool | None) -> bool | None:
    if left is False or right is False:
        return False
    return None if left is None or right is None else True


def _combine(terms: list[Cell], decisive: bool, line: Line, above: Line | None) -> bool | None:
    """OR is settled by the first True, AND by the first False."""
    result: bool | None = not decisive
    for term in terms:
        value: bool | None = term(line, above)
        if value is decisive:
            return value
        if value is None:
            result = None
    return result


def _like(value: str, pattern: str) -> bool:
    return _pattern(pattern).fullmatch(value) is not None


@lru_cache(maxsize=1_000)
def _pattern(pattern: str) -> re.Pattern[str]:
    wildcards = {"%": ".*", "_": "."}
    return re.compile("".join(wildcards.get(c) or re.escape(c) for c in pattern), re.DOTALL)


_COMPARISONS: dict[str, Callable[[Any, Any], bool]] = {
    "EQ": operator.eq,
    "NE": operator.eq,  # and then the opposite
    "GT": operator.gt,
    "GE": operator.ge,
    "LT": operator.lt,
    "LE": operator.le,
    "CONTAINS": operator.contains,
    "OMITS": operator.contains,
    "LIKE": _like,
    "NOT LIKE": _like,
}


# --- storing a result in its format --------------------------------------------------------------


def _fitter(usage: Usage) -> Callable[[Any], Any]:
    match usage.kind:
        case Kind.INTEGER:
            return _to_whole
        case Kind.PACKED:
            round_off = rounder(usage.decimals)
            return lambda value: round_off(value * NUDGE if isinstance(value, float) else value)
        case Kind.FLOAT | Kind.DOUBLE:
            return float
        case Kind.DATE:
            return lambda value: start_of_period(
                value.date() if isinstance(value, datetime) else value, usage
            )
        case Kind.ALPHA:
            return lambda value: value[: usage.length]
    return lambda value: value


def _to_whole(value: int | float | Decimal) -> int:
    whole = int(value * NUDGE if isinstance(value, float) else value)
    if not -(2**63) <= whole < 2**63:
        # The largest integer of the databases. It also stops LAST X * LAST X from growing forever.
        raise OverflowError
    return whole
