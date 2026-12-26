"""git：镜像 clone 与隔离 worktree。同一代码仓的镜像只保留一份，每个任务检出独立的 worktree。

导入的代码（压缩包或目录）存成本地裸仓库，地址写作 upload:<编号>，每次导入提交一个版本；
之后和 git 地址的代码仓走同样的流程，只是不需要从远端拉取。
"""
from __future__ import annotations

import hashlib
import re
import shutil
import subprocess
import threading
from collections.abc import Callable
from pathlib import Path

from . import proc

TIMEOUT_SECONDS = 1800        # 单条 git 命令的上限（大仓首次 clone 较慢）
UPLOAD_PREFIX = "upload:"
UPLOAD_PATTERN = re.compile(r"^upload:([0-9a-f]{16})$")
UPLOAD_BRANCH = "master"      # 导入的代码只有这一个分支，每次导入是它的一个新提交

_locks: dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()


class GitError(RuntimeError):
    pass


def _git(*args: str, cwd: Path | None = None, env: dict[str, str] | None = None,
         cancelled: Callable[[], bool] = proc.never) -> str:
    result = proc.run(["git", *args], cwd=cwd, env=env, timeout=TIMEOUT_SECONDS, cancelled=cancelled)
    if result.returncode != 0:
        raise GitError(f"git {args[0]} 失败：{result.stderr.strip()[-2000:]}")
    return result.stdout


def _lock(path: Path) -> threading.Lock:
    """同一镜像的更新和 worktree 增删要串行，否则 git 会因锁文件冲突失败。"""
    with _locks_guard:
        return _locks.setdefault(str(path), threading.Lock())


def is_upload(url: str) -> bool:
    return url.startswith(UPLOAD_PREFIX)


def mirror_path(url: str, data_dir: Path) -> Path:
    """代码所在的裸仓库：导入的代码在 data/uploads/<编号>.git，git 地址的镜像在 data/repos/ 下。"""
    if is_upload(url):
        match = UPLOAD_PATTERN.match(url)
        if not match:
            raise GitError(f"导入代码的地址不合法：{url}")
        return data_dir / "uploads" / f"{match[1]}.git"
    return data_dir / "repos" / f"{hashlib.sha1(url.encode()).hexdigest()[:16]}.git"


def ensure_mirror(url: str, data_dir: Path, cancelled: Callable[[], bool] = proc.never) -> Path:
    """确保 url 的裸镜像存在并更新到最新，返回镜像路径；导入的代码不用拉取，只检查存在。
    任务取消时立即中止拉取；首次 clone 中途失败或取消时删掉不完整的镜像。"""
    mirror = mirror_path(url, data_dir)
    if is_upload(url):
        if not mirror.exists():
            raise GitError("导入的代码不存在，请重新导入")
        return mirror
    with _lock(mirror):
        if mirror.exists():
            _git("-C", str(mirror), "remote", "update", "--prune", cancelled=cancelled)
            return mirror
        mirror.parent.mkdir(parents=True, exist_ok=True)
        try:
            _git("clone", "--mirror", url, str(mirror), cancelled=cancelled)
        except BaseException:
            shutil.rmtree(mirror, ignore_errors=True)
            raise
    return mirror


def resolve(mirror: Path, ref: str) -> str:
    """分支名、标签或 commit 前缀 → 完整的 commit sha；不存在时抛 GitError。"""
    return _git("-C", str(mirror), "rev-parse", "--verify", f"{ref}^{{commit}}").strip()


def tree_sizes(mirror: Path, sha: str) -> dict[str, int]:
    """某个 commit 中各文件的字节数（不检出代码，供预估耗时）。"""
    sizes = {}
    for line in _git("-C", str(mirror), "ls-tree", "-r", "-l", sha).splitlines():
        meta, _, path = line.partition("\t")
        parts = meta.split()
        if len(parts) == 4 and parts[1] == "blob" and parts[3].isdigit():
            sizes[path] = int(parts[3])
    return sizes


def read_files(mirror: Path, sha: str, paths: list[str]) -> dict[str, str]:
    """一次读出某个 commit 中多个文件的内容（不检出代码，供预估耗时）。"""
    if not paths:
        return {}
    request = "".join(f"{sha}:{path}\n" for path in paths).encode()
    result = proc.run(["git", "-C", str(mirror), "cat-file", "--batch"], stdin=request, text=False,
                      timeout=TIMEOUT_SECONDS)
    if result.returncode != 0:
        raise GitError(f"git cat-file 失败：{result.stderr.decode(errors='replace').strip()[-2000:]}")
    out, pos, texts = result.stdout, 0, {}
    for path in paths:                 # 每个文件：“<id> blob <字节数>\n<内容>\n”；不存在的为“<名称> missing\n”
        end = out.index(b"\n", pos)
        header, pos = out[pos:end].split(), end + 1
        if len(header) == 3 and header[1] == b"blob":
            size = int(header[2])
            texts[path] = out[pos:pos + size].decode("utf-8", errors="replace")
            pos += size + 1
    return texts


