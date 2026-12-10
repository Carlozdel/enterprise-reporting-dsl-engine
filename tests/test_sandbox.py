"""The fake data is repeatable, consistent across sources, has its awkward cases, and has nothing
personal in it."""

import sqlite3
from datetime import date

import duckdb
import httpx
import pyarrow as pa
import pyarrow.compute as pc
import pytest

from sandbox.company import Sandbox
from sandbox.data import Company

from .conftest import TEST_SALES

Tables = dict[str, pa.Table]


def generate(sales: int = TEST_SALES) -> Tables:
    company = Company(sales)
    batches = list(company.order_batches())
    return {
        "vendors": company.vendors,
        "store": company.store,
        "customers": company.customers,
        "products": company.products,
        "stock": company.stock,
        "orders": pa.concat_tables(orders for orders, _ in batches),
        "sales": pa.concat_tables(sales for _, sales in batches),
    }


@pytest.fixture(scope="module")
def tables() -> Tables:
    return generate()


@pytest.fixture(scope="module")
def db(tables: Tables) -> duckdb.DuckDBPyConnection:
    """All the tables together, to ask questions that cross them."""
    db = duckdb.connect()
    for name, table in tables.items():
        db.register(name, table)
    return db


def count(db: duckdb.DuckDBPyConnection, sql: str) -> int:
    row = db.execute(f"SELECT count(*) FROM {sql}").fetchone()
    assert row
    number: int = row[0]
    return number


@pytest.mark.parametrize("sales", [1_000, TEST_SALES])
def test_the_size_is_exact_and_the_data_repeatable(sales: int) -> None:
    first = generate(sales)
    assert first["sales"].num_rows == sales
    assert all(table.equals(first[name]) for name, table in generate(sales).items())


