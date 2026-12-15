"""Compare request data and effective grants before and inside the write transaction."""

import hashlib
import json
from collections.abc import Callable
from typing import Any

from cfp import CFP, DomainError, Principal

from .access import Data


def command_hash(
    user: Principal, args: tuple[Any, ...], grants: list[tuple[str, str]]
) -> str:
    data = json.dumps([user.route, args, grants], sort_keys=True)
    return hashlib.sha256(data.encode()).hexdigest()


def fingerprint(user: Principal, args: tuple[Any, ...]) -> str:
    return command_hash(
        user, args, sorted({(p["name"], p["edition_id"]) for p in user.permissions})
    )


def replay(service: CFP, user: Principal, *args: Any) -> Data | None:
    if not user.key:
        return None
    previous = service.s.get(
        "SELECT fingerprint,response FROM commands WHERE actor=%s AND key=%s",
        (user, user.key),
    )
    if not previous:
        return None
    # Retain compatibility with stored keys which counted overlapping group grants.
    grants = sorted((p["name"], p["edition_id"]) for p in user.permissions)
    if previous["fingerprint"] not in (
        fingerprint(user, args),
        command_hash(user, args, grants),
    ):
        raise DomainError(
            409, "Этот ключ использован для другой команды или изменились права"
        )
    cached: Data = json.loads(previous["response"])
    return cached


def execute(
    service: CFP, user: Principal, operation: Callable[..., Data], *args: Any
) -> Data:
    with service.s.atomic():
        previous = replay(service, user, *args)
        if previous is not None:
            return previous
        result = operation(user, *args)
        if user.key:
            service.s.db.execute(
                "INSERT INTO commands(actor,key,fingerprint,response) VALUES(%s,%s,%s,%s)",
                (user, user.key, fingerprint(user, args), json.dumps(result)),
            )
        return result
