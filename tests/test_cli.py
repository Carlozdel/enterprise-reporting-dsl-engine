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
        "SALES", "sales.mas", "sales.acx", "DUCKDB", "DUCK_DW:sales", "12", "5", "ok",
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
    assert main(["--catalog", str(catalog_copy), "show", "receipts"]) == 2
    assert "no file named RECEIPTS (available: CUSTOMERS," in capsys.readouterr().err


def test_check(catalog_copy: Path, capsys: Capture) -> None:
    command = ["--catalog", str(catalog_copy), "check"]
    assert main(command) == 0
    assert capsys.readouterr().out == "7 files checked: 0 errors, 0 warnings\n"

    replace(catalog_copy / "sales.mas", "USAGE=A8", "USAGE=B8")
    assert main(command) == 1
    assert "sales.mas:11: error: field CHANNEL: USAGE B8" in capsys.readouterr().out


def test_check_live(live_catalog: Path, capsys: Capture) -> None:
    assert main(["--catalog", str(live_catalog), "check", "--live"]) == 0
    assert "7 files checked against their sources: 0 errors" in capsys.readouterr().out


def test_missing_catalog(tmp_path: Path, capsys: Capture) -> None:
    assert main(["--catalog", str(tmp_path / "nowhere"), "list"]) == 2
    assert "catalog directory not found" in capsys.readouterr().err


def test_run(live_catalog: Path, tmp_path: Path, capsys: Capture) -> None:
    report = tmp_path / "report.fex"
    report.write_text(
        "TABLE FILE STORE\nPRINT STORE_NAME\nBY STORE_ID\nWHERE STORE_ID LE 2\nEND\n"
        "TABLE FILE STORE\nPRINT STORE_NAME\nWHERE STORE_ID GT 9999\nEND\n"
    )
    assert main(["--catalog", str(live_catalog), "run", str(report)]) == 0
    output = capsys.readouterr()
    assert output.out == (
        "Store\n   ID  Store\n-----  ----------\n    1  Store 0001\n    2  Store 0002\n\n"
    )
    assert "STORE: 2 lines" in output.err
    assert "STORE: 0 lines" in output.err


def test_run_sql(catalog_copy: Path, tmp_path: Path, capsys: Capture) -> None:
    report = tmp_path / "report.fex"
    report.write_text("TABLE FILE STORE\nSUM SQ_FEET\nBY REGION\nEND\n")
    # No source is running for this catalog, and none is needed.
    assert main(["--catalog", str(catalog_copy), "run", "--sql", str(report)]) == 0
    output = capsys.readouterr().out
    assert output.startswith("-- STORE: PG_CRM (postgres)\nSELECT\n")
    assert 'SUM("sq_feet") AS "SQ_FEET"' in output


def test_run_reports_mistakes_and_runs_nothing(
    live_catalog: Path, tmp_path: Path, capsys: Capture
) -> None:
    report = tmp_path / "report.fex"
    report.write_text("TABLE FILE STORE\nPRINT *\nEND\nTABLE FILE STORE\nPRINT REGIN\nEND\n")
    assert main(["--catalog", str(live_catalog), "run", str(report)]) == 1
    output = capsys.readouterr()
    assert output.out == ""
    assert output.err == (
        f"{report}:5: error: REGIN is not a field in STORE; did you mean REGION?\n"
    )


def test_run_without_a_usable_report(catalog_copy: Path, tmp_path: Path, capsys: Capture) -> None:
    empty = tmp_path / "empty.fex"
    empty.write_text("-* nothing yet\n")
    assert main(["--catalog", str(catalog_copy), "run", str(empty)]) == 1
    assert "there is no TABLE FILE request" in capsys.readouterr().err
    assert main(["--catalog", str(catalog_copy), "run", str(tmp_path / "none.fex")]) == 2
    assert "No such file" in capsys.readouterr().err


def test_run_when_the_source_is_down(catalog_copy: Path, tmp_path: Path, capsys: Capture) -> None:
    replace(catalog_copy / "connections.toml", "25432", "1")
    report = tmp_path / "report.fex"
    report.write_text("TABLE FILE STORE\nPRINT *\nEND\n")
    assert main(["--catalog", str(catalog_copy), "run", str(report)]) == 1
    assert "dsl: cannot connect to PG_CRM" in capsys.readouterr().err
