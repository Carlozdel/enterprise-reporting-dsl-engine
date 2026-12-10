"""Turns the text of a report, or of one expression, into the parts defined in syntax.py."""

import re
from dataclasses import replace
from pathlib import Path
from typing import Any, NoReturn

from lark import Lark, Token, Transformer, v_args
from lark.exceptions import UnexpectedCharacters, UnexpectedInput, UnexpectedToken, VisitError

from .syntax import (
    Arithmetic,
    Between,
    By,
    Call,
    Compare,
    Compute,
    Computed,
    Conditional,
    DefineFile,
    Definition,
    Expression,
    IsMissing,
    Item,
    Last,
    Logical,
    Name,
    Negative,
    Not,
    Number,
    Request,
    Statement,
    String,
    Verb,
    Where,
)

# Part of the standard language, and planned, but not understood yet.
_NOT_YET = frozenset(
    "ACROSS COUNT FOOTING HEADING JOIN LIST ON RANKED SUBFOOT SUBHEAD TOTAL".split()
)
RESERVED = _NOT_YET | frozenset(
    "AND AS BETWEEN BY COMPUTE CONTAINS DEFINE ELSE END EQ FILE FROM GE GT HIGHEST IF IN IS LAST LE"
    " LIKE LOWEST LT MISSING NE NOPRINT NOT OMITS OR PRINT RECORDLIMIT SUM TABLE THEN TO"
    " WHERE".split()
)
"""Words that cannot be field names."""

TOO_DEEP = "a calculation has too many steps inside each other; simplify it"


class LanguageError(Exception):
    """The text breaks the rules of the language."""

    def __init__(self, line: int, message: str) -> None:
        super().__init__(message)
        self.line = line


def parse_report(text: str) -> list[Statement]:
    statements: list[Statement] = _parse(text, "start")
    return statements


def parse_expression(text: str) -> Expression:
    expression: Expression = _parse(text, "expression")
    return expression


def _parse(text: str, start: str) -> Any:
    try:
        return _Builder().transform(_LARK.parse(text, start=start))
    except VisitError as error:
        if isinstance(error.orig_exc, LanguageError):
            raise error.orig_exc from None
        raise
    except UnexpectedInput as error:
        _explain(error, text, start)
    except RecursionError:
        raise LanguageError(1, TOO_DEEP) from None


def _check_name(token: Token) -> Token:
    """Called for each word that is about to be taken as a name."""
    word = token.upper()
    if word in _NOT_YET:
        raise LanguageError(
            token.line or 1, f"{word} is not supported yet, and cannot be used as a name"
        )
    if word in RESERVED and word != "RECORDLIMIT":
        hint = "; is END missing before it?" if word in ("TABLE", "DEFINE") else ""
        raise LanguageError(token.line or 1, f"expected a name, but found {word}{hint}")
    return token


_LARK = Lark(
    (Path(__file__).parent / "grammar.lark").read_text(encoding="utf-8"),
    parser="lalr",
    lexer="contextual",
    start=["start", "expression"],
    lexer_callbacks={"QNAME": _check_name},
    maybe_placeholders=False,
)


def _explain(error: UnexpectedInput, text: str, start: str) -> NoReturn:
    """Replace the parser's technical complaint with something a report writer can act on."""
    at_end = isinstance(error, UnexpectedToken) and error.token.type == "$END"
    if at_end:
        line = text.rstrip().count("\n") + 1
        if start == "expression":
            raise LanguageError(line, "the expression is not complete") from None
        opened = re.findall(r"(?im)^[ \t]*(TABLE|DEFINE)[ \t]+FILE\b", text)
        what = "DEFINE FILE" if opened and opened[-1].upper() == "DEFINE" else "the request"
        raise LanguageError(line, f"{what} is not closed with END") from None

    line = error.line
    position = error.pos_in_stream or 0
    rest = text[position:]
    word = re.match(r"[A-Za-z_][\w.]*|\d[\w.]*|\S", rest)
    found = word[0] if word else "the end of the line"
    line_start = text.rfind("\n", 0, position) + 1

    if found.startswith("'") and isinstance(error, UnexpectedCharacters):
        message = "text is missing its closing quote (')"
    elif found == '"':
        message = "use single quotes (') around text"
    elif found == "-" and re.match(r"\s*-[A-Za-z]", text[line_start:]):
        command = text[line_start:].split()[0]
        message = f"{command} is not supported yet"
    elif found.upper() in _NOT_YET:
        message = f"{found.upper()} is not supported yet"
    elif found in ("=", "<", ">", "!"):
        message = f"'{found}' is not an operator; use EQ, NE, GT, GE, LT or LE"
    else:
        expected = _expected(error)
        message = f"unexpected '{found}'" + (f"; expected {expected}" if expected else "")
    raise LanguageError(line, message) from None


