"""One-way, offline import from the old read-only SQLite file into an empty PostgreSQL database."""

import argparse
import json
import sqlite3
from contextlib import closing
from pathlib import Path

import psycopg
from psycopg.sql import SQL, Identifier, Placeholder

from .database import (
    Connection,
    InvalidationError,
    Store,
    close_approved_requests,
    migrate,
)
from .settings import database_url, epoch_path

TABLES = {
    "users": ("id", "email", "display_name", "password_hash", "created_at"),
    "groups": (
        "id",
        "group_name",
        "edition_id",
        "permissions",
        "created_by",
        "created_at",
    ),
    "memberships": ("group_id", "user_id", "added_by", "created_at"),
    "revoked_tokens": ("digest", "expires_at"),
    "access_requests": ("user_id", "edition_id", "created_at"),
}
REQUIRED = {"users", "groups", "memberships"}


class MigrationError(Exception):
    pass


def copy_table(source: sqlite3.Connection, db: Connection, name: str) -> int:
    fields = TABLES[name]
    insert = SQL("INSERT INTO {} ({}) VALUES ({})").format(
        Identifier(name),
        SQL(",").join(Identifier(column) for column in fields),
        SQL(",").join(Placeholder() for _ in fields),
    )
    count = 0
    # Column and table identifiers are from the fixed allowlist above.
    for row in source.execute(f'SELECT {",".join(fields)} FROM "{name}"'):
        values = list(row)
        if name == "groups":
            permissions = json.loads(values[3])
            if not isinstance(permissions, list) or not all(
                isinstance(p, str) for p in permissions
            ):
                raise MigrationError("Некорректный набор прав в старой группе")
            values[3] = permissions
        db.execute(insert, values)
        count += 1
    return count


def import_accounts(path: Path, storage: Store) -> dict[str, int]:
    uri = path.resolve(strict=True).as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as source:
        source.execute("PRAGMA query_only=ON")
        source.execute("BEGIN")
        tables = {
            r[0]
            for r in source.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        if not REQUIRED.issubset(tables):
            raise MigrationError(
                "Входной файл не содержит обязательных таблиц Identity"
            )
        with storage.transaction(access_change=True) as db:
            migrate(db)
            for name in TABLES:
                if db.execute(
                    SQL("SELECT 1 FROM {} LIMIT 1").format(Identifier(name))
                ).fetchone():
                    raise MigrationError("Целевая база Identity должна быть пустой")
            counts = {
                name: copy_table(source, db, name) for name in TABLES if name in tables
            }
            close_approved_requests(db)
            return counts


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    args = parser.parse_args()
    store = Store(database_url(), epoch_path())
    try:
        counts = import_accounts(args.source, store)
    except MigrationError as error:
        raise SystemExit(str(error)) from None
    except (
        OSError,
        sqlite3.Error,
        psycopg.Error,
        ValueError,
        TypeError,
        InvalidationError,
    ):
        raise SystemExit(
            "Перенос прерван. Проверьте конфигурацию, исходные данные и доступ к PostgreSQL."
        ) from None
    finally:
        store.close()
    print("Перенос завершён.", json.dumps(counts, ensure_ascii=False))


if __name__ == "__main__":
    main()
