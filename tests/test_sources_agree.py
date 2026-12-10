"""The same report must give the same answer whatever database the rows are in.

One small table full of awkward values is put in DuckDB, SQLite, PostgreSQL and an API. Every test
runs against all four and compares with an answer worked out by hand.
"""

import sqlite3
from collections.abc import Callable
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import duckdb
import pytest
from pytest_httpserver import HTTPServer

from dsl_engine.catalog import load_catalog
from dsl_engine.execute import run_plan
from sandbox.company import Sandbox

from .conftest import plan_report

COLUMNS = ("id", "qty", "price", "score", "word", "day", "later", "moment")
ROWS: list[tuple[Any, ...]] = [
    (1, 3, "10.50", 1.5, "Apple", "2024-01-31", "2024-02-03", "2024-01-31 08:30:00"),
    (2, 0, "0.00", 0.0, "apple pie", "2024-02-29", None, "2024-02-29 23:59:59"),
    (3, None, "7.25", None, None, "2024-08-15", "2024-08-15", "2024-08-15 00:00:00"),
    (4, -2, "3.33", -2.5, "50% off_x", "2025-12-31", "2026-01-01", "2025-12-31 12:00:00"),
    (5, 2_000_000_000, "99999999.99", 0.1, "it's", "2023-04-01", None, "2023-04-01 00:00:01"),
]
TABLE = """
CREATE TABLE things (
    id {int} NOT NULL PRIMARY KEY, qty {int}, price DECIMAL(10,2) NOT NULL, score {double},
    word VARCHAR(20), day DATE NOT NULL, later DATE, moment TIMESTAMP NOT NULL
)
"""
MASTER = """
FILENAME=THINGS, SUFFIX={suffix}, $
SEGNAME=THINGS, SEGTYPE=S0, $
  FIELDNAME=ID, ALIAS=id, USAGE=I5, ACTUAL=I4, $
  FIELDNAME=QTY, ALIAS=qty, USAGE=I11, ACTUAL=I4, MISSING=ON, $
  FIELDNAME=PRICE, ALIAS=price, USAGE=P12.2, ACTUAL=P6, $
  FIELDNAME=SCORE, ALIAS=score, USAGE=D8.2, ACTUAL=D8, MISSING=ON, $
  FIELDNAME=WORD, ALIAS=word, USAGE=A20, ACTUAL=A20V, MISSING=ON, $
  FIELDNAME=DAY, ALIAS=day, USAGE=YYMD, ACTUAL=DATE, $
  FIELDNAME=LATER, ALIAS=later, USAGE=YYMD, ACTUAL=DATE, MISSING=ON, $
  FIELDNAME=MOMENT, ALIAS=moment, USAGE=HYYMDS, ACTUAL=HYYMDS, $
  FIELDNAME=MOMENT_DAY, ALIAS=moment, USAGE=YYMD, ACTUAL=HYYMDS, $
  FIELDNAME=DAY_MONTH, ALIAS=day, USAGE=YYM, ACTUAL=DATE, $
{defines}
"""

Run = Callable[..., list[tuple[Any, ...]]]


