"""git：镜像 clone 与隔离 worktree。同一代码仓的镜像只保留一份，每个任务检出独立的 worktree。"""
from __future__ import annotations

import hashlib
import shutil
import subprocess
import threading
from pathlib import Path

TIMEOUT_SECONDS = 1800        # 单条 git 命令的上限（大仓首次 clone 较慢）

_locks: dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()


class GitError(RuntimeError):
    pass


def _git(*args: str, cwd: Path | None = None) -> str:
    proc = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, timeout=TIMEOUT_SECONDS)
    if proc.returncode != 0:
        raise GitError(f"git {args[0]} 失败：{proc.stderr.strip()[-2000:]}")
    return proc.stdout


def _lock(path: Path) -> threading.Lock:
    """同一镜像的更新和 worktree 增删要串行，否则 git 会因锁文件冲突失败。"""
    with _locks_guard:
        return _locks.setdefault(str(path), threading.Lock())


def mirror_path(url: str, cache_dir: Path) -> Path:
    return cache_dir / f"{hashlib.sha1(url.encode()).hexdigest()[:16]}.git"


def ensure_mirror(url: str, cache_dir: Path) -> Path:
    """确保 url 的裸镜像存在并更新到最新，返回镜像路径。"""
    mirror = mirror_path(url, cache_dir)
    with _lock(mirror):
        if mirror.exists():
            _git("-C", str(mirror), "remote", "update", "--prune")
        else:
            cache_dir.mkdir(parents=True, exist_ok=True)
            _git("clone", "--mirror", url, str(mirror))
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


def ls_remote(url: str, branch: str) -> str:
    """不 clone，直接查远端某分支的最新 commit。"""
    output = _git("ls-remote", url, f"refs/heads/{branch}").split()
    if not output:
        raise GitError(f"分支不存在：{branch}")
    return output[0]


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


def build_codegraph(worktree: Path) -> str | None:
    """在 worktree 中建 codegraph 索引（调用方先确认已安装），供 L3 Agent 检索调用关系。
    成功返回 None，失败返回原因（不影响任务）。"""
    try:
        proc = subprocess.run(["codegraph", "init"], cwd=worktree, capture_output=True, text=True,
                              timeout=TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        return f"codegraph init 超时（{TIMEOUT_SECONDS}s）"
    except OSError as exc:
        return f"codegraph 无法启动：{exc}"
    if proc.returncode != 0:
        return f"codegraph init 失败：{(proc.stderr or proc.stdout).strip()[-300:]}"
    return None
