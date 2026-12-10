"""Everything that talks to a data source: describing tables, and reading rows."""

import sqlite3
from collections.abc import Iterator
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import duckdb
import httpx
import psycopg
import pyarrow as pa
from sqlglot import exp
from sqlglot.errors import SqlglotError

from .catalog.connections import Connection

Row = tuple[Any, ...]


class SourceError(Exception):
    """The source answered, but the table could not be read."""


class ConnectionFailed(SourceError):
    """The source could not be reached at all."""


@dataclass(frozen=True)
class Column:
    name: str
    type: str
    """The type as the database spells it, such as numeric(12,2)."""
    nullable: bool


def describe_table(connection: Connection, table: str) -> list[Column]:
    """The columns of a table in a DuckDB, SQLite or PostgreSQL connection."""
    try:
        name = exp.to_table(table, dialect=connection.type)
    except SqlglotError as error:
        raise SourceError(f"TABLENAME {table} is not a valid table name") from error
    quoted = name.sql(connection.type, identify=True)
    columns = {"duckdb": _duckdb, "sqlite": _sqlite, "postgres": _postgres}[connection.type](
        connection, quoted, name
    )
    if not columns:
        raise SourceError(f"table {table} does not exist in {connection.name}")
    return columns


def _duckdb(connection: Connection, quoted: str, name: exp.Table) -> list[Column]:
    with _open_duckdb(connection) as db:
        try:
            rows = db.execute(f"DESCRIBE {quoted}").fetchall()
        except duckdb.CatalogException:
            return []
        except duckdb.Error as error:
            raise SourceError(f"{connection.name}: {_first_line(error)}") from error
    return [Column(row[0], row[1], row[2] == "YES") for row in rows]


def _sqlite(connection: Connection, quoted: str, name: exp.Table) -> list[Column]:
    with closing(_open_sqlite(connection)) as db:
        try:
            rows = db.execute(
                'SELECT name, type, "notnull", pk FROM pragma_table_info(?, ?)',
                (name.name, name.db or "main"),
            ).fetchall()
        except sqlite3.Error as error:
            raise ConnectionFailed(f"cannot read {connection.name}: {error}") from error
    return [Column(row[0], row[1], not row[2] and not row[3]) for row in rows]


def _postgres(connection: Connection, quoted: str, name: exp.Table) -> list[Column]:
    with _open_postgres(connection) as db:
        try:
            rows = db.execute(
                """
                SELECT attname, format_type(atttypid, atttypmod), NOT attnotnull
                FROM pg_attribute
                WHERE attrelid = to_regclass(%s) AND attnum > 0 AND NOT attisdropped
                ORDER BY attnum
                """,
                (quoted,),
            ).fetchall()
        except psycopg.Error as error:
            raise SourceError(f"{connection.name}: {_first_line(error)}") from error
    return [Column(*row) for row in rows]


def run_query(connection: Connection, sql: str) -> Iterator[Row]:
    """Run a query where the data is, and yield its rows as they arrive."""
    try:
        if connection.type == "duckdb":
            with _open_duckdb(connection) as duck:
                yield from _fetch(duck.execute(sql))
        elif connection.type == "sqlite":
            with closing(_open_sqlite(connection)) as lite:
                # As in the other databases, LIKE 'a%' must not find 'ABC'.
                lite.execute("PRAGMA case_sensitive_like = ON")
                yield from _fetch(lite.execute(sql))
        else:
            with _open_postgres(connection) as postgres, postgres.cursor() as cursor:
                yield from cursor.stream(sql.encode())
    except (duckdb.Error, sqlite3.Error, psycopg.Error) as error:
        raise SourceError(f"{connection.name}: {_first_line(error)}") from error


def query_arrow(table: pa.Table, name: str, sql: str) -> Iterator[Row]:
    """Run a DuckDB query on rows that are already in memory."""
    with duckdb.connect() as db:
        db.register(name, table)
        try:
            yield from _fetch(db.execute(sql))
        except duckdb.Error as error:
            raise SourceError(_first_line(error)) from error


