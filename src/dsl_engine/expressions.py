"""Checks the types in an expression and translates it to SQL.

The three databases disagree about division, integer overflow, missing values and dates. The SQL is
written so that an expression means the same in all of them:

- dividing by zero gives 0, and dividing whole numbers keeps the fraction;
- 4-byte integers grow when needed instead of overflowing;
- decimals behave as decimals, even in SQLite, which stores them as floating point;
- in a DEFINE, a missing number counts as 0 and missing text as blank.
"""

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import date, datetime
from enum import StrEnum
from typing import cast

from sqlglot import exp

from .dates import format_date, parse_date, period
from .formats import NUMERIC, Kind, Usage, parse_usage
from .language.parser import LanguageError
from .language.syntax import (
    Arithmetic,
    Between,
    Call,
    Compare,
    Conditional,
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

DEFAULT_USAGE = parse_usage("D12.2")
"""The format of a calculated number that was not given one."""

NUDGE = 1.000000000000001
"""In floating point 10.45 is really 10.449999999999999, and 4.35 * 100 is 434.99999999999994.
Multiplying by this, a change in the 15th digit, makes them round and cut as written."""


class Type(StrEnum):
    NUMBER = "a number"
    TEXT = "text"
    DATE = "a date"
    DATETIME = "a date-time"
    CONDITION = "a condition"


def type_of(kind: Kind) -> Type:
    if kind in NUMERIC:
        return Type.NUMBER
    return {Kind.DATE: Type.DATE, Kind.DATETIME: Type.DATETIME}.get(kind, Type.TEXT)


@dataclass(frozen=True)
class Value:
    """A translated expression."""

    sql: exp.Expr
    type: Type
    usage: Usage | None = None
    """For dates, the format that dates compared with it are expected in."""
    whole: bool = False
    """It is an integer in the database too."""
    wide: bool = False
    """It is an integer of 8 bytes."""
    places: int | None = None
    """For exact decimals, the number of decimal places. None for floating point."""
    nullable: bool = False
    segments: frozenset[str] = frozenset()
    """The segments its fields come from."""


Lookup = Callable[[Name], Value]

_COMPARISONS: dict[str, type[exp.Binary]] = {
    "EQ": exp.EQ,
    "NE": exp.NEQ,
    "GT": exp.GT,
    "GE": exp.GTE,
    "LT": exp.LT,
    "LE": exp.LTE,
}
_TEXT_ONLY = {"CONTAINS", "OMITS", "LIKE", "NOT LIKE"}


class Compiler:
    """Translates expressions for one database. `lookup` says what each name stands for, and `last`
    what it stands for after LAST, where that is allowed."""

    def __init__(
        self,
        lookup: Lookup,
        dialect: str,
        missing_is_zero: bool = False,
        last: Lookup | None = None,
    ) -> None:
        self._lookup = lookup
        self._dialect = dialect
        self._missing_is_zero = missing_is_zero
        self._last = last

    def condition(self, node: Expression) -> Value:
        value = self._compile(node)
        if value.type is not Type.CONDITION:
            raise LanguageError(
                node.line, f"expected a condition, but {_describe(node)} is a value"
            )
        return value

    def value(self, node: Expression) -> Value:
        value = self._compile(node)
        if value.type is Type.CONDITION:
            raise LanguageError(node.line, "expected a value, but this is a condition")
        return value

    def _compile(self, node: Expression) -> Value:
        match node:
            case Name():
                return self._name(node)
            case Last():
                if self._last is None:
                    raise LanguageError(
                        node.line,
                        "LAST works only in COMPUTE; before that, rows have no fixed order",
                    )
                return self._last(node.name)
            case Number():
                whole = node.text.lstrip("-").isdecimal()
                exact = "E" not in node.text.upper()
                places = len(node.text.partition(".")[2]) if exact else None
                return Value(exp.Literal.number(node.text), Type.NUMBER, whole=whole, places=places)
            case String():
                return Value(exp.Literal.string(node.value), Type.TEXT)
            case Arithmetic():
                return self._arithmetic(node)
            case Negative():
                operand = self._typed(node.operand, Type.NUMBER, "-")
                return replace(operand, sql=exp.Neg(this=_group(operand.sql)), usage=None)
            case Call():
                raise LanguageError(node.line, f"functions are not supported yet ({node.function})")
            case Compare():
                return self._compare(node)
            case IsMissing():
                return self._is_missing(node)
            case Between():
                operand = self.value(node.operand)
                low = self._comparable(node.operand, operand, node.low)
                high = self._comparable(node.operand, operand, node.high)
                test: exp.Expr = exp.Between(
                    this=_group(operand.sql), low=_group(low.sql), high=_group(high.sql)
                )
                return _condition(exp.Not(this=test) if node.negated else test, operand, low, high)
            case Logical():
                terms = [self.condition(term) for term in node.terms]
                combine = exp.and_ if node.operator == "AND" else exp.or_
                return _condition(combine(*(term.sql for term in terms)), *terms)
            case Not():
                operand = self.condition(node.operand)
                return _condition(exp.Not(this=_group(operand.sql)), operand)
            case Conditional():
                return self._conditional(node)

    def _name(self, node: Name) -> Value:
        value = self._lookup(node)
        if not (self._missing_is_zero and value.nullable):
            return value
        if value.type is Type.NUMBER:
            default: exp.Expr = exp.Literal.number(0)
        elif value.type is Type.TEXT:
            default = exp.Literal.string("")
        else:
            return value  # there is no date that could stand for a missing one
        return replace(
            value, sql=exp.Coalesce(this=value.sql, expressions=[default]), nullable=False
        )

    def _typed(self, node: Expression, wanted: Type, operator: str) -> Value:
        value = self.value(node)
        if value.type is not wanted:
            raise LanguageError(
                node.line, f"{operator} needs {wanted}, but {_describe(node)} is {value.type}"
            )
        return value

    # --- arithmetic --------------------------------------------------------------------------

    def _arithmetic(self, node: Arithmetic) -> Value:
        if node.operator in ("|", "||"):
            left = self._typed(node.left, Type.TEXT, node.operator)
            right = self._typed(node.right, Type.TEXT, node.operator)
            # || also drops the blanks at the end of the first text.
            first = (
                exp.Trim(this=left.sql, position="TRAILING") if node.operator == "||" else left.sql
            )
            joined = exp.DPipe(this=_group(first), expression=_group(right.sql), safe=False)
            return _combine(joined, Type.TEXT, left, right)

        left, right = self.value(node.left), self.value(node.right)
        if left.type is Type.DATE and node.operator in ("+", "-"):
            return self._date_arithmetic(node, left, right)
        for side, value in ((node.left, left), (node.right, right)):
            if value.type is not Type.NUMBER:
                raise LanguageError(
                    side.line,
                    f"{node.operator} needs a number, but {_describe(side)} is {value.type}",
                )
        if node.operator == "/":
            double = exp.DataType.build("double")
            quotient = exp.Div(
                this=exp.cast(left.sql, double),
                expression=exp.func("NULLIF", _group(right.sql), exp.Literal.number(0)),
                typed=True,
                safe=False,
            )
            result: exp.Expr
            if left.nullable or right.nullable:
                # Only a zero divisor gives 0. Missing operands give a missing result.
                by_zero = exp.EQ(this=_group(right.sql), expression=exp.Literal.number(0))
                nothing = exp.Mul(this=_group(left.sql), expression=exp.Literal.number(0))
                result = exp.Case().when(by_zero, nothing).else_(quotient)
            else:
                result = exp.Coalesce(this=quotient, expressions=[exp.Literal.number(0)])
            return _combine(result, Type.NUMBER, left, right)

        both_constant = isinstance(left.sql, exp.Literal) and isinstance(right.sql, exp.Literal)
        first = self._widened(left, constants_too=both_constant)
        kind = {"+": exp.Add, "-": exp.Sub, "*": exp.Mul}[node.operator]
        sql: exp.Expr = kind(this=_group(first), expression=_group(self._widened(right)))
        whole = left.whole and right.whole
        places = None
        if left.places is not None and right.places is not None:
            places = (
                left.places + right.places
                if node.operator == "*"
                else max(left.places, right.places)
            )
            if self._dialect == "sqlite" and not whole:
                # Take off the floating-point dust, so that 3.33 - 3 - 0.33 is exactly 0.
                sql = exp.Anonymous(this="ROUND", expressions=[sql, exp.Literal.number(places)])
        combined = _combine(sql, Type.NUMBER, left, right)
        return replace(combined, whole=whole, wide=whole, places=places)

    def _widened(self, value: Value, constants_too: bool = False) -> exp.Expr:
        """Give 4-byte integers room to grow: 3,000,000 * 1,000 does not fit in them."""
        fits = value.wide or not value.whole or self._dialect == "sqlite"
        if fits or (isinstance(value.sql, exp.Literal) and not constants_too):
            return value.sql
        return exp.cast(value.sql, exp.DataType.build("bigint"))

    def _date_arithmetic(self, node: Arithmetic, left: Value, right: Value) -> Value:
        if right.type is Type.DATE and node.operator == "-":
            if self._dialect == "sqlite":
                days = [exp.func("JULIANDAY", side.sql, dialect="sqlite") for side in (left, right)]
                difference = exp.cast(
                    exp.func("ROUND", exp.Sub(this=days[0], expression=days[1])),
                    exp.DataType.build("bigint"),
                )
            else:
                difference = exp.cast(
                    exp.Paren(this=exp.Sub(this=_group(left.sql), expression=_group(right.sql))),
                    exp.DataType.build("bigint"),
                )
            days_apart = _combine(difference, Type.NUMBER, left, right)
            return replace(days_apart, whole=True, wide=True, places=0)
        if right.type is Type.NUMBER and right.whole:
            if self._dialect == "sqlite":
                number = right.sql if node.operator == "+" else exp.Neg(this=_group(right.sql))
                text = exp.DPipe(
                    this=_group(number), expression=exp.Literal.string(" days"), safe=False
                )
                moved: exp.Expr = exp.Anonymous(this="DATE", expressions=[left.sql, text])
            else:
                number = exp.cast(right.sql, exp.DataType.build("int"))
                kind = exp.Add if node.operator == "+" else exp.Sub
                moved = kind(this=_group(left.sql), expression=number)
            return replace(_combine(moved, Type.DATE, left, right), usage=left.usage)
        raise LanguageError(
            node.line,
            "from a date you can subtract a date, or add and subtract a whole number of days",
        )

    # --- conditions --------------------------------------------------------------------------

    def _compare(self, node: Compare) -> Value:
        if node.operator in _TEXT_ONLY:
            return self._compare_text(node)
        left = self.value(node.left)
        # The constant may be on either side: '2024-01-01' LE SALE_DATE.
        if len(node.values) == 1 and isinstance(node.left, String | Number):
            other = self.value(node.values[0])
            if not isinstance(node.values[0], String | Number):
                left = self._comparable(node.values[0], other, node.left)
        values = [self._comparable(node.left, left, value) for value in node.values]
        if len(values) > 1:
            test: exp.Expr = exp.In(
                this=_group(left.sql), expressions=[_group(v.sql) for v in values]
            )
            if node.operator == "NE":
                test = exp.Not(this=test)
        else:
            test = _COMPARISONS[node.operator](
                this=_group(left.sql), expression=_group(values[0].sql)
            )
        return _condition(test, left, *values)

    def _comparable(self, left_node: Expression, left: Value, node: Expression) -> Value:
        """Translate a value that is compared with `left`. Constants may stand for dates."""
        if left.type in (Type.DATE, Type.DATETIME) and isinstance(node, String | Number):
            return self._date_constant(left, node)
        value = self.value(node)
        if value.type is left.type:
            return value
        if value.type in (Type.DATE, Type.DATETIME) and isinstance(left_node, String | Number):
            return value  # _compare has already read the constant as a date
        hint = ""
        if isinstance(node, Number) and left.type is Type.TEXT:
            hint = f"; write '{node.text}' in quotes"
        elif isinstance(node, String) and left.type is Type.NUMBER:
            hint = "; numbers are written without quotes"
        raise LanguageError(
            node.line,
            f"cannot compare {_describe(left_node)} ({left.type})"
            f" with {_describe(node)} ({value.type}){hint}",
        )

    def _date_constant(self, left: Value, node: String | Number) -> Value:
        return Value(self.moment(read_moment(left, node)), left.type, left.usage)

    def moment(self, value: date | datetime) -> exp.Expr:
        """A date or date-time constant. SQLite keeps both as text."""
        with_time = isinstance(value, datetime)
        text = value.isoformat(sep=" ") if isinstance(value, datetime) else value.isoformat()
        literal = exp.Literal.string(text)
        if self._dialect == "sqlite":
            return literal
        return exp.cast(literal, exp.DataType.build("timestamp" if with_time else "date"))

    def _compare_text(self, node: Compare) -> Value:
        left = self._typed(node.left, Type.TEXT, node.operator)
        values = [self._typed(value, Type.TEXT, node.operator) for value in node.values]
        tests: list[exp.Expr] = []
        for value in values:
            if node.operator in ("CONTAINS", "OMITS"):
                name = "INSTR" if self._dialect == "sqlite" else "STRPOS"
                found = exp.Anonymous(this=name, expressions=[left.sql, value.sql])
                tests.append(exp.GT(this=found, expression=exp.Literal.number(0)))
            else:
                like: exp.Expr = exp.Like(this=_group(left.sql), expression=_group(value.sql))
                if self._dialect == "postgres":
                    # Only PostgreSQL gives backslashes a special meaning unless told not to.
                    like = exp.Escape(this=like, expression=exp.Literal.string(""))
                tests.append(like)
        test = exp.or_(*tests)
        if node.operator in ("OMITS", "NOT LIKE"):
            test = exp.Not(this=_group(test))
        return _condition(test, left, *values)

    def _is_missing(self, node: IsMissing) -> Value:
        # The question is about the value itself, so nothing may stand in for it here.
        operand = Compiler(self._lookup, self._dialect, last=self._last).value(node.operand)
        test: exp.Expr = exp.Is(this=_group(operand.sql), expression=exp.Null())
        return _condition(exp.Not(this=test) if node.negated else test, operand)

    def _conditional(self, node: Conditional) -> Value:
        condition = self.condition(node.condition)
        then = self.value(node.then)
        if then.type in (Type.DATE, Type.DATETIME):
            otherwise = self._comparable(node.then, then, node.otherwise)
        else:
            otherwise = self.value(node.otherwise)
            if otherwise.type in (Type.DATE, Type.DATETIME):
                then = self._comparable(node.otherwise, otherwise, node.then)
        if then.type is not otherwise.type:
            raise LanguageError(
                node.otherwise.line,
                f"THEN gives {then.type} but ELSE gives {otherwise.type}; they must be the same",
            )
        whole = then.whole and otherwise.whole
        places = None
        if then.places is not None and otherwise.places is not None:
            places = max(then.places, otherwise.places)
        branches = [then.sql, otherwise.sql]
        if self._dialect == "duckdb" and places and not whole:
            # Left to itself, DuckDB drops decimal places when the branches are wide decimals with
            # different numbers of them. This keeps them all, with 22 digits before the point.
            common = exp.DataType.build(f"decimal({min(22 + places, 38)}, {places})")
            branches = [exp.cast(branch, common) for branch in branches]
        sql = exp.Case().when(condition.sql, branches[0]).else_(branches[1])
        result = _combine(sql, then.type, then, otherwise)
        return replace(
            result,
            usage=then.usage,
            whole=whole,
            places=places,
            segments=result.segments | condition.segments,
        )

    # --- results -----------------------------------------------------------------------------

    def store(self, value: Value, usage: Usage | None, line: int, owner: str) -> Value:
        """Fit a calculated value to the format it was declared with. Numbers can do without one.

        Whole numbers lose their fraction, packed decimals are rounded, text is cut to its length,
        and YYM, YYQ and YY keep only the month, quarter or year.
        """
        if usage is None:
            if value.type is not Type.NUMBER:
                example = "A20" if value.type is Type.TEXT else "YYMD"
                raise LanguageError(
                    line, f"{owner} is {value.type}, so it needs a format, such as /{example}"
                )
            usage = DEFAULT_USAGE
        wanted = type_of(usage.kind)
        if value.type is not wanted and not (value.type is Type.DATETIME and wanted is Type.DATE):
            raise LanguageError(
                line, f"{owner} has format {usage} ({usage.kind}), but its value is {value.type}"
            )
        if usage.kind is Kind.DATE:
            sql = value.sql
            if value.type is Type.DATETIME:
                sql = (
                    exp.Anonymous(this="DATE", expressions=[sql])
                    if self._dialect == "sqlite"
                    else exp.cast(sql, exp.DataType.build("date"))
                )
            if period(usage) is None:
                raise LanguageError(
                    line, f"{owner}: format {usage} is not a full date; use YYMD, YYM, YYQ or YY"
                )
            already = value.usage and period(value.usage) == period(usage)
            sql = sql if already else self.first_day(sql, usage)
            return replace(value, sql=sql, type=Type.DATE, usage=usage)
        if usage.kind is Kind.DATETIME:
            return replace(value, usage=usage)
        if usage.kind in NUMERIC:
            return self._store_number(value, usage)
        if usage.length and usage.kind is Kind.ALPHA:
            sql = exp.Substring(
                this=value.sql,
                start=exp.Literal.number(1),
                length=exp.Literal.number(usage.length),
            )
            return replace(value, sql=sql, usage=usage)
        return replace(value, usage=usage)

    def _store_number(self, value: Value, usage: Usage) -> Value:
        if usage.kind is Kind.INTEGER and value.whole:
            return replace(value, usage=usage)
        if usage.kind not in (Kind.INTEGER, Kind.PACKED):
            double = exp.cast(value.sql, exp.DataType.build("double"))
            return replace(value, sql=double, usage=usage, whole=False, wide=False, places=None)

        sqlite = self._dialect == "sqlite"
        sql = value.sql
        if not value.whole and (sqlite or value.places is None):
            sql = exp.Mul(this=_group(sql), expression=exp.Literal.number(str(NUDGE)))
        if usage.kind is Kind.INTEGER:
            # The others round when casting; SQLite already cuts.
            cut = sql if sqlite else exp.func("TRUNC", sql, dialect=self._dialect)
            whole = exp.cast(cut, exp.DataType.build("bigint"))
            return replace(value, sql=whole, usage=usage, whole=True, wide=True, places=0)
        if sqlite:
            places = exp.Literal.number(usage.decimals)
            sql = exp.Anonymous(this="ROUND", expressions=[sql, places])
        else:
            # 18 digits is the most DuckDB handles at full speed.
            digits = 18 if (usage.length or 0) <= 18 else 38
            sql = exp.cast(sql, exp.DataType.build(f"decimal({digits}, {usage.decimals})"))
        return replace(value, sql=sql, usage=usage, whole=False, wide=False, places=usage.decimals)

    def first_day(self, sql: exp.Expr, usage: Usage) -> exp.Expr:
        """The first day of the month, quarter or year, for formats that show no more than that."""
        unit = period(usage)
        if unit in (None, "day"):
            return sql
        if self._dialect != "sqlite":
            start = exp.Anonymous(this="DATE_TRUNC", expressions=[exp.Literal.string(unit), sql])
            return exp.cast(start, exp.DataType.build("date"))

        def call(name: str, *arguments: exp.Expr | str) -> exp.Expr:
            return exp.Anonymous(
                this=name,
                expressions=[exp.Literal.string(a) if isinstance(a, str) else a for a in arguments],
            )

        if unit == "year":
            return call("DATE", sql, "start of year")
        if unit == "month":
            return call("DATE", sql, "start of month")
        month = exp.cast(call("STRFTIME", "%m", sql), exp.DataType.build("int"))
        past = exp.Mod(
            this=exp.Paren(this=exp.Sub(this=month, expression=exp.Literal.number(1))),
            expression=exp.Literal.number(3),
        )
        months_back = exp.DPipe(
            this=exp.Paren(this=exp.Neg(this=exp.Paren(this=past))),
            expression=exp.Literal.string(" months"),
            safe=False,
        )
        return call("DATE", sql, "start of month", months_back)


def read_moment(like: Value, node: String | Number) -> date | datetime:
    """Read a constant that stands for a date or date-time, written the way `like` shows them."""
    text = node.value if isinstance(node, String) else node.text
    if like.type is Type.DATETIME:
        try:
            return datetime.fromisoformat(text.replace("/", "-"))
        except ValueError:
            raise LanguageError(
                node.line, f"'{text}' is not a date-time; write it like '2024-12-31 18:30:00'"
            ) from None
    assert like.usage
    try:
        return parse_date(text, like.usage)
    except ValueError:
        example = format_date(date(2024, 12, 31), like.usage)
        raise LanguageError(
            node.line, f"'{text}' is not a valid date here; write it like '{example}'"
        ) from None


def referenced(node: Expression) -> list[Name | Last]:
    """The names whose values an expression uses, leaving out those it only tests for MISSING."""
    match node:
        case Name() | Last():
            return [node]
        case Number() | String() | Call() | IsMissing():
            return []
        case Arithmetic():
            children: tuple[Expression, ...] = (node.left, node.right)
        case Negative() | Not():
            children = (node.operand,)
        case Compare():
            children = (node.left, *node.values)
        case Between():
            children = (node.operand, node.low, node.high)
        case Logical():
            children = node.terms
        case Conditional():
            children = (node.condition, node.then, node.otherwise)
    return [name for child in children for name in referenced(child)]


def _group(sql: exp.Expr) -> exp.Expr:
    """Add parentheses where the order of operators could otherwise change."""
    if isinstance(sql, exp.Connector):  # AND and OR, which sqlglot also counts as functions
        return exp.Paren(this=sql)
    if isinstance(sql, exp.Paren | exp.Func | exp.Column):
        return sql
    if isinstance(sql, exp.Binary | exp.Unary | exp.Predicate):
        return exp.Paren(this=sql)
    return sql


def _combine(sql: exp.Expr, type_: Type, *parts: Value) -> Value:
    return Value(
        sql,
        type_,
        nullable=any(part.nullable for part in parts),
        segments=cast(frozenset[str], frozenset()).union(*(part.segments for part in parts)),
    )


def _condition(sql: exp.Expr, *parts: Value) -> Value:
    return _combine(sql, Type.CONDITION, *parts)


def _describe(node: Expression) -> str:
    match node:
        case Name():
            return node.text
        case Last():
            return f"LAST {node.name.text}"
        case Number():
            return node.text
        case String():
            return f"'{node.value}'"
    return "the calculation"
