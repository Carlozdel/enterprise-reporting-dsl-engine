"""Parser for access files (.acx)."""

from pathlib import Path

from .attributes import Attributes
from .declarations import read_declarations
from .model import Access, AccessSegment
from .problems import Problem

_SEGMENT = {
    "SEGNAME": "SEGNAME",
    "SEGMENT": "SEGNAME",
    "TABLENAME": "TABLENAME",
    "CONNECTION": "CONNECTION",
    "KEYS": "KEYS",
    "KEY": "KEYS",
    "KEYFLD": "KEYFLD",
    "IXFLD": "IXFLD",
}
_IGNORED = frozenset({"DBSPACE", "KEYORDER", "PERSISTENCE", "WRITE"})


def parse_access(text: str, path: Path) -> tuple[Access, list[Problem]]:
    declarations, problems = read_declarations(text, path)
    segments: list[AccessSegment] = []
    for declaration in declarations:
        attributes = Attributes(declaration, path, problems, _SEGMENT, _IGNORED)
        name = attributes.name("SEGNAME", "the declaration")
        owner = f"segment {name}"
        table = attributes.require("TABLENAME", owner)
        connection = attributes.name("CONNECTION", owner)
        keys_text = attributes.get("KEYS") or "0"
        keys = int(keys_text) if keys_text.isdecimal() else attributes.names("KEYS")
        parent_fields, child_fields = attributes.names("KEYFLD"), attributes.names("IXFLD")
        if name and table and connection:
            segments.append(
                AccessSegment(
                    name,
                    table,
                    connection,
                    declaration.line,
                    keys=keys,
                    parent_fields=parent_fields,
                    child_fields=child_fields,
                )
            )
    return Access(path, tuple(segments)), problems
