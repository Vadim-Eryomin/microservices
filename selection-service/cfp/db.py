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


class Store:
    def __init__(self, path: str) -> None:
        self.path = path
        self.lock = threading.RLock()
        self.db = connect(path)
        try:
            with self.atomic():
                domain_schema.initialize(self.db)
        except BaseException:
            self.db.close()
            raise

    @contextmanager
    def atomic(self) -> Iterator[None]:
        """Serialize writers per shard even across processes. Nested commands use savepoints."""
        with self.lock:
            outer = self.db.info.transaction_status == psycopg.pq.TransactionStatus.IDLE
            with self.db.transaction():
                if outer:
                    self.db.execute("SET LOCAL lock_timeout='5s'")
                    self.db.execute(
                        "SELECT pg_advisory_xact_lock(hashtextextended('cfp:' || current_schema(), 0))"
                    )
                yield

    def get(self, sql: Query, args: tuple[Any, ...] = ()) -> Row | None:
        with self.lock:
            return self.db.execute(sql, args).fetchone()

    def one(self, sql: Query, args: tuple[Any, ...] = ()) -> Row:
        result = self.get(sql, args)
        if result is None:
            raise DomainError(409, "Не найдены данные для выполнения операции")
        return result

    def all(self, sql: Query, args: tuple[Any, ...] = ()) -> list[Row]:
        with self.lock:
            return self.db.execute(sql, args).fetchall()

    def emit(self, kind: str, payload: dict[str, Any]) -> str:
        event_id = str(uuid.uuid4())
        self.db.execute(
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
