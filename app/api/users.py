"""用户管理：仅管理员。"""
from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from .deps import AdminUser, RuntimeDep

router = APIRouter(prefix="/api/users", tags=["users"])


class UserCreate(BaseModel):
    username: str = Field(pattern=r"^[A-Za-z0-9_.-]{1,64}$")
    password: str = Field(min_length=8)
    role: Literal["admin", "user"] = "user"


class UserUpdate(BaseModel):
    password: str | None = Field(default=None, min_length=8)
    role: Literal["admin", "user"] | None = None
    disabled: bool | None = None


@router.get("")
def list_users(_: AdminUser, runtime: RuntimeDep) -> list[dict]:
    return runtime.users.list()


@router.post("")
def create_user(body: UserCreate, _: AdminUser, runtime: RuntimeDep) -> dict:
    try:
        runtime.users.create(body.username, body.password, body.role)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return runtime.users.get(body.username)


@router.put("/{username}")
def update_user(username: str, body: UserUpdate, admin: AdminUser, runtime: RuntimeDep) -> dict:
    if username == admin["username"] and (body.disabled or body.role == "user"):
        raise HTTPException(400, "不能停用自己或取消自己的管理员身份")
    try:
        runtime.users.update(username, password=body.password, role=body.role, disabled=body.disabled)
    except KeyError as exc:
        raise HTTPException(404, "用户不存在") from exc
    return runtime.users.get(username)
