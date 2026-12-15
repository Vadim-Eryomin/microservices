"""Deployment settings. Credentials stay on the server."""

import os
import secrets
from dataclasses import dataclass, field
from pathlib import Path


def database_url() -> str:
    value = os.getenv("AUTH_DATABASE_URL", "").strip()
    if not value:
        raise RuntimeError("Set AUTH_DATABASE_URL to the Identity PostgreSQL DSN")
    return value


def epoch_path() -> Path | None:
    value = os.getenv("AUTH_EPOCH_PATH", "").strip()
    return Path(value) if value else None


def secret(name: str) -> str:
    value = os.getenv(name, "")
    if len(value.strip()) < 32 or value.startswith("replace-"):
        raise RuntimeError(f"Set {name} to a random value with at least 32 characters")
    return value


@dataclass(frozen=True)
class Settings:
    dsn: str = field(repr=False)
    jwt_secret: str = field(repr=False)
    bootstrap_token: str = field(repr=False)
    token_minutes: int
    epoch_path: Path | None

    @classmethod
    def from_env(cls) -> "Settings":
        jwt_secret = secret("JWT_SECRET")
        bootstrap = secret("BOOTSTRAP_ADMIN_TOKEN")
        if secrets.compare_digest(bootstrap.encode(), jwt_secret.encode()):
            raise RuntimeError("JWT_SECRET and BOOTSTRAP_ADMIN_TOKEN must be different")
        minutes = int(os.getenv("ACCESS_TOKEN_MINUTES", "30"))
        if not 1 <= minutes <= 1440:
            raise RuntimeError("ACCESS_TOKEN_MINUTES must be between 1 and 1440")
        return cls(database_url(), jwt_secret, bootstrap, minutes, epoch_path())