def test_batches_do_not_overlap(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("sandbox.data.BATCH_ORDERS", 3_000)
    tables = generate()
    assert len(tables["sales"].column("sale_id").chunks) > 2
    for table, key in (("sales", "sale_id"), ("orders", "order_id")):
        ids = tables[table].column(key).to_pylist()
        assert ids == list(range(1, len(ids) + 1))


def test_only_harmless_columns(tables: Tables) -> None:
    """Adding a column with a name, address or contact in it should be noticed."""
    assert tables["customers"].column_names == ["cust_id", "cust_type", "tier", "join_date"]
    words = ("name", "mail", "phone", "address", "city", "street", "birth", "credit", "card")
    suspicious = {
        f"{table}.{column}"
        for table, data in tables.items()
        for column in data.column_names
        if any(word in column for word in words)
    }
    # These are labels such as "Store 0001".
    assert suspicious == {"vendors.vendor_name", "store.store_name", "products.prod_name"}


@pytest.mark.parametrize(
    ("child", "key", "parent"),
    [
        ("sales", "order_id", "orders"),
        ("sales", "store_id", "store"),
        ("sales", "cust_id", "customers"),
        ("sales", "prod_id", "products"),
        ("orders", "store_id", "store"),
        ("orders", "cust_id", "customers"),
        ("stock", "store_id", "store"),
        ("stock", "prod_id", "products"),
        ("products", "vendor_id", "vendors"),
    ],
)
def test_references_between_sources(
    db: duckdb.DuckDBPyConnection, child: str, key: str, parent: str
) -> None:
    assert count(db, f"{child} ANTI JOIN {parent} USING ({key}) WHERE {key} IS NOT NULL") == 0
    assert count(db, f"(SELECT {key} FROM {parent} GROUP BY 1 HAVING count(*) > 1)") == 0


def test_orders_agree_with_their_sales(db: duckdb.DuckDBPyConnection) -> None:
    differences = """
        orders LEFT JOIN (
            SELECT order_id, count(*) AS lines, sum(amount) AS total,
                   min(sale_date) AS day, min(store_id) AS store, max(cust_id) AS cust
            FROM sales GROUP BY order_id
        ) AS s USING (order_id)
        WHERE line_count <> coalesce(lines, 0) OR order_total <> coalesce(total, 0)
           OR (lines > 0 AND (order_date <> day OR store_id <> store
                              OR orders.cust_id IS DISTINCT FROM cust))
    """
    assert count(db, differences) == 0
    assert count(db, "sales WHERE amount <> quantity * unit_price - discount") == 0


def test_sales_happen_only_when_possible(db: duckdb.DuckDBPyConnection) -> None:
    assert count(db, "sales JOIN store USING (store_id) WHERE sale_date < open_date") == 0
    assert count(db, "sales JOIN store USING (store_id) WHERE sale_date > close_date") == 0
    assert count(db, "sales JOIN products USING (prod_id) WHERE sale_date < launch_date") == 0
    assert count(db, "sales JOIN customers USING (cust_id) WHERE sale_date < join_date") == 0


@pytest.mark.parametrize(
    "case",
    [
        "sales WHERE cust_id IS NULL",
        "sales WHERE quantity < 0",
        "orders WHERE status = 'CANCELLED' AND line_count = 0 AND ship_date IS NULL",
        "orders WHERE status = 'OPEN' AND ship_date IS NULL",
        "store WHERE close_date IS NOT NULL",
        "store ANTI JOIN sales USING (store_id) WHERE open_date > DATE '2025-12-31'",
        "products ANTI JOIN sales USING (prod_id)",
        "vendors ANTI JOIN products USING (vendor_id)",
        "customers WHERE tier IS NULL",
        "stock WHERE qty_on_hand = 0",
        "stock WHERE last_count IS NULL",
        "products WHERE prod_name LIKE '%é%'",
        "products WHERE prod_name LIKE '%''%'",
    ],
)
def test_awkward_case_is_present(db: duckdb.DuckDBPyConnection, case: str) -> None:
    assert count(db, case) > 0


def test_every_source_holds_the_generated_rows(sandbox: Sandbox, tables: Tables) -> None:
    def rows(name: str) -> list[tuple]:
        return list(zip(*(c.to_pylist() for c in tables[name].columns), strict=True))

    def select(name: str) -> str:
        columns = tables[name].column_names
        return f"SELECT {', '.join(columns)} FROM {name} ORDER BY {columns[0]}, {columns[1]}"

    with duckdb.connect(str(sandbox.root / "warehouse.duckdb"), read_only=True) as duck:
        assert duck.execute(select("sales")).fetchall() == rows("sales")

    with sandbox.postgres.connect("crm") as postgres:
        for name in ("customers", "store", "orders"):
            assert postgres.execute(select(name)).fetchall() == rows(name)

    lite = sqlite3.connect(sandbox.root / "operations.sqlite")
    assert lite.execute(select("stock")).fetchall() == [
        tuple(str(value) if isinstance(value, date) else value for value in row)
        for row in rows("stock")
    ]
    total = pc.sum(tables["products"].column("list_price")).as_py()
    found = lite.execute("SELECT count(*), sum(list_price) FROM products").fetchone()
    assert found == (tables["products"].num_rows, pytest.approx(float(total)))
    lite.close()

    base = f"http://127.0.0.1:{sandbox.api_port}"
    following, ids = "/v1/vendors?page_size=5", []
    while following:
        page = httpx.get(base + following, trust_env=False).raise_for_status().json()
        ids += [record["vendor_id"] for record in page["data"]]
        following = page["next"]
    assert ids == tables["vendors"].column("vendor_id").to_pylist()


def test_up_again_keeps_the_data_unless_asked(sandbox: Sandbox) -> None:
    def stores() -> int:
        with sandbox.postgres.connect("crm") as db:
            row = db.execute("SELECT count(*) FROM store").fetchone()
            assert row
            number: int = row[0]
            return number

    before = stores()
    with sandbox.postgres.connect("crm") as db:
        db.execute("DELETE FROM store")
    assert sandbox.up() is False
    assert stores() == 0
    assert sandbox.up(refill=True) is True
    assert stores() == before
    assert sandbox.row_counts()["sales"] == TEST_SALES
