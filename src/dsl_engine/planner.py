"""Works out what a report request means, and writes the SQL that answers it.

All filtering, calculating, grouping and sorting is left to the database, in a single query. Only
the finished lines of the report travel back.
"""

from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import TypeVar

from sqlglot import exp
from sqlglot.errors import SqlglotError

from .catalog import Catalog
from .catalog.connections import SQL_DIALECTS, Connection
from .catalog.fields import AlreadyReported, Fields, Named
from .catalog.model import Access, Field, Master, Segment
from .dates import period
from .expressions import Compiler, Type, type_of
from .formats import FormatError, Kind, Usage, parse_usage
from .language import LanguageError
from .language.parser import TOO_DEEP
from .language.syntax import (
    By,
    Compare,
    DefineFile,
    Expression,
    Item,
    Name,
    Number,
    Request,
    Statement,
)

_Part = TypeVar("_Part")

_AGGREGATES: dict[str, type[exp.Func]] = {
    "SUM": exp.Sum,
    "AVE": exp.Avg,
    "MIN": exp.Min,
    "MAX": exp.Max,
    "CNT": exp.Count,
}
_PREFIXES_NOT_YET = frozenset("ASQ CT DST FST LST MDN MDE PCT RNK RPCT ST TOT".split())
_COUNT_USAGE = parse_usage("I9C")


class ReportErrors(Exception):
    """Everything that is wrong with a request."""

    def __init__(self, errors: list[LanguageError]) -> None:
        super().__init__("\n".join(str(error) for error in errors))
        self.errors = errors


@dataclass(frozen=True)
class Column:
    """One column of the finished report."""

    title: tuple[str, ...]
    """One entry for each line of the heading."""
    usage: Usage
    sort: bool = False
    """It comes from BY, so a value that repeats is printed once."""
    hidden: bool = False


@dataclass(frozen=True)
class Plan:
    file: str
    connection: Connection
    table: str
    """TABLENAME: for an API, the resource to read."""
    dialect: str
    sql: str
    columns: tuple[Column, ...]
    fields: tuple[Field, ...]
    """The real fields of the segment, for sources whose rows must be loaded first."""


def plan_report(statements: list[Statement], catalog: Catalog) -> list[Plan]:
    """One plan for each TABLE request. Raises ReportErrors with every mistake found."""
    plans: list[Plan] = []
    errors: list[LanguageError] = []
    defined: dict[str, Fields] = {}  # what DEFINE FILE has added so far, for each file
    for statement in statements:
        try:
            if isinstance(statement, DefineFile):
                _define(statement, catalog, defined)
            else:
                plans.append(_plan_request(statement, catalog, defined.get(statement.file)))
        except ReportErrors as found:
            errors += found.errors
    if errors:
        raise ReportErrors(errors)
    return plans


def _define(statement: DefineFile, catalog: Catalog, defined: dict[str, Fields]) -> None:
    if statement.file == "*":
        defined.clear()
        return
    fields = defined.get(statement.file) if statement.add else None
    if fields is None:
        _, _, fields = _open(statement.file, statement.line, catalog)
    defined[statement.file] = fields

    errors: list[LanguageError] = []
    for number, definition in enumerate(statement.definitions, 1):
        later = {following.name for following in statement.definitions[number:]}
        try:
            fields.define(definition, later)
        except AlreadyReported:
            pass
        except LanguageError as error:
            errors.append(error)
    if errors:
        raise ReportErrors(errors)


def _open(file: str, line: int, catalog: Catalog) -> tuple[Master, Access, Fields]:
    """Find a file in the catalog, with the fields that its master file gives it."""
    entry = catalog.entries.get(file)
    if entry is None:
        known = ", ".join(catalog.entries) or "none"
        message = f"there is no file {file} in the catalog (available: {known})"
        raise ReportErrors([LanguageError(line, message)])
    if not entry.ok or not entry.master or not entry.access:
        message = f"the catalog files of {file} have errors; run: dsl check"
        raise ReportErrors([LanguageError(line, message)])
    # All connections of a file have the same type, because the file has a single SUFFIX.
    connection = catalog.connections[entry.access.segments[0].connection]
    return entry.master, entry.access, Fields(entry.master, SQL_DIALECTS[connection.type])


