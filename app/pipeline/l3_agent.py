"""L3 有效性判别：Agent 在只读 worktree 中针对每个问题取证、尝试反驳，给出有效 / 存疑 / 无效。

同一文件的问题在一次会话中判别（每次最多 BATCH_SIZE 个）。输出格式由平台固定；
格式不合法时在同一路由上追加提示重试一次，仍不合法则这批问题不带结论、直接交人工。
主题提示词模板 l3_judge 可用的变量：topic_title、file、candidates（问题列表）、codegraph（是否有索引）、
output_format（必须包含）。
"""
from __future__ import annotations

import logging
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor

from ..domain.finding import Issue
from ..llm import agent
from ..llm.output import extract_json
from ..llm.registry import ModelCancelled, ModelUnavailable
from ..vcs import codegraph
from .context import Cancelled, Context, Stage, StageSkipped
from .prompts import render

LOGGER = logging.getLogger(__name__)
BATCH_SIZE = 8
CONCURRENCY = 8
VERDICTS = ("valid", "uncertain", "invalid")

OUTPUT_FORMAT = (
    "最后只输出一个 JSON 对象（不要 Markdown 围栏），对每个问题给出结论：\n"
    '{"verdicts": [{"fingerprint": "问题方括号中的指纹", "verdict": "valid | uncertain | invalid", '
    '"reason": "一句话结论", "evidence": [{"file": "相对路径", "line": 行号, "note": "这一处说明了什么"}], '
    '"fix": "建议改法，没有可留空"}]}\n'
    "valid = 并发可达、对象共享且没有保护；invalid = 任一条件不成立（evidence 写明依据）；"
    "uncertain = 证据不足。"
)
RETRY_HINT = "\n\n上一次输出不是合法的 JSON 或缺少字段。请从头重试，严格只输出上面要求的 JSON 对象。"

RunAgent = Callable[..., agent.AgentResult]


def parse_verdicts(text: str, fingerprints: set[str]) -> dict[str, dict]:
    data = extract_json(text)
    items = data.get("verdicts")
    if not isinstance(items, list):
        raise ValueError("缺少 verdicts 列表")
    result = {}
    for item in items:
        if not isinstance(item, dict) or item.get("fingerprint") not in fingerprints:
            continue
        verdict = str(item.get("verdict", "")).strip().lower()
        if verdict not in VERDICTS:
            continue
        evidence = [
            {"file": str(e.get("file", "")), "line": int(e["line"]) if str(e.get("line", "")).isdigit() else 0,
             "note": str(e.get("note", ""))}
            for e in item.get("evidence") or [] if isinstance(e, dict)
        ]
        result[item["fingerprint"]] = {"verdict": verdict, "reason": str(item.get("reason", "")),
                                       "evidence": evidence, "fix": str(item.get("fix") or "")}
    if not result:
        raise ValueError("没有任何有效结论")
    return result


class L3Stage(Stage):
    name = "l3"
    title = "L3 有效性判别"

    def __init__(self, run_agent: RunAgent = agent.run):
        self.run_agent = run_agent

    def run(self, ctx: Context) -> str:
        todo = [i for i in ctx.issues if not i.existing]
        if not todo:
            raise StageSkipped("没有待判别的问题")
        routes = ctx.routes("l3")
        notes = []
        indexed = False
        if ctx.settings.codegraph_enabled:
            error = codegraph.build_index(ctx.workdir)
            indexed = error is None
            notes.append(f"codegraph 索引失败：{error}" if error else "已建 codegraph 索引")

        by_file: dict[str, list[Issue]] = {}
        for issue in todo:
            by_file.setdefault(issue.file, []).append(issue)
        batches = [items[i:i + BATCH_SIZE] for items in by_file.values() for i in range(0, len(items), BATCH_SIZE)]
        with ThreadPoolExecutor(CONCURRENCY) as pool:
            outcomes = list(pool.map(lambda pair: self._judge(ctx, routes, pair[0], pair[1], indexed),
                                     enumerate(batches)))
        if ctx.cancelled() or "cancelled" in outcomes:
            raise Cancelled
        judged = sum(i.verdict is not None for i in todo)
        if judged == 0 and batches:
            raise RuntimeError(f"L3 全部 {len(batches)} 次会话失败：{next(o for o in outcomes if o)}")
        counts = {v: sum(i.verdict == v for i in todo) for v in VERDICTS}
        notes.insert(0, f"{len(batches)} 次会话，判别 {judged}/{len(todo)} 个问题：有效 {counts['valid']}，"
                        f"存疑 {counts['uncertain']}，无效 {counts['invalid']}")
        return "；".join(notes)

    def _judge(self, ctx: Context, routes, index: int, issues: list[Issue], indexed: bool) -> str | None:
        """判别一批问题，结论写回 Issue。返回失败原因；取消时返回 "cancelled"。"""
        if ctx.cancelled():
            return "cancelled"
        topic = ctx.config.topics[issues[0].topic]
        if not topic.prompts.l3_judge.strip():
            return f"主题 {topic.name} 没有配置 L3 提示词"
        prompt = render(topic.prompts.l3_judge, topic_title=topic.title, file=issues[0].file,
                        candidates=issues, codegraph=indexed, output_format=OUTPUT_FORMAT)
        label = f"{issues[0].file}#{index}"
        fingerprints = {i.fingerprint for i in issues}

        def call(route, gateway):
            for attempt in (1, 2):
                log_prefix = ctx.work_root / "l3" / f"{index:04d}-{route.name}-{attempt}"
                try:
                    result = self.run_agent(route, gateway, ctx.workdir, prompt + (RETRY_HINT if attempt > 1 else ""),
                                            log_prefix, ctx.cancelled)
                except ModelUnavailable as exc:
                    ctx.record_call(layer="l3", label=label, route=route.name, engine=route.engine,
                                    model=route.model, ok=False, error=str(exc))
                    raise
                try:
                    verdicts = parse_verdicts(result.text, fingerprints)
                    error = ""
                except ValueError as exc:
                    verdicts, error = None, f"输出不合法：{exc}"
                ctx.record_call(layer="l3", label=label, route=route.name, engine=route.engine, model=route.model,
                                ok=verdicts is not None, error=error, input_tokens=result.input_tokens,
                                output_tokens=result.output_tokens, duration=result.duration)
                if verdicts is not None:
                    return verdicts
            return None

        try:
            route, verdicts = ctx.pool.call(routes, call)
        except ModelCancelled:
            return "cancelled"
        except ModelUnavailable as exc:
            LOGGER.warning("L3 会话失败 %s: %s", label, exc)
            return str(exc)
        if verdicts is None:
            return "Agent 输出两次都不合法"
        for issue in issues:
            if v := verdicts.get(issue.fingerprint):
                issue.verdict, issue.verdict_reason = v["verdict"], v["reason"]
                issue.evidence, issue.fix = v["evidence"], v["fix"]
                issue.verdict_model = route.model or route.name
        return None
