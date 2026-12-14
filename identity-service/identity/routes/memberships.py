from fastapi import APIRouter, HTTPException
from psycopg.errors import UniqueViolation

from ..access import Storage, authenticated
from ..database import close_approved_requests
from ..models import MemberIn
from ..security import Session
from .groups import group_row

router = APIRouter(prefix="/admin/groups/{group_id}/members", tags=["Состав групп"])


@router.post("", status_code=201)
def add_member(
    group_id: str, body: MemberIn, token: Session, storage: Storage
) -> dict[str, str]:
    with authenticated(storage, token, admin=True, access_change=True) as access:
        group_row(access.db, group_id)
        email = body.email.lower()
        user = access.db.execute(
            "SELECT id FROM users WHERE lower(email)=%s", (email,)
        ).fetchone()
        if not user:
            raise HTTPException(404, "Участник должен сначала зарегистрироваться")
        try:
            access.db.execute(
                "INSERT INTO memberships(group_id,user_id,added_by) VALUES (%s,%s,%s)",
                (group_id, user["id"], access.user.id),
            )
        except UniqueViolation as error:
            raise HTTPException(409, "Участник уже в группе") from error
        close_approved_requests(access.db, group_id)
        return {"group_id": group_id, "user_id": user["id"], "email": email}


@router.delete("/{user_id}")
def remove_member(
    group_id: str, user_id: str, token: Session, storage: Storage
) -> dict[str, str]:
    with authenticated(storage, token, admin=True, access_change=True) as access:
        group = group_row(access.db, group_id)
        if (
            group["group_name"] == "platform-admin"
            and not access.db.execute(
                "SELECT 1 FROM memberships WHERE group_id=%s AND user_id<>%s LIMIT 1",
                (group_id, user_id),
            ).fetchone()
        ):
            raise HTTPException(
                409, "В группе должен остаться хотя бы один администратор"
            )
        cur = access.db.execute(
            "DELETE FROM memberships WHERE group_id=%s AND user_id=%s",
            (group_id, user_id),
        )
        if not cur.rowcount:
            raise HTTPException(404, "Участника уже нет в группе")
    return {"group_id": group_id, "user_id": user_id, "status": "removed"}
