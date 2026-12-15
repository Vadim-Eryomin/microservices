from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator


class RequestBody(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=False)


class RegisterIn(RequestBody):
    email: EmailStr
    display_name: str = Field(min_length=1, max_length=120)
    password: str = Field(min_length=10, max_length=256)
    bootstrap_token: str | None = Field(default=None, min_length=32, max_length=256)

    @field_validator("display_name")
    @classmethod
    def clean_name(cls, name: str) -> str:
        if not name.strip() or "\x00" in name:
            raise ValueError("Введите имя")
        return name.strip()


class LoginIn(RequestBody):
    email: EmailStr
    password: str = Field(max_length=256)


class GroupIn(RequestBody):
    group_name: str = Field(
        min_length=3, max_length=120, pattern=r"^[a-zA-Z0-9][a-zA-Z0-9._-]*$"
    )
    edition_id: str = Field(min_length=1, max_length=120)
    permissions: list[str] = Field(min_length=1, max_length=32)

    @field_validator("edition_id")
    @classmethod
    def clean_edition(cls, value: str) -> str:
        if (
            not value.strip()
            or "\x00" in value
            or ("*" in value and value.strip() != "*")
        ):
            raise ValueError("Укажите выпуск")
        return value.strip()

    @field_validator("group_name")
    @classmethod
    def reserved_name(cls, value: str) -> str:
        if value.lower() == "platform-admin":
            raise ValueError("Имя группы зарезервировано")
        return value


class MemberIn(RequestBody):
    email: EmailStr


class Edition(RequestBody):
    edition_id: str = Field(min_length=1, max_length=120, pattern=r"^[^*]+$")

    @field_validator("edition_id")
    @classmethod
    def clean_edition(cls, value: str) -> str:
        if (
            not value.strip()
            or "\x00" in value
            or ("*" in value and value.strip() != "*")
        ):
            raise ValueError("Укажите выпуск")
        return value.strip()


class Coauthor(Edition):
    email: EmailStr


class Person(BaseModel):
    id: str
    display_name: str


class User(Person):
    email: str
    created_at: datetime


class SignIn(BaseModel):
    access_token: str
    token_type: Literal["bearer"] = "bearer"
    user: User


class Permission(BaseModel):
    name: str
    edition_id: str
    group_id: str
    group_name: str


class GroupSummary(BaseModel):
    id: str
    group_name: str
    edition_id: str


class Profile(User):
    groups: list[GroupSummary]
    permissions: list[Permission]


class Member(Person):
    email: str
    joined_at: datetime


class Group(GroupSummary):
    permissions: list[str]
    created_by: str
    created_at: datetime
    members: list[Member]


class PendingRequest(BaseModel):
    user_id: str
    edition_id: str
    display_name: str
    email: str
    created_at: datetime
