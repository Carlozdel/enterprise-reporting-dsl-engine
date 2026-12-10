"""Looks up and checks the attributes of one declaration."""

import difflib
import re
from pathlib import Path

from .declarations import Attribute, Declaration
from .problems import Problem, Severity

_NAME = re.compile(r"[A-Za-z_]\w*")


class Attributes:
    """The attributes of one declaration, with alternative spellings resolved.

    `known` maps every accepted spelling to its standard name. `ignored` lists attributes that are
    part of the standard but that this engine does not use. `positional` is the order of values
    given without a name.
    """

    def __init__(
        self,
        declaration: Declaration,
        path: Path,
        problems: list[Problem],
        known: dict[str, str],
        ignored: frozenset[str] = frozenset(),
        positional: tuple[str, ...] = (),
    ) -> None:
        self.line = declaration.line
        self._path = path
        self._problems = problems
        self._found: dict[str, Attribute] = {}

        next_position = len(positional)
        for attribute in declaration.attributes:
            if attribute.key is None:
                if next_position >= len(positional):
                    self.error(f"expected NAME=value, found '{attribute.value}'", attribute.line)
                    continue
                name = positional[next_position]
            elif attribute.key in known:
                name = known[attribute.key]
            elif attribute.key in ignored:
                self.warning(f"{attribute.key} is not used by this engine", attribute.line)
                continue
            else:
                close = difflib.get_close_matches(attribute.key, known, n=1)
                hint = f"; did you mean {close[0]}?" if close else ""
                self.error(f"unknown attribute {attribute.key}{hint}", attribute.line)
                if not close or known[close[0]] in self._found:
                    continue
                # Use the value anyway, so the typo is not also reported as a missing attribute.
                name = known[close[0]]

            if name in self._found:
                self.error(f"{name} is given twice", attribute.line)
                continue
            self._found[name] = attribute
            if name in positional:
                next_position = positional.index(name) + 1

    def error(self, message: str, line: int | None = None) -> None:
        self._problems.append(Problem(self._path, line or self.line, message))

    def warning(self, message: str, line: int | None = None) -> None:
        self._problems.append(Problem(self._path, line or self.line, message, Severity.WARNING))

    def line_of(self, name: str) -> int:
        return self._found[name].line if name in self._found else self.line

    def get(self, name: str) -> str | None:
        attribute = self._found.get(name)
        return attribute.value or None if attribute else None

    def require(self, name: str, owner: str) -> str | None:
        value = self.get(name)
        if value is None:
            self.error(f"{owner} has no {name}")
        return value

    def name(self, name: str, owner: str) -> str | None:
        """A required value that must be a valid identifier. Returned in upper case."""
        value = self.require(name, owner)
        if value is not None and not _NAME.fullmatch(value):
            self.error(
                f"{name} '{value}' is not a valid name (use letters, digits and _,"
                " not starting with a digit)",
                self.line_of(name),
            )
            return None
        return value.upper() if value else None

    def on_off(self, name: str) -> bool:
        value = (self.get(name) or "OFF").upper()
        if value not in ("ON", "OFF"):
            self.error(f"{name} must be ON or OFF, not '{value}'", self.line_of(name))
        return value == "ON"

    def names(self, name: str) -> tuple[str, ...]:
        """A list of field names separated by slashes, such as STORE_ID/PROD_ID."""
        value = self.get(name)
        if value is None:
            return ()
        names = tuple(part.strip().upper() for part in value.split("/"))
        if not all(_NAME.fullmatch(part) for part in names):
            self.error(
                f"{name} must be field names separated by '/', not '{value}'", self.line_of(name)
            )
            return ()
        return names