@pytest.fixture(params=["duckdb", "sqlite", "postgres", "rest"])
def run(
    request: pytest.FixtureRequest, tmp_path: Path, sandbox: Sandbox, httpserver: HTTPServer
) -> Run:
    """Runs a report, after adding DEFINEs to the master file or statements before the request."""
    kind = request.param
    if kind == "duckdb":
        path = tmp_path / "things.duckdb"
        with duckdb.connect(str(path)) as duck:
            duck.execute(TABLE.format(int="INTEGER", double="DOUBLE"))
            duck.executemany("INSERT INTO things VALUES (?, ?, ?, ?, ?, ?, ?, ?)", ROWS)
        settings = f'path = "{path}"'
    elif kind == "sqlite":
        path = tmp_path / "things.sqlite"
        lite = sqlite3.connect(path)
        lite.execute(TABLE.format(int="INTEGER", double="DOUBLE"))
        lite.executemany("INSERT INTO things VALUES (?, ?, ?, ?, ?, ?, ?, ?)", ROWS)
        lite.commit()
        lite.close()
        settings = f'path = "{path}"'
    elif kind == "postgres":
        with sandbox.postgres.connect() as db:
            db.execute("DROP TABLE IF EXISTS things")
            db.execute(TABLE.format(int="integer", double="double precision"))
            marks = ", ".join(["%s"] * len(COLUMNS))
            with db.cursor() as cursor:
                cursor.executemany(f"INSERT INTO things VALUES ({marks})", ROWS)
        settings = (
            f'host = "127.0.0.1"\nport = {sandbox.postgres_port}\ndbname = "postgres"\n'
            f'user = "postgres"\npassfile = "{sandbox.postgres.passfile}"'
        )
    else:
        records = [dict(zip(COLUMNS, row, strict=True)) for row in ROWS]
        pages = {"": (records[:2], "/things?page=2"), "page=2": (records[2:], None)}
        for query, (rows, following) in pages.items():
            httpserver.expect_request("/things", query_string=query).respond_with_json(
                {"rows": rows, "more": following}
            )
        settings = f'base_url = "{httpserver.url_for("/")}"\nrecords = "rows"\nnext = "more"'

    catalog = tmp_path / "catalog"
    catalog.mkdir()
    (catalog / "connections.toml").write_text(f'[SOURCE]\ntype = "{kind}"\n{settings}\n')
    (catalog / "things.acx").write_text(
        "SEGNAME=THINGS, TABLENAME=things, CONNECTION=SOURCE, KEYS=ID, $\n"
    )

    def run_report(report: str, defines: str = "", before: str = "") -> list[tuple[Any, ...]]:
        (catalog / "things.mas").write_text(
            MASTER.format(suffix=kind.upper(), defines=defines), encoding="utf-8"
        )
        loaded = load_catalog(catalog)
        assert [str(problem) for problem in loaded.problems] == []
        [plan] = plan_report(f"{before} TABLE FILE THINGS {report} END", loaded)
        return list(run_plan(plan))

    return run_report


def test_print_all(run: Run) -> None:
    rows = run("PRINT *")
    assert rows[0] == (
        1, 3, Decimal("10.50"), 1.5, "Apple", date(2024, 1, 31), date(2024, 2, 3),
        datetime(2024, 1, 31, 8, 30), date(2024, 1, 31), date(2024, 1, 1),
    )  # fmt: skip
    assert [row[0] for row in rows] == [1, 2, 3, 4, 5]
    assert rows[2][1] is rows[2][3] is rows[2][4] is None


