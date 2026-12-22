"""配置文档存储。

所有配置对象（代码仓、检查主题、规则集、绑定、扫描模板）都是“类型 + 名称 + JSON 内容”的文档。
每次保存追加一行，行号 revision 就是全局配置版本号；读取某个版本时，取每个文档版本号不大于它的最新一行。
"""
from __future__ import annotations

import json

from ..domain.config import Snapshot
from ..util import now_iso
from .db import Database

_LATEST = """
SELECT c.* FROM config_docs c
JOIN (SELECT kind, name, MAX(revision) AS r FROM config_docs
      WHERE revision <= :rev {kind_filter} GROUP BY kind, name) m
  ON c.kind = m.kind AND c.name = m.name AND c.revision = m.r
WHERE c.deleted = 0
ORDER BY c.kind, c.name
"""


def _row(row) -> dict:
    data = dict(row)
    data["body"] = json.loads(data["body"])
    data["deleted"] = bool(data["deleted"])
    return data


class ConfigStore:
    def __init__(self, db: Database):
        self.db = db

    def revision(self) -> int:
        with self.db.connect() as conn:
            return conn.execute("SELECT COALESCE(MAX(revision), 0) FROM config_docs").fetchone()[0]

    def save(self, kind: str, name: str, body: dict, author: str) -> int:
        with self.db.connect() as conn:
            cursor = conn.execute(
                "INSERT INTO config_docs (kind, name, body, author, created_at) VALUES (?, ?, ?, ?, ?)",
                (kind, name, json.dumps(body, ensure_ascii=False), author, now_iso()),
            )
            return cursor.lastrowid

    def delete(self, kind: str, name: str, author: str) -> int:
        if self.get(kind, name) is None:
            raise KeyError(f"{kind}/{name}")
        with self.db.connect() as conn:
            cursor = conn.execute(
                "INSERT INTO config_docs (kind, name, body, deleted, author, created_at) VALUES (?, ?, '{}', 1, ?, ?)",
                (kind, name, author, now_iso()),
            )
            return cursor.lastrowid

    def get(self, kind: str, name: str, revision: int | None = None) -> dict | None:
        rev = self.revision() if revision is None else revision
        with self.db.connect() as conn:
            row = conn.execute(
                "SELECT * FROM config_docs WHERE kind = ? AND name = ? AND revision <= ? ORDER BY revision DESC LIMIT 1",
                (kind, name, rev),
            ).fetchone()
        if row is None or row["deleted"]:
            return None
        return _row(row)

    def known(self, kind: str, name: str) -> bool:
        """是否曾经存在过（包括已删除），用于避免内置主题被删除后又被重新导入。"""
        with self.db.connect() as conn:
            return conn.execute(
                "SELECT 1 FROM config_docs WHERE kind = ? AND name = ? LIMIT 1", (kind, name)
            ).fetchone() is not None

    def list(self, kind: str | None = None, revision: int | None = None) -> list[dict]:
        rev = self.revision() if revision is None else revision
        sql = _LATEST.format(kind_filter="AND kind = :kind" if kind else "")
        with self.db.connect() as conn:
            rows = conn.execute(sql, {"rev": rev, "kind": kind}).fetchall()
        return [_row(row) for row in rows]

    def history(self, kind: str, name: str) -> list[dict]:
        with self.db.connect() as conn:
            rows = conn.execute(
                "SELECT revision, deleted, author, created_at FROM config_docs WHERE kind = ? AND name = ? "
                "ORDER BY revision DESC",
                (kind, name),
            ).fetchall()
        return [dict(row) | {"deleted": bool(row["deleted"])} for row in rows]

    def snapshot(self, revision: int | None = None) -> Snapshot:
        rev = self.revision() if revision is None else revision
        docs: dict[str, dict[str, dict]] = {}
        for doc in self.list(revision=rev):
            docs.setdefault(doc["kind"], {})[doc["name"]] = doc["body"]
        return Snapshot(rev, docs)