def _expected(error: UnexpectedInput) -> str:
    """What could have come instead, when that is a short list worth showing."""
    allowed = set(getattr(error, "accepts", None) or getattr(error, "allowed", None) or ())
    if "_TABLE" in allowed:
        return "TABLE FILE or DEFINE FILE"
    if allowed == {"_FILE"}:
        return "FILE"
    if "EQUAL" in allowed and "_END" not in allowed:
        return "=, as in: NAME/FORMAT = expression;"
    if "SEMICOLON" in allowed and "_END" not in allowed:
        return "';' at the end of the definition before it"
    if "_END" in allowed and not allowed & {"_BY", "_WHERE"}:
        return "NAME/FORMAT = expression; or END"
    if "_TO" in allowed:
        return "TO, as in: FROM 1 TO 5"
    if "_AND" in allowed and not allowed & {"_OR", "_END"}:
        return "AND, as in: BETWEEN 1 AND 5"
    if "_END" in allowed and "QNAME" not in allowed and "COMPARE" not in allowed:
        return "PRINT, SUM, COMPUTE, BY, WHERE or END"
    return ""


@v_args(meta=False)
class _Builder(Transformer[Token, Any]):
    """Lark calls the method named after each grammar rule, innermost rules first."""

    # --- statements ---

    def start(self, statements: list[Statement]) -> list[Statement]:
        return statements

    def define_file(self, parts: list[Any]) -> DefineFile:
        file = parts[0]
        options = {part.type for part in parts[1:] if isinstance(part, Token)}
        definitions = tuple(part for part in parts if isinstance(part, Definition))
        if file == "*" and (definitions or "CLEAR" not in options):
            raise LanguageError(file.line, "* is only for: DEFINE FILE * CLEAR END")
        return DefineFile(file.upper(), file.line, definitions, add="ADD" in options)

    def definition(self, parts: list[Any]) -> Definition:
        return self._definition(parts)

    def _definition(self, parts: list[Any]) -> Definition:
        name, *options, expression = parts
        if "." in name or name.upper() in RESERVED:
            raise LanguageError(name.line, f"{name.upper()} cannot be the name of a new field")
        types = {option.type: str(option) for option in options}
        return Definition(
            name.upper(),
            expression,
            name.line,
            format=types["FORMAT"][1:].strip() if "FORMAT" in types else None,
            missing="MISSING_ON" in types,
        )

    def request(self, parts: list[Any]) -> Request:
        file, *phrases = parts
        verbs = [p for p in phrases if isinstance(p, Verb)]
        for compute in (p for p in phrases if isinstance(p, Compute)):
            if verbs:
                verbs[-1] = replace(verbs[-1], items=verbs[-1].items + compute.items)
        return Request(
            file.upper(),
            file.line,
            verbs=tuple(verbs),
            sorts=tuple(p for p in phrases if isinstance(p, By)),
            filters=tuple(p for p in phrases if isinstance(p, Where)),
        )

    def verb(self, parts: list[Any]) -> Verb:
        word, *items = parts
        if isinstance(items[0], Compute):
            return Verb(word.upper(), items[0].items, word.line)
        for item in items:
            if isinstance(item, Computed):
                name = item.definition.name
                raise LanguageError(item.definition.line, f"write COMPUTE before {name} = ...")
        return Verb(word.upper(), tuple(items), word.line)

    def compute(self, parts: list[Any]) -> Compute:
        first = parts[1]
        if isinstance(first, Item):
            raise LanguageError(
                first.line, f"COMPUTE {first.name} needs an expression: {first.name}/FORMAT = ...;"
            )
        return Compute(tuple(parts[1:]))

    def entry(self, parts: list[Any]) -> Item | Computed:
        name = parts[0]
        options = {part.type: str(part) for part in parts[1:] if isinstance(part, Token)}
        title, hidden = options.get("TITLE"), "NOPRINT" in options
        for position, part in enumerate(parts):
            if not isinstance(part, Token):  # the expression after "="
                if name == "*":
                    raise LanguageError(name.line, "* cannot be the name of a new field")
                return Computed(self._definition(parts[: position + 1]), title, hidden)
        return Item(
            name.upper(),
            name.line,
            format=options["FORMAT"][1:].strip() if "FORMAT" in options else None,
            title=title,
            hidden=hidden,
        )

    def title(self, parts: list[Token]) -> Token:
        return Token("TITLE", _unquote(parts[0]))

    def by(self, parts: list[Token]) -> By:
        options = {p.type: p for p in parts}
        name = options["QNAME"]
        limit = int(options["INTEGER"]) if "INTEGER" in options else None
        if limit == 0:
            raise LanguageError(
                name.line or 1, "the number after HIGHEST or LOWEST must be 1 or more"
            )
        return By(
            name.upper(),
            name.line or 1,
            descending=options.get("DIRECTION", "").upper() == "HIGHEST",
            limit=limit,
            title=str(options["TITLE"]) if "TITLE" in options else None,
            hidden="NOPRINT" in options,
        )

    def where(self, parts: list[Any]) -> Where:
        return Where(parts[0], parts[0].line)

    # --- expressions ---

    def expression(self, parts: list[Any]) -> Expression:
        result: Expression = parts[0]
        return result

    def conditional(self, parts: list[Any]) -> Conditional:
        condition, then, otherwise = parts
        return Conditional(condition, then, otherwise, condition.line)

    def or_list(self, parts: list[list[Expression]]) -> Expression:
        """Each part is the list of terms between two ORs."""
        groups: list[list[Expression]] = [list(parts[0])]
        for terms in parts[1:]:
            before = groups[-1][-1]
            if isinstance(terms[0], Number | String) and isinstance(before, Compare):
                # STATUS EQ 'OPEN' OR 'SHIPPED' [AND ...]: one more value to compare with.
                if before.operator in ("GT", "GE", "LT", "LE"):
                    raise LanguageError(
                        terms[0].line, f"{before.operator} cannot be followed by a list of values"
                    )
                groups[-1][-1] = Compare(
                    before.operator, before.left, (*before.values, terms[0]), before.line
                )
                groups[-1] += terms[1:]
            else:
                groups.append(list(terms))
        return _join("OR", [_join("AND", group) for group in groups])

    def and_list(self, parts: list[Expression]) -> list[Expression]:
        return parts

    def negated(self, parts: list[Any]) -> Not:
        return Not(parts[0], parts[0].line)

    def compare(self, parts: list[Any]) -> Compare:
        left, operator, right = parts
        return Compare(_operator(operator), left, (right,), operator.line)

    def is_missing(self, parts: list[Any]) -> IsMissing:
        operand, operator = parts
        word = _operator(operator)
        if word not in ("EQ", "NE"):
            raise LanguageError(
                operator.line, f"use IS MISSING or IS-NOT MISSING, not {word} MISSING"
            )
        return IsMissing(operand, word == "NE", operator.line)

    def one_of(self, parts: list[Any]) -> Compare:
        left, word, *values = parts
        return Compare("EQ" if word.type == "IN" else "NE", left, tuple(values), word.line)

    def between(self, parts: list[Any]) -> Between:
        operand, word, low, high = parts
        return Between(operand, low, high, word.type.startswith("NOT_"), word.line)

    def _arithmetic(self, parts: list[Any]) -> Arithmetic:
        left, operator, right = parts
        return Arithmetic(str(operator), left, right, operator.line)

    add = multiply = _arithmetic

    def minus(self, parts: list[Any]) -> Negative:
        return Negative(parts[1], parts[0].line)

    def call(self, parts: list[Any]) -> Call:
        return Call(parts[0].upper(), parts[0].line)

    def name(self, parts: list[Token]) -> Name:
        return Name(parts[0].upper(), parts[0].line or 1)

    def last(self, parts: list[Token]) -> Last:
        line = parts[0].line or 1
        return Last(Name(parts[0].upper(), line), line)

    def number(self, parts: list[Token]) -> Number:
        return Number(str(parts[0]), parts[0].line or 1)

    def negative_number(self, parts: list[Token]) -> Number:
        return Number(f"-{parts[1]}", parts[0].line or 1)

    def string(self, parts: list[Token]) -> String:
        return String(_unquote(parts[0]), parts[0].line or 1)


def _join(operator: str, terms: list[Expression]) -> Expression:
    return terms[0] if len(terms) == 1 else Logical(operator, tuple(terms), terms[0].line)


def _operator(token: Token) -> str:
    word = " ".join(token.upper().replace("-", " ").split())
    return {"IS": "EQ", "IS NOT": "NE"}.get(word, word)


def _unquote(token: Token) -> str:
    return token[1:-1].replace("''", "'")
