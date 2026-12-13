from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import secrets
import sqlite3
import threading
import time
import uuid
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated

import jwt
from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.responses import JSONResponse, PlainTextResponse
from pydantic import BaseModel, EmailStr, Field, field_validator

ISSUER = "conference-identity"
JWT_SECRET = os.getenv("JWT_SECRET", "")
if len(JWT_SECRET) < 32 or JWT_SECRET.startswith("replace-"):
    raise RuntimeError("Set JWT_SECRET to a random value with at least 32 characters")
BOOTSTRAP_ADMIN_TOKEN = os.getenv("BOOTSTRAP_ADMIN_TOKEN", "")
if len(BOOTSTRAP_ADMIN_TOKEN) < 32 or BOOTSTRAP_ADMIN_TOKEN.startswith("replace-"):
    raise RuntimeError(
        "Set BOOTSTRAP_ADMIN_TOKEN to a random value with at least 32 characters"
    )
if secrets.compare_digest(BOOTSTRAP_ADMIN_TOKEN.encode(), JWT_SECRET.encode()):
    raise RuntimeError("JWT_SECRET and BOOTSTRAP_ADMIN_TOKEN must be different")
TOKEN_MINUTES = int(os.getenv("ACCESS_TOKEN_MINUTES", "30"))
if not 1 <= TOKEN_MINUTES <= 1440:
    raise RuntimeError("ACCESS_TOKEN_MINUTES must be between 1 and 1440")
PBKDF2_ITERATIONS = 600_000

PERMISSIONS = {
    "round.manage": "Создание и закрытие раундов отбора",
    "proposal.submit": "Создание и подача своих заявок",
    "proposal.edit": "Изменение своих заявок в разрешённый период",
    "proposal.withdraw": "Отзыв своих заявок",
    "proposal.manage": "Просмотр заявок, рецензий и статуса доставки писем",
    "review.assignment.manage": "Назначение и снятие рецензентов",
    "review.assignment.view": "Просмотр назначенных заявок",
    "review.submit": "Конфликты интересов и рецензии по назначенным заявкам",
    "discussion.internal": "Обсуждения комитета и вопросы спикерам",
    "discussion.speaker": "Ответы спикера комитету",
    "decision.manage": "Решения программного комитета",
    "participation.confirm": "Подтверждение принятого доклада",
    "participation.decline": "Отказ от участия",
    "participation.expire": "Закрытие срока подтверждения",
    "notification.retry": "Повтор отправки уведомлений о решениях",
    "outbox.manage": "Обработка исходящих событий",
    "identity.groups.manage": "Создание групп и изменение их состава/прав",
}

app = FastAPI(
    title="Conference Identity",
    version="2.0.0",
    servers=[{"url": "."}],
    description="Registration, JWT, groups and edition-scoped permissions",
    docs_url=None,
)


@app.get("/docs", include_in_schema=False)
def docs():
    return get_swagger_ui_html(
        openapi_url="openapi.json",
        swagger_favicon_url="data:,",
        title="Conference Identity API",
    )


lock = threading.RLock()
http_counts: Counter[int] = Counter()


