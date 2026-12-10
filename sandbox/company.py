"""Starts, fills and stops the fake company's data sources.

The table definitions are written out here, not derived from the catalog, so that
`dsl check --live` is a real comparison between two independent descriptions.
"""

import json
import os
import signal
import sqlite3
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import duckdb
import httpx
import pyarrow as pa
from psycopg import sql

from .api import DATA_FILE
from .data import Table, generate
from .postgres import READER, PostgresServer

PROJECT = Path(__file__).resolve().parent.parent

_DUCKDB = """
CREATE TABLE sales (
    sale_id     INTEGER       NOT NULL PRIMARY KEY,
    sale_date   DATE          NOT NULL,
    store_id    INTEGER       NOT NULL,
    cust_id     INTEGER,
    prod_id     INTEGER       NOT NULL,
    channel     VARCHAR       NOT NULL,
    quantity    INTEGER       NOT NULL,
    unit_price  DECIMAL(10,2) NOT NULL,
    unit_cost   DECIMAL(10,2) NOT NULL,
    discount    DECIMAL(12,2) NOT NULL,
    amount      DECIMAL(12,2) NOT NULL
)
"""

_POSTGRES = """
DROP TABLE IF EXISTS customers, store;
CREATE TABLE customers (
    cust_id       integer       PRIMARY KEY,
    cust_name     varchar(60)   NOT NULL,
    cust_type     varchar(10)   NOT NULL CHECK (cust_type IN ('RETAIL', 'BUSINESS')),
    email         varchar(80),
    city          varchar(40)   NOT NULL,
    state         char(2)       NOT NULL,
    join_date     date          NOT NULL,
    credit_limit  numeric(10,2)
);
CREATE TABLE store (
    store_id    integer      PRIMARY KEY,
    store_name  varchar(40)  NOT NULL,
    region      varchar(10)  NOT NULL,
    city        varchar(40)  NOT NULL,
    state       char(2)      NOT NULL,
    open_date   date         NOT NULL,
    close_date  date,
    sq_feet     integer      NOT NULL
);
"""

_SQLITE = """
CREATE TABLE products (
    prod_id      INTEGER       NOT NULL PRIMARY KEY,
    prod_name    VARCHAR(60)   NOT NULL,
    category     VARCHAR(20)   NOT NULL,
    vendor_id    INTEGER       NOT NULL,
    list_price   DECIMAL(10,2) NOT NULL,
    unit_cost    DECIMAL(10,2) NOT NULL,
    launch_date  DATE          NOT NULL,
    active       CHAR(1)       NOT NULL CHECK (active IN ('Y', 'N'))
);
CREATE TABLE stock (
    store_id       INTEGER NOT NULL,
    prod_id        INTEGER NOT NULL REFERENCES products (prod_id),
    qty_on_hand    INTEGER NOT NULL,
    reorder_level  INTEGER NOT NULL,
    last_count     DATE,
    PRIMARY KEY (store_id, prod_id)
);
"""


class SandboxError(Exception):
    pass


