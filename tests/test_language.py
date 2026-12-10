"""From the text of a report to its parts, and the messages when the text is wrong."""

import pytest

from dsl_engine.language import LanguageError, parse_expression, parse_report
from dsl_engine.language.syntax import (
    Arithmetic,
    Between,
    By,
    Compare,
    Computed,
    Conditional,
    DefineFile,
    Definition,
    IsMissing,
    Item,
    Last,
    Logical,
    Name,
    Not,
    Number,
    Request,
    String,
)


def name(text: str) -> Name:
    return Name(text, 1)


def text(value: str) -> String:
    return String(value, 1)


def number(value: str) -> Number:
    return Number(value, 1)


def test_request() -> None:
    [request] = parse_report(
        "-* A comment\n"
        "TABLE FILE sales\n"
        "SUM AMOUNT/D12.2C AS 'Net,Total' AND AVE.QUANTITY cnt.dst.cust_id NOPRINT\n"
        "BY HIGHEST 10 SALE_YEAR AS 'The buyer''s year'\n"
        "BY CHANNEL NOPRINT   -* another comment\n"
        "WHERE CHANNEL EQ 'ONLINE';\n"
        "WHERE STORE_ID GT 5\n"
        "END\n"
    )
    assert isinstance(request, Request)
    assert (request.file, request.line) == ("SALES", 2)
    [verb] = request.verbs
    assert (verb.name, verb.line) == ("SUM", 3)
    assert verb.items == (
        Item("AMOUNT", 3, format="D12.2C", title="Net,Total"),
        Item("AVE.QUANTITY", 3),
        Item("CNT.DST.CUST_ID", 3, hidden=True),
    )
    assert request.sorts == (
        By("SALE_YEAR", 4, descending=True, limit=10, title="The buyer's year"),
        By("CHANNEL", 5, hidden=True),
    )
    assert [where.line for where in request.filters] == [6, 7]


def test_several_requests_on_any_layout() -> None:
    requests = parse_report("table file a print * end TABLE\nFILE\nB\nSUM X\nBY Y END")
    assert all(isinstance(request, Request) for request in requests)
    assert [r.file for r in requests] == ["A", "B"]


def test_define_file() -> None:
    statements = parse_report(
        "DEFINE FILE sales ADD\n"
        "-* a comment\n"
        "TWICE/P12.2C = AMOUNT * 2;\n"
        "label / A5 MISSING ON = 'x';\n"
        "PLAIN MISSING OFF=1;\n"
        "END\n"
        "DEFINE FILE SALES CLEAR END\n"
        "DEFINE FILE * CLEAR END\n"
    )
    product = Arithmetic("*", Name("AMOUNT", 3), Number("2", 3), 3)
    assert statements == [
        DefineFile(
            "SALES",
            1,
            (
                Definition("TWICE", product, 3, format="P12.2C"),
                Definition("LABEL", String("x", 4), 4, format="A5", missing=True),
                Definition("PLAIN", Number("1", 5), 5),
            ),
            add=True,
        ),
        DefineFile("SALES", 7),
        DefineFile("*", 8),
    ]


def test_compute() -> None:
    [request] = parse_report(
        "TABLE FILE S\n"
        "SUM A AND COMPUTE X/D6.2% MISSING ON = A / LAST X; AS 'Share,%' NOPRINT\n"
        "Y = 1; B/I5\n"
        "BY C\n"
        "COMPUTE Z/I5 = 2;\n"
        "END"
    )
    assert isinstance(request, Request)
    [verb] = request.verbs
    share = Arithmetic("/", Name("A", 2), Last(Name("X", 2), 2), 2)
    assert verb.items == (
        Item("A", 2),
        Computed(Definition("X", share, 2, format="D6.2%", missing=True), "Share,%", True),
        Computed(Definition("Y", Number("1", 3), 3)),
        Item("B", 3, format="I5"),
        Computed(Definition("Z", Number("2", 5), 5, format="I5")),
    )


def test_compute_right_after_the_verb() -> None:
    [request] = parse_report("TABLE FILE S PRINT COMPUTE X = 1; END")
    assert isinstance(request, Request)
    assert [type(item) for item in request.verbs[0].items] == [Computed]


