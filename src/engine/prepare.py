"""准备代码：镜像 clone（导入的代码直接用本地仓库）、检出 worktree、检出源码依赖仓、生成扫描范围内的文件清单。

目录布局：任务目录/<代码仓名>/ 是项目根目录（编译、扫描都在这里）；依赖仓按配置的放置目录相对项目根目录检出，
可以在根目录下（如 common-lib），也可以是同级目录（如 ../common-lib，即 任务目录/common-lib）。
依赖仓只用于编译和 L3 查阅，文件清单只来自主仓，不会被扫描。

全量：范围 = 包含目录 − 排除目录。
增量：范围 = 改动文件（与目标分支的合并基点比较）∩ 包含目录 − 排除目录，再加上引用了改动类型的调用方文件。
"""
from __future__ import annotations

import os
import re
import shutil
from fnmatch import fnmatch
from pathlib import Path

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


def measure(root: Path, files: list[str]) -> dict[str, int]:
    """扫描范围的规模（只算能识别语言的源文件）：文件数、字节数、行数，供预估耗时。"""
    size = {"files": 0, "bytes": 0, "lines": 0}
    for path in files:
        file = root / path
        if for_file(path) is None or not file.is_file():
            continue
        data = file.read_bytes()
        size["files"] += 1
        size["bytes"] += len(data)
        size["lines"] += data.count(b"\n") + (1 if data and not data.endswith(b"\n") else 0)
    return size


class PrepareStage(Stage):
    name = "prepare"
    title = "准备代码"

    def run(self, ctx: Context) -> str:
        task, repo = ctx.task, ctx.repo
        data_dir = ctx.settings.data_dir
        mirror = git.ensure_mirror(repo.url, data_dir, ctx.cancelled)
        sha = task.commit_sha or git.resolve(mirror, task.branch or repo.default_branch)
        task_dir = data_dir / "worktrees" / task.id
        worktree = task_dir / repo.name
        ctx.cleanups.append(lambda: shutil.rmtree(task_dir, ignore_errors=True))     # 最后执行：删掉整个任务目录
        git.add_worktree(mirror, worktree, sha)
        ctx.cleanups.append(lambda: git.remove_worktree(mirror, worktree))
        ctx.workdir = worktree
        task.commit_sha = sha
        scope = [p for p in git.list_files(worktree) if in_scope(p, task.include, task.exclude)]
        deps = self.checkout_dependencies(ctx, task_dir, worktree, data_dir)

        if task.kind == "full":
            ctx.files = scope
            task.scope = measure(worktree, ctx.files)
            return f"commit {sha[:10]}，范围内 {len(ctx.files)} 个文件{deps}"

        base = git.merge_base(mirror, task.base_sha or git.resolve(mirror, task.base_branch), sha)
        task.base_sha = base
        in_range = set(scope)
        ctx.changed = [p for p in git.changed_files(mirror, base, sha) if p in in_range]
        callers = find_callers(ctx, ctx.changed, scope)
        ctx.files = ctx.changed + callers
        task.scope = measure(worktree, ctx.files)
        return (f"commit {sha[:10]}，基点 {base[:10]}，改动 {len(ctx.changed)} 个文件，"
                f"调用方 {len(callers)} 个文件{deps}")

    @staticmethod
    def checkout_dependencies(ctx: Context, task_dir: Path, root: Path, data_dir: Path) -> str:
        """按任务记录的依赖仓（地址、分支、放置目录）逐个检出，填入实际 commit；返回附加到阶段结果的说明。"""
        notes = []
        for dep in ctx.task.dependencies:
            target = Path(os.path.normpath(root / dep["path"]))
            if task_dir not in target.parents or target == root:
                raise RuntimeError(f"依赖仓的放置目录超出了任务目录：{dep['path']}")
            if target.exists():
                raise RuntimeError(f"依赖仓的放置目录 {dep['path']} 已存在（主仓中有同名文件或目录），请换一个目录")
            try:
                dep_mirror = git.ensure_mirror(dep["url"], data_dir, ctx.cancelled)
                dep_sha = dep.get("commit") or git.resolve(dep_mirror, dep["branch"])
                git.add_worktree(dep_mirror, target, dep_sha)
            except git.GitError as exc:
                raise RuntimeError(f"检出依赖仓 {dep['url']}（分支 {dep['branch']}）失败：{exc}") from exc
            ctx.cleanups.append(lambda m=dep_mirror, t=target: git.remove_worktree(m, t))
            dep["commit"] = dep_sha
            notes.append(f"{dep['path']} @ {dep['branch']} {dep_sha[:10]}")
        return f"；依赖仓：{'，'.join(notes)}" if notes else ""
