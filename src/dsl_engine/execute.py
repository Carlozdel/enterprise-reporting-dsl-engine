"""Runs a plan against its data source."""

from collections.abc import Callable, Iterator
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Context, Decimal
from typing import Any

import pyarrow as pa

from .catalog.model import Field
from .formats import Actual, Kind, Usage
from .json_values import convert
from .planner import Plan
from .sources import Row, SourceError, fetch_all_records, query_arrow, run_query

_ROOMY = Context(prec=60, rounding=ROUND_HALF_UP)


def run_plan(plan: Plan) -> Iterator[Row]:
    """The lines of the report, one value for each column of the plan.

    Packed decimals arrive as Decimal, dates as date, whatever the source uses for them.
    """
    if plan.connection.type == "rest":
        rows = query_arrow(_load_records(plan), plan.table, plan.sql)
    else:
        rows = run_query(plan.connection, plan.sql)
    all_columns = [(i, _converter(column.usage)) for i, column in enumerate(plan.columns)]
    converters = [(i, convert_value) for i, convert_value in all_columns if convert_value]
    for row in rows:
        line = list(row)
        for i, convert_value in converters:
            if line[i] is not None:
                line[i] = convert_value(line[i])
        yield tuple(line)


def rounder(places: int) -> Callable[[Any], Decimal]:
    """A function that rounds any number to a Decimal, halves away from zero."""
    step = Decimal(1).scaleb(-places)
    quantize = _ROOMY.quantize

    def round_off(value: Any) -> Decimal:
        return quantize(value if isinstance(value, Decimal) else Decimal(str(value)), step)

    return round_off


def _converter(usage: Usage) -> Callable[[Any], Any] | None:
    if usage.kind is Kind.PACKED:
        return rounder(usage.decimals)
    if usage.kind is Kind.DATE:
        return _to_date
    if usage.kind is Kind.DATETIME:
        return lambda value: datetime.fromisoformat(value) if isinstance(value, str) else value
    return None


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