@pytest.mark.parametrize("place", ["master", "DEFINE FILE", "COMPUTE"])
@pytest.mark.parametrize(
    ("definition", "expected"),
    [
        # Missing numbers count as 0, and dividing by zero gives 0.
        ("X/I9 = QTY + 1", [4, 1, 1, -1, 2_000_000_001]),
        ("X/D12.4 = PRICE / QTY", [3.5, 0, 0, -1.665, 0.049999999995]),
        # Whole numbers keep their fraction when divided, and lose it when stored as I.
        ("X/D12.2 = QTY / 2", [1.5, 0, 0, -1, 1_000_000_000]),
        ("X/I9 = QTY / 2", [1, 0, 0, -1, 1_000_000_000]),
        ("X/I9 = SCORE", [1, 0, 0, -2, 0]),
        # 4-byte columns must not overflow.
        ("X/P20.0 = QTY * 1000", [3000, 0, 0, -2000, 2_000_000_000_000]),
        ("X/P20.0 = QTY + QTY + QTY", [9, 0, 0, -6, 6_000_000_000]),
        # Decimals are rounded to their format, halves away from zero.
        ("X/P9.1 = PRICE - 0.05", ["10.5", "-0.1", "7.2", "3.3", "99999999.9"]),
        ("X/P9.2 = -PRICE * 2", ["-21.00", "0.00", "-14.50", "-6.66", "-199999999.98"]),
        ("X/P14.2 = (PRICE - 1) * (2 - 1)", ["9.50", "-1.00", "6.25", "2.33", "99999998.99"]),
        ("X/P14.2 = PRICE - (1 - 2)", ["11.50", "1.00", "8.25", "4.33", "100000000.99"]),
        ("X/P9.2 = ID / 200", ["0.01", "0.01", "0.02", "0.02", "0.03"]),
        ("X/I9 = (PRICE + 1.02) * 100", [1152, 102, 827, 435, 10_000_000_101]),
        ("X/I9 = ID / 10 * 30", [3, 6, 9, 12, 15]),
        ("X/P20.0 = 2000000000 * 3 + ID - ID", [6_000_000_000] * 5),
        # Missing text counts as blank; text is cut to its format.
        ("X/A3 = WORD", ["App", "app", "", "50%", "it'"]),
        ("X/A25 = WORD | '!'", ["Apple!", "apple pie!", "!", "50% off_x!", "it's!"]),
        ("X/A9 = 'a  ' || 'b' | 'c  '", ["abc  "] * 5),
        # Conditions
        ("X/A1 = IF QTY GT 0 THEN 'Y' ELSE 'N'", ["Y", "N", "N", "N", "Y"]),
        ("X/A1 = IF QTY IS MISSING THEN 'Y' ELSE 'N'", ["N", "N", "Y", "N", "N"]),
        ("X/A1 = IF ID BETWEEN 2 AND 4 THEN 'Y' ELSE 'N'", ["N", "Y", "Y", "Y", "N"]),
        ("X/A1 = IF QTY EQ 0 THEN 'Y' ELSE 'N'", ["N", "Y", "Y", "N", "N"]),
        (
            "X/A1 = IF NOT (QTY GT 0 AND PRICE GT 50) THEN 'Y' ELSE 'N'",
            ["Y", "Y", "Y", "Y", "N"],
        ),
        (
            "X/I2 = IF ID LE 2 THEN 1 ELSE IF ID EQ 3 THEN 2 ELSE 3",
            [1, 1, 2, 3, 3],
        ),
        (
            "X/P18.4 = IF ID LE 4 THEN QTY * PRICE * PRICE ELSE (ID - 3) * (8.3 - ID)",
            ["330.7500", "0.0000", "0.0000", "-22.1778", "6.6000"],
        ),
        # With MISSING ON, missing only when every field it uses is missing.
        ("X/I9 MISSING ON = QTY + 1", [4, 1, None, -1, 2_000_000_001]),
        ("X/D9.2 MISSING ON = QTY + SCORE", [4.5, 0, None, -4.5, 2_000_000_000.1]),
        ("X/D9.2 MISSING ON = QTY + PRICE", [13.5, 0, 7.25, 1.33, 2_099_999_999.99]),
        # Dates
        ("X/YYM = DAY", ["2024-01-01", "2024-02-01", "2024-08-01", "2025-12-01", "2023-04-01"]),
        ("X/YYQ = DAY", ["2024-01-01", "2024-01-01", "2024-07-01", "2025-10-01", "2023-04-01"]),
        ("X/YY = DAY", ["2024-01-01", "2024-01-01", "2024-01-01", "2025-01-01", "2023-01-01"]),
        ("X/YYMD = MOMENT", ["2024-01-31", "2024-02-29", "2024-08-15", "2025-12-31", "2023-04-01"]),
        (
            "X/YYMD = DAY + 1",
            ["2024-02-01", "2024-03-01", "2024-08-16", "2026-01-01", "2023-04-02"],
        ),
        (
            "X/YYMD = DAY - ID",
            ["2024-01-30", "2024-02-27", "2024-08-12", "2025-12-27", "2023-03-27"],
        ),
        # There is no date that could stand for a missing one, so this stays missing.
        ("X/I5 = LATER - DAY", [3, None, 0, 1, None]),
        (
            "X/A1 = IF DAY GE '2024/08/15' THEN 'Y' ELSE 'N'",
            ["N", "N", "Y", "Y", "N"],
        ),
    ],
)
def test_define(run: Run, definition: str, expected: list[Any], place: str) -> None:
    if place == "master":
        rows = run("PRINT X", defines=f"DEFINE {definition}; $")
    elif place == "COMPUTE":
        rows = run(f"PRINT COMPUTE {definition};")
    else:
        rows = run("PRINT X", before=f"DEFINE FILE THINGS {definition}; END")
    values = [row[0] for row in rows]
    if isinstance(values[0], Decimal):
        expected = [Decimal(value) for value in expected]
    elif isinstance(values[0], date):
        expected = [date.fromisoformat(value) for value in expected]
    elif any(isinstance(value, float) for value in values):
        expected = [value if value is None else pytest.approx(value) for value in expected]
    assert values == expected


