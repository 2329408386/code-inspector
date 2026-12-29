"""L3 有效性判别：Agent 在只读 worktree 中针对每个问题取证、尝试反驳，目标是拦截非问题，只把真正有意义的交给用户。

结论：有效（交给用户，带等级 C1 致命 / C2 严重 / C3 一般 / C4 提示）或无效（拦截，按指纹抽查约 10% 统计误拦截）。
定级：L3 对有效问题分别判断触发难度（likelihood）和影响（impact），程序按矩阵算出等级（model/topic.py grade）；
只给了 level 的旧输出按它给的。之后再按主题的分级规则（level_rules）匹配，命中的覆盖等级。
有效却给不出触发场景或代码位置的、以及旧格式的“存疑”，都定为 C4（证据不足）。一般只有 C1、C2 需要人工确认。
L3 读过代码后，为每个问题重写中文标题和问题说明（L1 工具的原文难读），原文保留在 original。
同一批中 L3 认定为同一根因的问题（如调用方与被调用方、读写同一标志的两个方法）合并为一个，
保留指纹最小的那个，其余记在 duplicates，结论取其中最严重的。
同一文件的问题在一次会话中判别（每次最多 task.l3_batch 个）。查阅代码的方式和输出格式由平台固定；
会话超时（查了很多代码没收尾）时把这批拆成两半各重试一次；
格式不合法时在同一模型上追加提示重试一次，仍不合法则这批问题不带结论（归入 C4）。
装了 codegraph 时先在 worktree 中建索引，供 Agent 检索调用关系。
主题提示词模板 l3_judge 可用的变量：topic_title、file、candidates（问题列表）、levels（等级 → 定义）、
codegraph（是否有索引）、output_format（必须包含）。
"""
from __future__ import annotations

import logging
import shutil
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

from ..model.task import Issue
from ..model.topic import IMPACT, LEVELS, LIKELIHOOD, Topic, grade
from ..util import git
from ..util.llm import ModelCancelled, ModelTimeout, ModelUnavailable, extract_json, render
from .context import Cancelled, Context, Invoke, Stage, StageSkipped, ask, invoke

LOGGER = logging.getLogger(__name__)


DEFAULT_LEVEL = "C3"           # 有效但没给等级时
WEAK_LEVEL = "C4"              # 证据不足（说不清触发场景、拿不出代码位置，或旧格式的“存疑”）
CROSS_TOPIC_LINES = 3          # 不同主题的有效问题在同一文件、行号相差不超过这么多时视为同一问题，合并
RANK = {"valid": 0, "uncertain": 1, "invalid": 2, None: 3}   # 合并同一根因时取最严重的结论，同为有效取更高的等级

# 结论的 JSON 格式
VERDICT_FORMAT = (
    "最后只输出一个 JSON 对象（不要 Markdown 围栏），对每个问题给出结论：\n"
    '{"verdicts": [{"fingerprint": "问题方括号中的指纹", "verdict": "valid | invalid", '
    '"likelihood": "valid 时必填：常规 | 特定条件 | 极端 | 无法确认", "impact": "valid 时必填：致命 | 严重 | 轻微", '
    '"title": "中文标题，一句话点明哪个字段 / 方法有什么问题，不超过 30 字", '
    '"description": "中文问题说明：涉及哪个共享状态、哪些方法怎样访问、为什么会冲突", '
    '"reason": "一句话结论；invalid 时写明依据或属于哪类无效情形", '
    '"evidence": [{"file": "相对路径", "line": 行号, "note": "这一处说明了什么"}], '
    '"scenario": "valid 时必填：哪些入口、哪两个线程（进程）同时执行到哪里、需要什么条件、造成什么后果", '
    '"same_as": "与本批另一个问题同一根因（改一处就都修好）时填它的指纹，否则留空", '
    '"fix": "建议改法，可留空"}]}'
)
# 查阅代码的方式。有的模型会来回查同样的代码直到超时：只要求不重复，不限制查多少（调用链可能很长，限制数量会漏掉真问题）
REVIEW_GUIDE = """## 查阅代码的方式
- 调用链该追多深就追多深，一直追到真实入口；不要因为链路长就提前下结论。
  以“非并发场景”“不共享”判 invalid 前，要查过所有相关的调用方。
- 不要重复：已经看过的代码、已经搜过的关键字不再查，直接用前面的结果；同一批问题共用已查到的入口和调用关系。
- 每个问题查清后就定下结论，转到下一个，不再回头反复确认；接下来的查询如果不会带来新信息，就该下结论了。
- 尽量把几个相关的查询合并到一条命令里，一次读完整个方法，不要一小段一小段地读。

"""

