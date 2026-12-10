"""The dsl command: inspect and check the metadata catalog."""

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from .catalog import Catalog, CatalogError, Entry, Severity, has_errors, load_catalog
from .catalog.live import check_sources
from .catalog.model import Segment


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        catalog = load_catalog(args.catalog)
        if args.command == "list":
            return _list(catalog)
        if args.command == "show":
            return _show(catalog, args.name)
        return _check(catalog, args.live)
    except CatalogError as error:
        print(f"dsl: {error}", file=sys.stderr)
        return 2


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="dsl", description="Inspect the metadata catalog.")
    parser.add_argument(
        "--catalog",
        type=Path,
        default=Path("catalog"),
        metavar="DIR",
        help="directory with the .mas and .acx files (default: ./catalog)",
    )
    commands = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")
    commands.add_parser("list", help="list the master and access files and their status")
    show = commands.add_parser("show", help="show the fields of one file")
    show.add_argument("name", metavar="FILE", help="for example: sales")
    check = commands.add_parser("check", help="report every problem in the catalog")
    check.add_argument(
        "--live",
        action="store_true",
        help="also compare with the real tables and APIs (they must be running)",
    )
    return parser


def _list(catalog: Catalog) -> int:
    if not catalog.entries:
        print(f"No .mas or .acx files in {catalog.path}")
        return 0
    rows = [
        (
            entry.name,
            entry.master_path.name if entry.master_path else "(missing)",
            entry.access_path.name if entry.access_path else "(missing)",
            entry.master.suffix if entry.master else "-",
            _locations(entry),
            str(sum(len(s.fields) for s in entry.master.segments)) if entry.master else "-",
            str(sum(len(s.defines) for s in entry.master.segments)) if entry.master else "-",
            _status(entry),
        )
        for entry in catalog.entries.values()
    ]
    _table(
        ("FILE", "MASTER", "ACCESS", "SUFFIX", "SOURCE", "FIELDS", "VIRTUAL", "STATUS"),
        rows,
        right=(5, 6),
    )
    if catalog.problems:
        print("\nRun 'dsl check' for details.")
    return 0


def _locations(entry: Entry) -> str:
    segments = entry.access.segments if entry.access else ()
    return ", ".join(f"{s.connection}:{s.table}" for s in segments) or "-"


def _status(entry: Entry) -> str:
    counts = [
        (sum(p.severity is severity for p in entry.problems), severity.value)
        for severity in Severity
    ]
    return ", ".join(_count(n, word) for n, word in counts if n) or "ok"


def _show(catalog: Catalog, name: str) -> int:
    entry = catalog.entries.get(name.upper())
    if entry is None:
        known = ", ".join(catalog.entries) or "none"
        print(f"dsl: no file named {name.upper()} (available: {known})", file=sys.stderr)
        return 2

    heading = entry.name
    if entry.master and entry.master.description:
        heading += f" - {entry.master.description}"
    print(heading)
    print(f"Master: {entry.master_path or '(missing)'}")
    print(f"Access: {entry.access_path or '(missing)'}")
    for segment in entry.master.segments if entry.master else ():
        _show_segment(entry, segment)
    if entry.problems:
        print("\nProblems")
        for problem in entry.problems:
            print(f"  {problem}")
    return 0


def _show_segment(entry: Entry, segment: Segment) -> None:
    parent = f", child of {segment.parent}" if segment.parent else ""
    print(f"\nSegment {segment.name} ({segment.segtype}{parent})")
    location = entry.access.segment(segment.name) if entry.access else None
    keys: tuple[str, ...] = ()
    if location:
        keys = location.key_fields(segment)
        print(f"  Source: {location.connection}, {location.table}")
        if location.parent_fields:
            print(
                f"  Joined: {'/'.join(location.parent_fields)} = {'/'.join(location.child_fields)}"
            )
    print()
    _table(
        ("FIELD", "COLUMN", "USAGE", "ACTUAL", "KEY", "MISSING", "TITLE"),
        [
            (
                f.name,
                f.alias,
                str(f.usage),
                str(f.actual),
                "key" if f.name in keys else "",
                "ON" if f.missing else "",
                (f.title or "").replace(",", " "),
            )
            for f in segment.fields
        ],
        indent="  ",
    )
    if segment.defines:
        print("\n  Virtual fields")
        for define in segment.defines:
            expression = " ".join(define.expression.split())
            print(f"    {define.name}/{define.usage} = {expression}")


def _check(catalog: Catalog, live: bool) -> int:
    problems = catalog.problems
    if live:
        problems = problems + check_sources(catalog)
    for problem in problems:
        print(problem)
    errors = sum(p.severity is Severity.ERROR for p in problems)
    scope = "checked against their sources" if live else "checked"
    print(
        f"{_count(len(catalog.entries), 'file')} {scope}:"
        f" {_count(errors, 'error')}, {_count(len(problems) - errors, 'warning')}"
    )
    return 1 if has_errors(problems) else 0


def _count(number: int, word: str) -> str:
    return f"{number} {word}" if number == 1 else f"{number} {word}s"


def _table(
    header: tuple[str, ...],
    rows: Sequence[tuple[str, ...]],
    right: tuple[int, ...] = (),
    indent: str = "",
) -> None:
    widths = [max(len(row[i]) for row in [header, *rows]) for i in range(len(header))]
    for row in [header, tuple("-" * width for width in widths), *rows]:
        cells = (
            cell.rjust(width) if i in right else cell.ljust(width)
            for i, (cell, width) in enumerate(zip(row, widths, strict=True))
        )
        print((indent + "  ".join(cells)).rstrip())


if __name__ == "__main__":
    sys.exit(main())
