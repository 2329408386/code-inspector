"""配置中心：代码仓、检查主题、模型共用一套接口。登录用户可读，管理员可写，每次写入生成新的配置版本。

模型每个 key 的 api_key 不返回给前端（返回 has_api_key），保存时留空表示沿用同名 key 已保存的值。
代码仓和检查主题可以复制；复制代码仓时，导入的代码连同全部版本一起复制。
"""
from __future__ import annotations

import copy
import tempfile
from pathlib import Path

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ValidationError

from ..engine import rule_io
from ..engine.context import invoke
from ..model.config import KINDS, validate_doc
from ..util import git, upload
from ..util.llm import ModelCancelled, ModelUnavailable
from ..util.settings import new_id
from .deps import AdminUser, CurrentUser, RuntimeDep

router = APIRouter()
TOPIC_TITLE_MAX = 30            # 主题显示名称最长字数（会写进提示词）


class ConfigWrite(BaseModel):
    body: dict
    note: str = ""                 # 版本说明（如“精简规则 v2”），建任务选择主题版本时显示


class RuleImport(BaseModel):
    text: str
    current: dict = {}             # 表单中当前的主题配置（可能未保存），用于对比新增 / 更新
    repair: bool = True            # 格式不对时用 L2 配置的模型改写


class ConfigCopy(BaseModel):
    name: str                      # 新名称


class ModelTest(BaseModel):
    name: str = ""                 # 已保存的模型名；key 的 api_key 留空时用它同名 key 已保存的值
    body: dict


def _check_kind(kind: str) -> None:
    if kind not in KINDS:
        raise HTTPException(404, f"未知配置类型：{kind}")


def _mask(doc: dict) -> dict:
    """返回给前端的配置：补齐新增字段的默认值（旧格式转成新格式），去掉密钥（只返回 has_api_key）。"""
    try:
        body = validate_doc(doc["kind"], doc["name"], doc["body"]).model_dump(exclude={"name"})
    except (ValidationError, ValueError):     # 旧版本保存的不合法配置原样返回，由用户在表单里修正
        body = dict(doc["body"])
    if doc["kind"] == "model":
        body.pop("api_key", None)
        body["keys"] = [{k: v for k, v in key.items() if k != "api_key"} | {"has_api_key": bool(key.get("api_key"))}
                        for key in body.get("keys") or [] if isinstance(key, dict)]
    return doc | {"body": body}


def _saved_keys(current: dict | None) -> dict[str, str]:
    """已保存的模型各 key 的 api_key（按 key 名称）；兼容旧的单 key 格式。"""
    if not current:
        return {}
    try:
        route = validate_doc("model", current["name"], current["body"])
    except (ValidationError, ValueError):
        return {}
    return {key.name: key.api_key for key in route.keys}


def _with_saved_key(key: dict, saved: dict[str, str]) -> dict:
    """前端提交的一个 key：去掉前端用的字段；api_key 留空时沿用已保存的（改名时 saved_as 指向原名）。"""
    result = {k: v for k, v in key.items() if k not in ("has_api_key", "saved_as")}
    if not key.get("api_key"):
        result["api_key"] = saved.get(key.get("saved_as") or key.get("name"), "")
    return result


@router.get("/configs/kinds")
def config_kinds(_: CurrentUser) -> list[dict]:
    return [{"kind": k, "title": title} for k, (title, _) in KINDS.items()]


@router.get("/configs/revision")
def config_revision(_: CurrentUser, runtime: RuntimeDep) -> dict:
    return {"revision": runtime.configs.revision()}


@router.get("/configs/model-activity")
def model_activity(_: CurrentUser, runtime: RuntimeDep) -> dict:
    """每个模型正在支撑的任务（名称）与进行中的调用数，配置中心的模型列表定时刷新显示。"""
    activity = runtime.pool.activity()
    names = {tid: (t.name or tid[:8]) for tid in {i for a in activity.values() for i in a["tasks"]}
             if (t := runtime.tasks.get(tid)) is not None}
    return {route: {"calls": a["calls"], "tasks": [{"id": i, "name": names.get(i, i[:8])} for i in a["tasks"]]}
            for route, a in activity.items()}


