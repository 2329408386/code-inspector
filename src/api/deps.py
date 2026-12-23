"""接口公共依赖：运行时、当前用户（CurrentUser 需要登录）、管理员（AdminUser）。"""
from __future__ import annotations

from typing import Annotated

from fastapi import Depends, HTTPException, Request

from ..engine.runtime import Runtime


def get_runtime(request: Request) -> Runtime:
    return request.app.state.runtime


RuntimeDep = Annotated[Runtime, Depends(get_runtime)]


def bearer_token(request: Request) -> str:
    header = request.headers.get("authorization", "")
    return header[7:] if header.lower().startswith("bearer ") else ""


def current_user(request: Request, runtime: RuntimeDep) -> dict:
    user = runtime.users.session_user(bearer_token(request))
    if user is None:
        raise HTTPException(401, "请先登录")
    return user


CurrentUser = Annotated[dict, Depends(current_user)]


def admin_user(user: CurrentUser) -> dict:
    if user["role"] != "admin":
        raise HTTPException(403, "需要管理员权限")
    return user


AdminUser = Annotated[dict, Depends(admin_user)]