def latest_commit(url: str, ref: str, data_dir: Path) -> str:
    """某分支的最新 commit：git 地址不 clone，直接查远端；导入的代码在本地解析（ref 也可以是某个版本的 commit）。"""
    if is_upload(url):
        return resolve(ensure_mirror(url, data_dir), ref)
    output = _git("ls-remote", url, f"refs/heads/{ref}").split()
    if not output:
        raise GitError(f"分支不存在：{ref}")
    return output[0]


def commit_dir(repo: Path, root: Path, message: str, author: str) -> str | None:
    """把 root 目录的全部内容提交为裸仓库 repo 的新版本（不存在时新建）；内容与上一版相同时返回 None。"""
    env = {"GIT_INDEX_FILE": str(root.parent / f"{root.name}.index"), "GIT_AUTHOR_NAME": author,
           "GIT_AUTHOR_EMAIL": f"{author}@code-inspector", "GIT_COMMITTER_NAME": author,
           "GIT_COMMITTER_EMAIL": f"{author}@code-inspector"}
    git = ("--git-dir", str(repo), "--work-tree", str(root))
    with _lock(repo):
        if not repo.exists():
            _git("init", "--bare", "--initial-branch", UPLOAD_BRANCH, str(repo))
        _git(*git, "add", "--all", "--force", ".", env=env)
        tree = _git(*git, "write-tree", env=env).strip()
        try:
            parent = resolve(repo, UPLOAD_BRANCH)
        except GitError:          # 第一次导入
            parent = ""
        if parent and _git("--git-dir", str(repo), "rev-parse", f"{parent}^{{tree}}").strip() == tree:
            return None
        sha = _git("--git-dir", str(repo), "commit-tree", tree, *(("-p", parent) if parent else ()), "-m", message,
                   env=env).strip()
        _git("--git-dir", str(repo), "update-ref", f"refs/heads/{UPLOAD_BRANCH}", sha)
    return sha


def log(repo: Path) -> list[dict]:
    """导入代码的各个版本（新的在前）：commit、时间、导入人、标题、说明。"""
    if not repo.exists():
        return []
    try:
        output = _git("--git-dir", str(repo), "log", "--format=%H%x1f%cI%x1f%an%x1f%s%x1f%b%x1e", UPLOAD_BRANCH)
    except GitError:              # 还没有任何版本
        return []
    keys = ("commit", "time", "author", "title", "note")
    return [dict(zip(keys, entry.strip("\n").split("\x1f"), strict=True))
            for entry in output.split("\x1e") if entry.strip()]


def clone_bare(source: Path, target: Path) -> None:
    """复制一份导入代码的裸仓库（含全部版本），之后两份各自独立。"""
    target.parent.mkdir(parents=True, exist_ok=True)
    with _lock(source):
        _git("clone", "--bare", "--no-hardlinks", str(source), str(target))


def add_worktree(mirror: Path, path: Path, sha: str) -> None:
    """把 sha 检出到 path（游离 HEAD）；path 已存在时先删掉旧的。"""
    with _lock(mirror):
        if path.exists():
            remove_worktree(mirror, path, locked=True)
        path.parent.mkdir(parents=True, exist_ok=True)
        _git("-C", str(mirror), "worktree", "add", "--detach", "--force", str(path), sha)


def remove_worktree(mirror: Path, path: Path, locked: bool = False) -> None:
    """删除 worktree 并从镜像中注销；调用方已持有该镜像的锁时传 locked=True（锁不可重入）。"""
    def remove() -> None:
        try:
            _git("-C", str(mirror), "worktree", "remove", "--force", str(path))
        except GitError:
            shutil.rmtree(path, ignore_errors=True)
            _git("-C", str(mirror), "worktree", "prune")

    if locked:
        remove()
    else:
        with _lock(mirror):
            remove()


def list_files(path: Path) -> list[str]:
    return [p for p in _git("-C", str(path), "ls-files", "-z").split("\0") if p]


def merge_base(path: Path, a: str, b: str) -> str:
    return _git("-C", str(path), "merge-base", a, b).strip()


def changed_files(path: Path, base: str, head: str) -> list[str]:
    """base 到 head 之间新增、修改、重命名的文件（不含删除）。"""
    output = _git("-C", str(path), "diff", "--name-only", "--diff-filter=AMR", "-z", base, head)
    return [p for p in output.split("\0") if p]


def build_codegraph(worktree: Path, cancelled: Callable[[], bool] = proc.never) -> str | None:
    """在 worktree 中建 codegraph 索引（调用方先确认已安装），供 L3 Agent 检索调用关系。
    成功返回 None，失败返回原因（不影响任务）；任务取消时抛 proc.Cancelled。"""
    try:
        result = proc.run(["codegraph", "init"], cwd=worktree, timeout=TIMEOUT_SECONDS, cancelled=cancelled)
    except subprocess.TimeoutExpired:
        return f"codegraph init 超时（{TIMEOUT_SECONDS}s）"
    except OSError as exc:
        return f"codegraph 无法启动：{exc}"
    if result.returncode != 0:
        return f"codegraph init 失败：{(result.stderr or result.stdout).strip()[-300:]}"
    return None
