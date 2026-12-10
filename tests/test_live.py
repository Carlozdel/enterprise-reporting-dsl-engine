"""Comparing the catalog with real data sources."""

from pathlib import Path

import pytest

from dsl_engine.catalog import load_catalog
from dsl_engine.catalog.live import check_sources
from sandbox.company import Sandbox

from .conftest import replace


def live_problems(path: Path) -> list[str]:
    catalog = load_catalog(path)
    assert [p for p in catalog.problems if p.severity == "error"] == []
    return [str(p).removeprefix(f"{path}/") for p in check_sources(catalog)]


def test_catalog_matches_the_sandbox(live_catalog: Path) -> None:
    assert live_problems(live_catalog) == []


@pytest.mark.parametrize(
    ("file", "old", "new", "expected"),
    [
        # DuckDB
        ("sales.mas", "ALIAS=channel", "ALIAS=chanel", "sales has no column chanel (it has:"),
        (
            "sales.mas",
            "ALIAS=sale_id,    USAGE=I9,      ACTUAL=I4",
            "ALIAS=sale_id, USAGE=I9, ACTUAL=I2",
            "column sale_id is INTEGER, which does not fit in ACTUAL=I2",
        ),
        (
            "sales.mas",
            "USAGE=P11.2C,  ACTUAL=P6,   TITLE='Unit,Cost'",
            "USAGE=P11.1C, ACTUAL=P6, TITLE='Unit,Cost'",
            "column unit_cost has 2 decimal places, but USAGE=P11.1C shows 1",
        ),
        ("sales.acx", "TABLENAME=sales", "TABLENAME=sale", "table sale does not exist in DUCK_DW"),
        # PostgreSQL
        ("store.mas", "ALIAS=region", "ALIAS=Region", "public.store has no column Region"),
        (
            "store.mas",
            "USAGE=A40,  ACTUAL=A40V, TITLE='Store'",
            "USAGE=A30, ACTUAL=A30V, TITLE='Store'",
            "column store_name is character varying(40), which does not fit in ACTUAL=A30V",
        ),
        (
            "customers.mas",
            "ACTUAL=P6",
            "ACTUAL=P5",
            "column credit_limit is numeric(10,2), which does not fit in ACTUAL=P5 (9 digits)",
        ),
        (
            "customers.mas",
            "ACTUAL=A80V, MISSING=ON",
            "ACTUAL=A80V",
            "column email can be null, but the field does not have MISSING=ON",
        ),
        (
            "store.acx",
            "public.store",
            "crm.store",
            "table crm.store does not exist in PG_CRM",
        ),
        # SQLite
        (
            "products.mas",
            "USAGE=YYMD,   ACTUAL=DATE",
            "USAGE=A10, ACTUAL=A10",
            "column launch_date is DATE, which does not match ACTUAL=A10",
        ),
        ("stock.acx", "TABLENAME=stock", "TABLENAME=stocks", "table stocks does not exist"),
        # REST
        ("vendors.mas", "contact_email", "email", "the API's records have no 'email' (they have:"),
        (
            "vendors.mas",
            "USAGE=A60,    ACTUAL=A60V",
            "USAGE=I9, ACTUAL=I4",
            "which does not match ACTUAL=I4",
        ),
        (
            "vendors.mas",
            "ACTUAL=A80V,   MISSING=ON",
            "ACTUAL=A80V",
            "the API returned a null, but the field does not have MISSING=ON",
        ),
        ("vendors.acx", "TABLENAME=vendors", "TABLENAME=suppliers", "/v1/suppliers answered 404"),
    ],
)
def test_drift_between_catalog_and_source(
    live_catalog: Path, file: str, old: str, new: str, expected: str
) -> None:
    replace(live_catalog / file, old, new)
    [problem] = live_problems(live_catalog)
    assert problem.startswith(f"{file}:")
    assert expected in problem


def test_unreachable_source_is_reported_once(live_catalog: Path, sandbox: Sandbox) -> None:
    replace(live_catalog / "connections.toml", str(sandbox.postgres_port), "1")
    replace(live_catalog / "connections.toml", "warehouse.duckdb", "gone.duckdb")
    problems = live_problems(live_catalog)
    assert len(problems) == 2  # CUSTOMERS and STORE share a connection
    assert "cannot connect to PG_CRM" in problems[0]
    assert "cannot open DUCK_DW: no file at" in problems[1]


def test_engine_login_cannot_write(live_catalog: Path) -> None:
    import psycopg

    settings = load_catalog(live_catalog).connections["PG_CRM"].settings
    with psycopg.connect(**settings) as db, pytest.raises(psycopg.errors.InsufficientPrivilege):
        db.execute("DELETE FROM store")
