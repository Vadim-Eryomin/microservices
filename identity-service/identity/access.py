"""All protected operations validate permissions in the transaction that uses them."""

import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, HTTPException, Request

from .database import Connection, Store
from .models import Permission, User
from .security import Token


def store(request: Request) -> Store:
    storage: Store = request.app.state.store
    return storage


Storage = Annotated[Store, Depends(store)]


@dataclass(frozen=True)
class Access:
    db: Connection
    user: User
    permissions: list[Permission]

    def allows(self, permission: str, edition: str) -> bool:
        return any(
            p.name == permission and p.edition_id in ("*", edition)
            for p in self.permissions
        )


def authorize(db: Connection, token: Token) -> Access:
    if (
        token.expires_at <= time.time()
        or db.execute(
            "SELECT 1 FROM revoked_tokens WHERE digest IN (%s, %s)",
            (token.digest, token.original),
        ).fetchone()
    ):
        raise HTTPException(401, "Сеанс завершён")
    row = db.execute(
        "SELECT id, email, display_name, created_at FROM users WHERE id=%s",
        (token.user_id,),
    ).fetchone()
    if not row:
        raise HTTPException(401, "Аккаунт недоступен")
    grants = db.execute(
        """SELECT g.id AS group_id,g.group_name,g.edition_id,unnest(g.permissions) AS name
           FROM groups g JOIN memberships m ON m.group_id=g.id
           WHERE m.user_id=%s ORDER BY g.edition_id,g.group_name""",
        (token.user_id,),
    )
    return Access(
        db, User.model_validate(row), [Permission.model_validate(p) for p in grants]
    )


@contextmanager
def authenticated(
    storage: Store,
    token: Token,
    *,
    admin: bool = False,
    write: bool = False,
    access_change: bool = False,
) -> Iterator[Access]:
    with storage.transaction(write=write, access_change=access_change) as db:
        access = authorize(db, token)
        if admin and not access.allows("identity.groups.manage", "*"):
            raise HTTPException(403, "Нужны права администратора групп")
        yield access
