from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import threading
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Annotated

import jwt
from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.openapi.docs import get_swagger_ui_html
from pydantic import BaseModel, EmailStr, Field

ISSUER = "conference-identity"
JWT_SECRET = os.getenv("JWT_SECRET", "")
if len(JWT_SECRET) < 32 or JWT_SECRET.startswith("replace-"):
    raise RuntimeError("Set JWT_SECRET to a random value with at least 32 characters")
BOOTSTRAP_ADMIN_TOKEN = os.getenv("BOOTSTRAP_ADMIN_TOKEN", "")
if len(BOOTSTRAP_ADMIN_TOKEN) < 32 or BOOTSTRAP_ADMIN_TOKEN.startswith("replace-"):
    raise RuntimeError("Set BOOTSTRAP_ADMIN_TOKEN to a random value with at least 32 characters")
TOKEN_MINUTES = int(os.getenv("ACCESS_TOKEN_MINUTES", "30"))
PBKDF2_ITERATIONS = 600_000

PERMISSIONS = {
    "round.manage": "Создание и закрытие раундов отбора",
    "proposal.submit": "Создание и подача своих заявок",
    "proposal.edit": "Изменение своих заявок в разрешённый период",
    "proposal.withdraw": "Отзыв своих заявок",
    "proposal.manage": "Просмотр заявок и управление решениями ПК",
    "review.assignment.manage": "Назначение и снятие рецензентов",
    "review.assignment.view": "Просмотр назначенных заявок",
    "review.submit": "Конфликты интересов и рецензии по назначенным заявкам",
    "discussion.internal": "Внутреннее обсуждение ПК",
    "discussion.speaker": "Вопросы ПК и ответы спикера",
    "decision.manage": "Решения программного комитета",
    "participation.confirm": "Подтверждение принятого доклада",
    "participation.decline": "Отказ от участия",
    "participation.expire": "Закрытие срока подтверждения",
    "notification.retry": "Повтор отправки уведомлений о решениях",
    "outbox.manage": "Обработка исходящих событий",
    "identity.groups.manage": "Создание групп и изменение их состава/прав",
}

app = FastAPI(title="Conference Identity", version="1.0.0", description="Registration, JWT, groups and edition-scoped permissions", docs_url=None)

@app.get("/docs", include_in_schema=False)
def docs():
    return get_swagger_ui_html(openapi_url="openapi.json", title="Conference Identity API")
lock = threading.RLock()


