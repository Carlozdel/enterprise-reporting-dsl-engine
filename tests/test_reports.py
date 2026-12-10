"""Whole reports against the sandbox, checked against totals worked out separately."""

from collections import defaultdict
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any

import pytest

from dsl_engine.calculate import CalculationError
from dsl_engine.catalog import load_catalog
from dsl_engine.cli import main
from dsl_engine.execute import run_plan
from dsl_engine.planner import ReportErrors
from sandbox.company import PROJECT
from sandbox.data import Company

from .conftest import CATALOG, TEST_SALES, plan_report, replace

# By name, so that reports somebody is still working on do not count as failures.
EXAMPLES = [
    "large_sales",
    "monthly_trend",
    "orders_by_status",
    "sales_by_size",
    "sales_by_year",
    "stock_to_reorder",
    "vendors_by_country",
]


def run(catalog: Path, report: str) -> list[tuple[Any, ...]]:
    [plan] = plan_report(report, load_catalog(catalog))
    return list(run_plan(plan))


def test_sales_by_year_and_channel(live_catalog: Path) -> None:
    expected: dict[tuple[int, str], list[Any]] = defaultdict(lambda: [0, Decimal(0), Decimal(0)])
    customers: dict[tuple[int, str], set[int]] = defaultdict(set)
    for _, sales in Company(TEST_SALES).order_batches():
        for row in sales.to_pylist():
            key = (row["sale_date"].year, row["channel"])
            expected[key][0] += row["quantity"]
            expected[key][1] += row["amount"]
            expected[key][2] += row["amount"] - row["quantity"] * row["unit_cost"]
            if row["cust_id"]:
                customers[key].add(row["cust_id"])

    rows = run(
        live_catalog,
        "TABLE FILE SALES SUM QUANTITY AMOUNT MARGIN CNT.DST.CUST_ID BY SALE_YEAR BY CHANNEL END",
    )
    assert [(year.year, channel, *rest) for year, channel, *rest in rows] == [
        (*key, *expected[key], len(customers[key])) for key in sorted(expected)
    ]


def test_define_file_totals(live_catalog: Path) -> None:
    """The calculations of reports/sales_by_size.fex, against the same thing in Python."""
    cent = Decimal("0.01")
    expected: dict[str, list[Any]] = defaultdict(lambda: [0, Decimal(0), Decimal(0)])
    for _, sales in Company(TEST_SALES).order_batches():
        for row in sales.to_pylist():
            if row["sale_date"].year != 2025:
                continue
            amount = row["amount"]
            size = next(
                (name for limit, name in ((0, "RETURN"), (100, "SMALL"), (1000, "MEDIUM"))
                 if amount < limit),
                "LARGE",
            )  # fmt: skip
            rate = Decimal("0.020") if row["channel"] == "STORE" else Decimal("0.005")
            commission = (amount * rate).quantize(cent, ROUND_HALF_UP)
            expected[size][0] += 1
            expected[size][1] += commission
            expected[size][2] += amount - row["quantity"] * row["unit_cost"] - commission

    text = (PROJECT / "reports" / "sales_by_size.fex").read_text()
    first, _ = plan_report(text, load_catalog(live_catalog))
    assert [
        (size, n, commission, profit) for size, n, _, commission, profit in run_plan(first)
    ] == [(size, *expected[size]) for size in sorted(expected)]


def columns(*statements: str) -> list[str]:
    """The headings of each request that follows some DEFINE FILEs."""
    plans = plan_report(" ".join(statements), load_catalog(CATALOG))
    return [" ".join(word for c in plan.columns for word in c.title) for plan in plans]


A, B = "DEFINE FILE SALES A/I5 = 1; END", "DEFINE FILE SALES B/I5 = 2; END"
ADD_B = "DEFINE FILE SALES ADD B/I5 = A + 1; END"
PRINT_A, PRINT_B = "TABLE FILE SALES PRINT A END", "TABLE FILE SALES PRINT B END"


def test_definitions_last_until_replaced() -> None:
    assert columns(A, PRINT_A, PRINT_A, B, PRINT_B) == ["A", "A", "B"]
    assert columns(A, ADD_B, PRINT_A, PRINT_B) == ["A", "B"]
    assert columns("DEFINE FILE SALES ADD A/I5 = 1; END", PRINT_A) == ["A"]
    # Another file's definitions are its own.
    assert columns(A, "DEFINE FILE STORE A/I5 = 1; END", PRINT_A) == ["A"]