def test_define_can_use_another(run: Run) -> None:
    defines = """
    DEFINE GROSS/P15.2 = PRICE * QTY; $
    DEFINE HALF/P15.2 = GROSS / 2; $
    DEFINE BIG/A3 = IF HALF GT 10 THEN 'yes' ELSE 'no'; $
    """
    assert run("PRINT HALF BIG WHERE ID LE 2", defines) == [
        (Decimal("15.75"), "yes"),
        (Decimal("0.00"), "no"),
    ]


def test_define_file_everywhere_in_a_request(run: Run) -> None:
    before = """
    DEFINE FILE THINGS
    YEAR/YY = DAY;
    SIZE/A5 = IF PRICE GE 10 THEN 'big' ELSE 'small';
    DOUBLE/P14.2 = PRICE * 2;
    MORE/P14.2 = DOUBLE + 1;
    ONE/I1 = 1;
    END
    """
    report = "SUM DOUBLE MAX.MORE CNT.ONE BY SIZE BY HIGHEST 1 YEAR WHERE MORE LT 100"
    assert run(report, before=before) == [
        ("big", date(2024, 1, 1), Decimal("21.00"), Decimal("22.00"), 1),
        ("small", date(2025, 1, 1), Decimal("6.66"), Decimal("7.66"), 1),
    ]
    assert run("SUM ONE", before=before) == [(5,)]


def test_define_file_can_replace_a_field(run: Run) -> None:
    defines = "DEFINE TWICE/P14.2 = PRICE * 2; $"
    before = "DEFINE FILE THINGS PRICE/P14.2 = PRICE + 1; PRICE/P14.2 = PRICE * 10; END"
    # Each one builds on the one before. The master's own DEFINE still uses the real field, which
    # can also be reached through its segment.
    rows = run("PRINT PRICE THINGS.PRICE TWICE WHERE PRICE EQ 115", defines, before)
    assert rows == [(Decimal("115.00"), Decimal("10.50"), Decimal("21.00"))]


CONDITIONS = [
    "QTY GT 0",
    "QTY NE 3 OR 0",
    "QTY IS MISSING OR SCORE IS MISSING",
    "SCORE EQ 0.1",
    "PRICE - 3 - 0.33 EQ 0",
    "ID + 0.5 EQ SCORE",
    "ID IN (2, 4) AND QTY LT 0 OR WORD EQ 'it''s'",
    "ID NOT BETWEEN 2 AND 4",
    "NOT (ID EQ 1 OR ID GT 3)",
    "WORD LIKE '_pp%'",
    "WORD LIKE '50%' OR 'it%'",
    "WORD NOT LIKE '%pp%'",
    "WORD CONTAINS '%' OR 'le'",
    "WORD OMITS 'pp'",
    "WORD GT 'a'",
    "DAY EQ '2024/02/29'",
    "'2024-08-15' LE DAY",
    "DAY_MONTH EQ '2024/02'",
    "MOMENT GE '2024-08-15 00:00:00'",
    "LATER GT DAY",
    "NOT LATER GT DAY",
    "LATER NE '2024-02-03'",
    "LATER - DAY GE 1",
    "DAY + 3 EQ LATER",
]


