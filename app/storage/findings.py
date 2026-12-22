"""候选问题、去重后的问题、人工结论与模型调用记录。"""
from __future__ import annotations

import json

from ..domain.finding import Candidate, Issue
from ..util import now_iso
from .db import Database

_JSON_FIELDS = ("rule_ids", "sources", "attrs", "evidence")
# L3 判为无效的问题，按指纹抽取约 10% 交人工抽查（同一问题每轮的抽查结果一致）
SAMPLE_PERCENT = 10


def needs_review(issue: dict) -> bool:
    if issue["existing"]:
        return False
    if issue["verdict"] != "invalid":
        return True
    return int(issue["fingerprint"][:8], 16) % 100 < SAMPLE_PERCENT


class FindingStore:
    def __init__(self, db: Database):
        self.db = db

    def save(self, task_id: str, candidates: list[Candidate], issues: list[Issue]) -> None:
        """整体覆盖某个任务的结果。"""
        with self.db.transaction() as conn:
            conn.execute("DELETE FROM candidates WHERE task_id = ?", (task_id,))
            conn.execute("DELETE FROM issues WHERE task_id = ?", (task_id,))
            conn.executemany(
                """INSERT INTO candidates (task_id, layer, source, topic, rule_id, category, file, line, method,
                   title, reason, attrs, fingerprint) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                [(task_id, c.layer, c.source, c.topic, c.rule_id, c.category, c.file, c.line, c.method, c.title,
                  c.reason, json.dumps(c.attrs, ensure_ascii=False), c.fingerprint) for c in candidates],
            )
            conn.executemany(
                """INSERT INTO issues (task_id, fingerprint, topic, category, file, line, method, title, reason,
                   rule_ids, sources, attrs, verdict, verdict_reason, evidence, fix, verdict_model, existing)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                [(task_id, i.fingerprint, i.topic, i.category, i.file, i.line, i.method, i.title, i.reason,
                  json.dumps(i.rule_ids), json.dumps(i.sources), json.dumps(i.attrs, ensure_ascii=False),
                  i.verdict, i.verdict_reason, json.dumps(i.evidence, ensure_ascii=False), i.fix, i.verdict_model,
                  int(i.existing)) for i in issues],
            )

    def issues(self, task_id: str) -> list[dict]:
        """任务的问题列表，附带该指纹最近一次人工结论，以及是否需要人工复核。"""
        with self.db.connect() as conn:
            rows = conn.execute(
                """SELECT i.*, r.decision AS review_decision, r.reason AS review_reason,
                          r.comment AS review_comment, r.reviewer AS reviewer
                   FROM issues i
                   LEFT JOIN reviews r ON r.id = (SELECT MAX(id) FROM reviews WHERE fingerprint = i.fingerprint)
                   WHERE i.task_id = ? ORDER BY i.file, i.line""",
                (task_id,),
            ).fetchall()
        result = []
        for row in rows:
            data = dict(row)
            for key in _JSON_FIELDS:
                data[key] = json.loads(data[key])
            data["existing"] = bool(data["existing"])
            data["needs_review"] = needs_review(data)
            result.append(data)
        return result

    def fingerprints(self, task_id: str, layer: str | None = None) -> set[str]:
        """任务的问题指纹；指定 layer 时为该层候选的指纹。"""
        with self.db.connect() as conn:
            if layer:
                rows = conn.execute("SELECT DISTINCT fingerprint FROM candidates WHERE task_id = ? AND layer = ?",
                                    (task_id, layer)).fetchall()
            else:
                rows = conn.execute("SELECT fingerprint FROM issues WHERE task_id = ?", (task_id,)).fetchall()
        return {row[0] for row in rows}

    def counts(self, task_id: str) -> dict:
        with self.db.connect() as conn:
            candidates = conn.execute("SELECT COUNT(*) FROM candidates WHERE task_id = ?", (task_id,)).fetchone()[0]
            issues = conn.execute("SELECT COUNT(*) FROM issues WHERE task_id = ?", (task_id,)).fetchone()[0]
        return {"candidates": candidates, "issues": issues}

    def add_review(self, fingerprint: str, decision: str, reason: str, comment: str, reviewer: str) -> None:
        with self.db.connect() as conn:
            if conn.execute("SELECT 1 FROM issues WHERE fingerprint = ? LIMIT 1", (fingerprint,)).fetchone() is None:
                raise KeyError(fingerprint)
            conn.execute(
                "INSERT INTO reviews (fingerprint, decision, reason, comment, reviewer, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (fingerprint, decision, reason, comment, reviewer, now_iso()),
            )

    # ---------------------------------------------------------------- 模型调用记录

    def record_call(self, task_id: str, *, layer: str, label: str, route: str, engine: str, model: str, ok: bool,
                    error: str = "", input_tokens: int = 0, output_tokens: int = 0, duration: float = 0.0) -> None:
        with self.db.connect() as conn:
            conn.execute(
                """INSERT INTO model_calls (task_id, layer, label, route, engine, model, ok, error, input_tokens,
                   output_tokens, duration, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (task_id, layer, label[:200], route, engine, model, int(ok), error[:2000], input_tokens,
                 output_tokens, round(duration, 2), now_iso()),
            )

    def call_stats(self, task_ids: list[str]) -> list[dict]:
        """按层汇总调用次数、失败次数、token 与耗时。"""
        if not task_ids:
            return []
        marks = ",".join("?" * len(task_ids))
        with self.db.connect() as conn:
            rows = conn.execute(
                f"""SELECT layer, COUNT(*) AS calls, SUM(ok = 0) AS failed, SUM(input_tokens) AS input_tokens,
                           SUM(output_tokens) AS output_tokens, ROUND(SUM(duration), 1) AS duration
                    FROM model_calls WHERE task_id IN ({marks}) GROUP BY layer ORDER BY layer""",
                task_ids,
            ).fetchall()
        return [dict(row) for row in rows]
