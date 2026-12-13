"""HTTP boundaries. Never use a caller-provided identity or a default grant."""

import hashlib
import hmac
import json
import os
from pathlib import Path
from typing import Annotated

import httpx
import jwt
from fastapi import Depends, Header, HTTPException, Request

from cfp import DomainError, Principal

JWT_SECRET = os.getenv("JWT_SECRET", "")
if len(JWT_SECRET) < 32 or JWT_SECRET.startswith("replace-"):
    raise RuntimeError("Set JWT_SECRET to a random value with at least 32 characters")
identity = httpx.Client(
    base_url=os.getenv("IDENTITY_URL", "http://127.0.0.1:8001"),
    timeout=httpx.Timeout(3, connect=1),
    trust_env=False,
)


def directory(path, user=None, ids=None):
    try:
        if ids is not None:
            signature = hmac.new(
                JWT_SECRET.encode(), b"selection:names", "sha256"
            ).hexdigest()
            response = identity.post(
                "/internal/names", json=ids, headers={"X-Service-Key": signature}
            )
        else:
            response = identity.get(
                path,
                headers={
                    "Authorization": user.authorization,
                    "X-Request-ID": user.request_id,
                },
            )
        if response.status_code in (401, 403):
            raise HTTPException(
                response.status_code, "Войдите заново или проверьте доступ"
            )
        response.raise_for_status()
        return response.json()
    except (httpx.HTTPError, ValueError) as error:
        raise HTTPException(
            503, "Сервис аккаунтов временно недоступен. Повторите позже."
        ) from error


def names(ids):
    ids = sorted(set(ids))
    result = {}
    for pos in range(0, len(ids), 500):
        result.update(directory("", ids=ids[pos : pos + 500]))
    return result


def current_principal(
    request: Request,
    authorization: Annotated[str | None, Header()] = None,
    idempotency_key: Annotated[str | None, Header(min_length=1, max_length=128)] = None,
):
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(401, "Войдите в аккаунт")
    try:
        claims = jwt.decode(
            authorization[7:],
            JWT_SECRET,
            algorithms=["HS256"],
            issuer="conference-identity",
            options={"require": ["exp", "sub", "iat"]},
        )
    except jwt.InvalidTokenError as error:
        raise HTTPException(401, "Войдите в аккаунт заново") from error
    user = Principal(claims["sub"], [])
    user.authorization = authorization
    user.request_id = request.state.request_id
    user.key = idempotency_key
    user.route = (request.method, request.url.path)
    profile = directory("/me", user)
    if profile["id"] != str(user):
        raise HTTPException(401, "Не удалось проверить аккаунт")
    user.permissions = profile["permissions"]
    return user


Identity = Annotated[Principal, Depends(current_principal)]


def authorize(user, permission, edition):
    if not user.has(permission, edition):
        raise DomainError(403, "Нет прав на это действие в выбранном выпуске")


def execute(service, user, operation, *args):
    """The command result and mutations commit together on one shard."""
    with service.s.atomic():
        if not user.key:
            return operation(user, *args)
        grants = sorted((p["name"], p["edition_id"]) for p in user.permissions)
        data = json.dumps([user.route, args, grants], sort_keys=True)
        fingerprint = hashlib.sha256(data.encode()).hexdigest()
        previous = service.s.get(
            "SELECT * FROM commands WHERE actor=? AND key=?", (user, user.key)
        )
        if previous:
            if previous["fingerprint"] != fingerprint:
                raise DomainError(
                    409, "Этот ключ использован для другой команды или изменились права"
                )
            return json.loads(previous["response"])
        result = operation(user, *args)
        service.s.db.execute(
            "INSERT INTO commands VALUES(?,?,?,?)",
            (user, user.key, fingerprint, json.dumps(result)),
        )
        return result


class Catalog:
    """Read-only catalog adapter. In demo mode use an editable deployment fixture."""

    def __init__(self):
        self.url = os.getenv("CATALOG_URL")
        if os.getenv("APP_ENV", "development") not in {"development", "production"}:
            raise RuntimeError("APP_ENV must be development or production")
        if os.getenv("APP_ENV") == "production":
            if (
                not self.url
                or not self.url.startswith("https://")
                or not httpx.URL(self.url).host
            ):
                raise RuntimeError("Set an HTTPS CATALOG_URL for production")
            if not os.getenv("KAFKA_BOOTSTRAP_SERVERS", "").strip():
                raise RuntimeError("Configure Kafka for production")
        self.path = Path(
            os.getenv("CATALOG_FILE", Path(__file__).with_name("catalog.json"))
        )

    def entries(self):
        try:
            if self.url:
                response = httpx.get(self.url, timeout=3, trust_env=False)
                response.raise_for_status()
                rows = response.json()
            else:
                rows = json.loads(self.path.read_text())
            result = {}
            for row in rows:
                code, title = row["edition_id"], row["title"]
                if (
                    not isinstance(code, str)
                    or not code.strip()
                    or code != code.strip()
                    or "*" in code
                    or len(code) > 120
                    or code in result
                ):
                    raise ValueError("Invalid catalog code")
                if not isinstance(title, str) or not title.strip() or len(title) > 180:
                    raise ValueError("Invalid title")
                result[code] = title.strip()
            return [
                {"edition_id": key, "title": value} for key, value in result.items()
            ]
        except (httpx.HTTPError, KeyError, TypeError, ValueError, OSError) as exc:
            raise DomainError(503, "Каталог конференций временно недоступен") from exc

    def title(self, edition, fallback):
        for row in self.entries():
            if row["edition_id"] == edition:
                return row["title"]
        if self.url:
            raise DomainError(400, "Выпуск не найден в каталоге")
        return fallback.strip() or edition
