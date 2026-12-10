"""Reading the text of master and access files."""

from pathlib import Path

import pytest

from dsl_engine.catalog.access import parse_access
from dsl_engine.catalog.master import parse_master
from dsl_engine.catalog.model import Access, Master

MAS, ACX = Path("sales.mas"), Path("sales.acx")

HEADER = "FILENAME=SALES, SUFFIX=DUCKDB, $\nSEGNAME=SALES, SEGTYPE=S0, $\n"
FIELD = "FIELDNAME=SALE_ID, ALIAS=sale_id, USAGE=I9, ACTUAL=I4, $\n"


def master(text: str) -> Master:
    parsed, problems = parse_master(text, MAS)
    assert problems == []
    assert parsed
    return parsed


def master_problems(text: str) -> list[str]:
    return [f"{p.line}: {p.message}" for p in parse_master(text, MAS)[1]]


def access(text: str) -> Access:
    parsed, problems = parse_access(text, ACX)
    assert problems == []
    return parsed


def test_master() -> None:
    parsed = master(HEADER + FIELD)
    assert (parsed.name, parsed.suffix) == ("SALES", "DUCKDB")
    [segment] = parsed.segments
    assert (segment.name, segment.segtype) == ("SALES", "S0")
    [field] = segment.fields
    assert (field.name, field.alias, field.line) == ("SALE_ID", "sale_id", 3)
    assert (str(field.usage), str(field.actual), field.missing) == ("I9", "I4", False)


def test_lower_case_short_names_and_no_spaces() -> None:
    parsed = master(
        "file=sales,suffix=duckdb,$\nsegment=sales,segtype=s0,$\n"
        "field=sale_id,alias=sale_id,format=i9,actual=i4,$"
    )
    assert parsed.name == "SALES"
    assert parsed.segments[0].fields[0].name == "SALE_ID"


def test_classic_layout() -> None:
    """No terminator on the FILENAME and SEGNAME lines, and values given by position."""
    parsed = master("FILENAME=CAR,SUFFIX=SQLITE\nSEGNAME=ORIGIN,SEGTYPE=S1\n FIELD=ID,id,I9,I4,$\n")
    field = parsed.segments[0].fields[0]
    assert (field.alias, str(field.usage), str(field.actual)) == ("id", "I9", "I4")


def test_comments_line_breaks_and_quotes() -> None:
    parsed = master(
        "$ a comment, with commas\n-* another\n" + HEADER + "FIELDNAME=SALE_ID, ALIAS=sale_id,\n"
        "-* a comment inside a declaration\n"
        "  USAGE=I9, ACTUAL=I4, TITLE='Sale,ID', DESCRIPTION='The buyer''s $ receipt', $ trailing\n"
    )
    field = parsed.segments[0].fields[0]
    assert field.title == "Sale,ID"
    assert field.description == "The buyer's $ receipt"


def test_double_quotes() -> None:
    parsed = master(HEADER + FIELD.replace("$", 'TITLE="Buyer\'s,ID", $'))
    assert parsed.segments[0].fields[0].title == "Buyer's,ID"
    table = access('SEGNAME=A, TABLENAME="Order Lines", CONNECTION=X, $').segments[0].table
    assert table == '"Order Lines"'


def test_windows_line_endings() -> None:
    assert master((HEADER + FIELD).replace("\n", "\r\n")).segments[0].fields[0].line == 3


def test_define() -> None:
    parsed = master(
        HEADER + FIELD + "DEFINE BIG/A3 MISSING ON = IF SALE_ID GT 10\n"
        "  THEN 'a;b' ELSE 'no';\n  TITLE='Big?', $\n"
        "DEFINE TWICE/I9 = SALE_ID * 2;$\n"
    )
    big, twice = parsed.segments[0].defines
    assert (big.name, str(big.usage), big.missing, big.title) == ("BIG", "A3", True, "Big?")
    assert big.expression.split() == "IF SALE_ID GT 10 THEN 'a;b' ELSE 'no'".split()
    assert (twice.expression, twice.missing) == ("SALE_ID * 2", False)