@router.get("/configs/model-health")
def model_health(_: CurrentUser, runtime: RuntimeDep) -> dict:
    """模型的运行时健康状态（只列出近期失败过的）。"""
    return runtime.pool.health()


@router.get("/configs/{kind}")
def list_configs(kind: str, _: CurrentUser, runtime: RuntimeDep) -> list[dict]:
    _check_kind(kind)
    return [_mask(doc) for doc in runtime.configs.list(kind)]


@router.get("/configs/{kind}/{name}")
def get_config(kind: str, name: str, _: CurrentUser, runtime: RuntimeDep, revision: int | None = None) -> dict:
    """某项配置；指定 revision 时取该版本（必须是这项配置自己的版本）。"""
    _check_kind(kind)
    doc = runtime.configs.get(kind, name, revision)
    if doc is None or (revision is not None and doc["revision"] != revision):
        raise HTTPException(404, "配置不存在")
    return _mask(doc)


@router.get("/configs/{kind}/{name}/versions")
def config_versions(kind: str, name: str, _: CurrentUser, runtime: RuntimeDep) -> list[dict]:
    """这项配置的各个版本（新的在前）：版本号、作者、时间、说明；主题附带启用的规则数。"""
    _check_kind(kind)
    return [v for v in runtime.configs.history(kind, name) if not v["deleted"]]


def _validated(kind: str, name: str, body: dict, runtime) -> BaseModel:
    """校验表单提交的配置；密钥字段留空时沿用已保存的值。"""
    data = {k: v for k, v in body.items() if k != "name" and not k.startswith("has_")}
    if kind == "model":
        if "keys" not in data and ("api_key" in data or "concurrency" in data):     # 旧格式：单个 key
            data["keys"] = [{"name": "key-1", "api_key": data.pop("api_key", ""),
                             "busy": data.pop("concurrency", 2)}]
        if isinstance(data.get("keys"), list):
            # api_key 留空：沿用已保存的同名 key（改了名称时前端带 saved_as 指向原名）
            saved = _saved_keys(runtime.configs.get(kind, name) if name else None)
            data["keys"] = [_with_saved_key(key, saved) for key in data["keys"] if isinstance(key, dict)]
    if kind == "topic":
        title = str(data.get("title") or "").strip()
        if not title or len(title) > TOPIC_TITLE_MAX or "\n" in title:
            raise HTTPException(422, f"显示名称会写进提示词，请填 1～{TOPIC_TITLE_MAX} 个字的问题领域名称，不能换行")
        data["title"] = title
        data["group"] = " ".join(str(data.get("group") or "").split())[:TOPIC_TITLE_MAX]
    try:
        return validate_doc(kind, name or "probe", data)
    except ValidationError as exc:
        errors = "；".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors())
        raise HTTPException(422, f"配置不合法：{errors}") from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.post("/configs/model-test")
def test_model(body: ModelTest, _: AdminUser, runtime: RuntimeDep) -> dict:
    """用表单当前的内容（不必先保存）发一次最简单的请求，检查模型是否可用。"""
    return runtime.probe_model(_validated("model", body.name, body.body, runtime))


@router.put("/configs/{kind}/{name}")
def save_config(kind: str, name: str, body: ConfigWrite, admin: AdminUser, runtime: RuntimeDep) -> dict:
    _check_kind(kind)
    model = _validated(kind, name, body.body, runtime)
    return {"revision": runtime.configs.save(kind, name, model.model_dump(exclude={"name"}), admin["username"],
                                             body.note.strip())}


def _upload_urls(body: dict) -> set[str]:
    """代码仓配置中导入代码的地址（主仓和依赖仓）。"""
    urls = {body.get("url", ""), *(d.get("url", "") for d in body.get("dependencies") or [])}
    return {url for url in urls if git.is_upload(url)}


