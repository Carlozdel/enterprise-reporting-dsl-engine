"""Checks the catalog against the real data sources: tables, columns, types and nulls."""

from collections.abc import Iterator
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from sqlglot import exp
from sqlglot.errors import SqlglotError

from ..sources import Column, ConnectionFailed, SourceError, describe_table, fetch_records
from .catalog import Catalog, Entry
from .connections import Connection
from .formats import NUMERIC, Actual, Kind
from .model import AccessSegment, Field, Segment
from .problems import Problem, Severity

_T = exp.DType
_INTEGER_BYTES = {_T.TINYINT: 1, _T.SMALLINT: 2, _T.INT: 4, _T.BIGINT: 8}
_FLOAT_BYTES = {_T.FLOAT: 4, _T.DOUBLE: 8}
_TEXT_TYPES = {_T.CHAR, _T.NCHAR, _T.VARCHAR, _T.NVARCHAR, _T.TEXT}
_DATETIME_TYPES = {_T.TIMESTAMP, _T.TIMESTAMPNTZ, _T.TIMESTAMPTZ, _T.DATETIME}


def check_sources(catalog: Catalog) -> list[Problem]:
    """Compare every error-free entry with its source. Unreachable sources are reported once."""
    problems: list[Problem] = []
    unreachable: set[str] = set()
    for entry in catalog.entries.values():
        if entry.ok:
            problems += _check_entry(entry, catalog, unreachable)
    return problems


def _check_entry(entry: Entry, catalog: Catalog, unreachable: set[str]) -> Iterator[Problem]:
    assert entry.master and entry.access
    for segment in entry.master.segments:
        location = entry.access.segment(segment.name)
        assert location
        if location.connection in unreachable:
            continue
        connection = catalog.connections[location.connection]
        try:
            found = list(_check_segment(connection, location, segment))
        except ConnectionFailed as error:
            unreachable.add(connection.name)
            yield Problem(catalog.path / "connections.toml", None, str(error).strip())
        except SourceError as error:
            yield Problem(entry.access.path, location.line, str(error))
        else:
            for field, message, severity in found:
                yield Problem(
                    entry.master.path, field.line, f"field {field.name}: {message}", severity
                )


def _check_segment(
    connection: Connection, location: AccessSegment, segment: Segment
) -> Iterator[tuple[Field, str, Severity]]:
    if connection.type == "rest":
        yield from _check_records(segment, fetch_records(connection, location.table))
        return

    columns = describe_table(connection, location.table)
    # PostgreSQL treats Name and name as different columns. DuckDB and SQLite do not.
    exact = connection.type == "postgres"
    by_name = {c.name if exact else c.name.lower(): c for c in columns}
    for field in segment.fields:
        column = by_name.get(field.alias if exact else field.alias.lower())
        if column is None:
            names = ", ".join(c.name for c in columns)
            message = f"{location.table} has no column {field.alias} (it has: {names})"
            yield field, message, Severity.ERROR
            continue
        if mismatch := _type_mismatch(field.actual, column, connection.type):
            yield field, mismatch, Severity.ERROR
        elif rounding := _rounding(field, column, connection.type):
            yield field, rounding, Severity.WARNING
        if column.nullable and not field.missing:
            message = f"column {column.name} can be null, but the field does not have MISSING=ON"
            yield field, message, Severity.WARNING


def _data_type(column: Column, dialect: str) -> tuple[exp.DType | None, list[int]]:
    try:
        parsed = exp.DataType.build(column.type, dialect=dialect)
    except (SqlglotError, ValueError):
        return None, []
    sizes = [int(p.name) for p in parsed.expressions if p.name.isdecimal()]
    kind = parsed.this
    return (kind if isinstance(kind, _T) else None), sizes


def _type_mismatch(actual: Actual, column: Column, dialect: str) -> str | None:
    """Why a column cannot be read as ACTUAL, or None if it can."""
    kind, sizes = _data_type(column, dialect)
    wrong_type = f"column {column.name} is {column.type}, which does not match ACTUAL={actual}"
    too_small = f"column {column.name} is {column.type}, which does not fit in ACTUAL={actual}"

    match actual.kind:
        case Kind.INTEGER:
            if kind not in _INTEGER_BYTES:
                return wrong_type
            # SQLite has a single integer type, so its declared size means nothing.
            if dialect != "sqlite" and _INTEGER_BYTES[kind] > (actual.length or 0):
                return too_small
        case Kind.FLOAT | Kind.DOUBLE:
            if kind not in _FLOAT_BYTES:
                return wrong_type
            if dialect != "sqlite" and _FLOAT_BYTES[kind] > (actual.length or 0):
                return too_small
        case Kind.PACKED:
            if kind is not _T.DECIMAL and kind not in _INTEGER_BYTES:
                return wrong_type
            if kind is _T.DECIMAL and sizes and sizes[0] > (actual.digits or 0):
                return f"{too_small} ({actual.digits} digits)"
        case Kind.ALPHA:
            if kind not in _TEXT_TYPES:
                return wrong_type
            if sizes and sizes[0] > (actual.length or 0):
                return too_small
        case Kind.TEXT:
            if kind not in _TEXT_TYPES:
                return wrong_type
        case Kind.DATE:
            if kind is not _T.DATE:
                return wrong_type
        case Kind.DATETIME:
            if kind not in _DATETIME_TYPES:
                return wrong_type
    return None


def _rounding(field: Field, column: Column, dialect: str) -> str | None:
    kind, sizes = _data_type(column, dialect)
    if kind is _T.DECIMAL and len(sizes) == 2 and sizes[1] > field.usage.decimals:
        return (
            f"column {column.name} has {sizes[1]} decimal places,"
            f" but USAGE={field.usage} shows {field.usage.decimals}"
        )
    return None


def _check_records(
    segment: Segment, records: list[dict[str, Any]]
) -> Iterator[tuple[Field, str, Severity]]:
    """JSON has no declared types, so compare the first page of values instead."""
    if not records:
        return
    for field in segment.fields:
        if not any(field.alias in record for record in records):
            names = ", ".join(records[0])
            message = f"the API's records have no '{field.alias}' (they have: {names})"
            yield field, message, Severity.ERROR
            continue
        values = [record.get(field.alias) for record in records]
        bad = next((v for v in values if v is not None and not _fits(v, field.actual)), None)
        if bad is not None:
            message = f"the API returned {bad!r}, which does not match ACTUAL={field.actual}"
            yield field, message, Severity.ERROR
        if None in values and not field.missing:
            message = "the API returned a null, but the field does not have MISSING=ON"
            yield field, message, Severity.WARNING


def _fits(value: Any, actual: Actual) -> bool:
    if actual.kind in NUMERIC:
        if isinstance(value, bool) or not isinstance(value, int | float | str):
            return False
        try:
            number = Decimal(str(value))
        except InvalidOperation:
            return False
        if not number.is_finite():
            return False
        if actual.kind is Kind.INTEGER:
            limit = 2 ** (8 * (actual.length or 0) - 1)
            return number == number.to_integral_value() and -limit <= number < limit
        return True
    if not isinstance(value, str):
        return False
    if actual.kind is Kind.ALPHA:
        return len(value) <= (actual.length or 0)
    try:
        if actual.kind is Kind.DATE:
            date.fromisoformat(value)
        elif actual.kind is Kind.DATETIME:
            datetime.fromisoformat(value)
    except ValueError:
        return False
    return True
