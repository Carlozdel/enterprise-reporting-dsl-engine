"""The dsl command: run reports, and inspect and check the metadata catalog."""

import argparse
import os
import sys
import time
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

from .calculate import CalculationError
from .catalog import Catalog, CatalogError, Entry, Severity, has_errors, load_catalog
from .catalog.live import check_sources
from .catalog.model import Segment
from .display import print_report
from .execute import run_plan
from .language import LanguageError, parse_report
from .language.syntax import Request
from .planner import Plan, ReportErrors, Session
from .sources import SourceError


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        catalog = load_catalog(args.catalog)
        if args.command == "list":
            return _list(catalog)
        if args.command == "show":
            return _show(catalog, args.name)
        if args.command == "check":
            return _check(catalog, args.live)
        return _run(catalog, args.report, args.sql)
    except CatalogError as error:
        print(f"dsl: {error}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("\ndsl: stopped", file=sys.stderr)
        return 130
    except BrokenPipeError:
        # The reader, such as "head", has seen enough. Keep Python from complaining about it.
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        return 0


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="dsl", description="Run reports and inspect the metadata catalog."
    )
    parser.add_argument(
        "--catalog",
        type=Path,
        default=Path("catalog"),
        metavar="DIR",
        help="directory with the .mas and .acx files (default: ./catalog)",
    )
    commands = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")
    run = commands.add_parser("run", help="run the reports in a .fex file")
    run.add_argument("report", type=Path, metavar="REPORT", help="for example: reports/sales.fex")
    run.add_argument("--sql", action="store_true", help="show the SQL instead of running it")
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


def _run(catalog: Catalog, path: Path, show_sql: bool) -> int:
    try:
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as error:
        reason = error.strerror if isinstance(error, OSError) else "it is not UTF-8 text"
        print(f"dsl: cannot read {path}: {reason}", file=sys.stderr)
        return 2

    try:
        statements = parse_report(text)
    except LanguageError as error:
        print(f"{path}:{error.line}: error: {error}", file=sys.stderr)
        print("dsl: nothing ran, because the file cannot be read to the end", file=sys.stderr)
        return 1

    total = sum(isinstance(statement, Request) for statement in statements)
    done = 0
    session = Session(catalog)
    for statement in statements:
        try:
            plan = session.plan(statement)
            if plan is None:
                continue
            if done:
                print()
            if show_sql:
                print(f"-- {plan.file}: {plan.connection.name} ({plan.connection.type})")
                print(f"{plan.sql};")
                if plan.calculations:
                    names = ", ".join(calculation.name for calculation in plan.calculations)
                    print(f"-- COMPUTE, on the lines this returns: {names}")
            else:
                _print_plan(plan)
        except (ReportErrors, SourceError, CalculationError) as error:
            # Whatever follows may depend on this statement, so it is not even looked at.
            sys.stdout.flush()
            if isinstance(error, ReportErrors):
                for mistake in error.errors:
                    print(f"{path}:{mistake.line}: error: {mistake}", file=sys.stderr)
            else:
                print(f"{path}:{statement.line}: error: {error}", file=sys.stderr)
            verb = "translated" if show_sql else "completed"
            progress = f"{done} of {_count(total, 'request')} {verb}"
            print(f"dsl: stopped at line {statement.line}; {progress}", file=sys.stderr)
            return 1
        done += 1
    if not total:
        print(f"dsl: there is no TABLE FILE request in {path}", file=sys.stderr)
        return 1
    return 0


def _print_plan(plan: Plan) -> None:
    started = time.monotonic()
    lines = 0

    def counted() -> Iterator[Sequence[Any]]:
        nonlocal lines
        for row in run_plan(plan):
            lines += 1
            yield row

    printed = False
    try:
        for line in print_report(plan.columns, counted()):
            print(line)
            printed = True
    except (SourceError, CalculationError) as error:
        if printed:
            raise type(error)(f"{error} (the report above is incomplete)") from error
        raise
    sys.stdout.flush()
    # Not part of the report, so it stays out of the way when the output goes to a file.
    elapsed = time.monotonic() - started
    print(f"\n{plan.file}: {_count(lines, 'line')}, {elapsed:.2f} s", file=sys.stderr)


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
    return f"{number:,} {word}" if number == 1 else f"{number:,} {word}s"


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
