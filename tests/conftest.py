"""Shared test fixtures."""

import shutil
import socket
from collections.abc import Iterator
from pathlib import Path

import pytest

from dsl_engine.catalog import Catalog
from dsl_engine.language import parse_report
from dsl_engine.planner import Plan, Session
from sandbox.company import PROJECT, Sandbox
from sandbox.postgres import find_binaries

CATALOG = PROJECT / "catalog"
TEST_SALES = 20_000


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port: int = probe.getsockname()[1]
        return port


@pytest.fixture(scope="session")
def sandbox(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Sandbox]:
    """The fake company, on its own ports and files, so a running demo is never touched."""
    if find_binaries() is None:
        pytest.skip("PostgreSQL server programs not found")
    company = Sandbox(tmp_path_factory.mktemp("sandbox"), _free_port(), _free_port())
    try:
        company.up(sales=TEST_SALES)
        yield company
    finally:
        company.down()


@pytest.fixture
def catalog_copy(tmp_path: Path) -> Path:
    """A copy of the project's catalog that a test may damage."""
    return Path(shutil.copytree(CATALOG, tmp_path / "catalog"))


@pytest.fixture
def live_catalog(catalog_copy: Path, sandbox: Sandbox) -> Path:
    """The same, with its connections pointing at the test sandbox."""
    replace(catalog_copy / "connections.toml", "../.sandbox", str(sandbox.root))
    replace(catalog_copy / "connections.toml", "25432", str(sandbox.postgres_port))
    replace(catalog_copy / "connections.toml", "28080", str(sandbox.api_port))
    return catalog_copy


def plan_report(text: str, catalog: Catalog) -> list[Plan]:
    """The plans of all the requests in a report, without running any."""
    session = Session(catalog)
    plans = [session.plan(statement) for statement in parse_report(text)]
    return [plan for plan in plans if plan]


def replace(path: Path, old: str, new: str) -> None:
    text = path.read_text(encoding="utf-8")
    assert old in text, f"{old!r} is not in {path.name}"
    path.write_text(text.replace(old, new), encoding="utf-8")
