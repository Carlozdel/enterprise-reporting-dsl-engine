"""Works out what a report request means, and writes the SQL that answers it.

All filtering, calculating, grouping and sorting is left to the database, in a single query. Only
the finished lines of the report travel back. COMPUTE is then worked out on those lines.
"""

from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from functools import partial
from typing import TypeVar

from sqlglot import exp
from sqlglot.errors import SqlglotError

from .calculate import Calculation, Calculator, Slot
from .catalog import Catalog
from .catalog.connections import SQL_DIALECTS, Connection
from .catalog.fields import AlreadyReported, Fields, Named
from .catalog.model import Access, Field, Master, Segment
from .dates import period
from .expressions import DEFAULT_USAGE, Compiler, Type, Value, type_of
from .formats import FormatError, Kind, Usage, parse_usage
from .language import LanguageError
from .language.parser import TOO_DEEP
from .language.syntax import (
    By,
    Compare,
    Computed,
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
    """Everything that is wrong with one statement."""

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
    average: bool = False
    """It comes from AVE., and keeps all its decimals until COMPUTE has used it."""


@dataclass(frozen=True)
class Plan:
    file: str
    connection: Connection
    table: str
    """TABLENAME: for an API, the resource to read."""
    dialect: str
    sql: str
    columns: tuple[Column, ...]
    calculations: tuple[Calculation, ...]
    """The columns that the query does not return, in the order to work them out."""
    fields: tuple[Field, ...]
    """The real fields of the segment, for sources whose rows must be loaded first."""


class _OnlyLater(LanguageError):
    """A COMPUTE refers to one further down, whose value exists only on the lines above."""

    def __init__(self, name: Name, slot: Slot) -> None:
        message = f"{name.text} is calculated only further down; LAST {name.text} would work"
        super().__init__(name.line, message)
        self.slot = slot


class Session:
    """What a report has set up so far.

    Statements are planned one at a time, in order, each one only when the ones before it are done.
    The first that raises ReportErrors must end the report: later ones may depend on it.
    """

    def __init__(self, catalog: Catalog) -> None:
        self._catalog = catalog
        self._defined: dict[str, Fields] = {}  # what DEFINE FILE has added, for each file

    def plan(self, statement: Statement) -> Plan | None:
        """The plan of a TABLE request. Other statements only affect the ones after them."""
        if isinstance(statement, DefineFile):
            _define(statement, self._catalog, self._defined)
            return None
        return _plan_request(statement, self._catalog, self._defined.get(statement.file))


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
        tuple(output.column for output in query.outputs),
        tuple(query.calculations),
        segment.fields,
    )


@dataclass(frozen=True)
class _Measure:
    """What a name stands for on a line of the report: a field, or an aggregate of it."""

    operation: str
    """SUM, AVE, CNT.DST and so on. Empty for PRINT, and for the fields in BY."""
    name: str
    field: Named
    usage: Usage
    sql: exp.Expr
    value: Value


@dataclass(frozen=True)
class _Output:
    """A column of the report, and where it comes from."""

    column: Column
    label: str
    sql: exp.Expr | None = None
    """None for a COMPUTE."""
    measure: _Measure | None = None


