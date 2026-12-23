"""L3 有效性判别：Agent 在只读 worktree 中针对每个问题取证、尝试反驳，目标是拦截非问题，只把真正有意义的交给用户。

结论：有效（交给用户）/ 存疑（单独列出）/ 无效（拦截，按指纹抽查约 10% 统计误拦截）。
判为有效必须给出具体的触发场景与后果（scenario），给不出的降为存疑；有效的问题同时给出触发难度：
高发（common，正常使用就会触发）/ 偶发（rare，需要特定时序、配置或负载）；几乎不会发生的（unlikely）降为存疑。
L3 读过代码后，为每个问题重写中文标题和问题说明（L1 工具的原文难读），原文保留在 original。
同一批中 L3 认定为同一根因的问题（如调用方与被调用方、读写同一标志的两个方法）合并为一个，
保留指纹最小的那个，其余记在 duplicates，结论取其中最严重的。
同一文件的问题在一次会话中判别（每次最多 L3_BATCH_SIZE 个）。输出格式由平台固定；
格式不合法时在同一模型上追加提示重试一次，仍不合法则这批问题不带结论、列为存疑。
装了 codegraph 时先在 worktree 中建索引，供 Agent 检索调用关系。
主题提示词模板 l3_judge 可用的变量：topic_title、file、candidates（问题列表）、codegraph（是否有索引）、
output_format（必须包含）。
"""
from __future__ import annotations

import logging
import shutil
from concurrent.futures import ThreadPoolExecutor

from ..model.task import Issue
from ..util import git
from ..util.llm import ModelCancelled, ModelUnavailable, extract_json, render
from .context import Cancelled, Context, Invoke, Stage, StageSkipped, ask, invoke

LOGGER = logging.getLogger(__name__)


L3_BATCH_SIZE = 8
CALL_TIMEOUT = 1800            # 单次会话最长秒数
VERDICTS = ("valid", "uncertain", "invalid")
TRIGGERS = ("common", "rare")               # 高发 / 偶发；unlikely（几乎不会发生）不是有效问题，转为存疑
RANK = {"valid": 0, "uncertain": 1, "invalid": 2, None: 3}   # 合并同一根因时取最严重的结论，同为有效取更易触发的