def test_add_and_clear_can_still_be_names() -> None:
    [statement] = parse_report("DEFINE FILE S CLEAR ADD/I5 = 1; CLEAR = ADD; END")
    assert isinstance(statement, DefineFile)
    assert [d.name for d in statement.definitions] == ["ADD", "CLEAR"]
    assert not statement.add


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        (
            "A - B - C",
            Arithmetic("-", Arithmetic("-", name("A"), name("B"), 1), name("C"), 1),
        ),
        (
            "A + B * C",
            Arithmetic("+", name("A"), Arithmetic("*", name("B"), name("C"), 1), 1),
        ),
        (
            "(A + B) / D8",
            Arithmetic("/", Arithmetic("+", name("A"), name("B"), 1), name("D8"), 1),
        ),
        ("A EQ 'x' OR 'y'", Compare("EQ", name("A"), (text("x"), text("y")), 1)),
        (
            "A EQ 'x' OR 'y' AND B GT 1",
            Logical(
                "AND",
                (
                    Compare("EQ", name("A"), (text("x"), text("y")), 1),
                    Compare("GT", name("B"), (number("1"),), 1),
                ),
                1,
            ),
        ),
        (
            "B GT 1 AND A NE 'x' OR 'y'",
            Logical(
                "AND",
                (
                    Compare("GT", name("B"), (number("1"),), 1),
                    Compare("NE", name("A"), (text("x"), text("y")), 1),
                ),
                1,
            ),
        ),
        (
            "A EQ 1 OR B EQ 2 AND C EQ 3",
            Logical(
                "OR",
                (
                    Compare("EQ", name("A"), (number("1"),), 1),
                    Logical(
                        "AND",
                        (
                            Compare("EQ", name("B"), (number("2"),), 1),
                            Compare("EQ", name("C"), (number("3"),), 1),
                        ),
                        1,
                    ),
                ),
                1,
            ),
        ),
        ("A IN (1, -2.5)", Compare("EQ", name("A"), (number("1"), number("-2.5")), 1)),
        ("A NOT IN ('x')", Compare("NE", name("A"), (text("x"),), 1)),
        ("A IS-NOT 'x'", Compare("NE", name("A"), (text("x"),), 1)),
        ("A NOT LIKE 'x%'", Compare("NOT LIKE", name("A"), (text("x%"),), 1)),
        ("A IS MISSING", IsMissing(name("A"), False, 1)),
        ("A IS NOT MISSING", IsMissing(name("A"), True, 1)),
        ("NOT A EQ MISSING", Not(IsMissing(name("A"), False, 1), 1)),
        ("A FROM 1 TO 5", Between(name("A"), number("1"), number("5"), False, 1)),
        ("A NOT-FROM 1 TO 5", Between(name("A"), number("1"), number("5"), True, 1)),
        ("A between 1 and 5", Between(name("A"), number("1"), number("5"), False, 1)),
        ("A NOT BETWEEN 1 AND 5", Between(name("A"), number("1"), number("5"), True, 1)),
        (
            # The first AND belongs to BETWEEN, the second joins two conditions.
            "A BETWEEN 1 AND 5 AND B EQ 'x' OR 'y'",
            Logical(
                "AND",
                (
                    Between(name("A"), number("1"), number("5"), False, 1),
                    Compare("EQ", name("B"), (text("x"), text("y")), 1),
                ),
                1,
            ),
        ),
        (
            "IF A GT 1 THEN 'x' ELSE IF A LT 0 THEN 'y' ELSE 'z'",
            Conditional(
                Compare("GT", name("A"), (number("1"),), 1),
                text("x"),
                Conditional(Compare("LT", name("A"), (number("0"),), 1), text("y"), text("z"), 1),
                1,
            ),
        ),
    ],
)
def test_expression(source: str, expected: object) -> None:
    assert parse_expression(source) == expected


