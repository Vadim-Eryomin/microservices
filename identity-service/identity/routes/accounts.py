"""Public registration and private session operations."""

import secrets
import time
import uuid

from fastapi import APIRouter, HTTPException
from psycopg.errors import UniqueViolation

from ..access import Storage, authenticated
from ..database import Connection
from ..models import GroupSummary, LoginIn, Profile, RegisterIn, SignIn, User
from ..security import (
    DUMMY_HASH,
    Config,
    Session,
    password_hash,
    password_matches,
    sign_in,
)

router = APIRouter(tags=["Аккаунт"])


def needs_admin(db: Connection) -> bool:
    return db.execute("SELECT 1 FROM users LIMIT 1").fetchone() is None


def create_admin_group(db: Connection, user_id: str) -> None:
    group_id = str(uuid.uuid4())
    db.execute(
        """INSERT INTO groups(id, group_name, edition_id, permissions, created_by)
           VALUES (%s, 'platform-admin', '*', ARRAY['identity.groups.manage'], %s)""",
        (group_id, user_id),
    )
    db.execute(
        "INSERT INTO memberships(group_id, user_id, added_by) VALUES (%s,%s,%s)",
        (group_id, user_id, user_id),
    )


@router.get("/registration")
def registration(storage: Storage) -> dict[str, bool]:
    with storage.transaction() as db:
        return {"setup_required": needs_admin(db)}


@router.post("/register", status_code=201)
def register(body: RegisterIn, storage: Storage, config: Config) -> SignIn:
    hashed = password_hash(body.password)
    user_id = str(uuid.uuid4())
    with storage.transaction(access_change=True) as db:
        is_first = needs_admin(db)
        if is_first and (
            not body.bootstrap_token
            or not secrets.compare_digest(
                body.bootstrap_token.encode(), config.bootstrap_token.encode()
            )
        ):
            raise HTTPException(403, "Нужен правильный ключ первого запуска")
        if not is_first and body.bootstrap_token is not None:
            raise HTTPException(400, "Ключ первого запуска уже использован")
        try:
            row = db.execute(
                """INSERT INTO users(id, email, display_name, password_hash)
                   VALUES (%s,%s,%s,%s) RETURNING id, email, display_name, created_at""",
                (user_id, body.email.lower(), body.display_name, hashed),
            ).fetchone()
        except UniqueViolation as error:
            raise HTTPException(
                409, "Этот адрес уже зарегистрирован. Войдите в аккаунт."
            ) from error
        if is_first:
            create_admin_group(db, user_id)
        return sign_in(User.model_validate(row), config)


@router.post("/login")
def login(body: LoginIn, storage: Storage, config: Config) -> SignIn:
    with storage.transaction() as db:
        user = db.execute(
            "SELECT * FROM users WHERE lower(email)=%s", (body.email.lower(),)
        ).fetchone()
    valid = password_matches(
        body.password, user["password_hash"] if user else DUMMY_HASH
    )
    if not valid or not user:
        raise HTTPException(
            401,
            "Проверьте адрес почты и пароль",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return sign_in(User.model_validate(user), config)


@router.post("/logout")
def logout(token: Session, storage: Storage) -> dict[str, str]:
    with authenticated(storage, token, access_change=True) as access:
        access.db.execute(
            "DELETE FROM revoked_tokens WHERE expires_at<=%s", (int(time.time()),)
        )
        access.db.execute(
            """INSERT INTO revoked_tokens(digest, expires_at) VALUES (%s,%s)
               ON CONFLICT (digest) DO NOTHING""",
            (token.digest, token.expires_at),
        )
    return {"status": "signed_out"}


@router.get("/me")
def profile(token: Session, storage: Storage) -> Profile:
    with authenticated(storage, token) as access:
        groups = access.db.execute(
            """SELECT g.id,g.group_name,g.edition_id FROM groups g
               JOIN memberships m ON m.group_id=g.id WHERE m.user_id=%s
               ORDER BY g.edition_id,g.group_name""",
            (access.user.id,),
        )
        return Profile(
            **access.user.model_dump(),
            groups=[GroupSummary.model_validate(g) for g in groups],
            permissions=access.permissions,
        )