# 定级：只要两项判断，等级由平台计算。降级信号针对模型常见的高估（看到“死锁”“丢失”等字眼就往高处定）
GRADING_GUIDE = """## 定级（valid 时必填 likelihood 和 impact，等级由平台按这两项计算，不用给等级）
触发难度 likelihood：
- 常规：日常请求、定时任务、消息消费的正常并发就会碰上，能写出真实入口（哪个接口、哪个定时任务、哪个消息）
- 特定条件：需要高负载、特定时序或特定的操作顺序
- 极端：只在启动、关闭、重新配置、故障恢复这类时间窗口里发生，或需要多个巧合同时出现
- 无法确认：查过关键代码仍缺少信息（入口在仓库之外、取决于部署方式或运行时配置），reason 写明缺什么
影响 impact：
- 致命：服务挂死、死锁、数据不可逆地损坏或丢失
- 严重：业务数据错误、请求失败，能人工恢复
- 轻微：只影响日志、监控、toString、统计；单次失败且下次自愈；少量资源泄漏
降级信号（命中时往低一档选）：
- 只在 close / shutdown / 启动 / 重复调用 start 时发生 → 极端
- 只影响诊断输出（toString、日志、监控）→ 轻微
- 后台辅助线程（监控、统计、清理）异常退出，不影响主业务 → 轻微
- 写不出真实入口 → 不能选“常规”
拿不准时两项都往低一档选。

"""

# 提示词模板中的 {{ output_format }}：查阅方式 + 定级 + 结论格式。由平台固定拼接，自定义过 l3_judge 模板的主题也生效
OUTPUT_FORMAT = REVIEW_GUIDE + GRADING_GUIDE + VERDICT_FORMAT


def _choice(value: object, options: dict[str, str]) -> str:
    """把模型给的选项（中文或英文，允许简写如“特定”）转成选项的键；不认识的为空。"""
    text = str(value or "").strip()
    return next((key for key, label in options.items() if text and (text == key or text in label)), "")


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
        if verdict not in ("valid", "uncertain", "invalid"):
            continue
        evidence = [
            {"file": str(e.get("file", "")), "line": int(e["line"]) if str(e.get("line", "")).isdigit() else 0,
             "note": str(e.get("note", ""))}
            for e in item.get("evidence") or [] if isinstance(e, dict)
        ]
        scenario = str(item.get("scenario") or "").strip()
        level = str(item.get("level") or "").strip().upper()
        likelihood, impact = _choice(item.get("likelihood"), LIKELIHOOD), _choice(item.get("impact"), IMPACT)
        reason = str(item.get("reason", ""))
        if verdict == "uncertain":               # 旧格式：当作证据不足的有效问题
            verdict, level = "valid", WEAK_LEVEL
        if verdict == "valid":
            if likelihood and impact:
                level = grade(likelihood, impact)
            level = level if level in LEVELS else DEFAULT_LEVEL
            if not scenario or not evidence:     # 说不清怎么触发、拿不出代码位置的，只作提示
                level = WEAK_LEVEL
        same_as = str(item.get("same_as") or "").strip()
        result[item["fingerprint"]] = {
            "verdict": verdict, "reason": reason, "evidence": evidence, "scenario": scenario,
            "fix": str(item.get("fix") or ""), "title": str(item.get("title") or "").strip(),
            "description": str(item.get("description") or "").strip(),
            "level": level if verdict == "valid" else None,
            "likelihood": likelihood if verdict == "valid" else "", "impact": impact if verdict == "valid" else "",
            "same_as": same_as if same_as in fingerprints and same_as != item["fingerprint"] else "",
        }
    if not result:
        raise ValueError("没有任何有效结论")
    return result


