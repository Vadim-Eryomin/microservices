"""Conference catalog boundary."""

import json
import os
from pathlib import Path

import httpx

from cfp import DomainError


class Catalog:
    """Read-only catalog adapter. In demo mode use an editable deployment fixture."""

    def __init__(self) -> None:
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
            os.getenv(
                "CATALOG_FILE", Path(__file__).resolve().parents[1] / "catalog.json"
            )
        )

    def entries(self) -> list[dict[str, str]]:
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

    def title(self, edition: str, fallback: str) -> str:
        for row in self.entries():
            if row["edition_id"] == edition:
                return row["title"]
        if self.url:
            raise DomainError(400, "Выпуск не найден в каталоге")
        return fallback.strip() or edition
