"""导入代码：管理员上传压缩包或目录，存成本地 git 仓库的一个版本。代码仓和依赖仓的“地址”写 upload:<编号>。

上传接口与配置无关：第一次导入时生成编号并返回地址，前端填进表单后随配置一起保存；之后再导入就是同一地址的新版本。
"""
from __future__ import annotations

import json
import tempfile
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile

from ..util import git, upload
from ..util.settings import new_id
from .deps import AdminUser, CurrentUser, RuntimeDep

router = APIRouter()
MAX_FIELD_BYTES = 32 << 20        # 目录上传时的路径清单（JSON）可能较大


def _repo(runtime, url: str) -> Path:
    try:
        return git.mirror_path(url, runtime.settings.data_dir)
    except git.GitError as exc:
        raise HTTPException(422, str(exc)) from exc


def _store(files: list[UploadFile], paths: list[str] | None, url: str, note: str, author: str, runtime) -> dict:
    """还原上传的代码并提交为新版本；返回地址、commit（内容未变化时为上一版）和文件数。"""
    settings = runtime.settings
    limits = upload.Limits(settings.max_upload_files, settings.max_upload_mb << 20)
    repo = _repo(runtime, url)
    with tempfile.TemporaryDirectory(prefix="upload-", dir=settings.data_dir) as tmp:
        root = Path(tmp) / "code"
        root.mkdir()
        if paths is None:              # 一个压缩包
            upload.extract(files[0].file, files[0].filename or "", root, limits)
            source = files[0].filename
        else:                          # 选目录上传：每个文件带相对路径
            if len(paths) != len(files):
                raise upload.UploadError("文件与路径数量不一致")
            for name, file in zip(paths, files, strict=True):
                upload.write_file(root, name, file.file, limits)
            source = f"目录 {paths[0].split('/')[0]}" if paths else "目录"
        root = upload.project_root(root)
        count = upload.file_count(root)
        title = f"{source} · {count} 个文件"
        sha = git.commit_dir(repo, root, f"{title}\n\n{note}" if note else title, author)
    return {"url": url, "commit": sha or git.resolve(repo, git.UPLOAD_BRANCH), "changed": sha is not None,
            "files": count}


@router.post("/uploads")
async def create_upload(request: Request, admin: AdminUser, runtime: RuntimeDep) -> dict:
    """表单字段：files（一个压缩包，或目录下的全部文件）、paths（目录上传时各文件的相对路径，JSON 数组）、
    url（已有的导入地址，为空表示第一次导入）、note（版本说明）。"""
    settings = runtime.settings
    if int(request.headers.get("content-length") or 0) > (settings.max_upload_mb << 20) + MAX_FIELD_BYTES:
        raise HTTPException(413, f"上传内容超过 {settings.max_upload_mb} MB 的上限")
    form = await request.form(max_files=settings.max_upload_files, max_fields=10, max_part_size=MAX_FIELD_BYTES)
    try:
        files = [f for f in form.getlist("files") if isinstance(f, UploadFile)]
        paths = json.loads(form["paths"]) if form.get("paths") else None
        url = str(form.get("url") or "") or f"{git.UPLOAD_PREFIX}{new_id()}"
        if not git.is_upload(url):
            raise HTTPException(422, f"不是导入代码的地址：{url}")
        if not files:
            raise HTTPException(422, "请选择压缩包或目录")
        return await run_in_threadpool(_store, files, paths, url, str(form.get("note") or "").strip(),
                                       admin["username"], runtime)
    except (upload.UploadError, json.JSONDecodeError, git.GitError) as exc:
        raise HTTPException(422, f"导入失败：{exc}") from exc
    finally:
        await form.close()


@router.get("/uploads/{upload_id}/versions")
def upload_versions(upload_id: str, _: CurrentUser, runtime: RuntimeDep) -> list[dict]:
    """导入代码的各个版本（新的在前）。"""
    return git.log(_repo(runtime, f"{git.UPLOAD_PREFIX}{upload_id}"))
