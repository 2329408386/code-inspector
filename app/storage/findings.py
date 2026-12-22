"""候选问题、去重后的问题与人工结论。"""
from __future__ import annotations

import json

from ..domain.finding import Candidate, Issue
from ..util import now_iso
from .db import Database

_JSON_FIELDS = ("rule_ids", "sources", "attrs", "evidence")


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
                   rule_ids, sources, attrs, verdict, verdict_reason, evidence)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                [(task_id, i.fingerprint, i.topic, i.category, i.file, i.line, i.method, i.title, i.reason,
                  json.dumps(i.rule_ids), json.dumps(i.sources), json.dumps(i.attrs, ensure_ascii=False),
                  i.verdict, i.verdict_reason, json.dumps(i.evidence, ensure_ascii=False)) for i in issues],
            )

    def issues(self, task_id: str) -> list[dict]:
        """任务的问题列表，附带该指纹最近一次人工结论。"""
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
            result.append(data)
        return result

    def fingerprints(self, task_id: str) -> set[str]:
        with self.db.connect() as conn:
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