class Store:
    def __init__(self):
        self.path = os.getenv("AUTH_DATABASE_PATH", "./data/identity.sqlite3")
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(
            self.path, check_same_thread=False, isolation_level=None
        )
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
        CREATE TABLE IF NOT EXISTS revoked_tokens(
          digest TEXT PRIMARY KEY, expires_at INTEGER NOT NULL);
        CREATE INDEX IF NOT EXISTS idx_revoked_exp ON revoked_tokens(expires_at);
        CREATE TABLE IF NOT EXISTS access_requests(
          user_id TEXT NOT NULL REFERENCES users(id), edition_id TEXT NOT NULL,
          created_at TEXT NOT NULL, PRIMARY KEY(user_id,edition_id));
        CREATE INDEX IF NOT EXISTS idx_memberships_user ON memberships(user_id);
        """)

    def get(self, sql: str, args: tuple = ()):
        return self.db.execute(sql, args).fetchone()

    def all(self, sql: str, args: tuple = ()):
        return self.db.execute(sql, args).fetchall()


store = Store()


def timestamp() -> str:
    return datetime.now(UTC).isoformat()


def password_hash(password: str) -> str:
    salt = secrets.token_bytes(16)
    key = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, PBKDF2_ITERATIONS)
    return f"pbkdf2_sha256${PBKDF2_ITERATIONS}${salt.hex()}${key.hex()}"


def password_matches(password: str, encoded: str) -> bool:
    try:
        algorithm, iterations, salt, expected = encoded.split("$")
        if algorithm != "pbkdf2_sha256":
            return False
        key = hashlib.pbkdf2_hmac(
            "sha256", password.encode(), bytes.fromhex(salt), int(iterations)
        )
        return hmac.compare_digest(key.hex(), expected)
    except (ValueError, TypeError):
        return False


def permissions_for(user_id: str) -> list[dict]:
    rows = store.all(
        """SELECT g.id,g.group_name,g.edition_id,g.permissions FROM groups g
                       JOIN memberships m ON m.group_id=g.id WHERE m.user_id=?""",
        (user_id,),
    )
    result: list[dict] = []
    for row in rows:
        for permission in json.loads(row["permissions"]):
            result.append(
                {
                    "name": permission,
                    "edition_id": row["edition_id"],
                    "group_id": row["id"],
                    "group_name": row["group_name"],
                }
            )
    return result


def create_token(user: sqlite3.Row) -> str:
    issued = datetime.now(UTC)
    claims = {
        "iss": ISSUER,
        "sub": user["id"],
        "iat": issued,
        "jti": uuid.uuid4().hex,
        "exp": issued + timedelta(minutes=TOKEN_MINUTES),
    }
    return jwt.encode(claims, JWT_SECRET, algorithm="HS256")


def bearer(authorization: Annotated[str | None, Header()] = None) -> dict:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(
            401, "Bearer token required", headers={"WWW-Authenticate": "Bearer"}
        )
    try:
        claims = jwt.decode(
            authorization[7:],
            JWT_SECRET,
            algorithms=["HS256"],
            issuer=ISSUER,
            options={"require": ["sub", "exp", "iat"]},
        )
        # Older tokens had no jti. Also honor revocations recorded before upgrade.
        original = hashlib.sha256(authorization[7:].encode()).hexdigest()
        claims["digest"] = (
            hashlib.sha256(("session:" + claims["jti"]).encode()).hexdigest()
            if claims.get("jti")
            else original
        )
        with lock:
            if store.get(
                "SELECT 1 FROM revoked_tokens WHERE digest IN (?,?)",
                (claims["digest"], original),
            ):
                raise HTTPException(401, "Сеанс завершён")
            if not store.get("SELECT id FROM users WHERE id=?", (claims["sub"],)):
                raise HTTPException(401, "Аккаунт недоступен")
            claims["permissions"] = permissions_for(claims["sub"])
        return claims
    except jwt.ExpiredSignatureError as error:
        raise HTTPException(
            401, "Token expired", headers={"WWW-Authenticate": "Bearer"}
        ) from error
    except jwt.InvalidTokenError as error:
        raise HTTPException(
            401, "Invalid token", headers={"WWW-Authenticate": "Bearer"}
        ) from error


def require_group_admin(claims: dict) -> None:
    if not any(
        p["name"] == "identity.groups.manage" and p["edition_id"] == "*"
        for p in claims.get("permissions", [])
    ):
        raise HTTPException(403, "Нужны права администратора групп")


class RegisterIn(BaseModel):
    email: EmailStr
    display_name: str = Field(min_length=1, max_length=120)
    password: str = Field(min_length=10, max_length=256)
    bootstrap_token: str | None = Field(default=None, min_length=32, max_length=256)

    @field_validator("display_name")
    @classmethod
    def clean_name(cls, name: str):
        if not name.strip():
            raise ValueError("Введите имя")
        return name.strip()


class LoginIn(BaseModel):
    email: EmailStr
    password: str = Field(max_length=256)


class GroupIn(BaseModel):
    group_name: str = Field(
        min_length=3, max_length=120, pattern=r"^[a-zA-Z0-9][a-zA-Z0-9._-]*$"
    )
    edition_id: str = Field(min_length=1, max_length=120)
    permissions: list[str] = Field(min_length=1, max_length=32)

    @field_validator("edition_id")
    @classmethod
    def clean_edition(cls, value: str):
        if not value.strip() or ("*" in value and value.strip() != "*"):
            raise ValueError("Укажите выпуск")
        return value.strip()

    @field_validator("group_name")
    @classmethod
    def reserved_name(cls, value: str):
        if value.lower() == "platform-admin":
            raise ValueError("Имя группы зарезервировано")
        return value


class MemberIn(BaseModel):
    email: EmailStr


@app.get("/health/live")
def live():
    return {"status": "ok"}


@app.get("/health/ready")
def ready():
    try:
        with lock:
            store.get("SELECT 1")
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
            if is_first and (
                not body.bootstrap_token
                or not secrets.compare_digest(
                    body.bootstrap_token.encode(), BOOTSTRAP_ADMIN_TOKEN.encode()
                )
            ):
                raise HTTPException(403, "Нужен правильный ключ первого запуска")
            if not is_first and body.bootstrap_token is not None:
                raise HTTPException(400, "Ключ первого запуска уже использован")
            store.db.execute(
                "INSERT INTO users VALUES(?,?,?,?,?)",
                (
                    user_id,
                    body.email.lower(),
                    body.display_name.strip(),
                    password_hash(body.password),
                    created,
                ),
            )
            if is_first:
                group_id = str(uuid.uuid4())
                admin_permissions = ["identity.groups.manage"]
                store.db.execute(
                    "INSERT INTO groups VALUES(?,?,?,?,?,?)",
                    (
                        group_id,
                        "platform-admin",
                        "*",
                        json.dumps(admin_permissions),
                        user_id,
                        created,
                    ),
                )
                store.db.execute(
                    "INSERT INTO memberships VALUES(?,?,?,?)",
                    (group_id, user_id, user_id, created),
                )
            store.db.execute("COMMIT")
        except sqlite3.IntegrityError as error:
            store.db.execute("ROLLBACK")
            raise HTTPException(
                409, "Этот адрес уже зарегистрирован. Войдите в аккаунт."
            ) from error
        except Exception:
            store.db.execute("ROLLBACK")
            raise
        user = store.get("SELECT * FROM users WHERE id=?", (user_id,))
        return {
            "access_token": create_token(user),
            "token_type": "bearer",
            "user": public_user(user),
        }


DUMMY_HASH = password_hash(secrets.token_hex(24))


@app.post("/login")
def login(body: LoginIn):
    with lock:
        user = store.get("SELECT * FROM users WHERE email=?", (body.email.lower(),))
    valid = password_matches(
        body.password, user["password_hash"] if user else DUMMY_HASH
    )
    with lock:
        if not valid or not user:
            raise HTTPException(
                401,
                "Проверьте адрес почты и пароль",
                headers={"WWW-Authenticate": "Bearer"},
            )
        return {
            "access_token": create_token(user),
            "token_type": "bearer",
            "user": public_user(user),
        }


def public_user(user: sqlite3.Row) -> dict:
    return {
        "id": user["id"],
        "email": user["email"],
        "display_name": user["display_name"],
        "created_at": user["created_at"],
    }


@app.post("/logout")
def logout(claims: Annotated[dict, Depends(bearer)]):
    with lock:
        store.db.execute(
            "DELETE FROM revoked_tokens WHERE expires_at<=?", (int(time.time()),)
        )
        store.db.execute(
            "INSERT OR IGNORE INTO revoked_tokens VALUES(?,?)",
            (claims["digest"], claims["exp"]),
        )
    return {"status": "signed_out"}


@app.get("/me")
def me(claims: Annotated[dict, Depends(bearer)]):
    with lock:
        user = store.get("SELECT * FROM users WHERE id=?", (claims["sub"],))
        if not user:
            raise HTTPException(401, "Account no longer exists")
        return {
            **public_user(user),
            "groups": groups_for(user["id"]),
            "permissions": permissions_for(user["id"]),
        }


def groups_for(user_id: str) -> list[dict]:
    return [
        dict(row)
        for row in store.all(
            """SELECT g.id,g.group_name,g.edition_id FROM groups g
      JOIN memberships m ON m.group_id=g.id WHERE m.user_id=? ORDER BY g.edition_id,g.group_name""",
            (user_id,),
        )
    ]


@app.get("/admin/permission-catalog")
def permission_catalog(claims: Annotated[dict, Depends(bearer)]):
    require_group_admin(claims)
    return [
        {"name": name, "description": description}
        for name, description in PERMISSIONS.items()
    ]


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
        if not row:
            raise HTTPException(404, "Группа не найдена")
        return group_detail(dict(row))


def group_detail(row: dict) -> dict:
    members = store.all(
        """SELECT u.id,u.email,u.display_name,m.created_at AS joined_at FROM users u
      JOIN memberships m ON m.user_id=u.id WHERE m.group_id=? ORDER BY u.email""",
        (row["id"],),
    )
    row["permissions"] = json.loads(row["permissions"])
    row["members"] = [dict(m) for m in members]
    return row


@app.post("/admin/groups", status_code=201)
def create_group(body: GroupIn, claims: Annotated[dict, Depends(bearer)]):
    require_group_admin(claims)
    validate_permissions(body.permissions, body.edition_id)
    group_id = str(uuid.uuid4())
    try:
        with lock, store.db:
            store.db.execute(
                "INSERT INTO groups VALUES(?,?,?,?,?,?)",
                (
                    group_id,
                    body.group_name,
                    body.edition_id,
                    json.dumps(sorted(set(body.permissions))),
                    claims["sub"],
                    timestamp(),
                ),
            )
    except sqlite3.IntegrityError as error:
        raise HTTPException(409, "В выпуске уже есть группа с этим кодом") from error
    return get_group(group_id, claims)


@app.put("/admin/groups/{group_id}")
def update_group(
    group_id: str, body: GroupIn, claims: Annotated[dict, Depends(bearer)]
):
    require_group_admin(claims)
    validate_permissions(body.permissions, body.edition_id)
    with lock:
        row = store.get("SELECT * FROM groups WHERE id=?", (group_id,))
        if not row:
            raise HTTPException(404, "Группа не найдена")
        if row["group_name"] == "platform-admin":
            raise HTTPException(409, "Эта группа защищена")
        try:
            store.db.execute(
                "UPDATE groups SET group_name=?,edition_id=?,permissions=? WHERE id=?",
                (
                    body.group_name,
                    body.edition_id,
                    json.dumps(sorted(set(body.permissions))),
                    group_id,
                ),
            )
            store.db.commit()
        except sqlite3.IntegrityError as error:
            raise HTTPException(
                409, "В выпуске уже есть группа с этим кодом"
            ) from error
    return get_group(group_id, claims)


@app.delete("/admin/groups/{group_id}")
def delete_group(group_id: str, claims: Annotated[dict, Depends(bearer)]):
    require_group_admin(claims)
    with lock:
        group = store.get("SELECT * FROM groups WHERE id=?", (group_id,))
        if not group:
            raise HTTPException(404, "Группа не найдена")
        if group["group_name"] == "platform-admin":
            raise HTTPException(409, "Эта группа защищена")
        store.db.execute("DELETE FROM groups WHERE id=?", (group_id,))
        store.db.commit()
    return {"id": group_id}


@app.post("/admin/groups/{group_id}/members", status_code=201)
def add_member(group_id: str, body: MemberIn, claims: Annotated[dict, Depends(bearer)]):
    require_group_admin(claims)
    with lock:
        group = store.get("SELECT * FROM groups WHERE id=?", (group_id,))
        if not group:
            raise HTTPException(404, "Группа не найдена")
        user = store.get("SELECT id FROM users WHERE email=?", (body.email.lower(),))
        if not user:
            raise HTTPException(404, "Участник должен сначала зарегистрироваться")
        try:
            store.db.execute("BEGIN IMMEDIATE")
            store.db.execute(
                "INSERT INTO memberships VALUES(?,?,?,?)",
                (group_id, user["id"], claims["sub"], timestamp()),
            )
            if "proposal.submit" in json.loads(group["permissions"]):
                store.db.execute(
                    "DELETE FROM access_requests WHERE user_id=? AND (edition_id=? OR ?='*')",
                    (user["id"], group["edition_id"], group["edition_id"]),
                )
            store.db.commit()
        except sqlite3.IntegrityError as error:
            store.db.rollback()
            raise HTTPException(409, "Участник уже в группе") from error
        except Exception:
            store.db.rollback()
            raise
    return {"group_id": group_id, "user_id": user["id"], "email": body.email.lower()}


@app.delete("/admin/groups/{group_id}/members/{user_id}")
def remove_member(
    group_id: str, user_id: str, claims: Annotated[dict, Depends(bearer)]
):
    require_group_admin(claims)
    with lock:
        group = store.get("SELECT group_name FROM groups WHERE id=?", (group_id,))
        if not group:
            raise HTTPException(404, "Группа не найдена")
        if (
            group["group_name"] == "platform-admin"
            and store.get(
                "SELECT COUNT(*) n FROM memberships WHERE group_id=?", (group_id,)
            )["n"]
            <= 1
        ):
            raise HTTPException(
                409, "В группе должен остаться хотя бы один администратор"
            )
        cur = store.db.execute(
            "DELETE FROM memberships WHERE group_id=? AND user_id=?",
            (group_id, user_id),
        )
        store.db.commit()
        if not cur.rowcount:
            raise HTTPException(404, "Участника уже нет в группе")
    return {"group_id": group_id, "user_id": user_id, "status": "removed"}


def validate_permissions(values: list[str], edition: str) -> None:
    if edition != "*" and {"identity.groups.manage", "outbox.manage"}.intersection(
        values
    ):
        raise HTTPException(
            400, "Управление доступом и очередью требует глобальной группы"
        )
    unknown = sorted(set(values) - PERMISSIONS.keys())
    if unknown:
        raise HTTPException(400, f"Unknown permissions: {', '.join(unknown)}")


Claims = Annotated[dict, Depends(bearer)]


def allowed(claims, action, edition):
    return any(
        p["name"] == action and p["edition_id"] in ("*", edition)
        for p in claims["permissions"]
    )


@app.exception_handler(RequestValidationError)
async def validation_error(request, exc):
    labels = {
        "email": "Проверьте адрес электронной почты",
        "password": "Проверьте длину пароля",
        "display_name": "Укажите имя",
        "bootstrap_token": "Проверьте ключ первого запуска",
        "group_name": "Укажите уникальный код группы латиницей от 3 символов",
        "permissions": "Выберите права группы",
    }
    field = exc.errors()[0]["loc"][-1]
    return JSONResponse(
        {"detail": labels.get(field, "Проверьте заполнение полей")}, 422
    )


@app.middleware("http")
async def request_context(request: Request, call_next):
    supplied = request.headers.get("X-Request-ID", "")
    request_id = (
        supplied
        if len(supplied) == 32 and all(c in "0123456789abcdef" for c in supplied)
        else uuid.uuid4().hex
    )
    start = time.monotonic()
    response = await call_next(request)
    http_counts[response.status_code] += 1
    response.headers["X-Request-ID"] = request_id
    response.headers["Cache-Control"] = "no-store"
    logging.getLogger("uvicorn.error").info(
        json.dumps(
            {
                "request_id": request_id,
                "endpoint": request.scope.get("route").path
                if request.scope.get("route")
                else "unknown",
                "status": response.status_code,
                "ms": round((time.monotonic() - start) * 1000),
            }
        )
    )
    return response


@app.get("/metrics", response_class=PlainTextResponse)
def metrics(claims: Claims):
    require_group_admin(claims)
    return "".join(
        f'identity_http_requests_total{{status="{status}"}} {count}\n'
        for status, count in sorted(http_counts.copy().items())
    )


@app.get("/registration")
def registration():
    with lock:
        return {"setup_required": store.get("SELECT 1 FROM users LIMIT 1") is None}


@app.get("/reviewers")
def reviewers(edition_id: str, claims: Claims):
    if not allowed(claims, "review.assignment.manage", edition_id):
        raise HTTPException(403, "Нельзя назначать рецензентов в этом выпуске")
    with lock:
        return [
            dict(row)
            for row in store.all(
                """
            SELECT u.id,u.display_name FROM users u
            JOIN memberships m ON m.user_id=u.id JOIN groups g ON g.id=m.group_id,
            json_each(g.permissions) action
            WHERE g.edition_id IN (?, '*') AND action.value IN ('review.assignment.view','review.submit')
            GROUP BY u.id HAVING count(DISTINCT action.value)=2 ORDER BY u.display_name,u.id
        """,
                (edition_id,),
            )
        ]


class Edition(BaseModel):
    edition_id: str = Field(min_length=1, max_length=120, pattern=r"^[^*]+$")

    @field_validator("edition_id")
    @classmethod
    def clean_edition(cls, value: str):
        if not value.strip() or ("*" in value and value.strip() != "*"):
            raise ValueError("Укажите выпуск")
        return value.strip()


class Coauthor(Edition):
    email: EmailStr


@app.post("/coauthors/resolve")
def coauthor(body: Coauthor, claims: Claims):
    if not allowed(claims, "proposal.submit", body.edition_id):
        raise HTTPException(403, "Недостаточно прав")
    with lock:
        user = store.get(
            "SELECT id,display_name FROM users WHERE email=?", (body.email.lower(),)
        )
        if not user:
            raise HTTPException(404, "Соавтору нужно зарегистрироваться с этим адресом")
        return dict(user)


@app.post("/internal/names", include_in_schema=False)
def names(ids: list[str], x_service_key: Annotated[str, Header()]):
    expected = hmac.new(JWT_SECRET.encode(), b"selection:names", "sha256").hexdigest()
    if (
        not hmac.compare_digest(x_service_key.encode(), expected.encode())
        or len(ids) > 500
    ):
        raise HTTPException(403, "Нет доступа")
    with lock:
        return {
            r["id"]: r["display_name"]
            for r in store.all(
                "SELECT id,display_name FROM users WHERE id IN (SELECT value FROM json_each(?))",
                (json.dumps(ids),),
            )
        }


@app.get("/access-requests")
def my_requests(claims: Claims):
    with lock:
        return [
            r["edition_id"]
            for r in store.all(
                "SELECT edition_id FROM access_requests WHERE user_id=?",
                (claims["sub"],),
            )
        ]


@app.post("/access-requests")
def request_access(body: Edition, claims: Claims):
    if allowed(claims, "proposal.submit", body.edition_id):
        raise HTTPException(409, "Вы уже можете подавать доклады")
    with lock:
        existing = my_requests(claims)
        if body.edition_id not in existing and len(existing) >= 20:
            raise HTTPException(429, "Дождитесь ответа на предыдущие запросы")
        store.db.execute(
            "INSERT OR IGNORE INTO access_requests VALUES(?,?,?)",
            (claims["sub"], body.edition_id, timestamp()),
        )
    return {"edition_id": body.edition_id}


@app.get("/admin/access-requests")
def access_requests(claims: Claims):
    require_group_admin(claims)
    with lock:
        return [
            dict(r)
            for r in store.all("""SELECT a.*,u.email,u.display_name FROM access_requests a
            JOIN users u ON a.user_id=u.id ORDER BY a.created_at""")
        ]


@app.delete("/admin/access-requests/{user_id}")
def dismiss_request(user_id: str, edition_id: str, claims: Claims):
    require_group_admin(claims)
    with lock:
        store.db.execute(
            "DELETE FROM access_requests WHERE user_id=? AND edition_id=?",
            (user_id, edition_id),
        )
    return {"user_id": user_id}


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("main:app", host="0.0.0.0", port=int(os.getenv("PORT", "8001")))
