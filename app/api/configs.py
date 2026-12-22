"""配置中心：所有配置类型共用一套接口。登录用户可读，管理员可写，每次写入生成新版本。"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, ValidationError

from ..domain.config import KINDS, validate_doc
from ..yamlio import dump_yaml, load_yaml
from .deps import AdminUser, CurrentUser, RuntimeDep

router = APIRouter(prefix="/api/configs", tags=["configs"])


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


@router.get("/kinds")
def kinds(_: CurrentUser) -> list[dict]:
    return [{"kind": k, "title": title} for k, (title, _) in KINDS.items()]


@router.get("/revision")
def revision(_: CurrentUser, runtime: RuntimeDep) -> dict:
    return {"revision": runtime.configs.revision()}


@router.get("/export", response_class=PlainTextResponse)
def export(_: CurrentUser, runtime: RuntimeDep) -> str:
    data: dict[str, list] = {}
    for doc in runtime.configs.list():
        data.setdefault(doc["kind"], []).append({"name": doc["name"], **doc["body"]})
    return dump_yaml(data)


@router.post("/import")
def import_configs(body: ImportRequest, admin: AdminUser, runtime: RuntimeDep) -> dict:
    try:
        data = load_yaml(body.yaml) or {}
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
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


@router.get("/model-health")
def model_health(_: CurrentUser, runtime: RuntimeDep) -> dict:
    """模型路由的运行时健康状态（只列出近期失败过的路由）。"""
    return runtime.pool.health()


@router.get("/{kind}")
def list_docs(kind: str, _: CurrentUser, runtime: RuntimeDep) -> list[dict]:
    _check_kind(kind)
    return runtime.configs.list(kind)


@router.get("/{kind}/{name}")
def get_doc(kind: str, name: str, _: CurrentUser, runtime: RuntimeDep, revision: int | None = None) -> dict:
    _check_kind(kind)
    doc = runtime.configs.get(kind, name, revision)
    if doc is None:
        raise HTTPException(404, "配置不存在")
    return doc | {"yaml": dump_yaml(doc["body"])}


@router.get("/{kind}/{name}/history")
def history(kind: str, name: str, _: CurrentUser, runtime: RuntimeDep) -> list[dict]:
    _check_kind(kind)
    return runtime.configs.history(kind, name)


@router.put("/{kind}/{name}")
def save_doc(kind: str, name: str, body: ConfigWrite, admin: AdminUser, runtime: RuntimeDep) -> dict:
    _check_kind(kind)
    if body.yaml is not None:
        try:
            data = load_yaml(body.yaml) or {}
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
    else:
        data = body.body or {}
    if not isinstance(data, dict):
        raise HTTPException(422, "配置内容应为键值对象")
    data.pop("name", None)
    rev = runtime.configs.save(kind, name, _validate(kind, name, data), admin["username"])
    return {"revision": rev}


@router.delete("/{kind}/{name}")
def delete_doc(kind: str, name: str, admin: AdminUser, runtime: RuntimeDep) -> dict:
    _check_kind(kind)
    try:
        rev = runtime.configs.delete(kind, name, admin["username"])
    except KeyError as exc:
        raise HTTPException(404, "配置不存在") from exc
    return {"revision": rev}
