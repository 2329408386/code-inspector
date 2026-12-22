from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from .deps import CurrentUser, RuntimeDep, bearer_token

router = APIRouter(prefix="/api/auth", tags=["auth"])


class LoginRequest(BaseModel):
    username: str
    password: str


@router.post("/login")
def login(body: LoginRequest, runtime: RuntimeDep) -> dict:
    user = runtime.users.authenticate(body.username, body.password)
    if user is None:
        raise HTTPException(401, "账号或密码错误")
    token, expires_at = runtime.users.create_session(user["username"])
    return {"token": token, "expires_at": expires_at, "user": user}


@router.post("/logout")
def logout(request: Request, runtime: RuntimeDep) -> dict:
    runtime.users.delete_session(bearer_token(request))
    return {"ok": True}


@router.get("/me")
def me(user: CurrentUser) -> dict:
    return user