def apply_level_rules(issues: list[Issue], topics: dict[str, Topic]) -> int:
    """按主题的分级规则覆盖有效问题的等级（第一条命中的生效）；返回被覆盖的问题数。"""
    changed = 0
    for issue in issues:
        topic = topics.get(issue.topic)
        if issue.verdict != "valid" or topic is None:
            continue
        rule = next((r for r in topic.level_rules if r.matches(issue)), None)
        if rule is not None:
            changed += rule.level != issue.level
            issue.level, issue.level_rule = rule.level, rule.id
    return changed


class L3Stage(Stage):
    name = "l3"
    title = "L3 有效性判别"

    def __init__(self, call: Invoke = invoke):
        self.call = call

    def run(self, ctx: Context) -> str:
        todo = [i for i in ctx.issues if i.reported]
        if not todo:
            raise StageSkipped("没有待判别的问题")
        notes = []
        indexed = False
        if shutil.which("codegraph"):
            error = git.build_codegraph(ctx.workdir, ctx.cancelled)
            indexed = error is None
            notes.append(f"codegraph 索引失败：{error}" if error else "已建 codegraph 索引")

        by_file: dict[tuple[str, str], list[Issue]] = {}        # 同一文件、同一主题的放一批（用该主题的提示词）
        for issue in todo:
            by_file.setdefault((issue.file, issue.topic), []).append(issue)
        size = max(1, ctx.task.l3_batch)
        batches = [items[i:i + size] for items in by_file.values() for i in range(0, len(items), size)]
        same_as: dict[str, str] = {}           # 各批次认定的同一根因：指纹 → 同根因的另一个指纹
        tick = ctx.counter("l3", len(batches))
        with ThreadPoolExecutor(max(1, min(len(batches), ctx.capacity("l3")))) as pool:
            outcomes = list(pool.map(lambda pair: tick(
                self._judge_batch(ctx, f"{pair[0]:04d}", pair[1], indexed, same_as)),
                                     enumerate(batches)))
        if ctx.cancelled() or "cancelled" in outcomes:
            raise Cancelled
        judged = sum(i.verdict is not None for i in todo)
        if judged == 0 and batches:
            raise RuntimeError(f"L3 全部 {len(batches)} 次会话失败：{next(o for o in outcomes if o)}")
        if judged < len(todo):
            notes.append(f"{len(todo) - judged} 个问题没有得到结论（会话失败或输出不合法），归入 {WEAK_LEVEL}")
        merged = merge_same_cause(ctx.issues, same_as)
        todo = [i for i in ctx.issues if i.reported]
        overridden = apply_level_rules(todo, ctx.config.topics)
        across = merge_across_topics(ctx.issues)
        todo = [i for i in ctx.issues if i.reported]
        counts = Counter(i.level for i in todo if i.verdict == "valid")
        levels = "、".join(f"{lv} {counts[lv]}" for lv in LEVELS if counts[lv])
        intercepted = sum(i.verdict == "invalid" for i in todo)
        notes.insert(0, f"{len(batches)} 次会话，判别 {judged} 个问题"
                        + (f"，其中 {merged} 个与其它问题同一根因、已合并" if merged else "")
                        + f"：有效 {levels or 0}，拦截 {intercepted}"
                        + (f"；分级规则调整了 {overridden} 个问题的等级" if overridden else "")
                        + (f"；{across} 个与其它主题报在同一位置、已合并" if across else ""))
        return "；".join(notes)

    def _judge_batch(self, ctx: Context, name: str, issues: list[Issue], indexed: bool,
                     same_as: dict[str, str]) -> str | None:
        """判别一批问题；会话超时则拆成两半各重试一次（只拆一次）。返回同 _judge。"""
        try:
            return self._judge(ctx, name, issues, indexed, same_as)
        except ModelTimeout as exc:
            if len(issues) == 1:
                return str(exc)
        middle = (len(issues) + 1) // 2
        errors = []
        for suffix, half in (("a", issues[:middle]), ("b", issues[middle:])):
            try:
                error = self._judge(ctx, name + suffix, half, indexed, same_as)
            except ModelTimeout as exc:
                error = str(exc)
            if error == "cancelled":
                return error
            if error:
                errors.append(error)
        return errors[0] if errors else None

    def _judge(self, ctx: Context, name: str, issues: list[Issue], indexed: bool,
               same_as: dict[str, str]) -> str | None:
        """判别一批问题，结论写回 Issue，同一根因记入 same_as。返回失败原因；取消时返回 "cancelled"；
        会话超时抛 ModelTimeout。"""
        if ctx.cancelled():
            return "cancelled"
        topic = ctx.config.topics[issues[0].topic]
        if not topic.prompts.l3_judge.strip():
            return f"主题 {topic.name} 没有配置 L3 提示词"
        prompt = render(topic.prompts.l3_judge, topic_title=topic.title, file=issues[0].file,
                        candidates=issues, levels=topic.levels, codegraph=indexed,
                        output_format=OUTPUT_FORMAT)
        label = f"{issues[0].file}#{name}"
        fingerprints = {i.fingerprint for i in issues}
        try:
            model, verdicts = ask(ctx, self.call, layer="l3", label=label, log_name=name, prompt=prompt,
                                  parse=lambda text: parse_verdicts(text, fingerprints), retry_hint=RETRY_HINT,
                                  raise_timeout=True)
        except ModelCancelled:
            return "cancelled"
        except ModelTimeout as exc:
            LOGGER.warning("L3 会话超时 %s（%d 个问题）: %s", label, len(issues), exc)
            raise
        except ModelUnavailable as exc:
            LOGGER.warning("L3 会话失败 %s: %s", label, exc)
            return str(exc)
        if verdicts is None:
            return "Agent 输出两次都不合法"
        for issue in issues:
            if v := verdicts.get(issue.fingerprint):
                apply_verdict(issue, v, model)
        same_as.update({fp: v["same_as"] for fp, v in verdicts.items() if v["same_as"]})
        return None


