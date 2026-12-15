"""PostgreSQL transactions and one-way invalidation of authorization snapshots."""

import hashlib
import logging
import os
import secrets
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import RLock
from typing import TypeAlias

import psycopg
from psycopg.rows import DictRow, dict_row
from psycopg.sql import SQL

from .projection import signed_snapshot

logger = logging.getLogger("uvicorn.error")
Connection: TypeAlias = psycopg.Connection[DictRow]
MIGRATIONS = Path(__file__).with_name("migrations")


class InvalidationError(Exception):
    """The access change cannot be committed without notifying readers."""


def write_atomic(path: Path, content: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete=False) as marker:
        tmp = Path(marker.name)
        try:
            marker.write(content)
            marker.flush()
            os.fchmod(marker.fileno(), 0o644)
            os.fsync(marker.fileno())
            tmp.replace(path)
        finally:
            tmp.unlink(missing_ok=True)


def publish_snapshot(path: Path, epoch: str, snapshot: bytes) -> None:
    """A failed secondary publication must not turn a committed change into a failure."""
    try:
        # A newer writer may already have invalidated this generation.
        if path.read_bytes() == epoch.encode("ascii"):
            write_atomic(path.with_name(path.name + ".snapshot"), snapshot)
    except OSError:
        logger.error('{"event":"identity_snapshot_write_failed","fallback":"http"}')


def close_approved_requests(db: Connection, group_id: str | None = None) -> None:
    """Close exactly the requests covered by current membership and scope."""
    db.execute(
        """DELETE FROM access_requests a USING memberships m, groups g
           WHERE m.group_id=g.id AND a.user_id=m.user_id
             AND (%s::text IS NULL OR g.id=%s)
             AND 'proposal.submit'=ANY(g.permissions)
             AND g.edition_id IN ('*', a.edition_id)""",
        (group_id, group_id),
    )


def migrate(db: Connection) -> None:
    db.execute(
        """CREATE TABLE IF NOT EXISTS identity_migrations (
           name text PRIMARY KEY, sha256 text NOT NULL,
           applied_at timestamptz NOT NULL DEFAULT now())"""
    )
    files = sorted(MIGRATIONS.glob("*.sql"))
    if not files:
        raise RuntimeError("Identity migrations are missing")
    for path in files:
        content = path.read_bytes()
        checksum = hashlib.sha256(content).hexdigest()
        applied = db.execute(
            "SELECT sha256 FROM identity_migrations WHERE name=%s", (path.name,)
        ).fetchone()
        if applied:
            if applied["sha256"] != checksum:
                raise RuntimeError(f"Changed Identity migration {path.name}")
            continue
        db.execute(SQL(content.decode("utf-8")))
        db.execute(
            "INSERT INTO identity_migrations (name, sha256) VALUES (%s, %s)",
            (path.name, checksum),
        )


class Store:
    def __init__(
        self, dsn: str, epoch_path: Path | None = None, jwt_secret: str | None = None
    ) -> None:
        self._jwt_secret = jwt_secret
        self.dsn = dsn
        self.epoch_path = epoch_path
        self._lock = RLock()
        self._connection: Connection | None = None

    def _connect(self) -> Connection:
        if self._connection is None or self._connection.closed:
            self._connection = psycopg.connect(
                self.dsn,
                autocommit=True,
                row_factory=dict_row,
                connect_timeout=3,
                application_name="identity",
            )
        return self._connection

    @contextmanager
    def transaction(
        self, *, access_change: bool = False, write: bool = False
    ) -> Iterator[Connection]:
        """Keep authorization checks and writes together, including during startup."""
        with self._lock:
            db = self._connect()
            epoch_path = self.epoch_path if access_change else None
            snapshot: bytes | None = None
            with db.transaction():
                db.execute("SET LOCAL statement_timeout = '10s'")
                # Coordinate readers with other Identity processes on the same DB.
                if write or access_change:
                    db.execute(
                        "SELECT pg_advisory_xact_lock(hashtext('identity.access'))"
                    )
                else:
                    db.execute(
                        "SELECT pg_advisory_xact_lock_shared(hashtext('identity.access'))"
                    )
                yield db
                if epoch_path is not None:
                    epoch = secrets.token_hex(32)
                    if self._jwt_secret:
                        snapshot = signed_snapshot(db, epoch, self._jwt_secret)
                    # Invalidate old grants before commit, never expose uncommitted ones.
                    try:
                        write_atomic(epoch_path, epoch.encode("ascii"))
                    except OSError as error:
                        raise InvalidationError from error
            if epoch_path is not None and snapshot is not None:
                publish_snapshot(epoch_path, epoch, snapshot)

    def initialize(self) -> None:
        with self.transaction(access_change=True) as db:
            migrate(db)
            close_approved_requests(db)

    def close(self) -> None:
        with self._lock:
            if self._connection is not None:
                self._connection.close()