def _fetch(cursor: duckdb.DuckDBPyConnection | sqlite3.Cursor) -> Iterator[Row]:
    while rows := cursor.fetchmany(10_000):
        yield from rows


def _open_duckdb(connection: Connection) -> duckdb.DuckDBPyConnection:
    path = _existing_file(connection)
    try:
        return duckdb.connect(str(path), read_only=True)
    except duckdb.Error as error:
        raise ConnectionFailed(f"cannot open {connection.name}: {_first_line(error)}") from error


def _open_sqlite(connection: Connection) -> sqlite3.Connection:
    return sqlite3.connect(f"{_existing_file(connection).as_uri()}?mode=ro", uri=True)


def _open_postgres(connection: Connection) -> psycopg.Connection:
    options: dict[str, Any] = {"connect_timeout": 5, **connection.settings}
    try:
        db = psycopg.connect(**options)
    except psycopg.Error as error:
        raise ConnectionFailed(
            f"cannot connect to {connection.name}: {_first_line(error)}"
        ) from error
    db.read_only = True
    return db


def fetch_records(connection: Connection, resource: str) -> list[dict[str, Any]]:
    """The first page of records from a REST resource."""
    with _api_client(connection) as client:
        return _fetch_page(client, connection, _resource_url(connection, resource))[0]


def fetch_all_records(connection: Connection, resource: str) -> Iterator[dict[str, Any]]:
    """All the records of a REST resource, page after page."""
    url: httpx.URL | None = _resource_url(connection, resource)
    start, visited = url, set()
    with _api_client(connection) as client:
        while url:
            visited.add(url)
            records, following = _fetch_page(client, connection, url)
            yield from records
            url = url.join(following) if following else None
            if url in visited:
                raise SourceError(f"{connection.name}: page {url} leads back to itself")
            if (
                url
                and start
                and (url.scheme, url.host, url.port)
                != (
                    start.scheme,
                    start.host,
                    start.port,
                )
            ):
                raise SourceError(f"{connection.name}: the next page is on another server ({url})")


def _resource_url(connection: Connection, resource: str) -> httpx.URL:
    text = f"{connection.settings['base_url'].rstrip('/')}/{resource.lstrip('/')}"
    try:
        return httpx.URL(text)
    except httpx.InvalidURL as error:
        raise ConnectionFailed(f"{connection.name}: {text} is not a valid address") from error


def _api_client(connection: Connection) -> httpx.Client:
    # A proxy set for the outside world must not be used to reach this machine.
    local = _resource_url(connection, "").host in ("127.0.0.1", "localhost", "::1")
    return httpx.Client(timeout=30, trust_env=not local)


def _fetch_page(
    client: httpx.Client, connection: Connection, url: httpx.URL
) -> tuple[list[dict[str, Any]], str | None]:
    """One page of records, and the address of the next page if there is one."""
    try:
        response = client.get(url)
    except httpx.HTTPError as error:
        raise ConnectionFailed(f"cannot reach {connection.name} at {url}: {error}") from error
    if not response.is_success:
        raise SourceError(f"{connection.name}: {url} answered {response.status_code}")
    try:
        body = response.json()
    except ValueError as error:
        raise SourceError(f"{connection.name}: {url} did not return JSON") from error

    settings = connection.settings
    key = settings.get("records")
    records = body.get(key) if key and isinstance(body, dict) else body
    if not isinstance(records, list) or not all(isinstance(r, dict) for r in records):
        where = f"under '{key}'" if key else "at the top level"
        raise SourceError(f"{connection.name}: {url} has no list of records {where}")
    following = (
        body.get(settings["next"]) if "next" in settings and isinstance(body, dict) else None
    )
    if following is not None and not isinstance(following, str):
        raise SourceError(f"{connection.name}: '{settings['next']}' in {url} is not an address")
    return records, following


def _existing_file(connection: Connection) -> Path:
    path = Path(connection.settings["path"])
    if not path.is_file():
        raise ConnectionFailed(f"cannot open {connection.name}: no file at {path}")
    return path


def _first_line(error: Exception) -> str:
    return str(error).splitlines()[0] if str(error) else type(error).__name__
