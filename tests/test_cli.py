from collections.abc import Iterator
from pathlib import Path

import pytest

from dsl_engine.cli import main
from dsl_engine.planner import Plan
from dsl_engine.sources import SourceError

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


GOOD = "TABLE FILE STORE\nPRINT STORE_NAME\nWHERE STORE_ID EQ 1\nEND\n"
GOOD_OUTPUT = "Store\n----------\nStore 0001\n"


def run_text(catalog: Path, tmp_path: Path, text: str, *options: str) -> int:
    (tmp_path / "report.fex").write_text(text)
    return main(["--catalog", str(catalog), "run", *options, str(tmp_path / "report.fex")])


def test_run_stops_at_the_first_bad_request(
    live_catalog: Path, tmp_path: Path, capsys: Capture
) -> None:
    bad = "TABLE FILE STORE\nPRINT REGIN\nBY STORE\nEND\n"
    also_bad = "TABLE FILE NOWHERE\nPRINT X\nEND\n"
    assert run_text(live_catalog, tmp_path, GOOD + bad + GOOD + also_bad) == 1
    output = capsys.readouterr()
    # The one before it is printed. The ones after it are not run, and not even checked.
    assert output.out == GOOD_OUTPUT
    summary, *errors = output.err.strip().splitlines()
    report = tmp_path / "report.fex"
    assert summary.startswith("STORE: 1 line, ")
    assert errors == [
        f"{report}:6: error: REGIN is not a field in STORE; did you mean REGION?",
        f"{report}:7: error: STORE is not a field in STORE; did you mean STORE_ID?",
        "dsl: stopped at line 5; 1 of 4 requests completed",
    ]


def test_run_using_fields_after_clear(live_catalog: Path, tmp_path: Path, capsys: Capture) -> None:
    define = "DEFINE FILE STORE\nLABEL/A5 = 'x';\nEND\n"
    table = "TABLE FILE STORE\nPRINT LABEL\nWHERE STORE_ID EQ 1\nEND\n"
    for clear in ("DEFINE FILE STORE CLEAR\nEND\n", "DEFINE FILE * CLEAR\nEND\n"):
        assert run_text(live_catalog, tmp_path, define + table + clear + table) == 1
        output = capsys.readouterr()
        assert output.out == "LABEL\n-----\nx\n"
        assert ":11: error: LABEL is not a field in STORE" in output.err
        assert "dsl: stopped at line 10; 1 of 2 requests completed" in output.err


def test_run_stops_at_a_bad_define_file(
    live_catalog: Path, tmp_path: Path, capsys: Capture
) -> None:
    # Even though the last request does not use the field.
    define = "DEFINE FILE STORE\nX/I5 = NOTHING;\nEND\n"
    assert run_text(live_catalog, tmp_path, GOOD + define + GOOD) == 1
    output = capsys.readouterr()
    assert output.out == GOOD_OUTPUT
    assert "dsl: stopped at line 5; 1 of 2 requests completed" in output.err


def test_run_nothing_when_the_file_cannot_be_read_to_the_end(
    live_catalog: Path, tmp_path: Path, capsys: Capture
) -> None:
    assert run_text(live_catalog, tmp_path, GOOD + "TABLE FILE STORE\nPRINT REGION\n") == 1
    output = capsys.readouterr()
    assert output.out == ""
    assert ":6: error: the request is not closed with END" in output.err
    assert "dsl: nothing ran" in output.err


def test_run_stops_when_a_source_fails(live_catalog: Path, tmp_path: Path, capsys: Capture) -> None:
    replace(live_catalog / "connections.toml", "operations.sqlite", "gone.sqlite")
    stock = "TABLE FILE STOCK\nPRINT *\nEND\n"
    assert run_text(live_catalog, tmp_path, GOOD + stock + GOOD) == 1
    output = capsys.readouterr()
    assert output.out == GOOD_OUTPUT + "\n"
    assert ":5: error: cannot open SQLITE_OPS" in output.err
    assert "dsl: stopped at line 5; 1 of 3 requests completed" in output.err


def test_run_says_so_when_a_report_breaks_off(
    live_catalog: Path, tmp_path: Path, capsys: Capture, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(plan: Plan) -> Iterator[tuple[str]]:
        for number in range(3_000):
            yield (f"Store {number}",)
        raise SourceError("PG_CRM: the connection was lost")

    monkeypatch.setattr("dsl_engine.cli.run_plan", broken)
    assert run_text(live_catalog, tmp_path, GOOD + GOOD) == 1
    error = capsys.readouterr().err
    assert "the connection was lost (the report above is incomplete)" in error
    assert "dsl: stopped at line 1; 0 of 2 requests completed" in error


def test_sql_mentions_compute(catalog_copy: Path, tmp_path: Path, capsys: Capture) -> None:
    text = "TABLE FILE STORE\nSUM SQ_FEET COMPUTE X = 1; Y = LAST X;\nEND\n"
    assert run_text(catalog_copy, tmp_path, text, "--sql") == 0
    output = capsys.readouterr().out
    assert output.endswith(";\n-- COMPUTE, on the lines this returns: X, Y\n")


def test_sql_stops_at_the_first_bad_request_too(
    catalog_copy: Path, tmp_path: Path, capsys: Capture
) -> None:
    bad = "TABLE FILE STORE\nPRINT REGIN\nEND\n"
    assert run_text(catalog_copy, tmp_path, GOOD + bad + GOOD, "--sql") == 1
    output = capsys.readouterr()
    assert output.out.count("SELECT") == 1
    assert "dsl: stopped at line 5; 1 of 3 requests translated" in output.err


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
    assert ":1: error: cannot connect to PG_CRM" in capsys.readouterr().err
