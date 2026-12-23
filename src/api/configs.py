"""配置中心：所有配置类型共用一套接口。登录用户可读，管理员可写，每次写入生成新版本。"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, ValidationError

from ..model.config import KINDS, validate_doc
from ..util.yamlio import dump_yaml, load_yaml
from .deps import AdminUser, CurrentUser, RuntimeDep

router = APIRouter()


class ConfigWrite(BaseModel):
    yaml: str | None = None
    body: dict | None = None


class ImportRequest(BaseModel):
    yaml: str


def _check_kind(kind: str) -> None:
    if kind not in KINDS:
        raise HTTPException(404, f"未知配置类型：{kind}")


def _validate(kind: str, name: str, body: dict) -> dict:
    try:
        model = validate_doc(kind, name, body)
    except ValidationError as exc:
        errors = "；".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors())
        raise HTTPException(422, f"配置不合法：{errors}") from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return model.model_dump(exclude={"name"})


def _parse_yaml(text: str):
    try:
        return load_yaml(text) or {}
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.get("/configs/kinds")
def config_kinds(_: CurrentUser) -> list[dict]:
    return [{"kind": k, "title": title} for k, (title, _) in KINDS.items()]


@router.get("/configs/revision")
def config_revision(_: CurrentUser, runtime: RuntimeDep) -> dict:
    return {"revision": runtime.configs.revision()}


@router.get("/configs/export", response_class=PlainTextResponse)
def export_configs(_: CurrentUser, runtime: RuntimeDep) -> str:
    data: dict[str, list] = {}
    for doc in runtime.configs.list():
        data.setdefault(doc["kind"], []).append({"name": doc["name"], **doc["body"]})
    return dump_yaml(data)


@router.post("/configs/import")
def import_configs(body: ImportRequest, admin: AdminUser, runtime: RuntimeDep) -> dict:
    data = _parse_yaml(body.yaml)
    if not isinstance(data, dict):
        raise HTTPException(422, "格式应为 {类型: [配置, ...]}")
    validated = []
    for kind, docs in data.items():
        _check_kind(kind)
        for doc in docs or []:
            doc = dict(doc)
            name = str(doc.pop("name", ""))
            validated.append((kind, name, _validate(kind, name, doc)))
    for kind, name, doc in validated:
        runtime.configs.save(kind, name, doc, admin["username"])
    return {"saved": len(validated), "revision": runtime.configs.revision()}


@router.get("/configs/model-health")
def model_health(_: CurrentUser, runtime: RuntimeDep) -> dict:
    """模型路由的运行时健康状态（只列出近期失败过的路由）。"""
    return runtime.pool.health()


@router.get("/configs/{kind}")
def list_configs(kind: str, _: CurrentUser, runtime: RuntimeDep) -> list[dict]:
    _check_kind(kind)
    return runtime.configs.list(kind)


@router.get("/configs/{kind}/{name}")
def get_config(kind: str, name: str, _: CurrentUser, runtime: RuntimeDep, revision: int | None = None) -> dict:
    _check_kind(kind)
    doc = runtime.configs.get(kind, name, revision)
    if doc is None:
        raise HTTPException(404, "配置不存在")
    return doc | {"yaml": dump_yaml(doc["body"])}


@router.get("/configs/{kind}/{name}/history")
def config_history(kind: str, name: str, _: CurrentUser, runtime: RuntimeDep) -> list[dict]:
    _check_kind(kind)
    return runtime.configs.history(kind, name)


@router.put("/configs/{kind}/{name}")
def save_config(kind: str, name: str, body: ConfigWrite, admin: AdminUser, runtime: RuntimeDep) -> dict:
    _check_kind(kind)
    data = _parse_yaml(body.yaml) if body.yaml is not None else body.body or {}
    if not isinstance(data, dict):
        raise HTTPException(422, "配置内容应为键值对象")
    data.pop("name", None)
    return {"revision": runtime.configs.save(kind, name, _validate(kind, name, data), admin["username"])}


@router.delete("/configs/{kind}/{name}")
def delete_config(kind: str, name: str, admin: AdminUser, runtime: RuntimeDep) -> dict:
    _check_kind(kind)
    try:
        return {"revision": runtime.configs.delete(kind, name, admin["username"])}
    except KeyError as exc:
        raise HTTPException(404, "配置不存在") from exc