OUTPUT_FORMAT = (
    "最后只输出一个 JSON 对象（不要 Markdown 围栏），对每个问题给出结论：\n"
    '{"verdicts": [{"fingerprint": "问题方括号中的指纹", "verdict": "valid | uncertain | invalid", '
    '"title": "中文标题，一句话点明哪个字段 / 方法有什么问题，不超过 30 字", '
    '"description": "中文问题说明：涉及哪个共享状态、哪些方法怎样访问、为什么会冲突；写问题本身，不写结论", '
    '"reason": "一句话结论", "evidence": [{"file": "相对路径", "line": 行号, "note": "这一处说明了什么"}], '
    '"scenario": "valid 时必填：具体怎样触发（哪些线程 / 入口同时执行到哪里）、造成什么后果", '
    '"trigger": "valid 时必填：common | rare | unlikely", '
    '"same_as": "与本次另一个问题是同一根因（改一处就都修好）时，填那个问题的指纹；否则留空", '
    '"fix": "建议改法，没有可留空"}]}\n'
    "valid = 亲自确认了并发可达、没有保护、后果真实且值得修，evidence 含并发入口和冲突的读写位置；"
    "invalid = 不成立或影响轻微（reason 写明依据或属于哪类无效情形）；uncertain = 查过关键代码仍缺少信息无法确认。"
    "只有 valid 会交给用户，宁可判 invalid / uncertain 也不要让非问题流到用户面前。\n"
    "trigger（触发难度）：common = 高发，默认配置、正常业务流程中就会触发（如常规并发请求、正常的失败与恢复）；"
    "rare = 偶发，需要特定时序（如两个操作恰好在很窄的窗口内交错）、特定配置、高负载或关闭 / 重启等少见时机，但现实中会发生；"
    "unlikely = 几乎不会发生：只在 Java 内存模型规范上成立而主流 JVM 实际不会出现（如循环中有 sleep / 方法调用的非 volatile 标志）、"
    "或需要几乎不可能的时序——这类不要判 valid，判 uncertain 并选 unlikely；需要调用方违反约定才出现的判 invalid。"
    "只有轻微影响（软上限略超、统计值不准、日志不准等）的不要判 valid，判 invalid。"
)
RETRY_HINT = "\n\n上一次输出不是合法的 JSON 或缺少字段。请从头重试，严格只输出上面要求的 JSON 对象。"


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
        scenario = str(item.get("scenario") or "").strip()
        trigger = str(item.get("trigger") or "").strip().lower()
        reason = str(item.get("reason", ""))
        if verdict == "valid" and (not scenario or not evidence):
            verdict = "uncertain"          # 说不清怎么触发、拿不出代码位置的不交给用户
        if trigger == "unlikely" and verdict == "valid":
            verdict = "uncertain"
        if trigger == "unlikely" and verdict == "uncertain" and not reason.startswith("几乎不触发"):
            reason = f"几乎不触发：{reason}"                     # 几乎不会发生的放进存疑，不交给用户
        same_as = str(item.get("same_as") or "").strip()
        result[item["fingerprint"]] = {
            "verdict": verdict, "reason": reason, "evidence": evidence, "scenario": scenario,
            "fix": str(item.get("fix") or ""), "title": str(item.get("title") or "").strip(),
            "description": str(item.get("description") or "").strip(),
            # 有效的问题必须有触发难度，没给或不合法按偶发
            "trigger": (trigger if trigger in TRIGGERS else "rare") if verdict == "valid" else None,
            "same_as": same_as if same_as in fingerprints and same_as != item["fingerprint"] else "",
        }
    if not result:
        raise ValueError("没有任何有效结论")
    return result


class L3Stage(Stage):
    name = "l3"
    title = "L3 有效性判别"

    def __init__(self, call: Invoke = invoke):
        self.call = call

    def run(self, ctx: Context) -> str:
        todo = [i for i in ctx.issues if not i.existing]
        if not todo:
            raise StageSkipped("没有待判别的问题")
        notes = []
        indexed = False
        if shutil.which("codegraph"):
            error = git.build_codegraph(ctx.workdir)
            indexed = error is None
            notes.append(f"codegraph 索引失败：{error}" if error else "已建 codegraph 索引")

        by_file: dict[str, list[Issue]] = {}
        for issue in todo:
            by_file.setdefault(issue.file, []).append(issue)
        batches = [items[i:i + L3_BATCH_SIZE] for items in by_file.values()
                   for i in range(0, len(items), L3_BATCH_SIZE)]
        same_as: dict[str, str] = {}           # 各批次认定的同一根因：指纹 → 同根因的另一个指纹
        tick = ctx.counter("l3", len(batches))
        with ThreadPoolExecutor(max(1, min(len(batches), ctx.capacity("l3")))) as pool:
            outcomes = list(pool.map(lambda pair: tick(self._judge(ctx, pair[0], pair[1], indexed, same_as)),
                                     enumerate(batches)))
        if ctx.cancelled() or "cancelled" in outcomes:
            raise Cancelled
        judged = sum(i.verdict is not None for i in todo)
        if judged == 0 and batches:
            raise RuntimeError(f"L3 全部 {len(batches)} 次会话失败：{next(o for o in outcomes if o)}")
        merged = merge_same_cause(ctx.issues, same_as)
        todo = [i for i in ctx.issues if not i.existing]
        counts = {v: sum(i.verdict == v for i in todo) for v in VERDICTS}
        notes.insert(0, f"{len(batches)} 次会话，判别 {judged} 个问题"
                        + (f"，其中 {merged} 个与其它问题同一根因、已合并" if merged else "")
                        + f"：有效 {counts['valid']}（交给用户），存疑 {counts['uncertain']}，拦截 {counts['invalid']}")
        return "；".join(notes)

    def _judge(self, ctx: Context, index: int, issues: list[Issue], indexed: bool,
               same_as: dict[str, str]) -> str | None:
        """判别一批问题，结论写回 Issue，同一根因记入 same_as。返回失败原因；取消时返回 "cancelled"。"""
        if ctx.cancelled():
            return "cancelled"
        topic = ctx.config.topics[issues[0].topic]
        if not topic.prompts.l3_judge.strip():
            return f"主题 {topic.name} 没有配置 L3 提示词"
        prompt = render(topic.prompts.l3_judge, topic_title=topic.title, file=issues[0].file,
                        candidates=issues, codegraph=indexed, output_format=OUTPUT_FORMAT)
        label = f"{issues[0].file}#{index}"
        fingerprints = {i.fingerprint for i in issues}
        try:
            route, verdicts = ask(ctx, self.call, layer="l3", label=label, log_name=f"{index:04d}", prompt=prompt,
                                  parse=lambda text: parse_verdicts(text, fingerprints), retry_hint=RETRY_HINT,
                                  timeout=CALL_TIMEOUT)
        except ModelCancelled:
            return "cancelled"
        except ModelUnavailable as exc:
            LOGGER.warning("L3 会话失败 %s: %s", label, exc)
            return str(exc)
        if verdicts is None:
            return "Agent 输出两次都不合法"
        for issue in issues:
            if v := verdicts.get(issue.fingerprint):
                apply_verdict(issue, v, route.model or route.name)
        same_as.update({fp: v["same_as"] for fp, v in verdicts.items() if v["same_as"]})
        return None


