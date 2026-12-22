"""准备代码：镜像 clone、检出 worktree、生成扫描范围内的文件清单、按需整仓构建。"""
from __future__ import annotations

import subprocess
from fnmatch import fnmatch

from ..domain.config import path_under
from ..tools import REGISTRY
from ..vcs import git
from .context import Context, Stage

BUILD_TIMEOUT_SECONDS = 3600


def in_scope(path: str, include: list[str], exclude: list[str]) -> bool:
    """包含目录为空表示整仓；排除规则支持目录前缀和通配符（如 **/test/**）。"""
    def hit(pattern: str) -> bool:
        return path_under(path, pattern) or fnmatch(path, pattern)

    return (not include or any(hit(p) for p in include)) and not any(hit(p) for p in exclude)


class PrepareStage(Stage):
    name = "prepare"
    title = "准备代码"

    def run(self, ctx: Context) -> str:
        repo = ctx.config.repo(ctx.task.repo)
        mirror = git.ensure_mirror(repo.url, ctx.settings.data_dir / "repos")
        sha = ctx.task.commit_sha or git.resolve(mirror, ctx.task.branch or repo.default_branch)
        worktree = ctx.settings.data_dir / "worktrees" / ctx.task.id
        git.add_worktree(mirror, worktree, sha)
        ctx.cleanups.append(lambda: git.remove_worktree(mirror, worktree))
        ctx.workdir = worktree
        ctx.task.commit_sha = sha
        ctx.files = [p for p in git.list_files(worktree) if in_scope(p, ctx.task.include, ctx.task.exclude)]

        built = ""
        if repo.build_command and any(adapter.needs_build for adapter in REGISTRY.values()):
            proc = subprocess.run(repo.build_command, shell=True, cwd=worktree, capture_output=True, text=True,
                                  timeout=BUILD_TIMEOUT_SECONDS)
            if proc.returncode != 0:
                raise RuntimeError(f"构建失败：{(proc.stderr or proc.stdout)[-2000:]}")
            built = "，已构建"
        return f"commit {sha[:10]}，范围内 {len(ctx.files)} 个文件{built}"
