"""登录、退出、当前用户；用户管理（仅管理员）。"""
from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from .deps import AdminUser, CurrentUser, RuntimeDep, bearer_token

router = APIRouter()


class LoginRequest(BaseModel):
    username: str
    password: str


@router.post("/auth/login")
def login(body: LoginRequest, runtime: RuntimeDep) -> dict:
    user = runtime.users.authenticate(body.username, body.password)
    if user is None:
        raise HTTPException(401, "账号或密码错误")
    token, expires_at = runtime.users.create_session(user["username"])
    return {"token": token, "expires_at": expires_at, "user": user}


@router.post("/auth/logout")
def logout(request: Request, runtime: RuntimeDep) -> dict:
    runtime.users.delete_session(bearer_token(request))
    return {"ok": True}


@router.get("/auth/me")
def me(user: CurrentUser) -> dict:
    return user


class UserCreate(BaseModel):
    username: str = Field(pattern=r"^[A-Za-z0-9_.-]{1,64}$")
    password: str = Field(min_length=8)
    role: Literal["admin", "user"] = "user"


class UserUpdate(BaseModel):
    password: str | None = Field(default=None, min_length=8)
    role: Literal["admin", "user"] | None = None
    disabled: bool | None = None


@router.get("/users")
def list_users(_: AdminUser, runtime: RuntimeDep) -> list[dict]:
    return runtime.users.list()


@router.post("/users")
def create_user(body: UserCreate, _: AdminUser, runtime: RuntimeDep) -> dict:
    try:
        runtime.users.create(body.username, body.password, body.role)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return runtime.users.get(body.username)


@router.put("/users/{username}")
def update_user(username: str, body: UserUpdate, admin: AdminUser, runtime: RuntimeDep) -> dict:
    if username == admin["username"] and (body.disabled or body.role == "user"):
        raise HTTPException(400, "不能停用自己或取消自己的管理员身份")
    try:
        runtime.users.update(username, password=body.password, role=body.role, disabled=body.disabled)
    except KeyError as exc:
        raise HTTPException(404, "用户不存在") from exc
    return runtime.users.get(username)
