"""The parts of a report request, as written: nothing here knows what the names refer to."""

from dataclasses import dataclass

# --- expressions ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class Name:
    text: str
    """Upper case, possibly qualified: AMOUNT or SALES.AMOUNT."""
    line: int


@dataclass(frozen=True)
class Number:
    text: str
    line: int


@dataclass(frozen=True)
class String:
    value: str
    line: int


@dataclass(frozen=True)
class Arithmetic:
    """operator is one of + - * / | and ||."""

    operator: str
    left: "Expression"
    right: "Expression"
    line: int


@dataclass(frozen=True)
class Negative:
    operand: "Expression"
    line: int


@dataclass(frozen=True)
class Call:
    function: str
    line: int


@dataclass(frozen=True)
class Compare:
    """operator is EQ, NE, GT, GE, LT, LE, CONTAINS, OMITS, LIKE or NOT LIKE.

    With several values (EQ 'A' OR 'B'), one match is enough; for the negative operators NE, OMITS
    and NOT LIKE, none may match.
    """

    operator: str
    left: "Expression"
    values: tuple["Expression", ...]
    line: int


@dataclass(frozen=True)
class IsMissing:
    operand: "Expression"
    negated: bool
    line: int


@dataclass(frozen=True)
class Between:
    operand: "Expression"
    low: "Expression"
    high: "Expression"
    negated: bool
    line: int


@dataclass(frozen=True)
class Logical:
    operator: str
    """AND or OR."""
    terms: tuple["Expression", ...]
    line: int


@dataclass(frozen=True)
class Not:
    operand: "Expression"
    line: int


@dataclass(frozen=True)
class Conditional:
    """IF condition THEN value ELSE value."""

    condition: "Expression"
    then: "Expression"
    otherwise: "Expression"
    line: int


Expression = (
    Name
    | Number
    | String
    | Arithmetic
    | Negative
    | Call
    | Compare
    | IsMissing
    | Between
    | Logical
    | Not
    | Conditional
)

# --- requests ------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Item:
    """One entry after PRINT or SUM."""

    name: str
    """Upper case, with any prefix: AMOUNT, AVE.AMOUNT or *."""
    line: int
    format: str | None = None
    title: str | None = None
    hidden: bool = False


@dataclass(frozen=True)
class Verb:
    name: str
    """PRINT or SUM."""
    items: tuple[Item, ...]
    line: int


@dataclass(frozen=True)
class By:
    name: str
    line: int
    descending: bool = False
    limit: int | None = None
    """Keep only this many different values: BY HIGHEST 10 ..."""
    title: str | None = None
    hidden: bool = False


@dataclass(frozen=True)
class Where:
    condition: Expression
    line: int


@dataclass(frozen=True)
class Request:
    """TABLE FILE ... END."""

    file: str
    line: int
    verbs: tuple[Verb, ...] = ()
    sorts: tuple[By, ...] = ()
    filters: tuple[Where, ...] = ()
