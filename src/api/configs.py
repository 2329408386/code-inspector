"""配置中心：代码仓、检查主题、模型共用一套接口。登录用户可读，管理员可写，每次写入生成新的配置版本。

模型的 api_key 不返回给前端（返回 has_api_key），保存时留空表示不修改。
"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ValidationError

from ..model.config import KINDS, SECRET_FIELDS, validate_doc
from .deps import AdminUser, CurrentUser, RuntimeDep

router = APIRouter()


class ConfigWrite(BaseModel):
    body: dict


def _check_kind(kind: str) -> None:
    if kind not in KINDS:
        raise HTTPException(404, f"未知配置类型：{kind}")


def _mask(doc: dict) -> dict:
    body = dict(doc["body"])
    for field in SECRET_FIELDS.get(doc["kind"], ()):
        body[f"has_{field}"] = bool(body.pop(field, ""))
    return doc | {"body": body}


@router.get("/configs/kinds")
def config_kinds(_: CurrentUser) -> list[dict]:
    return [{"kind": k, "title": title} for k, (title, _) in KINDS.items()]


@router.get("/configs/revision")
def config_revision(_: CurrentUser, runtime: RuntimeDep) -> dict:
    return {"revision": runtime.configs.revision()}


@router.get("/configs/model-health")
def model_health(_: CurrentUser, runtime: RuntimeDep) -> dict:
    """模型的运行时健康状态（只列出近期失败过的）。"""
    return runtime.pool.health()


@router.get("/configs/{kind}")
def list_configs(kind: str, _: CurrentUser, runtime: RuntimeDep) -> list[dict]:
    _check_kind(kind)
    return [_mask(doc) for doc in runtime.configs.list(kind)]


@router.get("/configs/{kind}/{name}")
def get_config(kind: str, name: str, _: CurrentUser, runtime: RuntimeDep) -> dict:
    _check_kind(kind)
    doc = runtime.configs.get(kind, name)
    if doc is None:
        raise HTTPException(404, "配置不存在")
    return _mask(doc)


@router.put("/configs/{kind}/{name}")
def save_config(kind: str, name: str, body: ConfigWrite, admin: AdminUser, runtime: RuntimeDep) -> dict:
    _check_kind(kind)
    data = {k: v for k, v in body.body.items() if k != "name" and not k.startswith("has_")}
    current = runtime.configs.get(kind, name)
    for field in SECRET_FIELDS.get(kind, ()):
        if not data.get(field) and current:
            data[field] = current["body"].get(field, "")
    try:
        model = validate_doc(kind, name, data)
    except ValidationError as exc:
        errors = "；".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors())
        raise HTTPException(422, f"配置不合法：{errors}") from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return {"revision": runtime.configs.save(kind, name, model.model_dump(exclude={"name"}), admin["username"])}


@router.delete("/configs/{kind}/{name}")
def delete_config(kind: str, name: str, admin: AdminUser, runtime: RuntimeDep) -> dict:
    _check_kind(kind)
    try:
        return {"revision": runtime.configs.delete(kind, name, admin["username"])}
    except KeyError as exc:
        raise HTTPException(404, "配置不存在") from exc
