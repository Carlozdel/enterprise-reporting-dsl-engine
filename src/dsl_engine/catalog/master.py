"""Parser for master files (.mas)."""

import re
from dataclasses import replace
from pathlib import Path

from ..formats import FormatError, check_compatible, parse_actual, parse_usage
from .attributes import Attributes
from .declarations import Declaration, read_declarations
from .model import Define, Field, Master, Segment
from .problems import Problem

_DESCRIPTION = {"DESCRIPTION": "DESCRIPTION", "DESC": "DESCRIPTION", "REMARKS": "DESCRIPTION"}

_FILE = {"FILENAME": "FILENAME", "FILE": "FILENAME", "SUFFIX": "SUFFIX", **_DESCRIPTION}
_SEGMENT = {
    "SEGNAME": "SEGNAME",
    "SEGMENT": "SEGNAME",
    "SEGTYPE": "SEGTYPE",
    "PARENT": "PARENT",
    **_DESCRIPTION,
}
_FIELD = {
    "FIELDNAME": "FIELDNAME",
    "FIELD": "FIELDNAME",
    "ALIAS": "ALIAS",
    "SYNONYM": "ALIAS",
    "USAGE": "USAGE",
    "FORMAT": "USAGE",
    "ACTUAL": "ACTUAL",
    "MISSING": "MISSING",
    "TITLE": "TITLE",
    **_DESCRIPTION,
}
_DEFINE = {"TITLE": "TITLE", **_DESCRIPTION}

_FILE_IGNORED = frozenset({"DATASET", "CODEPAGE", "TRANS_INFO", "BV_NAMESPACE"})
_FIELD_IGNORED = frozenset(
    {"ACCEPT", "FIELDTYPE", "HELPMESSAGE", "INDEX", "PROPERTY", "REFERENCE", "WITHIN"}
)
_FIELD_ORDER = ("FIELDNAME", "ALIAS", "USAGE", "ACTUAL")

_SEGTYPE = re.compile(r"S\d{0,3}|SH\d{0,3}|U")


def parse_master(text: str, path: Path) -> tuple[Master | None, list[Problem]]:
    """Read a master file. The master is None if there was no usable FILENAME declaration."""
    declarations, problems = read_declarations(text, path)
    master: Master | None = None
    segments: list[Segment] = []

    for declaration in declarations:
        kind = _kind(declaration)
        if kind == "FILE":
            if master or segments:
                problems.append(
                    Problem(path, declaration.line, "FILENAME must appear once, at the top")
                )
            else:
                master = _file(declaration, path, problems)
        elif kind == "SEGMENT":
            if segment := _segment(declaration, path, problems):
                segments.append(segment)
        elif kind in ("FIELD", "DEFINE"):
            parsed = (
                _field(declaration, path, problems)
                if kind == "FIELD"
                else _define(declaration, path, problems)
            )
            if not segments:
                problems.append(
                    Problem(path, declaration.line, f"{kind} must come after a SEGNAME declaration")
                )
            elif isinstance(parsed, Field):
                segments[-1] = replace(segments[-1], fields=(*segments[-1].fields, parsed))
            elif isinstance(parsed, Define):
                segments[-1] = replace(segments[-1], defines=(*segments[-1].defines, parsed))
        else:
            problems.append(
                Problem(
                    path,
                    declaration.line,
                    f"unsupported declaration {kind}"
                    " (expected FILENAME, SEGNAME, FIELDNAME or DEFINE)",
                )
            )

    if master is None:
        if not any(_kind(d) == "FILE" for d in declarations):
            problems.append(Problem(path, 1, "no FILENAME declaration"))
        return None, problems
    return replace(master, segments=tuple(segments)), problems


def _kind(declaration: Declaration) -> str:
    if declaration.define:
        return "DEFINE"
    if not declaration.attributes:
        return "(empty)"
    first = declaration.attributes[0]
    return {
        "FILENAME": "FILE",
        "FILE": "FILE",
        "SEGNAME": "SEGMENT",
        "SEGMENT": "SEGMENT",
        "FIELDNAME": "FIELD",
        "FIELD": "FIELD",
    }.get(first.key or "", first.key or f"'{first.value}'")


def _file(declaration: Declaration, path: Path, problems: list[Problem]) -> Master | None:
    attributes = Attributes(declaration, path, problems, _FILE, _FILE_IGNORED)
    name = attributes.name("FILENAME", "the file")
    suffix = attributes.require("SUFFIX", f"file {name}")
    if not name or not suffix:
        return None
    return Master(
        path, name, suffix.upper(), declaration.line, description=attributes.get("DESCRIPTION")
    )


def _segment(declaration: Declaration, path: Path, problems: list[Problem]) -> Segment | None:
    attributes = Attributes(declaration, path, problems, _SEGMENT)
    name = attributes.name("SEGNAME", "the segment")
    segtype = (attributes.get("SEGTYPE") or "S0").upper()
    if not _SEGTYPE.fullmatch(segtype):
        attributes.error(
            f"SEGTYPE {segtype} is not supported (use S0 for many rows per parent, U for one)",
            attributes.line_of("SEGTYPE"),
        )
    if not name:
        # Keep a placeholder so the fields that follow are not blamed for having no segment.
        name = f"SEGMENT_AT_LINE_{declaration.line}"
    parent = attributes.get("PARENT")
    return Segment(
        name,
        segtype,
        declaration.line,
        parent=parent.upper() if parent else None,
        description=attributes.get("DESCRIPTION"),
    )


def _field(declaration: Declaration, path: Path, problems: list[Problem]) -> Field | None:
    attributes = Attributes(declaration, path, problems, _FIELD, _FIELD_IGNORED, _FIELD_ORDER)
    name = attributes.name("FIELDNAME", "the field")
    if not name:
        return None
    owner = f"field {name}"
    alias = attributes.require("ALIAS", owner)
    usage_text = attributes.require("USAGE", owner)
    actual_text = attributes.require("ACTUAL", owner)
    missing = attributes.on_off("MISSING")

    usage = actual = None
    try:
        usage = parse_usage(usage_text) if usage_text else None
    except FormatError as error:
        attributes.error(f"{owner}: {error}", attributes.line_of("USAGE"))
    try:
        actual = parse_actual(actual_text) if actual_text else None
    except FormatError as error:
        attributes.error(f"{owner}: {error}", attributes.line_of("ACTUAL"))
    if not alias or not usage or not actual:
        return None

    try:
        check_compatible(usage, actual)
    except FormatError as error:
        attributes.error(f"{owner}: {error}", attributes.line_of("USAGE"))
    if usage.kind == actual.kind and usage.length and actual.length:
        if usage.text.startswith("A") and usage.length < actual.length:
            attributes.warning(
                f"{owner}: USAGE {usage} is shorter than ACTUAL {actual}, so values may be cut off",
                attributes.line_of("USAGE"),
            )
    return Field(
        name,
        alias,
        usage,
        actual,
        declaration.line,
        missing=missing,
        title=attributes.get("TITLE"),
        description=attributes.get("DESCRIPTION"),
    )


def _define(declaration: Declaration, path: Path, problems: list[Problem]) -> Define | None:
    header = declaration.define
    assert header
    attributes = Attributes(declaration, path, problems, _DEFINE)
    try:
        usage = parse_usage(header.usage)
    except FormatError as error:
        attributes.error(f"DEFINE {header.name}: {error}")
        return None
    return Define(
        header.name,
        usage,
        header.expression,
        declaration.line,
        missing=header.missing,
        title=attributes.get("TITLE"),
        description=attributes.get("DESCRIPTION"),
    )
