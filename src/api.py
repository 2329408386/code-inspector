"""HTTP 接口，统一前缀 /api。

权限：CurrentUser 表示需要登录（查看、人工判断），AdminUser 表示需要管理员（改配置、建 / 取消任务、管用户）。
"""
from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field, ValidationError

from . import evaluation, git
from .config import new_id, now_iso
from .models import KINDS, Task, validate_doc
from .runtime import Runtime
from .topics import dump_yaml, load_yaml

router = APIRouter(prefix="/api")


# ---------------------------------------------------------------- 公共依赖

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


# ---------------------------------------------------------------- 登录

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


# ---------------------------------------------------------------- 用户管理（仅管理员）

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


# ---------------------------------------------------------------- 配置中心：所有配置类型共用一套接口，每次写入生成新版本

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


# ---------------------------------------------------------------- 扫描任务

class TaskCreate(BaseModel):
    kind: Literal["full", "incremental"] = "full"
    preset: str = ""               # 扫描模板名；填写后用模板补全未填写的字段
    repo: str = ""
    branch: str = ""               # 增量扫描时为 MR 源分支
    commit_sha: str = ""
    base_branch: str = ""          # 增量扫描：MR 目标分支
    include: list[str] = Field(default_factory=list)
    exclude: list[str] = Field(default_factory=list)
    rulesets: list[str] = Field(default_factory=list)


def resolve_request(body: TaskCreate, runtime: Runtime) -> tuple[TaskCreate, int]:
    """用扫描模板和代码仓默认值补全请求，返回补全后的请求与当前配置版本号。"""
    snapshot = runtime.configs.snapshot()
    if body.preset:
        preset = snapshot.presets.get(body.preset)
        if preset is None:
            raise HTTPException(404, f"扫描模板不存在：{body.preset}")
        body = body.model_copy(update={
            "repo": body.repo or preset.repo, "branch": body.branch or preset.branch,
            "include": body.include or preset.include, "exclude": body.exclude or preset.exclude,
        })
    if not body.repo:
        raise HTTPException(422, "请选择代码仓")
    try:
        repo = snapshot.repo(body.repo)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    if body.kind == "incremental" and not body.base_branch:
        raise HTTPException(422, "增量扫描需要填写目标分支")
    unknown = [r for r in body.rulesets if r not in snapshot.rulesets]
    if unknown:
        raise HTTPException(404, f"规则集不存在：{', '.join(unknown)}")
    return body.model_copy(update={"branch": body.branch or repo.default_branch}), snapshot.revision


@router.get("/tasks")
def list_tasks(_: CurrentUser, runtime: RuntimeDep, batch: str | None = None) -> list[Task]:
    return runtime.tasks.list(batch=batch)


@router.post("/tasks")
def create_task(body: TaskCreate, admin: AdminUser, runtime: RuntimeDep) -> Task:
    body, revision = resolve_request(body, runtime)
    task = Task(
        id=new_id(), kind=body.kind, repo=body.repo, branch=body.branch, commit_sha=body.commit_sha,
        base_branch=body.base_branch, include=body.include, exclude=body.exclude, rulesets=body.rulesets,
        config_revision=revision, created_by=admin["username"], created_at=now_iso(),
    )
    return runtime.tasks.create(task)


@router.get("/tasks/{task_id}")
def get_task(task_id: str, _: CurrentUser, runtime: RuntimeDep) -> dict:
    task = runtime.tasks.get(task_id)
    if task is None:
        raise HTTPException(404, "任务不存在")
    repo = runtime.configs.snapshot(task.config_revision).repos.get(task.repo)
    return {"task": task, "events": runtime.tasks.events(task_id), "counts": runtime.findings.counts(task_id),
            "calls": runtime.findings.call_stats([task_id]), "browse_url": repo.browse_url if repo else ""}


@router.post("/tasks/{task_id}/cancel")
def cancel_task(task_id: str, _: AdminUser, runtime: RuntimeDep) -> dict:
    status = runtime.tasks.cancel(task_id)
    if status is None:
        raise HTTPException(404, "任务不存在")
    return {"status": status}


@router.get("/tasks/{task_id}/issues")
def task_issues(task_id: str, _: CurrentUser, runtime: RuntimeDep) -> list[dict]:
    return runtime.findings.issues(task_id)


# ---------------------------------------------------------------- 人工判断：结论按指纹记录，跨轮次、跨版本复用

class ReviewRequest(BaseModel):
    decision: Literal["confirmed", "rejected"]
    reason: str = ""
    comment: str = ""


@router.post("/issues/{fingerprint}/review")
def review_issue(fingerprint: str, body: ReviewRequest, user: CurrentUser, runtime: RuntimeDep) -> dict:
    if body.decision == "rejected" and not body.reason:
        raise HTTPException(422, "驳回时请选择原因")
    try:
        runtime.findings.add_review(fingerprint, body.decision, body.reason, body.comment, user["username"])
    except KeyError as exc:
        raise HTTPException(404, "问题不存在") from exc
    return {"ok": True}


# ---------------------------------------------------------------- 评测：同一任务重复 N 轮，看一致性、有效性、成本与 L4 建议

class EvalCreate(TaskCreate):
    rounds: int = Field(default=3, ge=2, le=10)


@router.get("/evals")
def list_evals(_: CurrentUser, runtime: RuntimeDep) -> list[dict]:
    return runtime.tasks.batches()


@router.post("/evals")
def create_eval(body: EvalCreate, admin: AdminUser, runtime: RuntimeDep) -> dict:
    if body.kind != "full":
        raise HTTPException(422, "评测只支持全量扫描")
    request, revision = resolve_request(body, runtime)
    commit = request.commit_sha
    if not commit:
        # 各轮必须扫同一个 commit，创建时就固定下来
        try:
            commit = git.ls_remote(runtime.configs.snapshot(revision).repo(request.repo).url, request.branch)
        except git.GitError as exc:
            raise HTTPException(422, f"无法解析分支 {request.branch}：{exc}") from exc
    batch = evaluation.create_batch(
        runtime.tasks, repo=request.repo, branch=request.branch, commit_sha=commit, include=request.include,
        exclude=request.exclude, rulesets=request.rulesets, config_revision=revision, rounds=body.rounds,
        created_by=admin["username"],
    )
    return {"batch": batch}


@router.get("/evals/{batch}")
def get_eval(batch: str, _: CurrentUser, runtime: RuntimeDep) -> dict:
    tasks = runtime.tasks.list(batch=batch, limit=100)
    if not tasks:
        raise HTTPException(404, "评测不存在")
    done = [t for t in tasks if t.status == "success"]
    rounds = [evaluation.Round(runtime.findings.issues(t.id), runtime.findings.fingerprints(t.id, "l1"),
                               runtime.findings.fingerprints(t.id, "l2")) for t in done]
    calls = runtime.findings.call_stats([t.id for t in tasks])
    return {"tasks": tasks, **evaluation.analyze(rounds, calls)}