@router.post("/configs/{kind}/{name}/copy")
def copy_config(kind: str, name: str, body: ConfigCopy, admin: AdminUser, runtime: RuntimeDep) -> dict:
    """复制代码仓或检查主题为新名称；导入的代码复制一份新的（含全部版本），两边之后互不影响。"""
    if kind not in ("repo", "topic"):
        raise HTTPException(422, "只有代码仓和检查主题可以复制")
    doc = runtime.configs.get(kind, name)
    if doc is None:
        raise HTTPException(404, "配置不存在")
    target = body.name.strip()
    if runtime.configs.get(kind, target) is not None:
        raise HTTPException(409, f"{target} 已存在，请换一个名称")
    data, created = copy.deepcopy(doc["body"]), []
    data_dir = runtime.settings.data_dir
    try:
        if kind == "repo":
            renamed = {url: f"{git.UPLOAD_PREFIX}{new_id()}" for url in _upload_urls(data)}
            for old, new in renamed.items():
                created.append(git.mirror_path(new, data_dir))
                git.clone_bare(git.mirror_path(old, data_dir), created[-1])
            for item in [data, *data.get("dependencies", [])]:
                item["url"] = renamed.get(item["url"], item["url"])
        model = _validated(kind, target, data, runtime)
        revision = runtime.configs.save(kind, target, model.model_dump(exclude={"name"}), admin["username"],
                                        f"复制自 {name}")
    except Exception as exc:
        for path in created:
            upload.remove(path)
        if isinstance(exc, git.GitError):
            raise HTTPException(422, f"复制导入的代码失败：{exc}") from exc
        raise
    return {"name": target, "revision": revision}


@router.delete("/configs/{kind}/{name}")
def delete_config(kind: str, name: str, admin: AdminUser, runtime: RuntimeDep) -> dict:
    """删除配置；代码仓导入的代码如果没有别的代码仓在用，一并删除。"""
    _check_kind(kind)
    doc = runtime.configs.get(kind, name)
    try:
        revision = runtime.configs.delete(kind, name, admin["username"])
    except KeyError as exc:
        raise HTTPException(404, "配置不存在") from exc
    if kind == "repo" and doc is not None:
        in_use = set().union(*(_upload_urls(d["body"]) for d in runtime.configs.list("repo")))
        for url in _upload_urls(doc["body"]) - in_use:
            upload.remove(git.mirror_path(url, runtime.settings.data_dir))
    return {"revision": revision}


def _topic(runtime, name: str):
    topic = runtime.configs.snapshot().topics.get(name)
    if topic is None:
        raise HTTPException(404, "检查主题不存在")
    return topic


@router.get("/configs/topic/{name}/rules")
def export_rules(name: str, _: CurrentUser, runtime: RuntimeDep) -> dict:
    """导出主题的 L1 / L2 / 分级规则（JSON），可编辑后再导入。"""
    return rule_io.export_rules(_topic(runtime, name))


@router.post("/configs/topic-rules/import")
def import_rules(body: RuleImport, _: AdminUser, runtime: RuntimeDep) -> dict:
    """解析导入的规则，返回预览（合法规则、错误、与表单中现有规则的差异），不保存。
    格式不对时可用 L2 配置的模型改写成正确格式；前端确认后合并进表单，再由用户保存为新版本。"""
    routes = runtime.configs.snapshot().routes("l2")

    def repair(prompt: str) -> str:
        def call(route, gateway):
            with tempfile.TemporaryDirectory(prefix="rules-") as tmp:
                return invoke(route, gateway, prompt, system="你是配置格式转换助手，只输出 JSON。", workdir=Path(tmp),
                              log_prefix=Path(tmp) / "repair", cancelled=lambda: False, timeout=300).text
        try:
            return runtime.pool.call(routes, call)[1]
        except (ModelUnavailable, ModelCancelled) as exc:
            raise HTTPException(502, f"模型改写失败：{exc}") from exc

    return rule_io.import_rules(body.text, body.current, repair if body.repair and routes else None) | {
        "can_repair": bool(routes)}
