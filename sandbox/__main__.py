"""The command that starts and stops the demo sources."""

import argparse
import sys
import time

from .company import Sandbox, SandboxError
from .data import DEFAULT_SALES
from .postgres import PostgresError

SOURCES = {
    "sales": "DuckDB",
    "orders": "PostgreSQL",
    "customers": "PostgreSQL",
    "store": "PostgreSQL",
    "products": "SQLite",
    "stock": "SQLite",
    "vendors": "REST API",
}


def main() -> int:
    parser = argparse.ArgumentParser(prog="python -m sandbox", description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    up = actions.add_parser("up", help="start the sources, filling them the first time")
    up.add_argument(
        "--sales",
        type=_rows,
        metavar="N",
        help=f"number of sales lines (default: keep what is there, or {DEFAULT_SALES:,})",
    )
    up.add_argument("--refill", action="store_true", help="generate the data again")
    actions.add_parser("down", help="stop the sources and keep their data")
    args = parser.parse_args()

    sandbox = Sandbox()
    try:
        if args.action == "down":
            sandbox.down()
            print("Stopped. The data stays in .sandbox/ and can be deleted.")
            return 0
        print("Starting. Filling the sources for the first time takes a minute or two.", flush=True)
        started = time.monotonic()
        filled = sandbox.up(args.sales, args.refill)
    except (SandboxError, PostgresError) as error:
        print(f"sandbox: {error}", file=sys.stderr)
        return 1
    counts = sandbox.row_counts()
    for name, source in SOURCES.items():
        print(f"{name:<10} {source:<11} {counts[name]:>12,} rows")
    state = f"Filled in {time.monotonic() - started:.0f} s" if filled else "The data was kept"
    print(f"\n{state}. PostgreSQL: port {sandbox.postgres_port}. API: port {sandbox.api_port}.")
    print("Stop them with: uv run python -m sandbox down")
    return 0


def _rows(text: str) -> int:
    number = int(text.replace(",", "").replace("_", ""))
    if not 1_000 <= number <= 100_000_000:
        raise argparse.ArgumentTypeError("must be between 1,000 and 100,000,000")
    return number


if __name__ == "__main__":
    sys.exit(main())