def test_conditions_mean_the_same_in_define_and_compute(run: Run) -> None:
    """DEFINE is translated to SQL, and COMPUTE is worked out here."""
    answers = [(f"C{n}/A1", f"IF {c} THEN 'Y' ELSE 'N'") for n, c in enumerate(CONDITIONS)]
    before = "".join(f"{name} = {value}; " for name, value in answers)
    names = " ".join(f"C{n}" for n in range(len(CONDITIONS)))
    in_sql = run(f"PRINT {names}", before=f"DEFINE FILE THINGS {before} END")
    in_python = [row[: len(CONDITIONS)] for row in run(f"PRINT COMPUTE {before}")]
    for number, condition in enumerate(CONDITIONS):
        columns = [[row[number] for row in rows] for rows in (in_sql, in_python)]
        assert columns[0] == columns[1], condition
        assert set(columns[0]) == {"Y", "N"}, condition  # otherwise it proves little


def test_compute_works_on_the_totals(run: Run) -> None:
    before = "DEFINE FILE THINGS SIZE/A5 = IF PRICE GE 10 THEN 'big' ELSE 'small'; END"
    report = """
    SUM PRICE
    COMPUTE DOUBLE/P14.2 = PRICE * 2;
    HALF/P14.2 = DOUBLE / 4; NOPRINT
    LABEL/A8 = SIZE | '!';
    EACH/D20.6 = AVE.PRICE;
    LATEST/YYMD = MAX.DAY + 1;
    BY SIZE
    """
    rows = [row[:7] for row in run(report, before=before)]
    assert rows == [
        (
            "big", Decimal("100000010.49"), Decimal("200000020.98"), Decimal("50000005.25"),
            "big!", pytest.approx(50000005.245), date(2024, 2, 1),
        ),
        (
            "small", Decimal("10.58"), Decimal("21.16"), Decimal("5.29"),
            "small!", pytest.approx(3.526667, abs=1e-6), date(2026, 1, 1),
        ),
    ]  # fmt: skip


def test_compute_uses_values_before_they_are_rounded_for_display(run: Run) -> None:
    # Both columns are shown without decimals, but their decimals still count.
    [row] = run("SUM PRICE/P12.0 AVE.PRICE COMPUTE X/P14.2 = PRICE; Y/D20.4 = AVE.PRICE * 5;")
    assert row[0] == Decimal("100000021")
    assert row[2] == Decimal("100000021.07")
    assert row[3] == pytest.approx(100000021.07)


def test_last(run: Run) -> None:
    report = """
    PRINT PRICE
    COMPUTE
    NUMBER/I5 = LAST NUMBER + 1;
    RUNNING/P14.2 = LAST RUNNING + PRICE;
    CHANGE/P14.2 = PRICE - LAST PRICE;
    BEFORE/A20 = LAST WORD;
    DAYS/I9 = DAY - LAST DAY;
    WHERE ID LE 4
    """
    rows = [row[:6] for row in run(report)]
    assert rows == [
        (Decimal("10.50"), 1, Decimal("10.50"), Decimal("10.50"), "", None),
        (Decimal("0.00"), 2, Decimal("10.50"), Decimal("-10.50"), "Apple", 29),
        (Decimal("7.25"), 3, Decimal("17.75"), Decimal("7.25"), "apple pie", 168),
        (Decimal("3.33"), 4, Decimal("21.08"), Decimal("-3.92"), "", 503),
    ]


def test_last_follows_the_order_of_the_report(run: Run) -> None:
    """A total that starts again in each year, with the newest first and only two years."""
    before = "DEFINE FILE THINGS YEAR/YY = DAY; END"
    report = """
    PRINT ID
    COMPUTE SO_FAR/I9 = IF YEAR EQ LAST YEAR THEN LAST SO_FAR + ID ELSE ID;
    FIRST/A1 = IF LAST ID IS MISSING THEN 'Y' ELSE 'N';
    BY HIGHEST 2 YEAR NOPRINT
    """
    rows = [row[1:4] for row in run(report, before=before)]
    assert rows == [(4, 4, "Y"), (1, 1, "N"), (2, 3, "N"), (3, 6, "N")]