@pytest.mark.parametrize(
    ("line", "message"),
    [
        ("FIELDNAME=A, ALIAS=a, USAGE=I9, ACTUAL=I4", "3: declaration is not closed with ',$'"),
        ("FIELDNAME=A, ALIAS=a USAGE=I9, ACTUAL=I4, $", "3: missing ',' before USAGE="),
        (
            "FIELDNAME=A, ALIAS=a, USAGE=I9, ACTUAL=I4, TITLE='x, $",
            "3: text is missing its closing",
        ),
        (
            "FIELDNAME=A, ALIAS=a, USAGE=I9, ACTUAL=I4, TITLE='x'y, $",
            "3: expected ',' or '$' after",
        ),
        ("FIELDNAME=A, ALIAS=a, USEAGE=I9, ACTUAL=I4, $", "3: unknown attribute USEAGE; did you"),
        ("FIELDNAME=A, ALIAS=a, ACTUAL=I4, $", "3: field A has no USAGE"),
        ("FIELDNAME=A, USAGE=I9, ACTUAL=I4, $", "3: field A has no ALIAS"),
        (
            "FIELDNAME=A-B, ALIAS=a, USAGE=I9, ACTUAL=I4, $",
            "3: FIELDNAME 'A-B' is not a valid name",
        ),
        ("FIELDNAME=A, ALIAS=a, ALIAS=b, USAGE=I9, ACTUAL=I4, $", "3: ALIAS is given twice"),
        (
            "FIELDNAME=A, ALIAS=a, USAGE=I9, ACTUAL=I4, MISSING=YES, $",
            "3: MISSING must be ON or OFF",
        ),
        ("FIELDNAME=A, ALIAS=a,\n USAGE=I9, ACTUAL=INT, $", "4: field A: ACTUAL INT is not a"),
        (
            "FIELDNAME=A, ALIAS=a, USAGE=A9, ACTUAL=I4, $",
            "3: field A: USAGE A9 (alphanumeric) cannot",
        ),
        ("FIELDNAME=A, ALIAS=a, USAGE=A5, ACTUAL=A9, $", "3: field A: USAGE A5 is shorter than"),
        ("DEFINE X/I9 = SALE_ID * 2, $", "3: the expression of DEFINE X must end in ';'"),
        ("DEFINE X = SALE_ID * 2; $", "3: expected DEFINE name/format"),
        ("DEFINE = SALE_ID * 2; $", "3: expected DEFINE name/format"),
        ("DEFINE X/Q9 = SALE_ID * 2; $", "3: DEFINE X: USAGE Q9 is not a supported format"),
        ("GROUP=G, ALIAS=g, USAGE=A9, ACTUAL=A9, $", "3: unsupported declaration GROUP"),
    ],
)
def test_each_mistake_is_reported_once_on_its_line(line: str, message: str) -> None:
    # The good field after the mistake shows that reading carries on properly.
    text = HEADER + line + "\n" + FIELD
    [problem] = master_problems(text)
    assert problem.startswith(message)
    parsed, _ = parse_master(text, MAS)
    assert parsed and "SALE_ID" in [f.name for f in parsed.segments[0].fields]


def test_every_mistake_in_a_file_is_reported() -> None:
    bad = "FIELDNAME=A, ALIAS=a USAGE=I9, ACTUAL=I4, $\nFIELDNAME=B, ALIAS=b, USAGE=I9, $\n"
    assert [p.split(":")[0] for p in master_problems(HEADER + bad)] == ["3", "4"]


def test_ignored_standard_attribute_is_a_warning() -> None:
    _, [problem] = parse_master(HEADER + FIELD.replace("$", "INDEX=I, $"), MAS)
    assert str(problem) == "sales.mas:3: warning: INDEX is not used by this engine"


@pytest.mark.parametrize("text", ["", "$ only a comment\n", FIELD])
def test_file_without_a_header(text: str) -> None:
    parsed, problems = parse_master(text, MAS)
    assert parsed is None
    assert "no FILENAME declaration" in [p.message for p in problems]


def test_access() -> None:
    parsed = access("segment=products, tablename=products,connection=sqlite_ops,keys=prod_id$")
    [entry] = parsed.segments
    assert entry.name == "PRODUCTS"
    assert (entry.table, entry.connection, entry.keys) == ("products", "SQLITE_OPS", ("PROD_ID",))


@pytest.mark.parametrize(
    ("keys", "expected"),
    [("KEYS=STORE_ID/PROD_ID,", ("STORE_ID", "PROD_ID")), ("KEYS=2,", 2), ("", 0)],
)
def test_access_keys(keys: str, expected: object) -> None:
    parsed = access(f"SEGNAME=STOCK, TABLENAME=ops.stock, CONNECTION=X, {keys} $")
    assert parsed.segments[0].keys == expected


def test_access_mistakes() -> None:
    text = "SEGNAME=A, CONNECTION=X, $\nSEGNAME=B, TABLENAME=b, CONECTION=X, $\n"
    assert [f"{p.line}: {p.message}" for p in parse_access(text, ACX)[1]] == [
        "1: segment A has no TABLENAME",
        "2: unknown attribute CONECTION; did you mean CONNECTION?",
    ]
