"""One PostgreSQL connection per selection shard, with nested command transactions."""

from __future__ import annotations

import json
import threading
import uuid
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from functools import wraps
from typing import Any, Concatenate, ParamSpec, Protocol, TypeVar

import psycopg
from psycopg.abc import QueryNoTemplate as Query
from psycopg.rows import RowMaker

import cfp
import domain_schema

from .identity import DomainError


class Row(dict[str, Any]):
    """Column names for the domain and optional positional access for scalar queries."""

    def __getitem__(self, key: str | int) -> Any:
        if isinstance(key, int):
            return tuple(self.values())[key]
        return super().__getitem__(key)


def _row_factory(cursor: psycopg.Cursor[Row]) -> RowMaker[Row]:
    names = tuple(field.name for field in cursor.description or ())

    def make_row(values: Sequence[Any]) -> Row:
        return Row(zip(names, values, strict=True))

    return make_row


def connect(dsn: str) -> psycopg.Connection[Row]:
    return psycopg.connect(
        dsn,
        row_factory=_row_factory,
        autocommit=True,
        connect_timeout=5,
        application_name="conference-selection",
    )


class PostgresSession:
    """Lock a physical connection for the full lifetime of each transaction."""

    def __init__(
        self,
        path: str,
        configure: Callable[[psycopg.Connection[Row]], None] | None = None,
    ) -> None:
        self.path = path
        self.lock = threading.RLock()
        self._configure = configure
        self._depth = 0
        self._closed = False
        self.db = self._connect()

    def _connect(self) -> psycopg.Connection[Row]:
        db = connect(self.path)
        try:
            if self._configure:
                with db.transaction():
                    self._configure(db)
            return db
        except BaseException:
            db.close()
            raise

    def close(self) -> None:
        with self.lock:
            self._closed = True
            self.db.close()

    def _connection(self) -> psycopg.Connection[Row]:
        """Under the store lock, replace a failed session only between operations."""
        if self.db.broken and not self._closed:
            if self._depth:
                # The driver no longer knows whether the transaction was open.
                # Starting a new session here would split a single command.
                raise psycopg.OperationalError("Transaction connection lost")
            self.db = self._connect()
        return self.db

    @contextmanager
    def _transaction(self) -> Iterator[psycopg.Connection[Row]]:
        with self.lock:
            db = self._connection()
            self._depth += 1
            try:
                with db.transaction():
                    yield db
                    # psycopg skips COMMIT on a dead session. A command that
                    # caught a statement error must still fail at this boundary.
                    if db.closed:
                        raise psycopg.OperationalError("Transaction connection lost")
            finally:
                self._depth -= 1


class Store(PostgresSession):
    def __init__(self, path: str) -> None:
        super().__init__(path)
        try:
            with self.atomic():
                domain_schema.initialize(self.db)
        except BaseException:
            self.close()
            raise

    @contextmanager
    def atomic(self) -> Iterator[None]:
        """Serialize writers per shard even across processes. Nested commands use savepoints."""
        with self._transaction() as db:
            if self._depth == 1:
                db.execute("SET LOCAL lock_timeout='5s'")
                db.execute(
                    "SELECT pg_advisory_xact_lock(hashtextextended('cfp:' || current_schema(), 0))"
                )
            yield

    def get(self, sql: Query, args: tuple[Any, ...] = ()) -> Row | None:
        with self.lock:
            return self._connection().execute(sql, args).fetchone()

    def one(self, sql: Query, args: tuple[Any, ...] = ()) -> Row:
        result = self.get(sql, args)
        if result is None:
            raise DomainError(409, "Не найдены данные для выполнения операции")
        return result

    def all(self, sql: Query, args: tuple[Any, ...] = ()) -> list[Row]:
        with self.lock:
            return self._connection().execute(sql, args).fetchall()

    def emit(self, kind: str, payload: dict[str, Any]) -> str:
        event_id = str(uuid.uuid4())
        with self.lock:
            self._connection().execute(
                "INSERT INTO outbox(id,kind,payload,created_at) VALUES(%s,%s,%s,%s)",
                (event_id, kind, json.dumps(payload, ensure_ascii=False), cfp.now()),
            )
        return event_id

    def proposal(self, pid: str) -> Row:
        proposal = self.get("SELECT * FROM proposals WHERE id=%s", (pid,))
        if not proposal:
            raise DomainError(404, "Заявка не найдена")
        return proposal


class HasStore(Protocol):
    s: Store


Subject = TypeVar("Subject", bound=HasStore)
Params = ParamSpec("Params")
Result = TypeVar("Result")


def command(
    method: Callable[Concatenate[Subject, Params], Result],
) -> Callable[Concatenate[Subject, Params], Result]:
    @wraps(method)
    def wrapped(
        self: Subject, /, *args: Params.args, **kwargs: Params.kwargs
    ) -> Result:
        with self.s.atomic():
            return method(self, *args, **kwargs)

    return wrapped