class Store:
    def __init__(self):
        self.path = os.getenv("AUTH_DATABASE_PATH", "./data/identity.sqlite3")
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS users(
          id TEXT PRIMARY KEY, email TEXT NOT NULL UNIQUE COLLATE NOCASE,
          display_name TEXT NOT NULL, password_hash TEXT NOT NULL, created_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS groups(
          id TEXT PRIMARY KEY, group_name TEXT NOT NULL, edition_id TEXT NOT NULL,
          permissions TEXT NOT NULL, created_by TEXT NOT NULL REFERENCES users(id), created_at TEXT NOT NULL,
          UNIQUE(group_name, edition_id));
        CREATE TABLE IF NOT EXISTS memberships(
          group_id TEXT NOT NULL REFERENCES groups(id) ON DELETE CASCADE,
          user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
          added_by TEXT NOT NULL REFERENCES users(id), created_at TEXT NOT NULL,
          PRIMARY KEY(group_id,user_id));
        CREATE INDEX IF NOT EXISTS idx_memberships_user ON memberships(user_id);
        """)

    def get(self, sql: str, args: tuple = ()):
        return self.db.execute(sql, args).fetchone()

    def all(self, sql: str, args: tuple = ()):
        return self.db.execute(sql, args).fetchall()


store = Store()


def timestamp() -> str:
    return datetime.now(timezone.utc).isoformat()


def password_hash(password: str) -> str:
    salt = secrets.token_bytes(16)
    key = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, PBKDF2_ITERATIONS)
    return f"pbkdf2_sha256${PBKDF2_ITERATIONS}${salt.hex()}${key.hex()}"


def password_matches(password: str, encoded: str) -> bool:
    try:
        algorithm, iterations, salt, expected = encoded.split("$")
        if algorithm != "pbkdf2_sha256": return False
        key = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), int(iterations))
        return hmac.compare_digest(key.hex(), expected)
    except (ValueError, TypeError):
        return False


def permissions_for(user_id: str) -> list[dict]:
    rows = store.all("""SELECT g.id,g.group_name,g.edition_id,g.permissions FROM groups g
                       JOIN memberships m ON m.group_id=g.id WHERE m.user_id=?""", (user_id,))
    result: list[dict] = []
    for row in rows:
        for permission in json.loads(row["permissions"]):
            result.append({"name": permission, "edition_id": row["edition_id"], "group_id": row["id"], "group_name": row["group_name"]})
    return result


def create_token(user: sqlite3.Row) -> str:
    issued = datetime.now(timezone.utc)
    claims = {
        "iss": ISSUER,
        "sub": user["id"],
        "email": user["email"],
        "name": user["display_name"],
        "iat": issued,
        "exp": issued + timedelta(minutes=TOKEN_MINUTES),
        "permissions": permissions_for(user["id"]),
    }
    return jwt.encode(claims, JWT_SECRET, algorithm="HS256")


def bearer(authorization: Annotated[str | None, Header()] = None) -> dict:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(401, "Bearer token required", headers={"WWW-Authenticate": "Bearer"})
    try:
        return jwt.decode(authorization[7:], JWT_SECRET, algorithms=["HS256"], issuer=ISSUER)
    except jwt.ExpiredSignatureError as error:
        raise HTTPException(401, "Token expired", headers={"WWW-Authenticate": "Bearer"}) from error
    except jwt.InvalidTokenError as error:
        raise HTTPException(401, "Invalid token", headers={"WWW-Authenticate": "Bearer"}) from error


def require_group_admin(claims: dict) -> None:
    if not any(p["name"] == "identity.groups.manage" and p["edition_id"] == "*" for p in claims.get("permissions", [])):
        raise HTTPException(403, "Group administrator permission required")


class RegisterIn(BaseModel):
    email: EmailStr
    display_name: str = Field(min_length=1, max_length=120)
    password: str = Field(min_length=10, max_length=256)
    bootstrap_token: str | None = Field(default=None, min_length=32, max_length=256)


class LoginIn(BaseModel):
    email: EmailStr
    password: str


class GroupIn(BaseModel):
    group_name: str = Field(min_length=3, max_length=120, pattern=r"^[a-zA-Z0-9][a-zA-Z0-9._-]*$")
    edition_id: str = Field(min_length=1, max_length=120)
    permissions: list[str]


class MemberIn(BaseModel):
    email: EmailStr


@app.get("/health/live")
def live(): return {"status": "ok"}


@app.get("/health/ready")
def ready():
    try:
        with lock: store.get("SELECT 1")
    except sqlite3.Error as error:
        raise HTTPException(503, "Identity database unavailable") from error
    return {"status": "ready"}


@app.post("/register", status_code=201)
def register(body: RegisterIn):
    user_id, created = str(uuid.uuid4()), timestamp()
    with lock:
        try:
            store.db.execute("BEGIN IMMEDIATE")
            is_first = store.get("SELECT COUNT(*) n FROM users")["n"] == 0
            if is_first and (not body.bootstrap_token or not secrets.compare_digest(body.bootstrap_token, BOOTSTRAP_ADMIN_TOKEN)):
                raise HTTPException(403, "A valid one-time administrator bootstrap token is required")
            if not is_first and body.bootstrap_token is not None:
                raise HTTPException(400, "The administrator bootstrap token is only valid for the first account")
            store.db.execute("INSERT INTO users VALUES(?,?,?,?,?)", (user_id, body.email.lower(), body.display_name.strip(), password_hash(body.password), created))
            if is_first:
                group_id = str(uuid.uuid4())
                admin_permissions = ["identity.groups.manage"]
                store.db.execute("INSERT INTO groups VALUES(?,?,?,?,?,?)", (group_id, "platform-admin", "*", json.dumps(admin_permissions), user_id, created))
                store.db.execute("INSERT INTO memberships VALUES(?,?,?,?)", (group_id, user_id, user_id, created))
            store.db.execute("COMMIT")
        except sqlite3.IntegrityError as error:
            store.db.execute("ROLLBACK")
            raise HTTPException(409, "An account with this email already exists") from error
        except Exception:
            store.db.execute("ROLLBACK")
            raise
        user = store.get("SELECT * FROM users WHERE id=?", (user_id,))
        return {"access_token": create_token(user), "token_type": "bearer", "user": public_user(user)}


@app.post("/login")
def login(body: LoginIn):
    with lock:
        user = store.get("SELECT * FROM users WHERE email=?", (body.email.lower(),))
        if not user or not password_matches(body.password, user["password_hash"]):
            raise HTTPException(401, "Email or password is incorrect", headers={"WWW-Authenticate": "Bearer"})
        return {"access_token": create_token(user), "token_type": "bearer", "user": public_user(user)}


def public_user(user: sqlite3.Row) -> dict:
    return {"id": user["id"], "email": user["email"], "display_name": user["display_name"], "created_at": user["created_at"]}


@app.get("/me")
def me(claims: Annotated[dict, Depends(bearer)]):
    with lock:
        user = store.get("SELECT * FROM users WHERE id=?", (claims["sub"],))
        if not user: raise HTTPException(401, "Account no longer exists")
        return {**public_user(user), "groups": groups_for(user["id"]), "permissions": permissions_for(user["id"])}


def groups_for(user_id: str) -> list[dict]:
    return [dict(row) for row in store.all("""SELECT g.id,g.group_name,g.edition_id FROM groups g
      JOIN memberships m ON m.group_id=g.id WHERE m.user_id=? ORDER BY g.edition_id,g.group_name""", (user_id,))]


@app.get("/admin/permission-catalog")
def permission_catalog(claims: Annotated[dict, Depends(bearer)]):
    require_group_admin(claims)
    return [{"name": name, "description": description} for name, description in PERMISSIONS.items()]


@app.get("/admin/groups")
def list_groups(claims: Annotated[dict, Depends(bearer)]):
    require_group_admin(claims)
    with lock:
        groups = store.all("SELECT * FROM groups ORDER BY edition_id,group_name")
        return [group_detail(dict(row)) for row in groups]


@app.get("/admin/groups/{group_id}")
def get_group(group_id: str, claims: Annotated[dict, Depends(bearer)]):
    require_group_admin(claims)
    with lock:
        row = store.get("SELECT * FROM groups WHERE id=?", (group_id,))
        if not row: raise HTTPException(404, "Group not found")
        return group_detail(dict(row))


def group_detail(row: dict) -> dict:
    members = store.all("""SELECT u.id,u.email,u.display_name,m.created_at AS joined_at FROM users u
      JOIN memberships m ON m.user_id=u.id WHERE m.group_id=? ORDER BY u.email""", (row["id"],))
    row["permissions"] = json.loads(row["permissions"])
    row["members"] = [dict(m) for m in members]
    return row


@app.post("/admin/groups", status_code=201)
def create_group(body: GroupIn, claims: Annotated[dict, Depends(bearer)]):
    require_group_admin(claims)
    validate_permissions(body.permissions)
    group_id = str(uuid.uuid4())
    try:
        with lock, store.db:
            store.db.execute("INSERT INTO groups VALUES(?,?,?,?,?,?)", (group_id, body.group_name, body.edition_id, json.dumps(sorted(set(body.permissions))), claims["sub"], timestamp()))
    except sqlite3.IntegrityError as error:
        raise HTTPException(409, "This group name already exists for the edition") from error
    return get_group(group_id, claims)


@app.put("/admin/groups/{group_id}")
def update_group(group_id: str, body: GroupIn, claims: Annotated[dict, Depends(bearer)]):
    require_group_admin(claims)
    validate_permissions(body.permissions)
    with lock:
        row = store.get("SELECT * FROM groups WHERE id=?", (group_id,))
        if not row: raise HTTPException(404, "Group not found")
        if row["group_name"] == "platform-admin": raise HTTPException(409, "The platform administrator group is protected")
        try:
            store.db.execute("UPDATE groups SET group_name=?,edition_id=?,permissions=? WHERE id=?", (body.group_name, body.edition_id, json.dumps(sorted(set(body.permissions))), group_id))
            store.db.commit()
        except sqlite3.IntegrityError as error:
            raise HTTPException(409, "This group name already exists for the edition") from error
    return get_group(group_id, claims)


@app.delete("/admin/groups/{group_id}")
def delete_group(group_id: str, claims: Annotated[dict, Depends(bearer)]):
    require_group_admin(claims)
    with lock:
        group = store.get("SELECT * FROM groups WHERE id=?", (group_id,))
        if not group: raise HTTPException(404, "Group not found")
        if group["group_name"] == "platform-admin": raise HTTPException(409, "The platform administrator group is protected")
        store.db.execute("DELETE FROM groups WHERE id=?", (group_id,)); store.db.commit()
    return {"id": group_id}


@app.post("/admin/groups/{group_id}/members", status_code=201)
def add_member(group_id: str, body: MemberIn, claims: Annotated[dict, Depends(bearer)]):
    require_group_admin(claims)
    with lock:
        if not store.get("SELECT 1 FROM groups WHERE id=?", (group_id,)): raise HTTPException(404, "Group not found")
        user = store.get("SELECT id FROM users WHERE email=?", (body.email.lower(),))
        if not user: raise HTTPException(404, "Register the user before adding them to a group")
        try:
            store.db.execute("INSERT INTO memberships VALUES(?,?,?,?)", (group_id, user["id"], claims["sub"], timestamp())); store.db.commit()
        except sqlite3.IntegrityError as error:
            raise HTTPException(409, "User is already a member") from error
    return {"group_id": group_id, "user_id": user["id"], "email": body.email.lower()}


@app.delete("/admin/groups/{group_id}/members/{user_id}")
def remove_member(group_id: str, user_id: str, claims: Annotated[dict, Depends(bearer)]):
    require_group_admin(claims)
    with lock:
        group = store.get("SELECT group_name FROM groups WHERE id=?", (group_id,))
        if not group: raise HTTPException(404, "Group not found")
        if group["group_name"] == "platform-admin" and store.get("SELECT COUNT(*) n FROM memberships WHERE group_id=?", (group_id,))["n"] <= 1:
            raise HTTPException(409, "At least one platform administrator must remain")
        cur = store.db.execute("DELETE FROM memberships WHERE group_id=? AND user_id=?", (group_id, user_id)); store.db.commit()
        if not cur.rowcount: raise HTTPException(404, "Membership not found")
    return {"group_id": group_id, "user_id": user_id, "status": "removed"}


def validate_permissions(values: list[str]) -> None:
    unknown = sorted(set(values) - PERMISSIONS.keys())
    if unknown: raise HTTPException(400, f"Unknown permissions: {', '.join(unknown)}")


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host="0.0.0.0", port=int(os.getenv("PORT", "8001")))
