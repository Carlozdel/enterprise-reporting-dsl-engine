"""Shared test fixtures."""

import glob
import os
import shutil
import subprocess
import tempfile
from collections.abc import Iterator
from pathlib import Path

import pytest


def _postgres_bin() -> Path | None:
    """Directory holding initdb and pg_ctl. Debian/Ubuntu keep it off PATH."""
    if found := shutil.which("initdb"):
        return Path(found).resolve().parent
    candidates = glob.glob("/usr/lib/postgresql/*/bin/initdb")
    if not candidates:
        return None
    return max((Path(c).parent for c in candidates), key=lambda p: float(p.parent.name))


@pytest.fixture(scope="session")
def postgres_dsn() -> Iterator[str]:
    """Connection string for a throwaway PostgreSQL server.

    It listens only on a Unix socket in its own temp directory, so it cannot clash with, or
    touch, any PostgreSQL already running on the machine.
    """
    bin_dir = _postgres_bin()
    if bin_dir is None:
        pytest.skip("PostgreSQL server binaries not found")

    # Not tmp_path: Unix socket paths are limited to about 100 characters.
    root = Path(tempfile.mkdtemp(prefix="dslpg"))
    data, log = root / "data", root / "server.log"
    env = {**os.environ, "LC_ALL": "C"}
    pg_ctl = [str(bin_dir / "pg_ctl"), "-D", str(data), "-w"]
    try:
        subprocess.run(
            [bin_dir / "initdb", "-D", data, "-U", "postgres", "-A", "trust", "-E", "UTF8"],
            check=True,
            env=env,
            stdout=subprocess.DEVNULL,
        )
        subprocess.run(
            [*pg_ctl, "-l", str(log), "-o", f"-k {root} -c listen_addresses=''", "start"],
            check=True,
            env=env,
            stdout=subprocess.DEVNULL,
        )
        yield f"host={root} user=postgres dbname=postgres"
    finally:
        if (data / "postmaster.pid").exists():
            subprocess.run([*pg_ctl, "-m", "immediate", "stop"], stdout=subprocess.DEVNULL)
        shutil.rmtree(root, ignore_errors=True)
