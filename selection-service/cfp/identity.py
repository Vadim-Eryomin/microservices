"""Authenticated subjects and domain errors."""

from __future__ import annotations

from typing import Any, Self


class DomainError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status, self.message = status, message


class Principal(str):
    """The Identity gateway refreshes permissions before each protected operation."""

    authorization: str
    request_id: str
    key: str | None
    route: tuple[str, str]
    profile: dict[str, Any]
    permissions: list[dict[str, Any]]

    def __new__(cls, user_id: str, permissions: list[dict[str, Any]]) -> Self:
        instance = super().__new__(cls, user_id)
        instance.permissions = permissions
        instance.authorization = ""
        instance.request_id = ""
        instance.key = None
        instance.route = ("", "")
        instance.profile = {}
        return instance

    def has(self, permission: str, edition_id: str | None = None) -> bool:
        return any(
            p.get("name") == permission
            and (
                p.get("edition_id") == "*"
                or edition_id is None
                or p.get("edition_id") == edition_id
            )
            for p in self.permissions
        )