class _Query:
    """The request while it is being worked out."""

    def __init__(self, request: Request, fields: Fields) -> None:
        self._request = request
        self._fields = fields
        self._compiler = Compiler(
            lambda name: self._field(name.text, name.line).value, fields.dialect
        )
        self._errors: list[LanguageError] = []
        self._segments: set[str] = set()
        self._filters: list[exp.Expr] = []
        self._record_limit: int | None = None
        self._summing = any(verb.name == "SUM" for verb in request.verbs[:1])
        self._compute_names = {
            item.definition.name
            for verb in request.verbs
            for item in verb.items
            if isinstance(item, Computed)
        }
        self._later: dict[str, Slot] = {}  # COMPUTEs still to be worked out
        self._computed: dict[str, Slot | None] = {}  # None: it has an error
        self.outputs: list[_Output] = []
        self.calculations: list[Calculation] = []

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
            places = [self._reserve(item) for item in verb.items]
            for item, place in zip(verb.items, places, strict=True):
                if isinstance(item, Computed) and place is not None:
                    self._attempt(partial(self._calculate, place=place), item)
        for where in request.filters:
            self._attempt(self._filter, where.condition)
        if not any(output.sql for output in self.outputs):
            # Nothing but COMPUTEs. The query must still say how many lines there are.
            lines = exp.Count(this=exp.Star()) if self._summing else exp.Literal.number(1)
            column = Column(("LINES",), _COUNT_USAGE, hidden=True)
            self.outputs.append(_Output(column, "LINES", lines))

        if not self._errors and len(self._segments) > 1:
            names = ", ".join(s.name for s in master.segments if s.name in self._segments)
            self._error(
                request.line,
                f"the request uses several segments ({names}); that is not supported yet",
            )
        if self._errors:
            raise ReportErrors(sorted(self._errors, key=lambda error: error.line))
        used = (s for s in master.segments if s.name in self._segments)
        return next(used, master.segments[0])  # it may use nothing but constants

    def _error(self, line: int, message: str) -> None:
        self._errors.append(LanguageError(line, message))

    def _attempt(self, step: Callable[[_Part], None], part: _Part) -> None:
        try:
            step(part)
        except AlreadyReported:
            pass
        except LanguageError as error:
            self._errors.append(error)

    def _sort(self, by: By) -> None:
        field = self._field(by.name, by.line)
        measure = _Measure("", by.name, field, field.usage, field.value.sql, field.value)
        column = Column(_title(by.title, field), field.usage, sort=True, hidden=by.hidden)
        self.outputs.append(_Output(column, by.name, measure.sql, measure))

    def _reserve(self, item: Item | Computed) -> int | None:
        """Add the column of an item, and say where it is if it is a COMPUTE.

        COMPUTEs get their places first and are worked out afterwards, because they may refer to
        each other's values on the line above.
        """
        if isinstance(item, Item):
            self._attempt(self._listed, item)
            return None
        definition = item.definition
        try:
            usage = parse_usage(definition.format) if definition.format else DEFAULT_USAGE
        except FormatError as error:
            self._error(definition.line, f"COMPUTE {definition.name}: {error}")
            self._computed[definition.name] = None
            return None
        title = tuple((definition.name if item.title is None else item.title).split(","))
        column = Column(title, usage, hidden=item.hidden)
        self.outputs.append(_Output(column, definition.name))
        place = len(self.outputs) - 1
        self._later[definition.name] = Slot(place, _stored_value(definition.name, usage))
        return place

    def _listed(self, item: Item) -> None:
        """A field after PRINT or SUM."""
        if item.name == "*":
            self._all_fields(item)
            return
        measure = self._measure(item.name, item.line)
        heading: tuple[str, ...] = ()
        if measure.operation not in ("", "SUM"):
            heading = tuple(measure.operation.replace("DST", "DISTINCT").split("."))
        column = Column(
            _title(item.title, measure.field, heading),
            self._display_format(item, measure.usage),
            hidden=item.hidden,
            average=measure.operation == "AVE",
        )
        self.outputs.append(_Output(column, item.name, measure.sql, measure))

    def _all_fields(self, item: Item) -> None:
        if self._summing:
            raise LanguageError(item.line, "SUM needs field names; * works only with PRINT")
        if item.format or item.title is not None:
            raise LanguageError(item.line, "* cannot have a format or a title of its own")
        for segment in self._fields.master.segments:
            for field in segment.fields:
                value = self._fields.value(segment, field)
                self._segments |= value.segments
                column = Column(_title(None, field), field.usage, hidden=item.hidden)
                self.outputs.append(_Output(column, field.name, value.sql))

    def _measure(self, full_name: str, line: int) -> _Measure:
        prefix, name = self._split_prefix(full_name, line)
        if prefix and not self._summing:
            raise LanguageError(
                line, f"{prefix}. needs SUM; PRINT shows each row as it is ({full_name})"
            )
        field = self._field(name, line)
        value = field.value
        if not self._summing:
            return _Measure("", name, field, field.usage, value.sql, value)

        operation = prefix or "SUM"
        if operation in ("SUM", "AVE") and value.type is not Type.NUMBER:
            raise LanguageError(
                line,
                f"cannot add up {name}, which is {value.type};"
                f" use it in BY, or with MIN., MAX., CNT. or CNT.DST.",
            )
        usage = field.usage
        argument = value.sql
        if operation.startswith("CNT"):
            usage = _COUNT_USAGE
            value = Value(argument, Type.NUMBER, usage, whole=True)
            if operation == "CNT.DST":
                argument = exp.Distinct(expressions=[argument])
        elif operation == "AVE":
            value = Value(argument, Type.NUMBER, usage)
            if usage.kind is Kind.INTEGER:
                usage = parse_usage("D12.2")  # an average of whole numbers is rarely whole
        sql = _AGGREGATES[operation.split(".")[0]](this=argument)
        return _Measure(operation, name, field, usage, sql, value)

    # --- COMPUTE -----------------------------------------------------------------------------

    def _calculate(self, item: Computed, place: int) -> None:
        definition = item.definition
        name = definition.name
        own = Slot(place, _stored_value(name, self.outputs[place].column.usage))
        if self._later.get(name) == own:
            del self._later[name]

        def find(wanted: Name) -> Slot:
            try:
                return self._on_the_line(wanted)
            except LanguageError:
                if wanted.text != name:
                    raise
                raise LanguageError(
                    wanted.line,
                    f"{name} has no value yet; LAST {name} is the one on the line above",
                ) from None

        def find_last(wanted: Name) -> Slot:
            if wanted.text == name:
                return own
            try:
                return self._on_the_line(wanted)
            except _OnlyLater as later:
                return later.slot  # on the line above, it has been worked out

        usage = parse_usage(definition.format) if definition.format else None
        try:
            cell = Calculator(find, find_last).prepare(definition, usage)
        except LanguageError:
            self._computed[name] = None
            raise
        self.calculations.append(Calculation(name, place, cell))
        self._computed[name] = own

    def _on_the_line(self, name: Name) -> Slot:
        """Find the value that a name in a COMPUTE stands for, adding a hidden column if needed."""
        if name.text in self._computed:
            slot = self._computed[name.text]
            if slot is None:
                raise AlreadyReported(name.line, f"the COMPUTE of {name.text} has an error")
            return slot
        for place, output in enumerate(self.outputs):
            if output.column.sort and output.label == name.text and output.measure:
                return Slot(place, output.measure.value)
        try:
            measure = self._measure(name.text, name.line)
        except LanguageError as error:
            later = self._later.get(name.text)
            if later is None:
                raise
            raise _OnlyLater(name, later) from error
        for place, output in enumerate(self.outputs):
            known = output.measure
            # Its format must be the field's own: AMOUNT/P12.0 has lost the cents.
            if known and (known.operation, known.name) == (measure.operation, measure.name):
                if output.column.usage == measure.usage:
                    return Slot(place, measure.value)
        column = Column(
            (name.text,), measure.usage, hidden=True, average=measure.operation == "AVE"
        )
        self.outputs.append(_Output(column, name.text, measure.sql, measure))
        return Slot(len(self.outputs) - 1, measure.value)

    # --- WHERE and fields --------------------------------------------------------------------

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
        try:
            field = self._fields.get(name, line)
        except LanguageError:
            if name in self._compute_names:
                raise LanguageError(
                    line,
                    f"{name} comes from COMPUTE, which works on the finished lines of the report;"
                    " only another COMPUTE can use it",
                ) from None
            raise
        self._segments |= field.value.segments
        return field

    def _split_prefix(self, name: str, line: int) -> tuple[str, str]:
        """AVE.AMOUNT is an average. SALES.AMOUNT is a field of segment SALES."""
        first, _, rest = name.partition(".")
        if not rest or self._fields.master.segment(first):
            return "", name
        if first == "CNT" and rest.startswith("DST."):
            return "CNT.DST", rest.removeprefix("DST.")
        if first in _AGGREGATES:
            return first, rest
        if first in _PREFIXES_NOT_YET:
            raise LanguageError(line, f"the prefix {first}. is not supported yet")
        return "", name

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
        columns = [(output.label, output.sql) for output in self.outputs if output.sql]
        names = list(_unique_names(label for label, _ in columns))
        # DuckDB reads a table in the order it was filled. PostgreSQL starts wherever it likes, and
        # SQLite may read backwards.
        natural_order = [] if self._fields.dialect == "duckdb" else keys
        query = exp.select(
            *(
                exp.alias_(sql, name, quoted=True)
                for (_, sql), name in zip(columns, names, strict=True)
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


def _unique_names(labels: Iterable[str]) -> Iterator[str]:
    """A readable, distinct name for each column of the query."""
    seen: dict[str, int] = {}
    for label in labels:
        name = label.replace(".", "_")
        seen[name] = seen.get(name, 0) + 1
        yield name if seen[name] == 1 else f"{name} {seen[name]}"


def _stored_value(name: str, usage: Usage) -> Value:
    """A value of a COMPUTE, known from its format alone."""
    return Value(exp.column(name), type_of(usage.kind), usage, whole=usage.kind is Kind.INTEGER)
