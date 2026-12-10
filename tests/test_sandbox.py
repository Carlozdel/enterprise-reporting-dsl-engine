"""The fake data is repeatable, consistent across sources, and has its awkward cases."""

import sqlite3
from datetime import date, datetime
from decimal import Decimal

import duckdb
import httpx
import pytest

from sandbox.company import Sandbox
from sandbox.data import Table, generate


@pytest.fixture(scope="module")
def tables() -> dict[str, Table]:
    return generate()


def column(table: Table, name: str) -> list:
    position = table.columns.index(name)
    return [row[position] for row in table.rows]


def test_same_seed_gives_same_data(tables: dict[str, Table]) -> None:
    assert generate() == tables


@pytest.mark.parametrize(
    ("child", "name", "parent"),
    [
        ("sales", "store_id", "store"),
        ("sales", "cust_id", "customers"),
        ("sales", "prod_id", "products"),
        ("stock", "store_id", "store"),
        ("stock", "prod_id", "products"),
        ("products", "vendor_id", "vendors"),
    ],
)
def test_references_between_sources(
    tables: dict[str, Table], child: str, name: str, parent: str
) -> None:
    known = column(tables[parent], name)
    assert len(set(known)) == len(known)
    assert set(column(tables[child], name)) - {None} <= set(known)


def test_sales_happen_only_when_possible(tables: dict[str, Table]) -> None:
    def dates(table: str, key: str, name: str) -> dict:
        return dict(zip(column(tables[table], key), column(tables[table], name), strict=True))

    opened, closed = (dates("store", "store_id", n) for n in ("open_date", "close_date"))
    launched = dates("products", "prod_id", "launch_date")
    joined = dates("customers", "cust_id", "join_date")
    sales = tables["sales"]
    for row in sales.rows:
        sale = dict(zip(sales.columns, row, strict=True))
        day, store = sale["sale_date"], sale["store_id"]
        assert opened[store] <= day and (closed[store] is None or day <= closed[store])
        assert launched[sale["prod_id"]] <= day
        assert sale["cust_id"] is None or joined[sale["cust_id"]] <= day
        assert sale["amount"] == sale["quantity"] * sale["unit_price"] - sale["discount"]


def test_awkward_cases_are_present(tables: dict[str, Table]) -> None:
    sales = tables["sales"]
    assert None in column(sales, "cust_id")
    assert min(column(sales, "quantity")) < 0
    assert len(set(column(tables["store"], "store_id")) - set(column(sales, "store_id"))) == 1
    assert len(set(column(tables["products"], "prod_id")) - set(column(sales, "prod_id"))) >= 3
    assert set(column(tables["vendors"], "vendor_id")) - set(
        column(tables["products"], "vendor_id")
    )
    assert "Siobhán O'Brien" in column(tables["customers"], "cust_name")


def test_every_source_holds_the_generated_rows(sandbox: Sandbox, tables: dict[str, Table]) -> None:
    def select(name: str) -> str:
        columns = tables[name].columns
        return f"SELECT {', '.join(columns)} FROM {name} ORDER BY {columns[0]}, {columns[1]}"

    with duckdb.connect(str(sandbox.root / "warehouse.duckdb"), read_only=True) as duck:
        assert duck.execute(select("sales")).fetchall() == tables["sales"].rows

    with sandbox.postgres.connect("crm") as postgres:
        for name in ("customers", "store"):
            assert postgres.execute(select(name)).fetchall() == tables[name].rows

    lite = sqlite3.connect(sandbox.root / "operations.sqlite")
    for name in ("products", "stock"):
        expected = [
            tuple(
                float(v) if isinstance(v, Decimal) else str(v) if isinstance(v, date) else v
                for v in row
            )
            for row in tables[name].rows
        ]
        assert lite.execute(select(name)).fetchall() == expected
    lite.close()

    base = f"http://127.0.0.1:{sandbox.api_port}"
    following, records = "/v1/vendors", []
    while following:
        page = httpx.get(base + following, trust_env=False).raise_for_status().json()
        records += page["data"]
        following = page["next"]
    vendors = tables["vendors"]
    assert [
        (*list(r.values())[:-1], datetime.fromisoformat(r["updated_at"])) for r in records
    ] == vendors.rows


def test_up_again_keeps_the_servers_and_refills_the_data(sandbox: Sandbox) -> None:
    with sandbox.postgres.connect("crm") as db:
        db.execute("DELETE FROM store")
    sandbox.up()
    with sandbox.postgres.connect("crm") as db:
        assert db.execute("SELECT count(*) FROM store").fetchone() == (12,)
