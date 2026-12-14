"""Private endpoints. The gateway must deny these paths to outside clients."""

import hmac
from collections import Counter
from typing import Annotated

from fastapi import APIRouter, Header, HTTPException
from fastapi.responses import PlainTextResponse

from ..access import Storage, authenticated
from ..security import Config, Session

router = APIRouter(include_in_schema=False)
http_counts: Counter[int] = Counter()


@router.get("/health/live")
def live() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/health/ready")
def ready(storage: Storage) -> dict[str, str]:
    with storage.transaction() as db:
        db.execute("SELECT id FROM users LIMIT 1")
    return {"status": "ready"}


@router.get("/metrics", response_class=PlainTextResponse)
def metrics(token: Session, storage: Storage) -> str:
    with authenticated(storage, token, admin=True):
        return "".join(
            f'identity_http_requests_total{{status="{status}"}} {count}\n'
            for status, count in sorted(http_counts.copy().items())
        )


@router.post("/internal/names")
def names(
    ids: list[str],
    x_service_key: Annotated[str, Header()],
    config: Config,
    storage: Storage,
) -> dict[str, str]:
    expected = hmac.new(
        config.jwt_secret.encode(), b"selection:names", "sha256"
    ).hexdigest()
    if (
        not hmac.compare_digest(x_service_key.encode(), expected.encode())
        or len(ids) > 500
    ):
        raise HTTPException(403, "Нет доступа")
    with storage.transaction() as db:
        return {
            row["id"]: row["display_name"]
            for row in db.execute(
                "SELECT id,display_name FROM users WHERE id=ANY(%s::text[])", (ids,)
            )
        }
