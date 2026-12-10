"""Usage: python -m sandbox up | down"""

import argparse
import sys

from .company import Sandbox, SandboxError
from .postgres import PostgresError

SOURCES = {
    "sales": "DuckDB",
    "customers": "PostgreSQL",
    "store": "PostgreSQL",
    "products": "SQLite",
    "stock": "SQLite",
    "vendors": "REST API",
}


def main() -> int:
    parser = argparse.ArgumentParser(prog="python -m sandbox", description=__doc__)
    parser.add_argument(
        "action", choices=["up", "down"], help="up: start and refill the sources; down: stop them"
    )
    action = parser.parse_args().action
    sandbox = Sandbox()
    try:
        if action == "down":
            sandbox.down()
            print("Stopped. The data stays in .sandbox/ and can be deleted.")
            return 0
        tables = sandbox.up()
    except (SandboxError, PostgresError) as error:
        print(f"sandbox: {error}", file=sys.stderr)
        return 1
    for name, source in SOURCES.items():
        print(f"{name:<10} {source:<11} {len(tables[name].rows):>7,} rows")
    print(f"\nPostgreSQL is on port {sandbox.postgres_port}, the API on port {sandbox.api_port}.")
    print("Stop them with: uv run python -m sandbox down")
    return 0


if __name__ == "__main__":
    sys.exit(main())
