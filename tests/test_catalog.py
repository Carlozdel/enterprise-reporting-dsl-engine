"""Loading a catalog directory and checking that its files agree."""

from pathlib import Path

import pytest

from dsl_engine.catalog import CatalogError, load_catalog

from .conftest import CATALOG, replace


def problems(path: Path) -> list[str]:
    """Each problem as file:line: message, without the directory."""
    return [str(p).removeprefix(f"{path}/") for p in load_catalog(path).problems]


def test_project_catalog_is_clean() -> None:
    catalog = load_catalog(CATALOG)
    assert catalog.problems == []
    assert list(catalog.entries) == [
        "CUSTOMERS", "ORDERS", "PRODUCTS", "SALES", "STOCK", "STORE", "VENDORS",
    ]  # fmt: skip
    stock = catalog.entries["STOCK"]
    assert stock.master and stock.access
    location = stock.access.segments[0]
    assert location.key_fields(stock.master.segments[0]) == ("STORE_ID", "PROD_ID")


def test_missing_directory(tmp_path: Path) -> None:
    with pytest.raises(CatalogError, match="not found"):
        load_catalog(tmp_path / "nowhere")


def test_missing_partner_files(catalog_copy: Path) -> None:
    (catalog_copy / "sales.acx").unlink()
    (catalog_copy / "stock.mas").unlink()
    assert problems(catalog_copy) == [
        "sales.mas: error: no access file (sales.acx)",
        "stock.acx: error: no master file (stock.mas)",
    ]


def test_file_that_is_not_text(catalog_copy: Path) -> None:
    (catalog_copy / "sales.mas").write_bytes(b"FILENAME=SALES, REMARKS='caf\xe9', $")
    assert problems(catalog_copy) == ["sales.mas: error: is not UTF-8 text"]


@pytest.mark.parametrize(
    ("file", "old", "new", "expected"),
    [
        (
            "sales.acx",
            "DUCK_DW",
            "DUCK_DB",
            "sales.acx:1: error: connection DUCK_DB is not in connections.toml"
            " (defined: DUCK_DW, PG_CRM, SQLITE_OPS, VENDOR_API)",
        ),
        (
            "sales.acx",
            "DUCK_DW",
            "PG_CRM",
            "sales.acx:1: error: connection PG_CRM is postgres,"
            " but the master file says SUFFIX=DUCKDB",
        ),
        (
            "sales.acx",
            "KEYS=SALE_ID",
            "KEYS=SALES_ID",
            "sales.acx:1: error: KEYS: SALES_ID is not a field in segment SALES",
        ),
        (
            "sales.acx",
            "KEYS=SALE_ID",
            "KEYS=CUST_ID",
            "sales.acx:1: error: KEYS: CUST_ID has MISSING=ON, so it cannot be a key",
        ),
        (
            "sales.acx",
            "KEYS=SALE_ID",
            "KEYS=13",
            "sales.acx:1: error: KEYS=13, but segment SALES has only 12 fields",
        ),
        (
            "sales.mas",
            "SUFFIX=DUCKDB",
            "SUFFIX=ORACLE",
            "sales.mas:2: error: SUFFIX=ORACLE is not supported"
            " (use DUCKDB, POSTGRES, SQLITE, REST)",
        ),
        (
            "sales.mas",
            "FILENAME=SALES",
            "FILENAME=SALE",
            "sales.mas:2: warning: FILENAME=SALE differs from the file's own name;"
            " reports will refer to it as SALES",
        ),
        (
            "sales.mas",
            "= QUANTITY * UNIT_PRICE",
            "= QTY * UNIT_PRICE",
            "sales.mas:26: error: DEFINE GROSS_AMOUNT: QTY is not a field in SALES",
        ),
        (
            "sales.mas",
            "= QUANTITY * UNIT_PRICE",
            "= MARGIN * 2",
            "sales.mas:26: error: DEFINE GROSS_AMOUNT uses MARGIN, which must be defined before it",
        ),
        (
            "sales.mas",
            "= QUANTITY * UNIT_PRICE",
            "= QUANTITY *",
            "sales.mas:26: error: DEFINE GROSS_AMOUNT: the expression is not complete",
        ),
        (
            "sales.mas",
            "= QUANTITY * UNIT_PRICE",
            "= QUANTITY * CHANNEL",
            "sales.mas:26: error: DEFINE GROSS_AMOUNT: * needs a number, but CHANNEL is text",
        ),
        (
            "sales.mas",
            "= QUANTITY * UNIT_PRICE",
            "=\n ABS(QUANTITY)",
            "sales.mas:26: error: DEFINE GROSS_AMOUNT: functions are not supported yet (ABS)",
        ),
        (
            "sales.mas",
            "DEFINE GROSS_AMOUNT/P15.2CM",
            "DEFINE GROSS_AMOUNT/A15",
            "sales.mas:26: error: DEFINE GROSS_AMOUNT has format A15 (alphanumeric),"
            " but its value is a number",
        ),
        (
            "sales.mas",
            "FIELDNAME=CHANNEL,",
            "FIELDNAME=TOTAL,",
            "sales.mas:11: error: TOTAL is a word of the report language,"
            " so it cannot be used as a name",
        ),
        (
            "sales.mas",
            "DEFINE MARGIN",
            "DEFINE AMOUNT",
            "sales.mas:28: error: AMOUNT is already defined on line 18",
        ),
    ],
)
def test_one_mistake_gives_one_problem(
    catalog_copy: Path, file: str, old: str, new: str, expected: str
) -> None:
    replace(catalog_copy / file, old, new)
    assert problems(catalog_copy) == [expected]