@pytest.mark.parametrize(
    "statements",
    [
        (A, B, PRINT_A),
        (A, "DEFINE FILE SALES CLEAR END", PRINT_A),
        (A, "DEFINE FILE * CLEAR END", PRINT_A),
        (A, "DEFINE FILE SALES END", PRINT_A),
        (PRINT_A, A),
        ("DEFINE FILE STORE A/I5 = 1; END", PRINT_A),
    ],
)
def test_definitions_that_are_gone_or_not_there_yet(statements: tuple[str, ...]) -> None:
    with pytest.raises(ReportErrors, match="^A is not a field in SALES$"):
        columns(*statements)


@pytest.mark.parametrize(
    ("definition", "message"),
    [
        ("X/I5 = AMOUT;", "AMOUT is not a field in SALES; did you mean AMOUNT?"),
        ("X/I5 = Y; Y/I5 = 1;", "Y is used here, but defined only further down"),
        ("X/I5 = X + 1;", "X is not a field in SALES"),
        ("X = CHANNEL;", "DEFINE X is text, so it needs a format, such as /A20"),
        ("X = SALE_DATE;", "DEFINE X is a date, so it needs a format, such as /YYMD"),
        ("X/A5 = AMOUNT;", "DEFINE X has format A5 (alphanumeric), but its value is a number"),
        ("X/Q5 = 1;", "DEFINE X: USAGE Q5 is not a supported format"),
        ("X/I5 = AMOUNT GT 5;", "expected a value, but this is a condition"),
        ("X = QUANTITY;" + "X = X + X * X;" * 40, "DEFINE X is too large"),
        ("X = QUANTITY;" + "X = X + 1;" * 500, "too many steps inside each other"),
    ],
)
def test_mistakes_in_a_definition_are_reported_once(definition: str, message: str) -> None:
    # X is used all over the request, and in another definition, without adding to the noise.
    [error] = errors(
        f"DEFINE FILE SALES {definition} Z/D9.2 = X; END"
        " TABLE FILE SALES SUM Z BY X WHERE X GT 1 END"
    )
    assert message in error


