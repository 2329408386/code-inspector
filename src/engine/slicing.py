"""代码切片：按语言切分文件，并按主题的预筛关键字跳过无关文件。切片只供 L2 使用。
"""
from __future__ import annotations

from ..util.lang import for_file
from .context import Context, Slice, Stage, StageSkipped


MAX_FILE_BYTES = 1_000_000


class SliceStage(Stage):
    name = "slicing"
    title = "代码切片"

    def run(self, ctx: Context) -> str:
        skipped = 0
        prefilter = ctx.repo.prefilter
        for path in ctx.files:
            slicer = for_file(path)
            if slicer is None:
                continue
            resolved = [r for r in ctx.rules_for(path) if r.l2 and slicer.language in r.topic.languages]
            if not resolved or (ctx.workdir / path).stat().st_size > MAX_FILE_BYTES:
                continue
            text = ctx.read(path)
            units = None
            for rules in resolved:
                keywords = rules.topic.prefilter.get(slicer.language, []) if prefilter else []
                if keywords and not any(k in text for k in keywords):
                    skipped += 1
                    continue
                language_rules = [r for r in rules.l2 if slicer.language in r.languages]
                units = units if units is not None else slicer.split(path, text)
                for unit in units:
                    ctx.slices.append(Slice(path, slicer.language, rules.topic.name, unit, language_rules))
        if not ctx.slices and not skipped:
            raise StageSkipped("没有适用 L2 规则的源文件")
        note = "" if prefilter else "（该代码仓已关闭预筛）"
        return f"{len(ctx.slices)} 个切片，预筛跳过 {skipped} 个文件{note}"
