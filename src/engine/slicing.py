"""代码切片：按任务选择的策略切片（保留原文件行号），按主题的预筛关键字跳过无关文件。切片只供 L2 使用。

策略（model.task.Slicing）：
  file     一个文件一片（默认）：多线程问题大多跨方法，模型需要看到整个文件
  split    大文件拆分：超过行数上限的文件按方法组拆成多片，其余整文件
  methods  按方法组：同 split，但上限小（默认 400 行），每片更聚焦，调用次数更多
  merge    小文件合并：同一目录的小文件合并成一片（不超过上限），调用次数更少
拆分时每片都带上类的骨架（类声明、字段、注解），方法体只放本片的；不连续的行之间用 ⋮ 标出。
"""
from __future__ import annotations

from collections.abc import Iterator
from pathlib import PurePosixPath

from ..model.config import ResolvedRules
from ..util.lang import Language, for_file
from .context import Context, Slice, Stage, StageSkipped


MAX_FILE_BYTES = 1_000_000     # 超过的文件不送 L2（多为生成代码）
STRATEGY_TITLES = {"file": "整文件", "split": "大文件拆分", "methods": "按方法组", "merge": "小文件合并"}


def numbered(text: str) -> str:
    """带行号的代码，模型按左侧行号报告问题位置。"""
    return "\n".join(f"{n:>5} | {line}" for n, line in enumerate(text.splitlines(), 1))


def numbered_lines(lines: list[str], numbers: list[int]) -> str:
    """只取部分行（原文件行号），不连续处插入 ⋮。"""
    out, prev = [], None
    for n in numbers:
        if prev is not None and n != prev + 1:
            out.append("      ⋮")
        out.append(f"{n:>5} | {lines[n - 1]}")
        prev = n
    return "\n".join(out)


def method_groups(text: str, language: Language, limit: int) -> list[list[int]]:
    """把文件按方法组切成若干片，每片是要展示的行号（骨架 + 若干完整的方法）。拆不开或只有一组时返回 []。"""
    units = language.units(text)
    if not units:
        return []
    lines = text.splitlines()
    inside = {n for a, b in units for n in range(a, b + 1)}
    skeleton = [n for n in range(1, len(lines) + 1) if n not in inside and lines[n - 1].strip()
                and not lines[n - 1].lstrip().startswith(("import ", "package "))]
    budget = max(limit - len(skeleton), limit // 2)          # 骨架很大时，方法至少占一半
    groups: list[list[tuple[int, int]]] = []
    size = 0
    for a, b in units:
        if groups and size + (b - a + 1) <= budget:
            groups[-1].append((a, b))
            size += b - a + 1
        else:
            groups.append([(a, b)])
            size = b - a + 1
    if len(groups) < 2:
        return []
    return [sorted(set(skeleton) | {n for a, b in group for n in range(a, b + 1)}) for group in groups]


class SliceStage(Stage):
    name = "slicing"
    title = "代码切片"

    def run(self, ctx: Context) -> str:
        if ctx.task.layers == "l1":
            raise StageSkipped("任务选择了只跑 L1")
        slicing = ctx.task.slicing
        skipped = 0
        files: list[tuple[str, Language, str, ResolvedRules]] = []
        # 极简模式不需要 L2 规则，所选主题都参与；按规则模式只用有启用 L2 规则的主题
        topics = ctx.rules() if ctx.task.l2_style == "free" else [r for r in ctx.rules() if r.l2]
        for path in ctx.files:
            language = for_file(path)
            if language is None:
                continue
            resolved = [r for r in topics if language.language in r.topic.languages]
            if not resolved or (ctx.workdir / path).stat().st_size > MAX_FILE_BYTES:
                continue
            text = ctx.read(path)
            if not text.strip():
                continue
            for rules in resolved:
                keywords = rules.topic.prefilter.get(language.language, [])
                if keywords and not any(k in text for k in keywords):
                    skipped += 1
                    continue
                files.append((path, language, text, rules))
        if not files and not skipped:
            raise StageSkipped("没有适用 L2 规则的源文件")
        build = self._merged if slicing.strategy == "merge" else self._split
        ctx.slices.extend(build(files, slicing.strategy, slicing.limit))
        scanned = len({path for path, *_ in files})
        limit = f"，每片不超过 {slicing.limit} 行" if slicing.strategy != "file" else ""
        return (f"{len(ctx.slices)} 片（{STRATEGY_TITLES[slicing.strategy]}{limit}），涉及 {scanned} 个文件，"
                f"预筛跳过 {skipped} 个文件（不含任何主题关键字）")

    @staticmethod
    def _split(files, strategy: str, limit: int) -> Iterator[Slice]:
        for path, language, text, rules in files:
            l2_rules = [r for r in rules.l2 if language.language in r.languages]
            lines = text.splitlines()
            groups = method_groups(text, language, limit) if strategy != "file" and len(lines) > limit else []
            if not groups:
                yield Slice(path, language.language, rules.topic.name, numbered(text), l2_rules)
                continue
            for index, numbers in enumerate(groups, 1):
                yield Slice(path, language.language, rules.topic.name, numbered_lines(lines, numbers), l2_rules,
                            part=f"{index}/{len(groups)}")

    @staticmethod
    def _merged(files, strategy: str, limit: int) -> Iterator[Slice]:
        """同一主题、同一目录的文件按顺序装箱，每箱不超过 limit 行；超过 limit 的文件单独一片。"""
        boxes: dict[tuple[str, str], list] = {}
        for item in files:
            path, _, text, rules = item
            boxes.setdefault((rules.topic.name, str(PurePosixPath(path).parent)), []).append(item)
        for items in boxes.values():
            box, size = [], 0
            for item in items + [None]:
                lines = len(item[2].splitlines()) if item else 0
                if box and (item is None or size + lines > limit):
                    yield SliceStage._box(box)
                    box, size = [], 0
                if item:
                    box.append(item)
                    size += lines

    @staticmethod
    def _box(box: list) -> Slice:
        path, language, text, rules = box[0]
        l2_rules = [r for r in rules.l2 if language.language in r.languages]
        if len(box) == 1:
            return Slice(path, language.language, rules.topic.name, numbered(text), l2_rules)
        code = "\n\n".join(f"// ===== 文件：{p} =====\n{numbered(t)}" for p, _, t, _ in box)
        return Slice(path, language.language, rules.topic.name, code, l2_rules, files=[p for p, *_ in box])