@pytest.mark.parametrize("steps", [250, 400, 2_000])
def test_a_deep_calculation_in_a_request(
    steps: int, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    report = tmp_path / "deep.fex"
    report.write_text(f"TABLE FILE SALES PRINT AMOUNT WHERE {'QUANTITY + ' * steps} 1 GT 5 END")
    assert main(["--catalog", str(CATALOG), "run", str(report)]) == 1
    assert "too many steps inside each other" in capsys.readouterr().err


def test_definitions_alone_are_not_a_report(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    report = tmp_path / "only.fex"
    report.write_text(A)
    assert main(["--catalog", str(CATALOG), "run", str(report)]) == 1
    assert "there is no TABLE FILE request" in capsys.readouterr().err


def test_monthly_trend(live_catalog: Path) -> None:
    """The calculations of reports/monthly_trend.fex, against the same thing in Python."""
    amounts: dict[date, Decimal] = defaultdict(Decimal)
    margins: dict[date, Decimal] = defaultdict(Decimal)
    for _, sales in Company(TEST_SALES).order_batches():
        for row in sales.to_pylist():
            if row["sale_date"].year >= 2024:
                month = row["sale_date"].replace(day=1)
                amounts[month] += row["amount"]
                margins[month] += row["amount"] - row["quantity"] * row["unit_cost"]

    expected = []
    before = None
    for month in sorted(amounts):
        amount = amounts[month]
        change = amount - before if before is not None else Decimal(0)
        so_far = sum(a for m, a in amounts.items() if m.year == month.year and m <= month)
        expected.append(
            (
                month.replace(month=1),
                month,
                amount,
                margins[month],
                pytest.approx(float(margins[month] / amount * 100)),
                change,
                pytest.approx(float(change / before * 100) if before else 0),
                so_far,
            )
        )
        before = amount

    text = (PROJECT / "reports" / "monthly_trend.fex").read_text()
    [plan] = plan_report(text, load_catalog(live_catalog))
    assert list(run_plan(plan)) == expected


@pytest.mark.parametrize(
    ("body", "message"),
    [
        (
            "SUM AMOUNT COMPUTE X = X + 1;",
            "X has no value yet; LAST X is the one on the line",
        ),
        (
            "SUM AMOUNT COMPUTE X = Y; Y = 1;",
            "Y is calculated only further down; LAST Y would",
        ),
        ("SUM AMOUNT COMPUTE X = AMOUT; Y = X; Z = LAST X;", "AMOUT is not a field in SALES"),
        ("SUM AMOUNT COMPUTE X/Q5 = 1; Y = X;", "COMPUTE X: USAGE Q5 is not a supported format"),
        ("SUM AMOUNT COMPUTE X = CHANNEL; BY CHANNEL", "COMPUTE X is text, so it needs a format"),
        (
            "SUM AMOUNT COMPUTE X/A5 = CHANNEL;",
            "cannot add up CHANNEL, which is text; use it in BY",
        ),
        ("SUM AMOUNT COMPUTE X/A5 = AMOUNT;", "COMPUTE X has format A5 (alphanumeric), but its"),
        ("PRINT COMPUTE X = AVE.AMOUNT;", "AVE. needs SUM"),
        ("COMPUTE X = 1;", "the request has no PRINT or SUM"),
        ("SUM AMOUNT COMPUTE X = 1; BY X", "X comes from COMPUTE, which works on the finished"),
        ("SUM AMOUNT COMPUTE X = 1; WHERE X GT 1", "X comes from COMPUTE, which works on the fin"),
        ("PRINT AMOUNT WHERE LAST AMOUNT GT 1", "LAST works only in COMPUTE"),
    ],
)
def test_mistakes_with_compute(body: str, message: str) -> None:
    [error] = errors(f"TABLE FILE SALES {body} END")
    assert message in error


def test_last_is_not_for_define() -> None:
    [error] = errors("DEFINE FILE SALES X = LAST AMOUNT; END TABLE FILE SALES SUM X END")
    assert "LAST works only in COMPUTE" in error


def test_a_result_that_grows_too_large(live_catalog: Path) -> None:
    for kind in ("I9", "P15.2"):
        report = f"TABLE FILE STORE PRINT COMPUTE X/{kind} = LAST X * LAST X + 3; END"
        with pytest.raises(CalculationError, match="COMPUTE X: the result is too large"):
            run(live_catalog, report)


def test_two_databases_give_the_same_totals(live_catalog: Path) -> None:
    in_duckdb = run(live_catalog, "TABLE FILE SALES SUM AMOUNT CNT.SALE_ID BY SALE_MONTH END")
    in_postgres = run(
        live_catalog,
        "TABLE FILE ORDERS SUM ORDER_TOTAL LINE_COUNT BY ORDER_MONTH"
        " WHERE STATUS NE 'CANCELLED' END",
    )
    assert len(in_duckdb) == 60
    assert in_duckdb == in_postgres


@pytest.mark.parametrize("name", EXAMPLES)
def test_example_reports(name: str, live_catalog: Path, capsys: pytest.CaptureFixture[str]) -> None:
    report = PROJECT / "reports" / f"{name}.fex"
    assert main(["--catalog", str(live_catalog), "run", str(report)]) == 0
    output = capsys.readouterr()
    assert "lines, " in output.err or "line, " in output.err
    assert "Traceback" not in output.err


def errors(report: str, catalog: Path = CATALOG) -> list[str]:
    with pytest.raises(ReportErrors) as caught:
        plan_report(report, load_catalog(catalog))
    return [f"{error.line}: {error}" for error in caught.value.errors]


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ("PRINT AMOUT", "AMOUT is not a field in SALES; did you mean AMOUNT?"),
        ("SUM AMOUNT BY REGION", "REGION is not a field in SALES"),
        ("BY CHANNEL", "the request has no PRINT or SUM"),
        ("SUM AMOUNT PRINT CHANNEL", "only one PRINT or SUM"),
        ("SUM CHANNEL", "cannot add up CHANNEL, which is text; use it in BY"),
        ("SUM SALE_DATE", "cannot add up SALE_DATE, which is a date"),
        ("SUM *", "SUM needs field names"),
        ("PRINT AVE.AMOUNT", "AVE. needs SUM"),
        ("SUM PCT.AMOUNT", "the prefix PCT. is not supported yet"),
        ("PRINT AMOUNT/Q5", "USAGE Q5 is not a supported format"),
        ("PRINT AMOUNT/YYMD", "AMOUNT is a number; format YYMD cannot show it"),
        ("PRINT SALE_YEAR/YYMD", "SALE_YEAR has format YY; it has no more detail for YYMD"),
        ("PRINT */D5", "* cannot have a format"),
        ("PRINT AMOUNT WHERE CHANNEL EQ 5", "CHANNEL (text) with 5 (a number); write '5' in"),
        ("PRINT AMOUNT WHERE AMOUNT GT '5'", "numbers are written without quotes"),
        ("PRINT AMOUNT WHERE SALE_DATE GT '2024-13-01'", "write it like '2024/12/31'"),
        ("PRINT AMOUNT WHERE SALE_QUARTER EQ 'x'", "write it like '2024 Q4'"),
        ("PRINT AMOUNT WHERE AMOUNT", "expected a condition, but AMOUNT is a value"),
        ("PRINT AMOUNT WHERE AMOUNT LIKE '5%'", "LIKE needs text, but AMOUNT is a number"),
        ("PRINT AMOUNT WHERE ABS(AMOUNT) GT 5", "functions are not supported yet (ABS)"),
        ("PRINT AMOUNT WHERE SALE_DATE * 2 GT 5", "* needs a number, but SALE_DATE is a date"),
        ("PRINT AMOUNT WHERE RECORDLIMIT GT 5", "write it as: WHERE RECORDLIMIT EQ 100"),
        ("PRINT AMOUNT WHERE RECORDLIMIT EQ 0", "RECORDLIMIT must be a whole number above 0"),
    ],
)
def test_mistakes_in_a_request(body: str, message: str) -> None:
    [error] = errors(f"TABLE FILE SALES {body} END")
    assert message in error


