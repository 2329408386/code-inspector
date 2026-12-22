"""L3 有效性判别：由 Agent 对每个问题取证、尝试反驳，给出有效 / 存疑 / 无效。

待实现：迁移 code-review-service 的 llm/codex.py、llm/opencode.py、llm/registry.py，
渲染主题的 l3_judge 提示词，在只读 worktree 中运行 Agent，写回 Issue.verdict / verdict_reason / evidence。
未接入前，问题不带 L3 结论，直接进入人工判断。
"""
from __future__ import annotations

from .context import Context, Stage, StageSkipped


class L3Stage(Stage):
    name = "l3"
    title = "L3 有效性判别"

    def run(self, ctx: Context) -> str:
        if not ctx.issues:
            raise StageSkipped("没有待判别的问题")
        raise StageSkipped(f"Agent 判别尚未接入，{len(ctx.issues)} 个问题直接进入人工判断")
