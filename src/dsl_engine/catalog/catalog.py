"""Loads a directory of master and access files."""

from dataclasses import dataclass, field
from pathlib import Path

from .access import parse_access
from .connections import Connection, load_connections
from .master import parse_master
from .model import Access, Master
from .problems import Problem, has_errors
from .validate import validate_access, validate_master, validate_pair

CONNECTIONS_FILE = "connections.toml"


class CatalogError(Exception):
    """The catalog directory itself cannot be used."""


@dataclass(frozen=True)
class Entry:
    """One data source: its master file, its access file, and whatever is wrong with them."""

    name: str
    master_path: Path | None
    access_path: Path | None
    master: Master | None = None
    access: Access | None = None
    problems: list[Problem] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not has_errors(self.problems)


@dataclass(frozen=True)
class Catalog:
    path: Path
    entries: dict[str, Entry]
    connections: dict[str, Connection]
    connection_problems: list[Problem]

    @property
    def problems(self) -> list[Problem]:
        return [*self.connection_problems, *(p for e in self.entries.values() for p in e.problems)]


def load_catalog(path: Path) -> Catalog:
    """Read and check every file in the directory. Mistakes in files are reported, not raised."""
    if not path.is_dir():
        raise CatalogError(f"catalog directory not found: {path}")
    connections, connection_problems = load_connections(path / CONNECTIONS_FILE)

    files: dict[str, dict[str, Path]] = {}
    duplicates: dict[str, list[Problem]] = {}
    for file in sorted(path.iterdir()):
        extension = file.suffix.lower()
        if extension not in (".mas", ".acx") or not file.is_file():
            continue
        name = file.stem.upper()
        pair = files.setdefault(name, {})
        if extension in pair:
            message = f"same name as {pair[extension].name} (upper and lower case are equal)"
            duplicates.setdefault(name, []).append(Problem(file, None, message))
        else:
            pair[extension] = file

    entries = {
        name: _load_entry(name, pair.get(".mas"), pair.get(".acx"), connections)
        for name, pair in files.items()
    }
    for name, problems in duplicates.items():
        entries[name].problems.extend(problems)
    return Catalog(path, entries, connections, connection_problems)


def _load_entry(
    name: str,
    master_path: Path | None,
    access_path: Path | None,
    connections: dict[str, Connection],
) -> Entry:
    master: Master | None = None
    access: Access | None = None
    master_problems: list[Problem] = []
    access_problems: list[Problem] = []

    if master_path:
        text = _read(master_path, master_problems)
        if text is not None:
            master, master_problems = parse_master(text, master_path)
            # With fields missing because of errors, name checks would blame the wrong lines.
            if master and not has_errors(master_problems):
                master_problems += validate_master(master)
    if access_path:
        text = _read(access_path, access_problems)
        if text is not None:
            access, access_problems = parse_access(text, access_path)
            access_problems += validate_access(
                access, master.suffix if master else None, connections
            )

    if master_path and not access_path:
        expected = master_path.with_suffix(".acx")
        access_problems.append(Problem(master_path, None, f"no access file ({expected.name})"))
    if access_path and not master_path:
        expected = access_path.with_suffix(".mas")
        master_problems.append(Problem(access_path, None, f"no master file ({expected.name})"))

    problems = [*master_problems, *access_problems]
    if master and access and not has_errors(problems):
        problems += validate_pair(master, access)
    return Entry(name, master_path, access_path, master, access, problems)


def _read(path: Path, problems: list[Problem]) -> str | None:
    try:
        return path.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError:
        problems.append(Problem(path, None, "is not UTF-8 text"))
    except OSError as error:
        problems.append(Problem(path, None, f"cannot be read: {error.strerror}"))
    return None
