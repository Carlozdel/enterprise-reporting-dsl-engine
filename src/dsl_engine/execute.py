"""Runs a plan against its data source."""

from collections.abc import Callable, Iterator, Sequence
from datetime import date, datetime
from typing import Any

import pyarrow as pa

from .catalog.model import Field
from .formats import Actual, Kind, Usage
from .json_values import convert
from .planner import Column, Plan
from .rounding import rounder
from .sources import Row, SourceError, fetch_all_records, query_arrow, run_query

Converter = Callable[[Any], Any]


def run_plan(plan: Plan) -> Iterator[Row]:
    """The lines of the report, one value for each column of the plan.

    Packed decimals arrive as Decimal, dates as date, whatever the source uses for them.
    """
    if plan.connection.type == "rest":
        rows = query_arrow(_load_records(plan), plan.table, plan.sql)
    else:
        rows = run_query(plan.connection, plan.sql)
    yield from _calculated(plan, rows) if plan.calculations else _converted(plan, rows)


def _converted(plan: Plan, rows: Iterator[Row]) -> Iterator[Row]:
    converters = _converters(plan.columns)
    for row in rows:
        line = list(row)
        _convert(line, converters)
        yield tuple(line)


def _calculated(plan: Plan, rows: Iterator[Row]) -> Iterator[Row]:
    """Fit the columns of the query and those of COMPUTE together."""
    calculations = plan.calculations
    computed = {calculation.position for calculation in calculations}
    places = [i for i in range(len(plan.columns)) if i not in computed]
    # An average is rounded to its format only after it has been used.
    averages = [i for i in places if plan.columns[i].average]
    first = [(i, f) for i, f in _converters(plan.columns) if i in places and i not in averages]
    first += [(i, float) for i in averages]
    last = [(i, f) for i, f in _converters(plan.columns) if i in averages]

    above: list[Any] | None = None
    for row in rows:
        line: list[Any] = [None] * len(plan.columns)
        for place, value in zip(places, row, strict=True):
            line[place] = value
        _convert(line, first)
        for calculation in calculations:
            line[calculation.position] = calculation.run(line, above)
        above = line
        finished = line.copy()
        _convert(finished, last)
        yield tuple(finished)


def _converters(columns: Sequence[Column]) -> list[tuple[int, Converter]]:
    return [(i, f) for i, column in enumerate(columns) if (f := _converter(column.usage))]


def _convert(line: list[Any], converters: list[tuple[int, Converter]]) -> None:
    for i, convert_value in converters:
        if line[i] is not None:
            line[i] = convert_value(line[i])


def _converter(usage: Usage) -> Converter | None:
    if usage.kind is Kind.INTEGER:
        return _to_integer
    if usage.kind in (Kind.FLOAT, Kind.DOUBLE):
        return float
    if usage.kind is Kind.PACKED:
        return rounder(usage.decimals)
    if usage.kind is Kind.DATE:
        return _to_date
    if usage.kind is Kind.DATETIME:
        return lambda value: datetime.fromisoformat(value) if isinstance(value, str) else value
    return None


def _to_integer(value: Any) -> Any:
    """PostgreSQL adds up integers as decimals."""
    if isinstance(value, int):
        return value
    return int(value) if value == value // 1 else value


def _to_date(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.date()
    return date.fromisoformat(value) if isinstance(value, str) else value


def _load_records(plan: Plan) -> pa.Table:
    """Read a whole API resource into memory, with the types that the master file gives."""
    columns: list[list[Any]] = [[] for _ in plan.fields]
    for number, record in enumerate(fetch_all_records(plan.connection, plan.table), 1):
        for field, column in zip(plan.fields, columns, strict=True):
            value = record.get(field.alias)
            try:
                column.append(convert(value, field.actual))
            except ValueError:
                raise SourceError(
                    f"{plan.connection.name}: in record {number}, {field.alias} is {value!r},"
                    f" which does not match ACTUAL={field.actual} of {field.name}"
                ) from None
    return pa.table(
        {
            field.alias: _arrow_column(field, column)
            for field, column in zip(plan.fields, columns, strict=True)
        }
    )


def _arrow_column(field: Field, values: list[Any]) -> pa.Array:
    if field.actual.kind is Kind.PACKED:
        round_off = rounder(field.usage.decimals)
        values = [value if value is None else round_off(value) for value in values]
    return pa.array(values, _arrow_type(field.actual, field.usage))


def _arrow_type(actual: Actual, usage: Usage) -> pa.DataType:
    match actual.kind:
        case Kind.INTEGER:
            return pa.int64()
        case Kind.FLOAT | Kind.DOUBLE:
            return pa.float64()
        case Kind.PACKED:
            return pa.decimal128(38, usage.decimals)
        case Kind.DATE:
            return pa.date32()
        case Kind.DATETIME:
            return pa.timestamp("us")
    return pa.string()
