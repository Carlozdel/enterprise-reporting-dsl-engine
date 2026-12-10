"""Checks that a master file and its access file make sense, and agree with each other.

Nothing here contacts a data source. See live.py for that.
"""

import re
from collections.abc import Iterator

from .connections import SUFFIXES, Connection
from .formats import NUMERIC, Kind
from .model import Access, AccessSegment, Define, Field, Master, Segment
from .problems import Problem, Severity

_KEYWORDS = frozenset(
    "AND AS BETWEEN CONTAINS DECODE DIV ELSE EQ EXCEEDS FROM GE GT IF IN IS LAST LE LIKE LT"
    " MISSING MOD NE NOT OMITS OR THEN TO".split()
)
_QUOTED = re.compile(r"'(?:[^']|'')*'")
_DECODE_LIST = re.compile(r"\b(DECODE\s+[\w.]+\s*)\([^)]*\)", re.IGNORECASE)
_NAME_NOT_CALL = re.compile(r"(?<![\w.])([A-Za-z_]\w*(?:\.[A-Za-z_]\w*)?)(?!\w|\.|\s*\()")


def validate_master(master: Master) -> list[Problem]:
    return [
        *_check_file(master),
        *_check_segments(master),
        *(p for segment in master.segments for p in _check_names(master, segment)),
        *_check_defines(master),
    ]


def validate_access(
    access: Access, suffix: str | None, connections: dict[str, Connection]
) -> list[Problem]:
    """Checks that need nothing from the master except its SUFFIX."""
    problems = []
    seen: set[str] = set()
    for entry in access.segments:
        if entry.name in seen:
            problems.append(Problem(access.path, entry.line, f"segment {entry.name} appears twice"))
        seen.add(entry.name)

        connection = connections.get(entry.connection)
        if connection is None:
            known = ", ".join(sorted(connections)) or "none"
            problems.append(
                Problem(
                    access.path,
                    entry.line,
                    f"connection {entry.connection} is not in connections.toml (defined: {known})",
                )
            )
        elif suffix in SUFFIXES and SUFFIXES[suffix] != connection.type:
            problems.append(
                Problem(
                    access.path,
                    entry.line,
                    f"connection {entry.connection} is {connection.type},"
                    f" but the master file says SUFFIX={suffix}",
                )
            )
    return problems


def validate_pair(master: Master, access: Access) -> list[Problem]:
    """Checks that compare the two files. Both must already be free of errors."""
    problems = []
    for segment in master.segments:
        entry = access.segment(segment.name)
        if entry is None:
            problems.append(
                Problem(access.path, None, f"no entry for segment {segment.name} of the master")
            )
        else:
            problems += _check_keys(access, entry, segment)
            problems += _check_link(access, entry, master, segment)
    for entry in access.segments:
        if master.segment(entry.name) is None:
            problems.append(
                Problem(
                    access.path, entry.line, f"segment {entry.name} is not in {master.path.name}"
                )
            )
    return problems


def _check_file(master: Master) -> Iterator[Problem]:
    if master.suffix not in SUFFIXES:
        yield Problem(
            master.path,
            master.line,
            f"SUFFIX={master.suffix} is not supported (use {', '.join(SUFFIXES)})",
        )
    if master.name != master.path.stem.upper():
        yield Problem(
            master.path,
            master.line,
            f"FILENAME={master.name} differs from the file's own name;"
            f" reports will refer to it as {master.path.stem.upper()}",
            Severity.WARNING,
        )
    if not master.segments:
        yield Problem(master.path, master.line, "the file has no segments")


def _check_segments(master: Master) -> Iterator[Problem]:
    earlier: set[str] = set()
    for segment in master.segments:
        if segment.name in earlier:
            yield Problem(master.path, segment.line, f"segment {segment.name} appears twice")
        if not segment.fields:
            yield Problem(master.path, segment.line, f"segment {segment.name} has no fields")
        if segment.parent is None and earlier:
            yield Problem(
                master.path,
                segment.line,
                f"segment {segment.name} needs a PARENT; only the first segment can be the root",
            )
        if segment.parent is not None and segment.parent not in earlier:
            yield Problem(
                master.path,
                segment.line,
                f"PARENT={segment.parent} of segment {segment.name} is not an earlier segment",
            )
        earlier.add(segment.name)


