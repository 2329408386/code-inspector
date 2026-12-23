"""代码切片：一个文件一片（带行号），按主题的预筛关键字跳过无关文件。切片只供 L2 使用。

不按类 / 方法拆分：多线程问题大多跨方法（一处检查、另一处修改），模型需要看到整个文件。
"""
from __future__ import annotations

from ..util.lang import for_file
from .context import Context, Slice, Stage, StageSkipped


MAX_FILE_BYTES = 1_000_000     # 超过的文件不送 L2（多为生成代码）


def numbered(text: str) -> str:
    """带行号的代码，模型按左侧行号报告问题位置。"""
    return "\n".join(f"{n:>5} | {line}" for n, line in enumerate(text.splitlines(), 1))


class SliceStage(Stage):
    name = "slicing"
    title = "代码切片"

    def run(self, ctx: Context) -> str:
        skipped = 0
        topics = [r for r in ctx.rules() if r.l2]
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
                language_rules = [r for r in rules.l2 if language.language in r.languages]
                ctx.slices.append(Slice(path, language.language, rules.topic.name, numbered(text), language_rules))
        if not ctx.slices and not skipped:
            raise StageSkipped("没有适用 L2 规则的源文件")
        return f"{len(ctx.slices)} 个文件（一个文件一片），预筛跳过 {skipped} 个文件（不含任何主题关键字）"