def test_last_can_see_columns_further_down(run: Run) -> None:
    rows = run("PRINT COMPUTE A/I9 = LAST B + 1; B/I9 = A * 2; WHERE ID LE 3")
    assert [row[:2] for row in rows] == [(1, 2), (3, 6), (7, 14)]


def test_nothing_but_compute(run: Run) -> None:
    assert [row[0] for row in run("PRINT COMPUTE N/I5 = LAST N + 1;")] == [1, 2, 3, 4, 5]
    assert [row[0] for row in run("SUM COMPUTE N/I5 = LAST N + 1;")] == [1]
    assert run("SUM COMPUTE N/I5 = 1; WHERE ID GT 99") == []


def test_last_with_missing_on(run: Run) -> None:
    rows = run("PRINT COMPUTE A/I11 MISSING ON = LAST QTY; B/I11 MISSING ON = LAST QTY + ID;")
    assert [row[:2] for row in rows] == [(None, 1), (3, 5), (0, 3), (None, 4), (-2, 3)]


@pytest.mark.parametrize(
    ("condition", "expected"),
    [
        ("QTY GT 0", [1, 5]),
        ("QTY NE 3", [2, 4, 5]),  # a missing value is neither equal nor different
        ("QTY IS MISSING", [3]),
        ("QTY IS-NOT MISSING", [1, 2, 4, 5]),
        ("ID EQ 1 OR 3 OR 5", [1, 3, 5]),
        ("ID NE 1 OR 3 OR 5", [2, 4]),
        ("ID IN (2, 4) AND QTY LT 0", [4]),
        ("ID NOT IN (2, 4)", [1, 3, 5]),
        ("ID FROM 2 TO 4", [2, 3, 4]),
        ("ID NOT-FROM 2 TO 4", [1, 5]),
        ("ID BETWEEN 2 AND 4", [2, 3, 4]),
        ("ID NOT BETWEEN 2 AND 4", [1, 5]),
        ("NOT ID BETWEEN 2 AND 4", [1, 5]),
        ("ID BETWEEN 2 AND 4 AND QTY LT 0 OR ID EQ 1", [1, 4]),
        ("PRICE BETWEEN 3.33 AND 10.50", [1, 3, 4]),
        ("QTY BETWEEN -2 AND 3", [1, 2, 4]),
        ("QTY NOT BETWEEN 0 AND 3", [4, 5]),  # the missing one is neither inside nor outside
        ("DAY BETWEEN '2024-01-31' AND '2024/08/15'", [1, 2, 3]),
        ("DAY NOT BETWEEN '2024-01-31' AND '2024/08/15'", [4, 5]),
        ("WORD BETWEEN 'A' AND 'B'", [1]),
        ("DAY BETWEEN '2024-01-01' AND LATER", [1, 3, 4]),
        ("ID EQ 1 OR ID GT 3 AND QTY GT 0", [1, 5]),
        ("(ID EQ 1 OR ID GT 3) AND QTY LT 0", [4]),
        ("NOT (ID EQ 1 OR ID GT 3)", [2, 3]),
        ("NOT (ID GT 1 AND ID LT 5)", [1, 5]),
        ("PRICE * 2 EQ 21", [1]),
        ("PRICE - 3 - 0.33 EQ 0", [4]),
        ("WORD EQ 'Apple'", [1]),
        ("WORD EQ 'it''s'", [5]),
        ("WORD LIKE 'A%'", [1]),  # capitals matter
        ("WORD LIKE 'A%' OR 'it%'", [1, 5]),
        ("WORD NOT LIKE '%pp%'", [4, 5]),
        ("WORD CONTAINS 'pp'", [1, 2]),
        ("WORD CONTAINS '%' OR 's'", [4, 5]),  # no wildcards here
        ("WORD OMITS 'pp'", [4, 5]),
        ("DAY EQ '2024-02-29'", [2]),
        ("DAY EQ '2024/02/29'", [2]),
        ("DAY EQ 20240229", [2]),
        ("DAY FROM '2024-01-01' TO '2024-12-31'", [1, 2, 3]),
        ("'2024-08-15' LE DAY", [3, 4]),
        ("DAY_MONTH EQ '2024/02'", [2]),
        ("DAY_MONTH EQ '2024-02-10'", [2]),
        ("MOMENT_DAY EQ '2024-02-29'", [2]),
        ("MOMENT GE '2024-08-15 00:00:00'", [3, 4]),
        ("LATER GT DAY", [1, 4]),
        ("LATER - DAY GE 1", [1, 4]),
    ],
)
def test_where(run: Run, condition: str, expected: list[int]) -> None:
    assert [row[0] for row in run(f"PRINT ID WHERE {condition}")] == expected


