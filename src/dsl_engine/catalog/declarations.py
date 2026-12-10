"""Reader for the declaration syntax shared by master (.mas) and access (.acx) files.

    FIELDNAME=SALE_ID, ALIAS=sale_id, USAGE=I9, ACTUAL=I4, $  anything here is a comment
    DEFINE GROSS/P12.2C = QUANTITY * UNIT_PRICE; TITLE='Gross', $

This module knows the punctuation only. What each attribute means is decided by master.py and
access.py. After a syntax error the reader skips to the next declaration and carries on, so one
run reports every mistake in the file.
"""

import re
from dataclasses import dataclass
from pathlib import Path

from .problems import Problem


@dataclass(frozen=True)
class Attribute:
    key: str | None
    """Upper-cased name, or None for a value given by position (FIELDNAME=ID, id, I9, I4, $)."""
    value: str
    line: int


@dataclass(frozen=True)
class DefineHeader:
    name: str
    usage: str
    missing: bool
    expression: str


@dataclass(frozen=True)
class Declaration:
    line: int
    attributes: tuple[Attribute, ...]
    define: DefineHeader | None = None


_START = re.compile(
    r"[ \t]*(?:(?P<word>FILENAME|FILE|SEGNAME|SEGMENT|FIELDNAME|FIELD|GROUP)[ \t]*="
    r"|DEFINE\b|(?:COMPUTE|FILTER)[ \t]+\w)",
    re.IGNORECASE,
)
_OPTIONAL_TERMINATOR = {"FILENAME", "FILE", "SEGNAME", "SEGMENT"}
_KEY = re.compile(r"([A-Za-z_]\w*)[ \t]*=[ \t]*")
_DEFINE = re.compile(r"DEFINE\b[ \t]*", re.IGNORECASE)
_DEFINE_HEADER = re.compile(
    r"(?P<name>[A-Za-z_]\w*)\s*/\s*(?P<usage>[\w.%]+)(?:\s+MISSING\s+(?P<missing>ON|OFF))?\s*=",
    re.IGNORECASE,
)


class _SyntaxError(Exception):
    def __init__(self, line: int, message: str) -> None:
        super().__init__(message)
        self.line = line


def read_declarations(text: str, path: Path) -> tuple[list[Declaration], list[Problem]]:
    return _Reader(text, path).read()


