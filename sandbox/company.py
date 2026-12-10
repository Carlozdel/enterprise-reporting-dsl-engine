"""Starts, fills and stops the fake company's data sources.

The table definitions are written out here, not derived from the catalog, so that
`dsl check --live` is a real comparison between two independent descriptions.
"""

import hashlib
import io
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
import psycopg
import pyarrow as pa
import pyarrow.csv
from psycopg import sql

from .api import DATA_FILE
from .data import DEFAULT_SALES, Company
from .postgres import READER, PostgresServer

PROJECT = Path(__file__).resolve().parent.parent
WAREHOUSE, OPERATIONS, FILLED = "warehouse.duckdb", "operations.sqlite", "filled.json"

_DUCKDB = """
CREATE TABLE sales (
    sale_id     INTEGER       NOT NULL,
    order_id    INTEGER       NOT NULL,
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
DROP TABLE IF EXISTS customers, store, orders;
CREATE TABLE customers (
    cust_id    integer      NOT NULL,
    cust_type  varchar(10)  NOT NULL,
    tier       varchar(10),
    join_date  date         NOT NULL
);
CREATE TABLE store (
    store_id    integer      NOT NULL,
    store_name  varchar(40)  NOT NULL,
    region      varchar(10)  NOT NULL,
    store_type  varchar(10)  NOT NULL,
    open_date   date         NOT NULL,
    close_date  date,
    sq_feet     integer      NOT NULL
);
CREATE TABLE orders (
    order_id     integer        NOT NULL,
    order_date   date           NOT NULL,
    store_id     integer        NOT NULL,
    cust_id      integer,
    channel      varchar(10)    NOT NULL,
    status       varchar(10)    NOT NULL,
    ship_date    date,
    line_count   integer        NOT NULL,
    order_total  numeric(12,2)  NOT NULL
);
"""

