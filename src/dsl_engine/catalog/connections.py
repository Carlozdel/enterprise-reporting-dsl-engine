"""Connections: the names used by CONNECTION= in access files, and what they point to.

They live in connections.toml next to the .mas and .acx files, so moving from a test database to a
production one never means editing the catalog. Passwords do not belong in that file: PostgreSQL
connections use the standard mechanisms (passfile, ~/.pgpass or PGPASSWORD).
"""

import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from .problems import Problem

# For each type: the settings it needs, then the ones it may have.
_SETTINGS: dict[str, tuple[frozenset[str], frozenset[str]]] = {
    "duckdb": (frozenset({"path"}), frozenset()),
    "sqlite": (frozenset({"path"}), frozenset()),
    "postgres": (
        frozenset({"host", "dbname", "user"}),
        frozenset({"port", "passfile", "sslmode"}),
    ),
    "rest": (frozenset({"base_url"}), frozenset({"records", "next"})),
}
_FILE_SETTINGS = ("path", "passfile")

SUFFIXES = {"DUCKDB": "duckdb", "POSTGRES": "postgres", "SQLITE": "sqlite", "REST": "rest"}
"""The SUFFIX values a master file may use, and the connection type each one needs."""


SQL_DIALECTS = {"duckdb": "duckdb", "sqlite": "sqlite", "postgres": "postgres", "rest": "duckdb"}
"""The SQL each connection type understands. Rows from an API are loaded into DuckDB first."""


@dataclass(frozen=True)
class Connection:
    name: str
    type: str
    settings: dict[str, str] = field(default_factory=dict)


def load_connections(path: Path) -> tuple[dict[str, Connection], list[Problem]]:
    """Read connections.toml. File paths in it are relative to the file itself."""
    try:
        document = tomllib.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}, [Problem(path, None, "file not found; it defines the catalog's connections")]
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as error:
        return {}, [Problem(path, None, f"cannot be read: {error}")]

    connections: dict[str, Connection] = {}
    problems: list[Problem] = []

    def problem(message: str) -> None:
        problems.append(Problem(path, None, message))

    for raw_name, table in document.items():
        name = raw_name.upper()
        if not isinstance(table, dict):
            problem(f"'{raw_name}' is outside any [CONNECTION] section")
            continue
        if not re.fullmatch(r"[A-Z_]\w*", name):
            problem(f"[{raw_name}] is not a valid connection name")
            continue
        if name in connections:
            problem(f"connection {name} is defined twice")
            continue
        settings = {key: str(value) for key, value in table.items()}
        kind = settings.pop("type", "")
        if kind not in _SETTINGS:
            problem(f"connection {name}: type must be one of {', '.join(_SETTINGS)}, not '{kind}'")
            continue
        required, optional = _SETTINGS[kind]
        for missing in sorted(required - settings.keys()):
            problem(f"connection {name}: '{missing}' is required for type {kind}")
        for unknown in sorted(settings.keys() - required - optional):
            problem(f"connection {name}: '{unknown}' is not a setting for type {kind}")
        for key in _FILE_SETTINGS:
            if key in settings:
                expanded = Path(settings[key]).expanduser()
                settings[key] = str((path.parent / expanded).resolve())
        connections[name] = Connection(name, kind, settings)
    return connections, problems
