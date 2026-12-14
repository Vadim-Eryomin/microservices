"""Group settings and their existing members' effective access."""

from uuid import uuid4

from fastapi import APIRouter, HTTPException
from psycopg.errors import UniqueViolation
from psycopg.rows import DictRow

from ..access import Storage, authenticated
from ..database import Connection, close_approved_requests
from ..models import Group, GroupIn, Member
from ..permissions import PERMISSIONS
from ..security import Session

router = APIRouter(prefix="/admin", tags=["Группы и права"])


def validate_permissions(body: GroupIn) -> list[str]:
    permissions = set(body.permissions)
    if (
        body.edition_id != "*"
        and {"identity.groups.manage", "outbox.manage"} & permissions
    ):
        raise HTTPException(
            400, "Управление доступом и очередью требует глобальной группы"
        )
    if permissions - PERMISSIONS.keys():
        raise HTTPException(400, "Неизвестное право группы")
    return sorted(permissions)


def group_row(db: Connection, group_id: str, *, editable: bool = False) -> DictRow:
    row = db.execute("SELECT * FROM groups WHERE id=%s", (group_id,)).fetchone()
    if not row:
        raise HTTPException(404, "Группа не найдена")
    if editable and row["group_name"] == "platform-admin":
        raise HTTPException(409, "Эта группа защищена")
    return row


def details(db: Connection, groups: list[DictRow]) -> list[Group]:
    members: dict[str, list[Member]] = {g["id"]: [] for g in groups}
    rows = db.execute(
        """SELECT m.group_id,u.id,u.email,u.display_name,m.created_at AS joined_at
           FROM memberships m JOIN users u ON m.user_id=u.id
           WHERE m.group_id=ANY(%s::text[]) ORDER BY u.email""",
        (list(members),),
    )
    for row in rows:
        members[row["group_id"]].append(Member.model_validate(row))
    return [Group(**g, members=members[g["id"]]) for g in groups]


@router.get("/permission-catalog")
def permission_catalog(token: Session, storage: Storage) -> list[dict[str, str]]:
    with authenticated(storage, token, admin=True):
        return [
            {"name": name, "description": description}
            for name, description in PERMISSIONS.items()
        ]


@router.get("/groups")
def list_groups(token: Session, storage: Storage) -> list[Group]:
    with authenticated(storage, token, admin=True) as access:
        groups = access.db.execute(
            "SELECT * FROM groups ORDER BY edition_id,group_name"
        )
        return details(access.db, groups.fetchall())


@router.get("/groups/{group_id}")
def get_group(group_id: str, token: Session, storage: Storage) -> Group:
    with authenticated(storage, token, admin=True) as access:
        return details(access.db, [group_row(access.db, group_id)])[0]


@router.post("/groups", status_code=201)
def create_group(body: GroupIn, token: Session, storage: Storage) -> Group:
    with authenticated(storage, token, admin=True, access_change=True) as access:
        group_id = str(uuid4())
        try:
            access.db.execute(
                """INSERT INTO groups(id, group_name, edition_id, permissions, created_by)
                   VALUES (%s,%s,%s,%s,%s)""",
                (
                    group_id,
                    body.group_name,
                    body.edition_id,
                    validate_permissions(body),
                    access.user.id,
                ),
            )
        except UniqueViolation as error:
            raise HTTPException(
                409, "В выпуске уже есть группа с этим кодом"
            ) from error
        return details(access.db, [group_row(access.db, group_id)])[0]


@router.put("/groups/{group_id}")
def update_group(
    group_id: str, body: GroupIn, token: Session, storage: Storage
) -> Group:
    with authenticated(storage, token, admin=True, access_change=True) as access:
        group_row(access.db, group_id, editable=True)
        try:
            access.db.execute(
                """UPDATE groups SET group_name=%s,edition_id=%s,permissions=%s
                   WHERE id=%s""",
                (
                    body.group_name,
                    body.edition_id,
                    validate_permissions(body),
                    group_id,
                ),
            )
        except UniqueViolation as error:
            raise HTTPException(
                409, "В выпуске уже есть группа с этим кодом"
            ) from error
        close_approved_requests(access.db, group_id)
        return details(access.db, [group_row(access.db, group_id)])[0]


@router.delete("/groups/{group_id}")
def delete_group(group_id: str, token: Session, storage: Storage) -> dict[str, str]:
    with authenticated(storage, token, admin=True, access_change=True) as access:
        group_row(access.db, group_id, editable=True)
        access.db.execute("DELETE FROM groups WHERE id=%s", (group_id,))
    return {"id": group_id}