def _plan_request(request: Request, catalog: Catalog, defined: Fields | None) -> Plan:
    _, access, fields = _open(request.file, request.line, catalog)
    try:
        return _write_query(request, catalog, access, defined or fields)
    except RecursionError:
        raise ReportErrors([LanguageError(request.line, TOO_DEEP)]) from None


def _write_query(request: Request, catalog: Catalog, access: Access, fields: Fields) -> Plan:
    dialect = fields.dialect
    query = _Query(request, fields)
    segment = query.analyze()

    location = access.segment(segment.name)
    assert location
    connection = catalog.connections[location.connection]
    try:
        table = exp.to_table(
            f'"{location.table}"' if connection.type == "rest" else location.table, dialect=dialect
        )
    except SqlglotError:
        message = f"TABLENAME {location.table} in {access.path.name} is not a valid table name"
        raise ReportErrors([LanguageError(request.line, message)]) from None
    keys = [query.column(segment, name) for name in location.key_fields(segment)]
    sql = query.build(table, keys).sql(dialect, identify=True, pretty=True)
    return Plan(
        request.file,
        connection,
        location.table,
        dialect,
        sql,
        tuple(column for column, _ in query.output),
        segment.fields,
    )


class _Query:
    """The request while it is being worked out."""

    def __init__(self, request: Request, fields: Fields) -> None:
        self._request = request
        self._fields = fields
        self._compiler = Compiler(fields.lookup, fields.dialect)
        self._errors: list[LanguageError] = []
        self._unusable = False
        self._segments: set[str] = set()
        self._filters: list[exp.Expr] = []
        self._record_limit: int | None = None
        self._summing = False
        self.output: list[tuple[Column, exp.Expr]] = []

    # --- analysis ----------------------------------------------------------------------------

    def analyze(self) -> Segment:
        request = self._request
        master = self._fields.master
        if not request.verbs:
            self._error(request.line, "the request has no PRINT or SUM")
        for verb in request.verbs[1:]:
            self._error(verb.line, "only one PRINT or SUM in a request is supported for now")

        for by in request.sorts:
            self._attempt(self._sort, by)
        for verb in request.verbs[:1]:
            self._summing = verb.name == "SUM"
            for item in verb.items:
                self._attempt(self._summed if self._summing else self._printed, item)
        for where in request.filters:
            self._attempt(self._filter, where.condition)

        if not self._errors and len(self._segments) > 1:
            names = ", ".join(s.name for s in master.segments if s.name in self._segments)
            self._error(
                request.line,
                f"the request uses several segments ({names}); that is not supported yet",
            )
        if self._errors or self._unusable:
            raise ReportErrors(sorted(self._errors, key=lambda error: error.line))
        used = (s for s in master.segments if s.name in self._segments)
        return next(used, master.segments[0])  # it may use nothing but constants

    def _error(self, line: int, message: str) -> None:
        self._errors.append(LanguageError(line, message))

    def _attempt(self, step: Callable[[_Part], None], part: _Part) -> None:
        try:
            step(part)
        except AlreadyReported:
            self._unusable = True
        except LanguageError as error:
            self._errors.append(error)

    def _sort(self, by: By) -> None:
        field = self._field(by.name, by.line)
        column = Column(_title(by.title, field), field.usage, sort=True, hidden=by.hidden)
        self.output.append((column, field.value.sql))

    def _printed(self, item: Item) -> None:
        if item.name == "*":
            self._all_fields(item)
            return
        prefix, name = self._split_prefix(item)
        if prefix:
            raise LanguageError(
                item.line, f"{prefix}. needs SUM; PRINT shows each row as it is ({item.name})"
            )
        field = self._field(name, item.line)
        usage = self._display_format(item, field.usage)
        column = Column(_title(item.title, field), usage, hidden=item.hidden)
        self.output.append((column, field.value.sql))

    def _all_fields(self, item: Item) -> None:
        if item.format or item.title is not None:
            raise LanguageError(item.line, "* cannot have a format or a title of its own")
        segments = self._fields.master.segments
        for segment in segments:
            for field in segment.fields:
                value = self._fields.value(segment, field)
                self._segments |= value.segments
                column = Column(_title(None, field), field.usage, hidden=item.hidden)
                self.output.append((column, value.sql))

    def _summed(self, item: Item) -> None:
        if item.name == "*":
            raise LanguageError(item.line, "SUM needs field names; * works only with PRINT")
        prefix, name = self._split_prefix(item)
        field = self._field(name, item.line)
        operation = prefix or "SUM"
        if operation in ("SUM", "AVE") and field.value.type is not Type.NUMBER:
            raise LanguageError(
                item.line,
                f"cannot add up {name}, which is {field.value.type};"
                f" use it in BY, or with MIN., MAX., CNT. or CNT.DST.",
            )

        usage = field.usage
        argument: exp.Expr = field.value.sql
        heading: tuple[str, ...] = (operation,) if prefix and prefix != "SUM" else ()
        if operation.startswith("CNT"):
            usage = _COUNT_USAGE
            if operation == "CNT.DST":
                argument = exp.Distinct(expressions=[argument])
                heading = ("CNT", "DISTINCT")
        elif operation == "AVE" and usage.kind is Kind.INTEGER:
            usage = parse_usage("D12.2")  # an average of whole numbers is rarely whole

        column = Column(
            _title(item.title, field, heading),
            self._display_format(item, usage),
            hidden=item.hidden,
        )
        self.output.append((column, _AGGREGATES[operation.split(".")[0]](this=argument)))

    def _filter(self, condition: Expression) -> None:
        match condition:
            case Compare(left=Name(text="RECORDLIMIT"), values=values, operator=operator):
                number = values[0]
                if operator != "EQ" or len(values) > 1 or not isinstance(number, Number):
                    raise LanguageError(condition.line, "write it as: WHERE RECORDLIMIT EQ 100")
                if not number.text.isdecimal() or int(number.text) == 0:
                    raise LanguageError(
                        condition.line, "RECORDLIMIT must be a whole number above 0"
                    )
                limit = int(number.text)
                self._record_limit = min(limit, self._record_limit or limit)
            case _:
                value = self._compiler.condition(condition)
                self._segments |= value.segments
                self._filters.append(value.sql)

    def _field(self, name: str, line: int) -> Named:
        field = self._fields.get(name, line)
        self._segments |= field.value.segments
        return field

    def _split_prefix(self, item: Item) -> tuple[str, str]:
        """AVE.AMOUNT is an average. SALES.AMOUNT is a field of segment SALES."""
        first, _, rest = item.name.partition(".")
        if not rest or self._fields.master.segment(first):
            return "", item.name
        if first == "CNT" and rest.startswith("DST."):
            return "CNT.DST", rest.removeprefix("DST.")
        if first in _AGGREGATES:
            return first, rest
        if first in _PREFIXES_NOT_YET:
            raise LanguageError(item.line, f"the prefix {first}. is not supported yet")
        return "", item.name

    def _display_format(self, item: Item, usage: Usage) -> Usage:
        """The format written after the field (AMOUNT/D12.2), or the field's own."""
        if item.format is None:
            return usage
        try:
            wanted = parse_usage(item.format)
        except FormatError as error:
            raise LanguageError(item.line, f"{item.name}: {error}") from None
        if type_of(wanted.kind) is not type_of(usage.kind):
            raise LanguageError(
                item.line, f"{item.name} is {type_of(usage.kind)}; format {wanted} cannot show it"
            )
        if wanted.kind is Kind.DATE and period(usage) not in ("day", period(wanted)):
            raise LanguageError(
                item.line, f"{item.name} has format {usage}; it has no more detail for {wanted}"
            )
        return wanted

    # --- SQL ---------------------------------------------------------------------------------

    def column(self, segment: Segment, name: str) -> exp.Expr:
        field = segment.field(name)
        assert field  # the catalog checks KEYS
        return self._fields.value(segment, field).sql

    def build(self, table: exp.Table, keys: list[exp.Expr]) -> exp.Select:
        sorts = self._request.sorts
        names = list(_unique_names(self._request, self.output))
        # DuckDB reads a table in the order it was filled. PostgreSQL starts wherever it likes, and
        # SQLite may read backwards.
        natural_order = [] if self._fields.dialect == "duckdb" else keys
        query = exp.select(
            *(
                exp.alias_(sql, name, quoted=True)
                for (_, sql), name in zip(self.output, names, strict=True)
            )
        )
        if self._record_limit is None:
            query = query.from_(table).where(*self._filters)
        else:
            # The limit is on the rows read, before they are grouped or sorted.
            rows = exp.select("*").from_(table).where(*self._filters).limit(self._record_limit)
            query = query.from_(_order_by(rows, natural_order).subquery("records"))
        if self._summing:
            if sorts:
                query = query.group_by(*(_position(n) for n in range(1, len(sorts) + 1)))
            else:
                # Without groups SQL gives a line of nulls even when no rows were found.
                query = query.having("COUNT(*) > 0")
        if not sorts:
            return query if self._summing else _order_by(query, natural_order)
        order = [_ordered(_position(n), by.descending) for n, by in enumerate(sorts, 1)]
        # Rows that tie are put in the order of their key, so a report never changes by itself.
        ties = [] if self._summing else keys
        if any(by.limit for by in sorts):
            labels = [f"key {number}" for number in range(1, len(ties) + 1)]
            hidden = [
                exp.alias_(key, label, quoted=True) for key, label in zip(ties, labels, strict=True)
            ]
            query = self._limit_groups(query.select(*hidden), names)
            ties = [exp.column(label, quoted=True) for label in labels]
        return query.order_by(*order, *ties)

    def _limit_groups(self, query: exp.Select, names: list[str]) -> exp.Select:
        """BY HIGHEST 10 X: number the different values of X, and keep the first ten."""
        sorts = self._request.sorts
        columns = [exp.column(name, quoted=True) for name in names]
        ranks: list[exp.Expr] = []
        tests: list[exp.Expr] = []
        for position, by in enumerate(sorts):
            if by.limit is None:
                continue
            rank = exp.Window(
                this=exp.DenseRank(),
                partition_by=[column.copy() for column in columns[:position]],
                order=exp.Order(expressions=[_ordered(columns[position].copy(), by.descending)]),
            )
            label = f"rank {position + 1}"  # like "key 1", the blank keeps it apart from fields
            ranks.append(exp.alias_(rank, label, quoted=True))
            tests.append(
                exp.LTE(
                    this=exp.column(label, quoted=True), expression=exp.Literal.number(by.limit)
                )
            )
        ranked = exp.select("*", *ranks).from_(query.subquery("lines"))
        return exp.select(*columns).from_(ranked.subquery("ranked")).where(*tests)


def _order_by(query: exp.Select, terms: list[exp.Expr]) -> exp.Select:
    return query.order_by(*terms) if terms else query


def _position(number: int) -> exp.Expr:
    return exp.Literal.number(number)


def _ordered(sql: exp.Expr, descending: bool) -> exp.Expr:
    """Missing values count as the lowest, whatever the database's own habit is."""
    return exp.Ordered(this=sql, desc=descending, nulls_first=not descending)


def _title(own: str | None, item: Field | Named, heading: tuple[str, ...] = ()) -> tuple[str, ...]:
    if own is not None:
        return tuple(own.split(","))
    return (*heading, *(item.title or item.name).split(","))


def _unique_names(request: Request, output: list[tuple[Column, exp.Expr]]) -> Iterator[str]:
    """A readable, distinct name for each column of the query."""
    words = [by.name for by in request.sorts]
    for verb in request.verbs:
        words += [item.name for item in verb.items]
    if len(words) != len(output):  # PRINT *
        words = [" ".join(column.title) for column, _ in output]
    seen: dict[str, int] = {}
    for word in words:
        name = word.replace(".", "_").upper()
        seen[name] = seen.get(name, 0) + 1
        yield name if seen[name] == 1 else f"{name} {seen[name]}"
