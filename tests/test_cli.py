from pathlib import Path

import pytest

from dsl_engine.cli import main

from .conftest import replace

Capture = pytest.CaptureFixture[str]


def test_list(catalog_copy: Path, capsys: Capture) -> None:
    (catalog_copy / "store.acx").unlink()
    assert main(["--catalog", str(catalog_copy), "list"]) == 0
    lines = {line.split()[0]: line.split() for line in capsys.readouterr().out.splitlines() if line}
    assert lines["SALES"] == [
        "SALES", "sales.mas", "sales.acx", "DUCKDB", "DUCK_DW:sales", "11", "2", "ok",
    ]  # fmt: skip
    assert lines["STORE"][2:4] == ["(missing)", "POSTGRES"]
    assert lines["STORE"][-2:] == ["1", "error"]


def test_show(catalog_copy: Path, capsys: Capture) -> None:
    assert main(["--catalog", str(catalog_copy), "show", "Stock"]) == 0
    output = capsys.readouterr().out
    assert "STOCK - Stock on hand, per store and product" in output
    assert "Source: SQLITE_OPS, stock" in output
    assert "REORDER_FLAG/A1 = IF QTY_ON_HAND LE REORDER_LEVEL THEN 'Y' ELSE 'N'" in output


def test_show_unknown_file(catalog_copy: Path, capsys: Capture) -> None:
    assert main(["--catalog", str(catalog_copy), "show", "orders"]) == 2
    assert "no file named ORDERS (available: CUSTOMERS," in capsys.readouterr().err


def test_check(catalog_copy: Path, capsys: Capture) -> None:
    command = ["--catalog", str(catalog_copy), "check"]
    assert main(command) == 0
    assert capsys.readouterr().out == "6 files checked: 0 errors, 0 warnings\n"

    replace(catalog_copy / "sales.mas", "USAGE=A8", "USAGE=B8")
    assert main(command) == 1
    assert "sales.mas:10: error: field CHANNEL: USAGE B8" in capsys.readouterr().out


def test_check_live(live_catalog: Path, capsys: Capture) -> None:
    assert main(["--catalog", str(live_catalog), "check", "--live"]) == 0
    assert "6 files checked against their sources: 0 errors" in capsys.readouterr().out


def test_missing_catalog(tmp_path: Path, capsys: Capture) -> None:
    assert main(["--catalog", str(tmp_path / "nowhere"), "list"]) == 2
    assert "catalog directory not found" in capsys.readouterr().err
