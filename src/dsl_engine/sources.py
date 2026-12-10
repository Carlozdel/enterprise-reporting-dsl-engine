"""Asks a data source what a table really looks like."""

import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import duckdb
import httpx
import psycopg
from sqlglot import exp
from sqlglot.errors import SqlglotError

from .catalog.connections import Connection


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
    path = _existing_file(connection)
    try:
        db = duckdb.connect(str(path), read_only=True)
    except duckdb.Error as error:
        raise ConnectionFailed(f"cannot open {connection.name}: {_first_line(error)}") from error
    with db:
        try:
            rows = db.execute(f"DESCRIBE {quoted}").fetchall()
        except duckdb.CatalogException:
            return []
        except duckdb.Error as error:
            raise SourceError(f"{connection.name}: {_first_line(error)}") from error
    return [Column(row[0], row[1], row[2] == "YES") for row in rows]


def _sqlite(connection: Connection, quoted: str, name: exp.Table) -> list[Column]:
    path = _existing_file(connection)
    db = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)
    try:
        rows = db.execute(
            'SELECT name, type, "notnull", pk FROM pragma_table_info(?, ?)',
            (name.name, name.db or "main"),
        ).fetchall()
    except sqlite3.Error as error:
        raise ConnectionFailed(f"cannot read {connection.name}: {error}") from error
    finally:
        db.close()
    return [Column(row[0], row[1], not row[2] and not row[3]) for row in rows]


def _postgres(connection: Connection, quoted: str, name: exp.Table) -> list[Column]:
    options: dict[str, Any] = {"connect_timeout": 5, **connection.settings}
    try:
        with psycopg.connect(**options) as db:
            rows = db.execute(
                """
                SELECT attname, format_type(atttypid, atttypmod), NOT attnotnull
                FROM pg_attribute
                WHERE attrelid = to_regclass(%s) AND attnum > 0 AND NOT attisdropped
                ORDER BY attnum
                """,
                (quoted,),
            ).fetchall()
    except psycopg.OperationalError as error:
        raise ConnectionFailed(
            f"cannot connect to {connection.name}: {_first_line(error)}"
        ) from error
    except psycopg.Error as error:
        raise SourceError(f"{connection.name}: {_first_line(error)}") from error
    return [Column(*row) for row in rows]


def fetch_records(connection: Connection, resource: str) -> list[dict[str, Any]]:
    """The first page of records from a REST resource."""
    url = f"{connection.settings['base_url'].rstrip('/')}/{resource.lstrip('/')}"
    # A proxy set for the outside world must not be used to reach this machine.
    local = urlsplit(url).hostname in ("127.0.0.1", "localhost", "::1")
    try:
        response = httpx.get(url, timeout=10, trust_env=not local)
    except (httpx.HTTPError, httpx.InvalidURL) as error:
        raise ConnectionFailed(f"cannot reach {connection.name} at {url}: {error}") from error
    if not response.is_success:
        raise SourceError(f"{connection.name}: {url} answered {response.status_code}")

    try:
        body = response.json()
    except ValueError as error:
        raise SourceError(f"{connection.name}: {url} did not return JSON") from error
    key = connection.settings.get("records")
    records = body.get(key) if key and isinstance(body, dict) else body
    if not isinstance(records, list) or not all(isinstance(r, dict) for r in records):
        where = f"under '{key}'" if key else "at the top level"
        raise SourceError(f"{connection.name}: {url} has no list of records {where}")
    return records


def _existing_file(connection: Connection) -> Path:
    path = Path(connection.settings["path"])
    if not path.is_file():
        raise ConnectionFailed(f"cannot open {connection.name}: no file at {path}")
    return path


def _first_line(error: Exception) -> str:
    return str(error).splitlines()[0] if str(error) else type(error).__name__