@pytest.mark.parametrize(
    ("source", "line", "message"),
    [
        ("TABLE FILE S\nPRINT A\n", 2, "the request is not closed with END"),
        ("TABLE S\nPRINT A\nEND", 1, "unexpected 'S'; expected FILE"),
        ("SUM A\nEND", 1, "unexpected 'SUM'; expected TABLE FILE"),
        ("TABLE FILE S\nPRNT A\nEND", 2, "unexpected 'PRNT'; expected PRINT, SUM, COMPUTE, BY"),
        ("TABLE FILE S\nPRINT\nEND", 3, "expected a name, but found END"),
        ("TABLE FILE S\nSUM A\nBY\nWHERE B EQ 1\nEND", 4, "expected a name, but found WHERE"),
        ("TABLE FILE S\nSUM A ACROSS B\nEND", 2, "ACROSS is not supported yet"),
        ("TABLE FILE S\nSUM A\nON TABLE HOLD\nEND", 3, "ON is not supported yet"),
        ("-SET &X = 1;\nTABLE FILE S\nSUM A\nEND", 1, "-SET is not supported yet"),
        ("TABLE FILE S\nSUM A\nWHERE B = 5\nEND", 3, "'=' is not an operator; use EQ"),
        ("TABLE FILE S\nSUM A\nWHERE B EQ 'x\nEND", 3, "text is missing its closing quote"),
        ('TABLE FILE S\nSUM A\nWHERE B EQ "x"\nEND', 3, "use single quotes"),
        ("TABLE FILE S\nSUM A\nWHERE B GT 5 OR 6\nEND", 3, "GT cannot be followed by a list"),
        ("TABLE FILE S\nSUM A\nWHERE B BETWEEN 1 TO 5\nEND", 3, "'TO'; expected AND, as in: BETW"),
        ("TABLE FILE S\nSUM A\nWHERE B BETWEEN 1\nEND", 4, "'END'; expected AND, as in: BETW"),
        ("TABLE FILE S\nSUM A\nWHERE B FROM 1 AND 5\nEND", 3, "'AND'; expected TO, as in: FROM"),
        ("TABLE FILE S\nSUM A\nBY HIGHEST 0 B\nEND", 3, "must be 1 or more"),
        ("TABLE FILE S\nSUM A\nTABLE FILE S\nSUM A\nEND", 3, "found TABLE; is END missing before"),
        ("TABLE FILE S\nSUM A\nX = 1;\nEND", 3, "write COMPUTE before X = ..."),
        ("TABLE FILE S\nSUM A\nCOMPUTE X\nEND", 3, "COMPUTE X needs an expression"),
        ("TABLE FILE S\nSUM A\nCOMPUTE X = 1\nBY B\nEND", 4, "expected ';' at the end of the"),
        ("TABLE FILE S\nSUM A\nCOMPUTE * = 1;\nEND", 3, "* cannot be the name of a new field"),
        ("TABLE FILE S\nSUM A\nCOMPUTE BY = 1;\nEND", 3, "expected a name, but found BY"),
        ("DEFINE FILE S\nA/I5 = 1;", 2, "DEFINE FILE is not closed with END"),
        ("DEFINE FILE S\nA/I5 = 1;\nTABLE FILE S", 3, "found TABLE; is END missing before it?"),
        ("DEFINE FILE S\nA/I5 = B\nC/I5 = 1;\nEND", 3, "'C'; expected ';' at the end of the def"),
        ("DEFINE FILE S\nA/I5 = B\nEND", 3, "'END'; expected ';' at the end of the definition"),
        ("DEFINE FILE S\nA/I5 EQ B;\nEND", 2, "'EQ'; expected =, as in: NAME/FORMAT = expr"),
        ("DEFINE FILE S\n5A = B;\nEND", 2, "expected NAME/FORMAT = expression; or END"),
        ("DEFINE FILE S\nSUM/I5 = 1;\nEND", 2, "expected a name, but found SUM"),
        ("DEFINE FILE S\nX.Y/I5 = 1;\nEND", 2, "X.Y cannot be the name of a new field"),
        ("DEFINE FILE *\nA/I5 = 1;\nEND", 1, "* is only for: DEFINE FILE * CLEAR END"),
        ("TABLE FILE S\nSUM A, B\nEND", 2, "unexpected ','"),
    ],
)
def test_mistakes(source: str, line: int, message: str) -> None:
    with pytest.raises(LanguageError) as caught:
        parse_report(source)
    assert caught.value.line == line
    assert message in str(caught.value)


@pytest.mark.parametrize("source", ["A +", "", "A B", "(A", "A GT", "IF A GT 1 THEN 2"])
def test_incomplete_expressions(source: str) -> None:
    with pytest.raises(LanguageError):
        parse_expression(source)