class _Reader:
    def __init__(self, text: str, path: Path) -> None:
        self.text = text.replace("\r\n", "\n").replace("\r", "\n")
        self.path = path
        self.pos = 0

    def read(self) -> tuple[list[Declaration], list[Problem]]:
        declarations: list[Declaration] = []
        problems: list[Problem] = []
        while self._skip_to_declaration():
            start = self.pos
            try:
                declarations.append(self._declaration())
            except _SyntaxError as error:
                problems.append(Problem(self.path, error.line, str(error)))
                self._recover(start)
        return declarations, problems

    # --- positions ---------------------------------------------------------------------------

    def _line(self, pos: int | None = None) -> int:
        return self.text.count("\n", 0, self.pos if pos is None else pos) + 1

    def _peek(self) -> str:
        return self.text[self.pos : self.pos + 1]

    def _skip_line(self) -> None:
        end = self.text.find("\n", self.pos)
        self.pos = len(self.text) if end < 0 else end + 1

    def _at_line_start(self) -> bool:
        line_start = self.text.rfind("\n", 0, self.pos) + 1
        return not self.text[line_start : self.pos].strip()

    def _at_new_declaration(self) -> bool:
        return self._at_line_start() and bool(_START.match(self.text, self.pos))

    def _skip_blank(self) -> None:
        """Skip spaces, line breaks and -* comment lines."""
        while self.pos < len(self.text):
            if self._peek().isspace():
                self.pos += 1
            elif self.text.startswith("-*", self.pos) and self._at_line_start():
                self._skip_line()
            else:
                return

    def _skip_to_declaration(self) -> bool:
        """Skip blanks and comments. False at the end of the file."""
        self._skip_blank()
        while self._peek() == "$":
            self._skip_line()
            self._skip_blank()
        return self.pos < len(self.text)

    def _recover(self, start: int) -> None:
        """Move to the next line that begins a declaration."""
        if self.pos > start and self._at_new_declaration():
            return
        self._skip_line()
        while self.pos < len(self.text) and not _START.match(self.text, self.pos):
            self._skip_line()

    # --- grammar -----------------------------------------------------------------------------

    def _declaration(self) -> Declaration:
        start = self.pos
        line = self._line()
        define = self._define_header() if _DEFINE.match(self.text, self.pos) else None
        first = _START.match(self.text, start)
        first_word = (first["word"] or "").upper() if first else ""

        attributes: list[Attribute] = []
        while True:
            self._skip_blank()
            if self._peek() == "$":
                self._skip_line()
                return Declaration(line, tuple(attributes), define)
            ended = self.pos >= len(self.text)
            if ended or (self.pos > start and self._at_new_declaration()):
                # Standard masters may leave the terminator off FILENAME and SEGNAME lines.
                if first_word in _OPTIONAL_TERMINATOR and attributes:
                    return Declaration(line, tuple(attributes), define)
                raise _SyntaxError(line, "declaration is not closed with ',$'")
            attributes.append(self._attribute())

    def _attribute(self) -> Attribute:
        line = self._line()
        key = None
        if match := _KEY.match(self.text, self.pos):
            key = match[1].upper()
            self.pos = match.end()
        value = self._value(key)

        while self._peek() in (" ", "\t"):
            self.pos += 1
        if self._peek() == ",":
            self.pos += 1
        elif self._peek() not in ("", "\n", "$"):
            raise _SyntaxError(line, f"expected ',' or '$' after {key or 'value'} '{value}'")
        return Attribute(key, value, line)

    def _value(self, key: str | None) -> str:
        line = self._line()
        # In TABLENAME, double quotes belong to the SQL name: "Order Lines".
        if self._peek() == "'" or (self._peek() == '"' and key != "TABLENAME"):
            return self._quoted()
        start = self.pos
        while self._peek() not in ("", ",", "$", "\n"):
            self.pos += 1
        value = self.text[start : self.pos].strip()
        if match := re.search(r"\s([A-Za-z_]\w*)\s*=", value):
            raise _SyntaxError(
                line,
                f"missing ',' before {match[1].upper()}= (or put the value of {key} in quotes)",
            )
        return value

    def _quoted(self) -> str:
        """A value in quotes. Two quote marks in a row inside it stand for one."""
        start = self.pos
        quote = self._peek()
        self.pos += 1
        parts: list[str] = []
        while True:
            char = self._peek()
            if char in ("", "\n"):
                raise _SyntaxError(
                    self._line(start), f"text is missing its closing quote ({quote})"
                )
            self.pos += 1
            if char != quote:
                parts.append(char)
            elif self._peek() == quote:
                parts.append(quote)
                self.pos += 1
            else:
                return "".join(parts)

    def _define_header(self) -> DefineHeader:
        line = self._line()
        keyword = _DEFINE.match(self.text, self.pos)
        assert keyword
        match = _DEFINE_HEADER.match(self.text, keyword.end())
        if not match:
            raise _SyntaxError(line, "expected DEFINE name/format [MISSING ON] = expression;")
        self.pos = match.end()
        start = self.pos
        while self._peek() != ";":
            if self._peek() == "'":
                self._quoted()
            elif self._peek() in ("", "$") or self._at_new_declaration():
                raise _SyntaxError(
                    line, f"the expression of DEFINE {match['name']} must end in ';'"
                )
            else:
                self.pos += 1
        expression = self.text[start : self.pos].strip()
        self.pos += 1
        self._skip_blank()
        if self._peek() == ",":
            self.pos += 1
        if not expression:
            raise _SyntaxError(line, f"DEFINE {match['name']} has no expression")
        missing = (match["missing"] or "OFF").upper() == "ON"
        return DefineHeader(match["name"].upper(), match["usage"], missing, expression)
