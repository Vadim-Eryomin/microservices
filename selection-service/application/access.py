"""Locally verify each JWT. Only cache profiles while Identity's revocation marker is intact."""

import hashlib
import hmac
import os
import re
import threading
import time
from collections import OrderedDict
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import httpx
import jwt
from fastapi import HTTPException

from cfp import DomainError, Principal

from .snapshot import fallback_profile

Data = dict[str, Any]


def authorize(user: Principal, permission: str, edition: str) -> None:
    if not user.has(permission, edition):
        raise DomainError(403, "Нет прав на это действие в выбранном выпуске")


class AccessGateway:
    def __init__(self) -> None:
        self.secret = os.getenv("JWT_SECRET", "")
        if len(self.secret) < 32 or self.secret.startswith("replace-"):
            raise RuntimeError("Set a random JWT_SECRET of at least 32 characters")
        self.client = httpx.Client(
            base_url=os.getenv("IDENTITY_URL", "http://127.0.0.1:8001"),
            timeout=httpx.Timeout(3, connect=1),
            trust_env=False,
        )
        self.ttl = int(os.getenv("AUTH_CACHE_SECONDS", "30"))
        if not 0 <= self.ttl <= 300:
            raise RuntimeError("AUTH_CACHE_SECONDS must be between 0 and 300")
        self.marker = (
            Path(os.environ["AUTH_EPOCH_PATH"])
            if os.getenv("AUTH_EPOCH_PATH")
            else None
        )
        self.lock = threading.Lock()
        self.profiles: OrderedDict[tuple[str, str], tuple[float, Data]] = OrderedDict()

    def epoch(self) -> str | None:
        if not self.marker or not self.ttl:
            return None
        try:
            value = self.marker.read_text(encoding="ascii").strip()
        except (OSError, UnicodeError):
            return None
        return value if re.fullmatch("[0-9a-f]{64}", value) else None

    def directory(
        self, path: str, user: Principal | None = None, ids: list[str] | None = None
    ) -> Any:
        try:
            if ids is not None:
                signature = hmac.new(
                    self.secret.encode(), b"selection:names", "sha256"
                ).hexdigest()
                response = self.client.post(
                    "/internal/names", json=ids, headers={"X-Service-Key": signature}
                )
            elif user is not None:
                response = self.client.get(
                    path,
                    headers={
                        "Authorization": user.authorization,
                        "X-Request-ID": user.request_id,
                    },
                )
            else:
                raise ValueError("Missing subject")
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

    def names(self, ids: Iterable[str], *, required: bool = False) -> dict[str, str]:
        users = sorted(set(ids))
        result: dict[str, str] = {}
        for pos in range(0, len(users), 500):
            try:
                result.update(self.directory("", ids=users[pos : pos + 500]))
            except HTTPException as error:
                if required or error.status_code != 503:
                    raise
                break
        return result

    def validate_authors(self, user: Principal, authors: list[str]) -> None:
        others = set(authors) - {str(user)}
        if others and others.difference(self.names(others, required=True)):
            raise DomainError(
                400, "Проверьте соавторов. Каждый соавтор должен зарегистрироваться."
            )

    def profile(self, user: Principal, expiry: int, jti: str | None) -> Data:
        digest = hashlib.sha256(user.authorization.encode()).hexdigest()
        epoch = self.epoch()
        if epoch:
            with self.lock:
                hit = self.profiles.pop((digest, epoch), None)
                if hit and hit[0] > time.time():
                    self.profiles[(digest, epoch)] = hit
                    return hit[1]
        try:
            profile: Data = self.directory("/me", user)
        except HTTPException as error:
            if error.status_code != 503 or not epoch or self.marker is None:
                raise
            backup = fallback_profile(
                self.marker, epoch, self.secret, str(user), user.authorization[7:], jti
            )
            if backup is None or self.epoch() != epoch or time.time() >= expiry:
                raise
            profile = backup
        if profile.get("id") != str(user) or not isinstance(
            profile.get("permissions"), list
        ):
            raise HTTPException(401, "Не удалось проверить аккаунт")
        if epoch and self.epoch() == epoch:
            with self.lock:
                self.profiles[(digest, epoch)] = (
                    min(expiry, time.time() + self.ttl),
                    profile,
                )
                if len(self.profiles) > 4096:
                    self.profiles.popitem(last=False)
        return profile

    def authenticate(self, authorization: str | None, request_id: str) -> Principal:
        if not authorization or not authorization.startswith("Bearer "):
            raise HTTPException(401, "Войдите в аккаунт")
        try:
            claims = jwt.decode(
                authorization[7:],
                self.secret,
                algorithms=["HS256"],
                issuer="conference-identity",
                options={"require": ["exp", "sub", "iat"]},
            )
            expiry = int(claims["exp"])
        except (jwt.InvalidTokenError, TypeError, ValueError) as error:
            raise HTTPException(401, "Войдите в аккаунт заново") from error
        user = Principal(claims["sub"], [])
        user.authorization = authorization
        user.request_id = request_id
        user.profile = self.profile(user, expiry, claims.get("jti"))
        user.permissions = user.profile["permissions"]
        return user
