"""Access requests are closed by the same transaction that grants access."""

from fastapi import APIRouter, HTTPException

from ..access import Storage, authenticated
from ..database import Connection
from ..models import Edition, PendingRequest
from ..security import Session

router = APIRouter(tags=["Запросы спикеров"])


def requested_editions(db: Connection, user_id: str) -> list[str]:
    return [
        row["edition_id"]
        for row in db.execute(
            "SELECT edition_id FROM access_requests WHERE user_id=%s ORDER BY created_at",
            (user_id,),
        )
    ]


@router.get("/access-requests")
def my_requests(token: Session, storage: Storage) -> list[str]:
    with authenticated(storage, token) as access:
        return requested_editions(access.db, access.user.id)


@router.post("/access-requests")
def request_access(body: Edition, token: Session, storage: Storage) -> dict[str, str]:
    with authenticated(storage, token, write=True) as access:
        if access.allows("proposal.submit", body.edition_id):
            raise HTTPException(409, "Вы уже можете подавать доклады")
        existing = requested_editions(access.db, access.user.id)
        if body.edition_id not in existing and len(existing) >= 20:
            raise HTTPException(429, "Дождитесь ответа на предыдущие запросы")
        access.db.execute(
            """INSERT INTO access_requests(user_id, edition_id) VALUES (%s,%s)
               ON CONFLICT (user_id, edition_id) DO NOTHING""",
            (access.user.id, body.edition_id),
        )
    return {"edition_id": body.edition_id}


@router.get("/admin/access-requests")
def access_requests(token: Session, storage: Storage) -> list[PendingRequest]:
    with authenticated(storage, token, admin=True) as access:
        return [
            PendingRequest.model_validate(row)
            for row in access.db.execute(
                """SELECT a.*,u.email,u.display_name FROM access_requests a
                   JOIN users u ON a.user_id=u.id ORDER BY a.created_at"""
            )
        ]


@router.delete("/admin/access-requests/{user_id}")
def dismiss_request(
    user_id: str, edition_id: str, token: Session, storage: Storage
) -> dict[str, str]:
    with authenticated(storage, token, admin=True, write=True) as access:
        access.db.execute(
            "DELETE FROM access_requests WHERE user_id=%s AND edition_id=%s",
            (user_id, edition_id),
        )
    return {"user_id": user_id}