def apply_verdict(issue: Issue, v: dict, model: str) -> None:
    issue.verdict, issue.verdict_reason, issue.level = v["verdict"], v["reason"], v["level"]
    issue.likelihood, issue.impact = v["likelihood"], v["impact"]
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
        best = min(members, key=lambda i: (RANK[i.verdict], LEVELS.index(i.level) if i.level else len(LEVELS)))
        if best is not keep:
            for name in ("verdict", "verdict_reason", "level", "likelihood", "impact", "evidence", "scenario", "fix",
                         "verdict_model"):
                setattr(keep, name, getattr(best, name))
        for other in members:
            if other is keep:
                continue
            _absorb(keep, other)
            issues.remove(other)
            merged += 1
    return merged


def _absorb(keep: Issue, other: Issue) -> None:
    """other 并入 keep：记入 duplicates（连同 other 已合并的），规则和来源取并集。"""
    keep.duplicates += [{"fingerprint": other.fingerprint, "topic": other.topic, "file": other.file,
                         "line": other.line, "method": other.method, "title": other.title, "level": other.level},
                        *other.duplicates]
    keep.rule_ids = sorted(set(keep.rule_ids) | set(other.rule_ids))
    keep.sources = sorted(set(keep.sources) | set(other.sources))


def merge_across_topics(issues: list[Issue]) -> int:
    """多个主题各自经 L3 判为有效、报在同一位置（同一文件，行号相差不超过 CROSS_TOPIC_LINES）的问题合并成一个：
    保留等级最高的（同级取主题名靠前的），其余记入 duplicates 并移出问题列表。issues 原地修改；返回合并掉的问题数。"""
    def rank(i: Issue) -> tuple:
        return LEVELS.index(i.level) if i.level in LEVELS else len(LEVELS), i.topic, i.fingerprint

    kept: list[Issue] = []
    merged = 0
    for issue in sorted((i for i in issues if i.reported and i.verdict == "valid"), key=rank):
        keep = next((k for k in kept if k.file == issue.file and k.topic != issue.topic
                     and abs(k.line - issue.line) <= CROSS_TOPIC_LINES), None)
        if keep is None:
            kept.append(issue)
            continue
        _absorb(keep, issue)
        issues.remove(issue)
        merged += 1
    return merged