def apply_verdict(issue: Issue, v: dict, model: str) -> None:
    issue.verdict, issue.verdict_reason, issue.trigger = v["verdict"], v["reason"], v["trigger"]
    issue.evidence, issue.scenario, issue.fix, issue.verdict_model = v["evidence"], v["scenario"], v["fix"], model
    if v["title"] or v["description"]:
        issue.original = {"title": issue.title, "reason": issue.reason}
        issue.title = v["title"] or issue.title
        issue.reason = v["description"] or issue.reason


def merge_same_cause(issues: list[Issue], same_as: dict[str, str]) -> int:
    """把 L3 认定为同一根因的问题合并：保留指纹最小的（各轮一致），结论取最严重的，其余记入 duplicates 并移出问题列表。
    issues 会被原地修改；返回被合并掉的问题数。"""
    if not same_as:
        return 0
    parent = {i.fingerprint: i.fingerprint for i in issues}

    def root(fp: str) -> str:
        while parent[fp] != fp:
            fp = parent[fp]
        return fp

    for a, b in same_as.items():
        ra, rb = root(a), root(b)
        if ra != rb:
            parent[max(ra, rb)] = min(ra, rb)
    groups: dict[str, list[Issue]] = {}
    for issue in issues:
        groups.setdefault(root(issue.fingerprint), []).append(issue)
    merged = 0
    for members in groups.values():
        if len(members) < 2:
            continue
        keep = min(members, key=lambda i: i.fingerprint)
        best = min(members, key=lambda i: (RANK[i.verdict], TRIGGERS.index(i.trigger) if i.trigger else 3))
        if best is not keep:
            for name in ("verdict", "verdict_reason", "trigger", "evidence", "scenario", "fix", "verdict_model"):
                setattr(keep, name, getattr(best, name))
        for other in members:
            if other is keep:
                continue
            keep.duplicates.append({"fingerprint": other.fingerprint, "file": other.file, "line": other.line,
                                    "method": other.method, "title": other.title})
            keep.rule_ids = sorted(set(keep.rule_ids) | set(other.rule_ids))
            keep.sources = sorted(set(keep.sources) | set(other.sources))
            issues.remove(other)
            merged += 1
    return merged
