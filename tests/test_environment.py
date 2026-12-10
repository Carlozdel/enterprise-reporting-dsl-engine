"""Checks that the toolchain the engine is built on works on this machine.

These exercise the libraries and data sources, not the engine itself.
"""

import sqlite3
from decimal import Decimal

import duckdb
import httpx
import psycopg
import pyarrow as pa
import pytest
import sqlglot
from lark import Lark
from pytest_httpserver import HTTPServer

from sandbox.company import Sandbox


def test_lark_parses_a_report_request() -> None:
    grammar = r"""
        start: "TABLE" "FILE" NAME "SUM" NAME "BY" NAME "END"
        NAME: /[A-Z_]+/
        %ignore /\s+/
    """
    tree = Lark(grammar, parser="lalr").parse("TABLE FILE SALES SUM AMOUNT BY REGION END")
    assert [str(token) for token in tree.children] == ["SALES", "AMOUNT", "REGION"]


@pytest.mark.parametrize("dialect", ["duckdb", "sqlite", "postgres"])
def test_sqlglot_sql_runs_on_each_dialect(dialect: str, request: pytest.FixtureRequest) -> None:
    query = (
        sqlglot.select("region", "SUM(amount) AS total")
        .from_("sales")
        .group_by("region")
        .having("SUM(amount) > 10")
    )
    setup = [
        "CREATE TABLE sales (region VARCHAR(10), amount INTEGER)",
        "INSERT INTO sales VALUES ('EAST', 10), ('EAST', 5), ('WEST', 7)",
    ]
    conn: duckdb.DuckDBPyConnection | sqlite3.Connection | psycopg.Connection
    if dialect == "duckdb":
        conn = duckdb.connect()
    elif dialect == "sqlite":
        conn = sqlite3.connect(":memory:")
    else:
        conn = request.getfixturevalue("sandbox").postgres.connect()
    try:
        for statement in setup:
            conn.execute(statement)
        assert conn.execute(query.sql(dialect=dialect)).fetchall() == [("EAST", 15)]
    finally:
        conn.close()  # uncommitted, so nothing is left behind in PostgreSQL


def test_join_across_postgres_sqlite_and_api(sandbox: Sandbox, httpserver: HTTPServer) -> None:
    """Rows from three separate sources meet in DuckDB, loaded through Arrow.

    DuckDB's own SQLite/PostgreSQL extensions are deliberately not used: they are downloaded at
    run time, which fails on machines without access to extensions.duckdb.org.
    """
    with sandbox.postgres.connect() as pg:
        orders = pg.execute(
            "SELECT * FROM (VALUES (1, 'A', 10.50), (2, 'B', 4.25), (1, 'B', 2.00))"
            " AS orders (customer_id, product, amount)"
        ).fetchall()

    lite = sqlite3.connect(":memory:")
    customers = lite.execute("SELECT 1, 'Acme' UNION ALL SELECT 2, 'Globex'").fetchall()
    lite.close()

    httpserver.expect_request("/rates").respond_with_json([{"product": "A", "rate": 2}])
    # trust_env=False: never send a localhost request through a configured proxy.
    response = httpx.get(httpserver.url_for("/rates"), trust_env=False)
    rates = response.raise_for_status().json()

    def table(names: list[str], rows: list[tuple]) -> pa.Table:
        return pa.table(dict(zip(names, map(list, zip(*rows, strict=True)), strict=True)))

    with duckdb.connect() as db:
        db.register("orders", table(["customer_id", "product", "amount"], orders))
        db.register("customers", table(["id", "name"], customers))
        db.register("rates", pa.Table.from_pylist(rates))
        result = db.execute(
            """
            SELECT c.name, SUM(o.amount * COALESCE(r.rate, 1)) AS total
            FROM orders o
            JOIN customers c ON c.id = o.customer_id
            LEFT JOIN rates r ON r.product = o.product
            GROUP BY c.name ORDER BY c.name
            """
        ).fetchall()

    assert result == [("Acme", Decimal("23.00")), ("Globex", Decimal("4.25"))]
