"""准备代码：镜像 clone、检出 worktree、生成扫描范围内的文件清单。

全量：范围 = 包含目录 − 排除目录。
增量：范围 = 改动文件（与目标分支的合并基点比较）∩ 包含目录 − 排除目录，再加上引用了改动类型的调用方文件。
"""
from __future__ import annotations

import re
from fnmatch import fnmatch

from ..util import git
from ..util.lang import for_file
from .context import Context, Stage


MAX_CALLERS = 50
MAX_CALLER_SCAN_BYTES = 1_000_000


def path_under(path: str, prefix: str) -> bool:
    prefix = prefix.strip("/")
    return not prefix or path == prefix or path.startswith(prefix + "/")


def in_scope(path: str, include: list[str], exclude: list[str]) -> bool:
    """包含目录为空表示整仓；排除规则支持目录前缀和通配符（如 **/test/**）。"""
    def hit(pattern: str) -> bool:
        return path_under(path, pattern) or fnmatch(path, pattern)

    return (not include or any(hit(p) for p in include)) and not any(hit(p) for p in exclude)


def find_callers(ctx: Context, changed: list[str], candidates: list[str]) -> list[str]:
    """在候选文件中查找引用了改动文件所声明类型的文件（按单词匹配类型名）。"""
    names: set[str] = set()
    for path in changed:
        language = for_file(path)
        if language and (ctx.workdir / path).exists():
            names |= language.declared_types(ctx.read(path))
    if not names:
        return []
    pattern = re.compile(r"\b(" + "|".join(sorted(map(re.escape, names))) + r")\b")
    callers = []
    for path in candidates:
        if path in changed or for_file(path) is None:
            continue
        file = ctx.workdir / path
        if file.stat().st_size <= MAX_CALLER_SCAN_BYTES and pattern.search(ctx.read(path)):
            callers.append(path)
            if len(callers) >= MAX_CALLERS:
                break
    return callers


class PrepareStage(Stage):
    name = "prepare"
    title = "准备代码"

    def run(self, ctx: Context) -> str:
        task, repo = ctx.task, ctx.repo
        mirror = git.ensure_mirror(repo.url, ctx.settings.data_dir / "repos")
        sha = task.commit_sha or git.resolve(mirror, task.branch or repo.default_branch)
        worktree = ctx.settings.data_dir / "worktrees" / task.id
        git.add_worktree(mirror, worktree, sha)
        ctx.cleanups.append(lambda: git.remove_worktree(mirror, worktree))
        ctx.workdir = worktree
        task.commit_sha = sha
        scope = [p for p in git.list_files(worktree) if in_scope(p, task.include, task.exclude)]

        if task.kind == "full":
            ctx.files = scope
            return f"commit {sha[:10]}，范围内 {len(ctx.files)} 个文件"

        base = git.merge_base(mirror, task.base_sha or git.resolve(mirror, task.base_branch), sha)
        task.base_sha = base
        in_range = set(scope)
        ctx.changed = [p for p in git.changed_files(mirror, base, sha) if p in in_range]
        callers = find_callers(ctx, ctx.changed, scope)
        ctx.files = ctx.changed + callers
        return (f"commit {sha[:10]}，基点 {base[:10]}，改动 {len(ctx.changed)} 个文件，"
                f"调用方 {len(callers)} 个文件")