def test_sum(run: Run) -> None:
    [row] = run(
        "SUM QTY PRICE AVE.QTY AVE.PRICE MIN.DAY MAX.WORD CNT.QTY CNT.DST.DAY_MONTH MAX.SCORE"
    )
    assert row == (
        2_000_000_001,
        Decimal("100000021.07"),
        pytest.approx(500_000_000.25),
        Decimal("20000004.21"),
        date(2023, 4, 1),
        "it's",
        4,
        5,
        1.5,
    )


def test_sum_of_nothing_is_no_line(run: Run) -> None:
    assert run("SUM QTY WHERE ID GT 99") == []
    assert run("SUM QTY BY WORD WHERE ID GT 99") == []


def test_missing_values_sort_first_and_last(run: Run) -> None:
    assert [row[0] for row in run("PRINT ID BY QTY")] == [None, -2, 0, 3, 2_000_000_000]
    assert [row[0] for row in run("PRINT ID BY HIGHEST QTY")] == [2_000_000_000, 3, 0, -2, None]


def test_group_and_sort(run: Run) -> None:
    defines = "DEFINE YEAR/YY = DAY; $ \nDEFINE SIGN/A1 = IF QTY GT 0 THEN '+' ELSE '-'; $"
    assert run("SUM CNT.ID PRICE BY HIGHEST YEAR BY SIGN", defines) == [
        (date(2025, 1, 1), "-", 1, Decimal("3.33")),
        (date(2024, 1, 1), "+", 1, Decimal("10.50")),
        (date(2024, 1, 1), "-", 2, Decimal("7.25")),
        (date(2023, 1, 1), "+", 1, Decimal("99999999.99")),
    ]


def test_grouping_by_a_constant(run: Run) -> None:
    # GROUP BY 1 would mean "the first column" to the database.
    assert run("SUM ID BY ONE", "DEFINE ONE/I1 = 1; $") == [(1, 15)]
    assert run("SUM ID BY ONE", "DEFINE ONE/A3 = 'all'; $") == [("all", 15)]


def test_limits_on_groups(run: Run) -> None:
    defines = "DEFINE YEAR/YY = DAY; $"
    # Two different years, with all their rows; ties are in key order.
    assert [row[1] for row in run("PRINT ID BY HIGHEST 2 YEAR", defines)] == [4, 1, 2, 3]
    # The lowest price of each year.
    rows = run("PRINT ID BY YEAR NOPRINT BY LOWEST 1 PRICE", defines)
    assert [row[2] for row in rows] == [5, 2, 4]
    assert run("SUM ID BY LOWEST 1 YEAR", defines) == [(date(2023, 1, 1), 5)]


def test_record_limit_comes_before_grouping(run: Run) -> None:
    assert run("SUM ID WHERE RECORDLIMIT EQ 2") == [(3,)]
    assert run("PRINT ID BY HIGHEST ID WHERE RECORDLIMIT EQ 2 WHERE ID GT 1") == [(3, 3), (2, 2)]


def test_the_same_field_twice(run: Run) -> None:
    assert run("PRINT ID ID/I9 WHERE ID EQ 1") == [(1, 1)]
    assert run("SUM ID AVE.ID BY ID WHERE ID EQ 1") == [(1, 1, 1)]