@dataclass(frozen=True)
class Sandbox:
    root: Path = PROJECT / ".sandbox"
    postgres_port: int = 25432
    api_port: int = 28080

    @property
    def postgres(self) -> PostgresServer:
        return PostgresServer(self.root, self.postgres_port)

    def up(self) -> dict[str, Table]:
        """Start everything and (re)create all the data. Safe to run again at any time."""
        self.root.mkdir(parents=True, exist_ok=True)
        tables = generate()
        self._fill_duckdb(tables)
        self._fill_sqlite(tables)
        self._write_vendors(tables["vendors"])
        self.postgres.start()
        self._fill_postgres(tables)
        self._start_api()
        return tables

    def down(self) -> None:
        self.postgres.stop()
        health = self._api_health()
        if health and health.get("root") == str(self.root):
            os.kill(health["pid"], signal.SIGTERM)

    # --- data --------------------------------------------------------------------------------

    def _fill_duckdb(self, tables: dict[str, Table]) -> None:
        def fill(path: Path) -> None:
            sales = tables["sales"]
            columns = zip(*sales.rows, strict=True)
            arrow = pa.table(dict(zip(sales.columns, map(list, columns), strict=True)))
            with duckdb.connect(str(path)) as db:
                db.execute(_DUCKDB)
                db.register("new_sales", arrow)
                db.execute("INSERT INTO sales BY NAME SELECT * FROM new_sales")

        self._replace_file("warehouse.duckdb", fill)

    def _fill_sqlite(self, tables: dict[str, Table]) -> None:
        def fill(path: Path) -> None:
            db = sqlite3.connect(path)
            db.executescript(_SQLITE)
            for name in ("products", "stock"):
                table = tables[name]
                marks = ", ".join("?" * len(table.columns))
                # SQLite has no decimal or date type. It converts decimal text to a number
                # because of the column's declared type, and keeps dates as ISO text.
                rows = [
                    tuple(v if v is None or isinstance(v, int) else str(v) for v in row)
                    for row in table.rows
                ]
                db.executemany(
                    f"INSERT INTO {name} ({', '.join(table.columns)}) VALUES ({marks})", rows
                )
            db.commit()
            db.close()

        self._replace_file("operations.sqlite", fill)

    def _write_vendors(self, vendors: Table) -> None:
        records = [dict(zip(vendors.columns, row, strict=True)) for row in vendors.rows]
        text = json.dumps(records, default=lambda v: v.isoformat(), ensure_ascii=False, indent=1)
        self._replace_file(DATA_FILE, lambda path: path.write_text(text, encoding="utf-8"))

    def _replace_file(self, name: str, fill: Callable[[Path], Any]) -> None:
        """Build the new file to one side, so nobody ever sees it half written."""
        temporary = self.root / f"new-{name}"
        temporary.unlink(missing_ok=True)
        fill(temporary)
        temporary.replace(self.root / name)

    def _fill_postgres(self, tables: dict[str, Table]) -> None:
        with self.postgres.connect(autocommit=True) as db:
            if not db.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (READER,)).fetchone():
                db.execute(
                    sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(
                        sql.Identifier(READER), sql.Literal(self.postgres.reader_password())
                    )
                )
            if not db.execute("SELECT 1 FROM pg_database WHERE datname = 'crm'").fetchone():
                db.execute("CREATE DATABASE crm")
        with self.postgres.connect("crm") as db:
            db.execute(_POSTGRES)
            for name in ("customers", "store"):
                table = tables[name]
                copy = sql.SQL("COPY {} ({}) FROM STDIN").format(
                    sql.Identifier(name), sql.SQL(", ").join(map(sql.Identifier, table.columns))
                )
                with db.cursor() as cursor, cursor.copy(copy) as stream:
                    for row in table.rows:
                        stream.write_row(row)
            # The engine only ever reads, so its login can do nothing else.
            db.execute(
                sql.SQL("GRANT SELECT ON customers, store TO {}").format(sql.Identifier(READER))
            )

    # --- API ---------------------------------------------------------------------------------

    def _api_health(self) -> dict[str, Any] | None:
        """Who is answering on the API port: {} for a stranger, None for nobody."""
        try:
            response = httpx.get(
                f"http://127.0.0.1:{self.api_port}/health", timeout=2, trust_env=False
            )
            body = response.json()
        except httpx.ConnectError:
            return None
        except (httpx.HTTPError, ValueError):
            return {}
        return body if isinstance(body, dict) and "root" in body else {}

    def _start_api(self) -> None:
        health = self._api_health()
        if health is not None:
            if health.get("root") == str(self.root):
                return
            owner = health.get("root", "another program")
            raise SandboxError(f"port {self.api_port} is already used by {owner}")
        with (self.root / "api.log").open("w") as log:
            process = subprocess.Popen(
                [sys.executable, "-m", "sandbox.api", str(self.root), str(self.api_port)],
                cwd=PROJECT,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=log,
                start_new_session=True,
            )
        for _ in range(100):
            if self._api_health():
                return
            if process.poll() is not None:
                break
            time.sleep(0.1)
        process.kill()
        raise SandboxError(f"the vendor API did not start; see {self.root / 'api.log'}")