def _check_names(master: Master, segment: Segment) -> Iterator[Problem]:
    first_seen: dict[str, int] = {}
    items: list[Field | Define] = [*segment.fields, *segment.defines]
    for item in sorted(items, key=lambda f: f.line):
        if item.name in first_seen:
            yield Problem(
                master.path,
                item.line,
                f"{item.name} is already defined on line {first_seen[item.name]}",
            )
        first_seen.setdefault(item.name, item.line)


def _check_defines(master: Master) -> Iterator[Problem]:
    """Every name in a DEFINE must be a real field, or a DEFINE from further up the file."""
    available: set[str] = set()
    for segment in master.segments:
        for field in segment.fields:
            available |= {field.name, f"{segment.name}.{field.name}"}
    all_defines = {d.name for s in master.segments for d in s.defines}

    for segment in master.segments:
        for define in segment.defines:
            for name in referenced_names(define.expression):
                if name in available:
                    continue
                reason = (
                    "which must be defined before it"
                    if name in all_defines
                    else "which is not a field in this file"
                )
                yield Problem(
                    master.path, define.line, f"DEFINE {define.name} uses {name}, {reason}"
                )
            available |= {define.name, f"{segment.name}.{define.name}"}


def referenced_names(expression: str) -> list[str]:
    """Field names used in an expression, in order, without repeats.

    This only picks out words; it does not check the expression's grammar.
    """
    text = _QUOTED.sub("''", expression)
    text = _DECODE_LIST.sub(r"\1", text)
    names = (match[1].upper() for match in _NAME_NOT_CALL.finditer(text))
    return list(dict.fromkeys(name for name in names if name not in _KEYWORDS))


def _check_keys(access: Access, entry: AccessSegment, segment: Segment) -> Iterator[Problem]:
    if isinstance(entry.keys, int):
        if entry.keys > len(segment.fields):
            yield Problem(
                access.path,
                entry.line,
                f"KEYS={entry.keys}, but segment {segment.name} has only"
                f" {len(segment.fields)} fields",
            )
        return
    for name in entry.keys:
        field = segment.field(name)
        if field is None:
            yield Problem(
                access.path, entry.line, f"KEYS: {name} is not a field in segment {segment.name}"
            )
        elif field.missing:
            yield Problem(
                access.path, entry.line, f"KEYS: {name} has MISSING=ON, so it cannot be a key"
            )


def _check_link(
    access: Access, entry: AccessSegment, master: Master, segment: Segment
) -> Iterator[Problem]:
    """KEYFLD and IXFLD say how a child segment joins to its parent."""
    parent = master.segment(segment.parent) if segment.parent else None
    if parent is None:
        if entry.parent_fields or entry.child_fields:
            yield Problem(
                access.path,
                entry.line,
                f"KEYFLD/IXFLD are only for segments with a PARENT; {segment.name} has none",
            )
        return
    if not entry.parent_fields or len(entry.parent_fields) != len(entry.child_fields):
        yield Problem(
            access.path,
            entry.line,
            f"segment {segment.name} needs KEYFLD (fields in {parent.name}) and IXFLD"
            f" (matching fields in {segment.name}), with the same number of fields in each",
        )
        return
    for parent_name, child_name in zip(entry.parent_fields, entry.child_fields, strict=True):
        parent_field, child_field = parent.field(parent_name), segment.field(child_name)
        if parent_field is None:
            yield Problem(
                access.path,
                entry.line,
                f"KEYFLD: {parent_name} is not a field in segment {parent.name}",
            )
        if child_field is None:
            yield Problem(
                access.path,
                entry.line,
                f"IXFLD: {child_name} is not a field in segment {segment.name}",
            )
        if parent_field and child_field:
            kinds = _family(parent_field.actual.kind), _family(child_field.actual.kind)
            if kinds[0] != kinds[1]:
                yield Problem(
                    access.path,
                    entry.line,
                    f"cannot join {parent_name} ({parent_field.actual.kind})"
                    f" to {child_name} ({child_field.actual.kind})",
                )


def _family(kind: Kind) -> str:
    if kind in NUMERIC:
        return "numeric"
    return "text" if kind in (Kind.ALPHA, Kind.TEXT) else kind.value
