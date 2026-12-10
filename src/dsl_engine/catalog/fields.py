"""Finds the fields of a master file by name, and translates them to SQL."""

import difflib
from collections.abc import Collection
from dataclasses import dataclass, replace
from itertools import islice

from sqlglot import exp

from ..expressions import Compiler, Lookup, Type, Value, referenced, type_of
from ..formats import FormatError, Kind, Usage, parse_usage
from ..language import LanguageError, parse_expression
from ..language.parser import TOO_DEEP
from ..language.syntax import Definition, Expression, Name
from .model import Define, Field, Master, Segment

_DEFAULT_USAGE = parse_usage("D12.2")
_LARGEST = 20_000
"""SQL terms in one calculation. Each use of a virtual field repeats its whole calculation."""


class AlreadyReported(LanguageError):
    """A field cannot be used because its own definition is wrong, which has been reported."""


@dataclass(frozen=True)
class Named:
    """A field, real or virtual, ready to be used in a query."""

    name: str
    usage: Usage
    title: str | None
    value: Value


class Fields:
    """The fields of one master file for one database dialect, plus those of DEFINE FILE.

    A field from DEFINE FILE hides a field of the master with the same name. Qualified with its
    segment, as in SALES.AMOUNT, the field of the master can still be reached.
    """

    def __init__(self, master: Master, dialect: str) -> None:
        self.master = master
        self.dialect = dialect
        self._values: dict[tuple[str, str], Value] = {}
        self._defined: dict[str, Named | None] = {}  # None: its definition is wrong

    def get(self, name: str, line: int) -> Named:
        """Look up a field from DEFINE FILE or the master."""
        if name in self._defined:
            defined = self._defined[name]
            if defined is None:
                raise AlreadyReported(line, f"the definition of {name} has an error")
            return defined
        segment, item = self.find(name, line)
        return Named(item.name, item.usage, item.title, self.value(segment, item))

    def define(self, definition: Definition, later: Collection[str] = ()) -> None:
        """Add a field from DEFINE FILE. It can use everything that exists up to now, including a
        field with its own name, which it then replaces. `later` are names still to be defined."""

        def lookup(name: Name) -> Value:
            try:
                return self.get(name.text, name.line).value
            except AlreadyReported:
                raise
            except LanguageError:
                if name.text not in later:
                    raise
                raise LanguageError(
                    name.line, f"{name.text} is used here, but defined only further down"
                ) from None

        name = definition.name
        try:
            usage = parse_usage(definition.format) if definition.format else None
            value = self._calculate(
                definition.expression, usage, definition.missing, lookup, f"DEFINE {name}"
            )
        except FormatError as error:
            self._defined[name] = None
            raise LanguageError(definition.line, f"DEFINE {name}: {error}") from None
        except LanguageError:
            self._defined[name] = None
            raise
        self._defined[name] = Named(name, usage or _DEFAULT_USAGE, None, value)

    def find(self, name: str, line: int) -> tuple[Segment, Field | Define]:
        """Look up FIELD or SEGMENT.FIELD."""
        *qualifier, last = name.upper().split(".")
        found = [
            (segment, item)
            for segment in self.master.segments
            if not qualifier or qualifier == [segment.name]
            for item in segment.items
            if item.name == last
        ]
        if not found:
            names = [item.name for s in self.master.segments for item in s.items]
            names += self._defined
            close = difflib.get_close_matches(last, names, n=1, cutoff=0.75)
            hint = f"; did you mean {close[0]}?" if close else ""
            raise LanguageError(line, f"{name} is not a field in {self.master.name}{hint}")
        if len(found) > 1:
            options = " or ".join(f"{segment.name}.{last}" for segment, _ in found)
            raise LanguageError(line, f"{name} is in more than one segment; write {options}")
        return found[0]

    def lookup(self, name: Name) -> Value:
        return self.get(name.text, name.line).value

    def value(self, segment: Segment, item: Field | Define) -> Value:
        key = (segment.name, item.name)
        if key not in self._values:
            self._values[key] = (
                self._real(segment, item)
                if isinstance(item, Field)
                else self._virtual(segment, item)
            )
        return self._values[key]

    def _real(self, segment: Segment, field: Field) -> Value:
        column: exp.Expr = exp.column(field.alias, quoted=True)
        if field.usage.kind is Kind.DATE:
            if field.actual.kind is Kind.DATETIME:
                # Through store(), so that equal days are equal values.
                whole_day = Value(column, type_of(field.actual.kind))
                column = self._compiler().store(whole_day, field.usage, field.line, field.name).sql
            else:
                column = self._compiler().first_day(column, field.usage)
        return Value(
            column,
            type_of(field.usage.kind),
            usage=field.usage,
            whole=field.actual.kind is Kind.INTEGER,
            wide=field.actual.kind is Kind.INTEGER and field.actual.length == 8,
            places=_places(field),
            nullable=field.missing,
            segments=frozenset({segment.name}),
        )

    def _virtual(self, segment: Segment, define: Define) -> Value:
        def lookup(name: Name) -> Value:
            owner, item = self.find(name.text, name.line)
            if isinstance(item, Define) and item.line >= define.line:
                raise LanguageError(
                    name.line,
                    f"DEFINE {define.name} uses {name.text}, which must be defined before it",
                )
            return self.value(owner, item)

        try:
            tree = parse_expression(define.expression)
            result = self._calculate(
                tree, define.usage, define.missing, lookup, f"DEFINE {define.name}"
            )
        except LanguageError as error:
            # The expression starts on the line of the DEFINE, so its first line is that one.
            raise LanguageError(define.line + error.line - 1, str(error)) from None
        if not result.segments:
            result = replace(result, segments=frozenset({segment.name}))
        return result

    def _calculate(
        self, tree: Expression, usage: Usage | None, missing: bool, lookup: Lookup, owner: str
    ) -> Value:
        """The value of a virtual field, fitted to its format. Only numbers can do without one."""
        try:
            compiler = Compiler(lookup, self.dialect, missing_is_zero=True)
            value = compiler.value(tree)
            if usage is None and value.type is not Type.NUMBER:
                example = "A20" if value.type is Type.TEXT else "YYMD"
                raise LanguageError(
                    tree.line, f"{owner} is {value.type}, so it needs a format, such as /{example}"
                )
            result = compiler.store(value, usage or _DEFAULT_USAGE, tree.line, owner)
            if missing:
                # Missing only when every field it uses is missing; otherwise they count as 0.
                used = [lookup(name) for name in referenced(tree)]
                if used and all(value.nullable for value in used):
                    tests = [exp.Is(this=value.sql, expression=exp.Null()) for value in used]
                    sql = exp.Case().when(exp.and_(*tests), exp.Null()).else_(result.sql)
                    result = replace(result, sql=sql, nullable=True)
            if next(islice(result.sql.walk(), _LARGEST, None), None):
                raise LanguageError(
                    tree.line,
                    f"{owner} is too large: each virtual field it uses brings its whole"
                    " calculation along, and together they grow too much",
                )
        except RecursionError:
            raise LanguageError(tree.line, f"{owner}: {TOO_DEEP}") from None
        return result

    def _compiler(self) -> Compiler:
        return Compiler(self.lookup, self.dialect)


def _places(field: Field) -> int | None:
    """Decimal places of an exact number; None for floating point and everything else."""
    if field.actual.kind is Kind.INTEGER:
        return 0
    return field.usage.decimals if field.actual.kind is Kind.PACKED else None
