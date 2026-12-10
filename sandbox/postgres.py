"""A private PostgreSQL server that keeps everything inside one directory.

It listens on 127.0.0.1 only, with random passwords kept in a pgpass file. It does not touch any
PostgreSQL already installed or running on the machine.
"""

import glob
import os
import secrets
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

import psycopg

ADMIN, READER = "postgres", "report_reader"


class PostgresError(Exception):
    pass


def find_binaries() -> Path | None:
    """Directory holding initdb and pg_ctl. Debian and Ubuntu keep it off PATH."""
    if found := shutil.which("initdb"):
        return Path(found).resolve().parent
    candidates = [Path(p).parent for p in glob.glob("/usr/lib/postgresql/*/bin/initdb")]
    return max(candidates, key=lambda p: float(p.parent.name), default=None)


@dataclass(frozen=True)
class PostgresServer:
    root: Path
    port: int

    @property
    def passfile(self) -> Path:
        return self.root / "pgpass"

    @property
    def _data(self) -> Path:
        return self.root / "postgres"

    def connect(self, dbname: str = "postgres", autocommit: bool = False) -> psycopg.Connection:
        return psycopg.connect(
            host="127.0.0.1",
            port=self.port,
            user=ADMIN,
            passfile=str(self.passfile),
            dbname=dbname,
            autocommit=autocommit,
        )

    def is_running(self) -> bool:
        return self._data.is_dir() and self._pg_ctl("status", check=False) == 0

    def start(self) -> None:
        if not (self._data / "PG_VERSION").exists():
            self._create()
        if not self.is_running():
            options = (
                f"-p {self.port} -c listen_addresses=127.0.0.1 -c unix_socket_directories=''"
                # Nothing replicates this server, so loading a new table can skip the log.
                " -c wal_level=minimal -c max_wal_senders=0 -c max_wal_size=4GB"
            )
            self._pg_ctl("start", "-w", "-l", str(self.root / "postgres.log"), "-o", options)

    def stop(self) -> None:
        if self.is_running():
            self._pg_ctl("stop", "-w", "-m", "fast")

    def _create(self) -> None:
        shutil.rmtree(self._data, ignore_errors=True)
        passwords = {ADMIN: secrets.token_urlsafe(24), READER: secrets.token_urlsafe(24)}
        self.passfile.unlink(missing_ok=True)
        descriptor = os.open(self.passfile, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "w") as file:
            file.writelines(f"*:*:*:{user}:{word}\n" for user, word in passwords.items())

        initial = self.root / "initial-password"
        initial.touch(mode=0o600)
        initial.write_text(passwords[ADMIN])
        try:
            self._run(
                "initdb", "-D", str(self._data), "-U", ADMIN, "-A", "scram-sha-256", "-E", "UTF8",
                "--pwfile", str(initial),
            )  # fmt: skip
        finally:
            initial.unlink()

    def reader_password(self) -> str:
        for line in self.passfile.read_text().splitlines():
            *_, user, password = line.split(":")
            if user == READER:
                return password
        raise PostgresError(f"{self.passfile} has no password for {READER}")

    def _pg_ctl(self, action: str, *arguments: str, check: bool = True) -> int:
        return self._run("pg_ctl", action, "-D", str(self._data), *arguments, check=check)

    def _run(self, program: str, *arguments: str, check: bool = True) -> int:
        binaries = find_binaries()
        if binaries is None:
            raise PostgresError(
                "PostgreSQL server programs not found (on Debian/Ubuntu: apt install postgresql)"
            )
        # Output goes to a file, not a pipe: the server would hold a pipe open forever.
        log = self.root / "postgres-setup.log"
        with log.open("w") as output:
            code = subprocess.run(
                [str(binaries / program), *arguments],
                env={**os.environ, "LC_ALL": "C"},
                stdin=subprocess.DEVNULL,
                stdout=output,
                stderr=subprocess.STDOUT,
            ).returncode
        if check and code != 0:
            server_log = self.root / "postgres.log"
            details = log.read_text()
            if program == "pg_ctl" and server_log.exists():
                details += "\n".join(server_log.read_text().splitlines()[-5:])
            raise PostgresError(f"{program} failed:\n{details.strip()}")
        return code