def test_every_mistake_is_reported_on_its_line() -> None:
    report = "TABLE FILE SALES\nSUM AMOUT\nBY CHANEL\nWHERE STORE EQ 5\nEND"
    assert [error[:2] for error in errors(report)] == ["2:", "3:", "4:"]


def test_no_far_fetched_suggestions() -> None:
    assert errors("TABLE FILE SALES SUM AMOUNT BY REGION END") == [
        "1: REGION is not a field in SALES"
    ]


def test_unknown_file() -> None:
    [error] = errors("TABLE FILE SALE PRINT X END")
    assert "there is no file SALE in the catalog (available: CUSTOMERS, ORDERS," in error


def test_file_with_errors_is_not_used(catalog_copy: Path) -> None:
    replace(catalog_copy / "sales.mas", "USAGE=A8", "USAGE=B8")
    [error] = errors("TABLE FILE SALES PRINT AMOUNT END", catalog_copy)
    assert "the catalog files of SALES have errors; run: dsl check" in error


def test_only_one_segment_at_a_time(live_catalog: Path) -> None:
    (live_catalog / "items.mas").write_text(
        "FILENAME=ITEMS, SUFFIX=SQLITE, $\n"
        "SEGNAME=PRODUCTS, $\nFIELD=PROD_ID, prod_id, I6, I4, $\n"
        "FIELD=NAME, prod_name, A60, A60, $\n"
        "SEGNAME=STOCK, PARENT=PRODUCTS, $\nFIELD=PROD_ID, prod_id, I6, I4, $\n"
        "FIELD=QTY, qty_on_hand, I9, I4, $\n"
    )
    (live_catalog / "items.acx").write_text(
        "SEGNAME=PRODUCTS, TABLENAME=products, CONNECTION=SQLITE_OPS, KEYS=1, $\n"
        "SEGNAME=STOCK, TABLENAME=stock, CONNECTION=SQLITE_OPS, KEYFLD=PROD_ID, IXFLD=PROD_ID, $\n"
    )
    rows = run(live_catalog, "TABLE FILE ITEMS SUM QTY BY STOCK.PROD_ID WHERE QTY GT 0 END")
    assert len(rows) > 10
    [error] = errors("TABLE FILE ITEMS SUM QTY BY NAME END", live_catalog)
    assert "several segments (PRODUCTS, STOCK)" in error
    [error] = errors("TABLE FILE ITEMS PRINT PROD_ID END", live_catalog)
    assert "write PRODUCTS.PROD_ID or STOCK.PROD_ID" in error
