"""人工判断：登录用户即可提交。结论按指纹记录，跨轮次、跨版本复用。"""
from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from .deps import CurrentUser, RuntimeDep

router = APIRouter(prefix="/api/issues", tags=["issues"])


class ReviewRequest(BaseModel):
    decision: Literal["confirmed", "rejected"]
    reason: str = ""
    comment: str = ""


@router.post("/{fingerprint}/review")
def review(fingerprint: str, body: ReviewRequest, user: CurrentUser, runtime: RuntimeDep) -> dict:
    if body.decision == "rejected" and not body.reason:
        raise HTTPException(422, "驳回时请选择原因")
    try:
        runtime.findings.add_review(fingerprint, body.decision, body.reason, body.comment, user["username"])
    except KeyError as exc:
        raise HTTPException(404, "问题不存在") from exc
    return {"ok": True}
