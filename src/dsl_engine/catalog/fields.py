"""Finds the fields of a master file by name, and translates them to SQL."""

import difflib
from dataclasses import replace

from sqlglot import exp

from ..expressions import Compiler, Value, referenced, type_of
from ..formats import Kind
from ..language import LanguageError, parse_expression
from ..language.syntax import Name
from .model import Define, Field, Master, Segment


class Fields:
    """The real and virtual fields of one master file, for one database dialect."""

    def __init__(self, master: Master, dialect: str) -> None:
        self.master = master
        self.dialect = dialect
        self._values: dict[tuple[str, str], Value] = {}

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
            close = difflib.get_close_matches(last, names, n=1, cutoff=0.75)
            hint = f"; did you mean {close[0]}?" if close else ""
            raise LanguageError(line, f"{name} is not a field in {self.master.name}{hint}")
        if len(found) > 1:
            options = " or ".join(f"{segment.name}.{last}" for segment, _ in found)
            raise LanguageError(line, f"{name} is in more than one segment; write {options}")
        return found[0]

    def lookup(self, name: Name) -> Value:
        return self.value(*self.find(name.text, name.line))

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
            compiler = Compiler(lookup, self.dialect, missing_is_zero=True)
            owner = f"DEFINE {define.name}"
            result = compiler.store(compiler.value(tree), define.usage, tree.line, owner)
            if define.missing:
                # Missing only when every field it uses is missing; otherwise they count as 0.
                used = [lookup(name) for name in referenced(tree)]
                if used and all(value.nullable for value in used):
                    tests = [exp.Is(this=value.sql, expression=exp.Null()) for value in used]
                    sql = exp.Case().when(exp.and_(*tests), exp.Null()).else_(result.sql)
                    result = replace(result, sql=sql, nullable=True)
        except LanguageError as error:
            # The expression starts on the line of the DEFINE, so its first line is that one.
            raise LanguageError(define.line + error.line - 1, str(error)) from None
        if not result.segments:
            result = replace(result, segments=frozenset({segment.name}))
        return result

    def _compiler(self) -> Compiler:
        return Compiler(self.lookup, self.dialect)


def _places(field: Field) -> int | None:
    """Decimal places of an exact number; None for floating point and everything else."""
    if field.actual.kind is Kind.INTEGER:
        return 0
    return field.usage.decimals if field.actual.kind is Kind.PACKED else None
