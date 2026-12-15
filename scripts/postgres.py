"""Private development cluster. Never start, stop, or modify a system PostgreSQL service."""

import os
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from importlib.metadata import distribution
from pathlib import Path
from tempfile import TemporaryDirectory

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo

ROOT = Path(__file__).resolve().parents[1]
BIN = Path(str(distribution("pgserver").locate_file("pgserver/pginstall/bin")))
DATABASES = {
    "AUTH_DATABASE_URL": "identity",
    "DATABASE_URL": "cfp0",
    "SHARD_1_URL": "cfp1",
}


@contextmanager
def cluster(path: Path) -> Iterator[str]:
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    data = path / "data"
    if not (data / "PG_VERSION").exists():
        subprocess.run(
            [
                BIN / "initdb",
                "-D",
                data,
                "-U",
                "postgres",
                "--auth-local=trust",
                "--auth-host=reject",
                "--encoding=UTF8",
                "--locale=C",
            ],
            check=True,
            stdout=subprocess.DEVNULL,
        )
    # This socket is reachable only by the owner of the randomly named directory.
    with TemporaryDirectory(prefix="section-pg-", dir="/tmp") as directory:
        ctl = [str(BIN / "pg_ctl"), "-D", str(data), "-w"]
        subprocess.run(
            [*ctl, "-l", path / "server.log", "-o", f"-h '' -k {directory}", "start"],
            check=True,
        )
        try:
            yield make_conninfo(host=directory, dbname="postgres", user="postgres")
        finally:
            subprocess.run([*ctl, "stop", "-m", "fast"], check=True)


def provision(dsn: str) -> dict[str, str]:
    result: dict[str, str] = {}
    with psycopg.connect(dsn, autocommit=True) as db:
        for variable, name in DATABASES.items():
            ident = sql.Identifier(name)
            if not db.execute(
                "SELECT FROM pg_roles WHERE rolname=%s", (name,)
            ).fetchone():
                db.execute(sql.SQL("CREATE ROLE {} LOGIN").format(ident))
            if not db.execute(
                "SELECT FROM pg_database WHERE datname=%s", (name,)
            ).fetchone():
                db.execute(sql.SQL("CREATE DATABASE {} OWNER {}").format(ident, ident))
            db.execute(sql.SQL("REVOKE ALL ON DATABASE {} FROM PUBLIC").format(ident))
            result[variable] = make_conninfo(dsn, user=name, dbname=name)
    return result


def import_legacy(path: Path, urls: dict[str, str], marker: Path) -> None:
    """Optional one-way import. Resume per database, never clobber an existing database."""
    files = (
        ("identity.sqlite3", "identity-service", ["-m", "identity.import_legacy"]),
        ("cfp.sqlite3", "selection-service", ["import_sqlite.py", "--shard", "0"]),
        ("cfp-1.sqlite3", "selection-service", ["import_sqlite.py", "--shard", "1"]),
    )
    for filename, folder, command in files:
        source = path / filename
        imported = marker.parent / ("imported-" + filename)
        if not source.is_file() or imported.exists():
            continue
        subprocess.run(
            [sys.executable, *command, str(source)],
            cwd=ROOT / folder,
            check=True,
            env={**os.environ, **urls, "AUTH_EPOCH_PATH": str(marker)},
        )
        imported.touch(mode=0o600, exist_ok=False)


def test_run(command: list[str]) -> int:
    if os.getenv("CFP_TEST_DATABASE_URL"):
        return subprocess.call(command, cwd=ROOT)
    with (
        TemporaryDirectory(prefix="section-tests-") as directory,
        cluster(Path(directory)) as url,
    ):
        return subprocess.call(
            command, cwd=ROOT, env={**os.environ, "CFP_TEST_DATABASE_URL": url}
        )


if __name__ == "__main__":
    if len(sys.argv) < 2:
        raise SystemExit("Pass a test command to scripts/postgres.py")
    raise SystemExit(test_run(sys.argv[1:]))