PARENT_CHILD_MAS = """\
FILENAME=ITEMS, SUFFIX=SQLITE, $
SEGNAME=PRODUCTS, SEGTYPE=S0, $
  FIELDNAME=PROD_ID, ALIAS=prod_id, USAGE=I6, ACTUAL=I4, $
  FIELDNAME=PROD_NAME, ALIAS=prod_name, USAGE=A60, ACTUAL=A60V, $
SEGNAME=STOCK, PARENT=PRODUCTS, SEGTYPE=S0, $
  FIELDNAME=STOCK_PROD, ALIAS=prod_id, USAGE=I6, ACTUAL=I4, $
  FIELDNAME=QTY, ALIAS=qty_on_hand, USAGE=I6, ACTUAL=I4, $
  DEFINE DOUBLE_QTY/I6 = QTY * 2 + PRODUCTS.PROD_ID; $
"""
PARENT_CHILD_ACX = """\
SEGNAME=PRODUCTS, TABLENAME=products, CONNECTION=SQLITE_OPS, KEYS=1, $
SEGNAME=STOCK, TABLENAME=stock, CONNECTION=SQLITE_OPS, KEYFLD=PROD_ID, IXFLD=STOCK_PROD, $
"""


@pytest.mark.parametrize(
    ("old", "new", "expected"),
    [
        ("", "", None),
        ("PARENT=PRODUCTS, ", "", "segment STOCK needs a PARENT"),
        ("PARENT=PRODUCTS", "PARENT=PRODUCT", "PARENT=PRODUCT of segment STOCK is not an earlier"),
        (", KEYFLD=PROD_ID, IXFLD=STOCK_PROD", "", "segment STOCK needs KEYFLD"),
        ("KEYFLD=PROD_ID", "KEYFLD=PRODUCT", "KEYFLD: PRODUCT is not a field in segment PRODUCTS"),
        ("IXFLD=STOCK_PROD", "IXFLD=PROD_ID", "IXFLD: PROD_ID is not a field in segment STOCK"),
        ("KEYFLD=PROD_ID", "KEYFLD=PROD_NAME", "cannot join PROD_NAME (alphanumeric) to"),
        ("SEGNAME=STOCK, TABLENAME", "SEGNAME=STOK, TABLENAME", "no entry for segment STOCK"),
    ],
)
def test_parent_and_child_segments(
    catalog_copy: Path, old: str, new: str, expected: str | None
) -> None:
    (catalog_copy / "items.mas").write_text(
        PARENT_CHILD_MAS.replace(old, new) if old else PARENT_CHILD_MAS
    )
    (catalog_copy / "items.acx").write_text(
        PARENT_CHILD_ACX.replace(old, new) if old else PARENT_CHILD_ACX
    )
    found = load_catalog(catalog_copy).problems
    if expected is None:
        assert found == []
    else:
        assert expected in found[0].message


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ('[X]\ntype = "oracle"', "type must be one of"),
        ('[X]\ntype = "duckdb"', "'path' is required"),
        ('[X]\ntype = "sqlite"\npath = "a"\npassword = "b"', "'password' is not a setting"),
        ('x = 1\n[Y]\ntype = "sqlite"\npath = "a"', "'x' is outside any"),
        ("[X", "cannot be read"),
    ],
)
def test_bad_connections_file(tmp_path: Path, text: str, message: str) -> None:
    (tmp_path / "connections.toml").write_text(text)
    [problem] = load_catalog(tmp_path).problems
    assert message in problem.message


def test_connection_paths_are_relative_to_the_file(catalog_copy: Path) -> None:
    connection = load_catalog(catalog_copy).connections["DUCK_DW"]
    expected = catalog_copy.parent / ".sandbox" / "warehouse.duckdb"
    assert connection.settings["path"] == str(expected.resolve())