# Added after loading, which is much faster than checking every row on the way in.
_POSTGRES_KEYS = """
ALTER TABLE customers ADD PRIMARY KEY (cust_id);
ALTER TABLE store ADD PRIMARY KEY (store_id);
ALTER TABLE orders ADD PRIMARY KEY (order_id);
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
) WITHOUT ROWID;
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

    def up(self, sales: int | None = None, refill: bool = False) -> bool:
        """Start everything, and fill the sources if needed. True if they were filled.

        Data that is already there is kept, unless another size is asked for or the code that
        generates it has changed.
        """
        self.root.mkdir(parents=True, exist_ok=True)
        self.postgres.start()
        current = self._filled()
        up_to_date = (
            current.get("code") == _code_version()
            and sales in (None, current.get("sales"))
            and all((self.root / name).is_file() for name in (WAREHOUSE, OPERATIONS, DATA_FILE))
        )
        if refill or not up_to_date:
            self._fill(sales or current.get("sales") or DEFAULT_SALES)
        self._start_api()
        return refill or not up_to_date

    def row_counts(self) -> dict[str, int]:
        counts: dict[str, int] = self._filled()["rows"]
        return counts

    def down(self) -> None:
        self.postgres.stop()
        health = self._api_health()
        if health and health.get("root") == str(self.root):
            os.kill(health["pid"], signal.SIGTERM)

    # --- data --------------------------------------------------------------------------------

    def _filled(self) -> dict[str, Any]:
        """What the last complete fill left behind, or nothing if there was none."""
        try:
            filled: dict[str, Any] = json.loads((self.root / FILLED).read_text())
        except (FileNotFoundError, ValueError):
            return {}
        return filled

    def _fill(self, sales: int) -> None:
        (self.root / FILLED).unlink(missing_ok=True)
        company = Company(sales)
        self._write_vendors(company)
        self._fill_sqlite(company)
        self._fill_large_tables(company)
        rows = {
            "sales": sales,
            "orders": company.orders_count,
            "customers": company.customers.num_rows,
            "store": company.store.num_rows,
            "products": company.products.num_rows,
            "stock": company.stock.num_rows,
            "vendors": company.vendors.num_rows,
        }
        record = {"code": _code_version(), "sales": sales, "rows": rows}
        self._replace_file(FILLED, lambda path: path.write_text(json.dumps(record, indent=1)))

    def _fill_large_tables(self, company: Company) -> None:
        """Sales go to DuckDB and orders to PostgreSQL, batch by batch as they are generated."""
        self._prepare_postgres()

        def fill(path: Path) -> None:
            with duckdb.connect(str(path)) as duck, self.postgres.connect("crm") as postgres:
                duck.execute(_DUCKDB)
                postgres.execute(_POSTGRES)
                _copy(postgres, "customers", company.customers)
                _copy(postgres, "store", company.store)
                for orders, sales in company.order_batches():
                    _copy(postgres, "orders", orders)
                    duck.register("batch", sales)
                    duck.execute("INSERT INTO sales BY NAME SELECT * FROM batch")
                    duck.unregister("batch")
                postgres.execute(_POSTGRES_KEYS)
                # The engine only ever reads, so its login can do nothing else.
                postgres.execute(
                    sql.SQL("GRANT SELECT ON customers, store, orders TO {}").format(
                        sql.Identifier(READER)
                    )
                )
                postgres.execute("ANALYZE customers, store, orders")

        self._replace_file(WAREHOUSE, fill)

    def _prepare_postgres(self) -> None:
        with self.postgres.connect(autocommit=True) as db:
            if not db.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (READER,)).fetchone():
                db.execute(
                    sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(
                        sql.Identifier(READER), sql.Literal(self.postgres.reader_password())
                    )
                )
            if not db.execute("SELECT 1 FROM pg_database WHERE datname = 'crm'").fetchone():
                db.execute("CREATE DATABASE crm")

    def _fill_sqlite(self, company: Company) -> None:
        def fill(path: Path) -> None:
            db = sqlite3.connect(path)
            db.executescript(_SQLITE)
            for name, table in (("products", company.products), ("stock", company.stock)):
                # SQLite has no decimal or date type. It turns decimal text into a number because
                # of the column's declared type, and keeps dates as ISO text.
                columns = [
                    column if pa.types.is_integer(column.type) else column.cast(pa.string())
                    for column in table.columns
                ]
                marks = ", ".join("?" * len(columns))
                for batch in pa.table(columns, table.column_names).to_batches(100_000):
                    rows = zip(*(column.to_pylist() for column in batch.columns), strict=True)
                    db.executemany(
                        f"INSERT INTO {name} ({', '.join(table.column_names)}) VALUES ({marks})",
                        rows,
                    )
            db.commit()
            db.execute("ANALYZE")
            db.close()

        self._replace_file(OPERATIONS, fill)

    def _write_vendors(self, company: Company) -> None:
        text = json.dumps(
            company.vendors.to_pylist(),
            default=lambda value: value.isoformat(),
            ensure_ascii=False,
            indent=1,
        )
        self._replace_file(DATA_FILE, lambda path: path.write_text(text, encoding="utf-8"))

    def _replace_file(self, name: str, fill: Callable[[Path], Any]) -> None:
        """Build the new file to one side, so nobody ever sees it half written."""
        temporary = self.root / f"new-{name}"
        temporary.unlink(missing_ok=True)
        fill(temporary)
        temporary.replace(self.root / name)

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


def _copy(db: psycopg.Connection, name: str, table: pa.Table) -> None:
    text = io.BytesIO()
    pyarrow.csv.write_csv(table, text, pyarrow.csv.WriteOptions(include_header=False))
    statement = sql.SQL("COPY {} ({}) FROM STDIN (FORMAT csv)").format(
        sql.Identifier(name), sql.SQL(", ").join(map(sql.Identifier, table.column_names))
    )
    with db.cursor() as cursor, cursor.copy(statement) as stream:
        stream.write(text.getbuffer())


def _code_version() -> str:
    """Changes whenever the code that generates or stores the data does."""
    here = Path(__file__).resolve()
    code = here.read_bytes() + here.with_name("data.py").read_bytes()
    return hashlib.sha256(code).hexdigest()[:16]
