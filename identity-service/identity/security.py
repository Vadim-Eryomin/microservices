"""Password hashing, signed session credentials and API authentication."""

import hashlib
import hmac
import secrets
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Annotated

import jwt
from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from .models import SignIn, User
from .settings import Settings

ISSUER = "conference-identity"
PBKDF2_ITERATIONS = 600_000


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


DUMMY_HASH = password_hash(secrets.token_hex(24))


def sign_in(account: User, settings: Settings) -> SignIn:
    issued = datetime.now(UTC)
    claims = {
        "iss": ISSUER,
        "sub": account.id,
        "iat": issued,
        "jti": uuid.uuid4().hex,
        "exp": issued + timedelta(minutes=settings.token_minutes),
    }
    encoded = jwt.encode(claims, settings.jwt_secret, algorithm="HS256")
    return SignIn(access_token=encoded, user=account)


@dataclass(frozen=True)
class Token:
    user_id: str
    digest: str
    original: str
    expires_at: int


def settings(request: Request) -> Settings:
    config: Settings = request.app.state.settings
    return config


Config = Annotated[Settings, Depends(settings)]
Credentials = Annotated[
    HTTPAuthorizationCredentials | None, Depends(HTTPBearer(auto_error=False))
]


def bearer(config: Config, credentials: Credentials) -> Token:
    """Only parse and authenticate the token. Check live access in the transaction."""
    if credentials is None:
        raise HTTPException(
            401, "Войдите в аккаунт", headers={"WWW-Authenticate": "Bearer"}
        )
    encoded = credentials.credentials
    try:
        claims = jwt.decode(
            encoded,
            config.jwt_secret,
            algorithms=["HS256"],
            issuer=ISSUER,
            options={"require": ["sub", "exp", "iat"]},
        )
        # Older tokens had no jti. Honor pre-upgrade token hashes as well.
        original = hashlib.sha256(encoded.encode()).hexdigest()
        digest = (
            hashlib.sha256(("session:" + claims["jti"]).encode()).hexdigest()
            if claims.get("jti")
            else original
        )
        return Token(claims["sub"], digest, original, int(claims["exp"]))
    except (jwt.InvalidTokenError, ValueError, TypeError) as error:
        raise HTTPException(
            401,
            "Сеанс недействителен. Войдите ещё раз.",
            headers={"WWW-Authenticate": "Bearer"},
        ) from error


Session = Annotated[Token, Depends(bearer)]
