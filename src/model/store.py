"""SQLite 存储：连接与迁移、用户与会话、配置文档、扫描任务、问题与模型调用记录。

每次操作用独立的短连接，API 线程和工作线程之间不共享连接。表结构在 schema.sql。
"""
from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
import sqlite3
from collections.abc import Iterator, Sized
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

from ..util.settings import now_iso
from .config import Snapshot
from .task import Candidate, Issue, Task

SCHEMA_FILE = Path(__file__).with_name("schema.sql")
ROLES = ("admin", "user")
SESSION_HOURS = 72
# L3 拦截（判为无效）的问题，按指纹抽取约 10% 交人工抽查，用来统计误拦截（同一问题每轮的抽查结果一致）
SAMPLE_PERCENT = 10


class Database:
    def __init__(self, path: Path):
        self.path = Path(path)

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.path, timeout=30, isolation_level=None, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        try:
            yield conn
        finally:
            conn.close()

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
            except BaseException:
                conn.execute("ROLLBACK")
                raise
            conn.execute("COMMIT")

    def migrate(self) -> None:
        """按顺序执行 schema.sql 中尚未执行的迁移。"""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        parts = re.split(r"^-- @migration (\S+)\s*$", SCHEMA_FILE.read_text(encoding="utf-8"), flags=re.M)
        with self.connect() as conn:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute(
                "CREATE TABLE IF NOT EXISTS schema_migrations (version TEXT PRIMARY KEY, applied_at TEXT NOT NULL)"
            )
            applied = {row[0] for row in conn.execute("SELECT version FROM schema_migrations")}
            for version, sql in zip(parts[1::2], parts[2::2]):
                if version not in applied:
                    conn.executescript(
                        f"BEGIN;\n{sql}\nINSERT INTO schema_migrations VALUES ('{version}', '{now_iso()}');\nCOMMIT;"
                    )


# ---------------------------------------------------------------- 用户与会话

def _scrypt(password: str, salt: bytes) -> bytes:
    return hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1, dklen=32)


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    return f"scrypt${salt.hex()}${_scrypt(password, salt).hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, salt, digest = stored.split("$")
    except ValueError:
        return False
    return algo == "scrypt" and hmac.compare_digest(_scrypt(password, bytes.fromhex(salt)).hex(), digest)


def token_digest(token: str) -> str:
    """库里只存令牌的摘要，数据库泄露也拿不到可用令牌。"""
    return hashlib.sha256(token.encode()).hexdigest()


class UserStore:
    def __init__(self, db: Database):
        self.db = db

    def count(self) -> int:
        with self.db.connect() as conn:
            return conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]

    def create(self, username: str, password: str, role: str) -> None:
        if role not in ROLES:
            raise ValueError(f"未知角色：{role}")
        try:
            with self.db.connect() as conn:
                conn.execute(
                    "INSERT INTO users (username, password_hash, role, created_at) VALUES (?, ?, ?, ?)",
                    (username, hash_password(password), role, now_iso()),
                )
        except sqlite3.IntegrityError as exc:
            raise ValueError(f"用户已存在：{username}") from exc

    def get(self, username: str) -> dict | None:
        with self.db.connect() as conn:
            row = conn.execute(
                "SELECT username, role, disabled, created_at FROM users WHERE username = ?", (username,)
            ).fetchone()
        return dict(row) if row else None

    def list(self) -> list[dict]:
        with self.db.connect() as conn:
            rows = conn.execute("SELECT username, role, disabled, created_at FROM users ORDER BY username").fetchall()
        return [dict(row) for row in rows]

    def update(self, username: str, *, password: str | None = None, role: str | None = None,
               disabled: bool | None = None) -> None:
        if role is not None and role not in ROLES:
            raise ValueError(f"未知角色：{role}")
        with self.db.transaction() as conn:
            if conn.execute("SELECT 1 FROM users WHERE username = ?", (username,)).fetchone() is None:
                raise KeyError(username)
            if password is not None:
                conn.execute("UPDATE users SET password_hash = ? WHERE username = ?",
                             (hash_password(password), username))
                conn.execute("DELETE FROM sessions WHERE username = ?", (username,))
            if role is not None:
                conn.execute("UPDATE users SET role = ? WHERE username = ?", (role, username))
            if disabled is not None:
                conn.execute("UPDATE users SET disabled = ? WHERE username = ?", (int(disabled), username))
                if disabled:
                    conn.execute("DELETE FROM sessions WHERE username = ?", (username,))

    def authenticate(self, username: str, password: str) -> dict | None:
        with self.db.connect() as conn:
            row = conn.execute(
                "SELECT username, role, password_hash FROM users WHERE username = ? AND disabled = 0", (username,)
            ).fetchone()
        if row is None or not verify_password(password, row["password_hash"]):
            return None
        return {"username": row["username"], "role": row["role"]}

    def create_session(self, username: str) -> tuple[str, str]:
        token = secrets.token_urlsafe(32)
        expires_at = (datetime.now(UTC) + timedelta(hours=SESSION_HOURS)).isoformat(timespec="seconds")
        with self.db.connect() as conn:
            conn.execute("DELETE FROM sessions WHERE expires_at < ?", (now_iso(),))
            conn.execute(
                "INSERT INTO sessions (token_digest, username, expires_at) VALUES (?, ?, ?)",
                (token_digest(token), username, expires_at),
            )
        return token, expires_at

    def session_user(self, token: str) -> dict | None:
        if not token:
            return None
        with self.db.connect() as conn:
            row = conn.execute(
                """SELECT u.username, u.role FROM sessions s JOIN users u ON u.username = s.username
                   WHERE s.token_digest = ? AND s.expires_at > ? AND u.disabled = 0""",
                (token_digest(token), now_iso()),
            ).fetchone()
        return dict(row) if row else None

    def delete_session(self, token: str) -> None:
        with self.db.connect() as conn:
            conn.execute("DELETE FROM sessions WHERE token_digest = ?", (token_digest(token),))


# ---------------------------------------------------------------- 配置文档
# 所有配置对象都是“类型 + 名称 + JSON 内容”的文档。每次保存追加一行，行号 revision 就是全局配置版本号；
# 读取某个版本时，取每个文档版本号不大于它的最新一行。

_LATEST = """
SELECT c.* FROM config_docs c
JOIN (SELECT kind, name, MAX(revision) AS r FROM config_docs
      WHERE revision <= :rev {kind_filter} GROUP BY kind, name) m
  ON c.kind = m.kind AND c.name = m.name AND c.revision = m.r
WHERE c.deleted = 0
ORDER BY c.kind, c.name
"""


def _doc(row) -> dict:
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

    def save(self, kind: str, name: str, body: dict, author: str, note: str = "") -> int:
        with self.db.connect() as conn:
            cursor = conn.execute(
                "INSERT INTO config_docs (kind, name, body, author, created_at, note) VALUES (?, ?, ?, ?, ?, ?)",
                (kind, name, json.dumps(body, ensure_ascii=False), author, now_iso(), note),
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
                "SELECT * FROM config_docs WHERE kind = ? AND name = ? AND revision <= ? "
                "ORDER BY revision DESC LIMIT 1",
                (kind, name, rev),
            ).fetchone()
        if row is None or row["deleted"]:
            return None
        return _doc(row)

    def latest(self, kind: str, name: str) -> dict | None:
        """最新一行（包括删除标记）；从未存在过时为 None。"""
        with self.db.connect() as conn:
            row = conn.execute("SELECT * FROM config_docs WHERE kind = ? AND name = ? ORDER BY revision DESC LIMIT 1",
                               (kind, name)).fetchone()
        return _doc(row) if row else None

    def list(self, kind: str | None = None, revision: int | None = None) -> list[dict]:
        rev = self.revision() if revision is None else revision
        sql = _LATEST.format(kind_filter="AND kind = :kind" if kind else "")
        with self.db.connect() as conn:
            rows = conn.execute(sql, {"rev": rev, "kind": kind}).fetchall()
        return [_doc(row) for row in rows]

    def history(self, kind: str, name: str) -> list[dict]:
        """某个配置的各个版本（新的在前），带版本说明；主题附带启用的 L1 / L2 规则数。"""
        with self.db.connect() as conn:
            rows = conn.execute(
                "SELECT revision, deleted, author, created_at, note, body FROM config_docs WHERE kind = ? AND name = ? "
                "ORDER BY revision DESC",
                (kind, name),
            ).fetchall()
        result = []
        for row in rows:
            item = {k: row[k] for k in ("revision", "author", "created_at", "note")} | {"deleted": bool(row["deleted"])}
            if kind == "topic" and not row["deleted"]:
                body = json.loads(row["body"])
                item |= {"l1": sum(r.get("enabled", True) for r in body.get("l1_rules", [])),
                         "l2": sum(r.get("enabled", True) for r in body.get("l2_rules", []))}
            result.append(item)
        return result

    def snapshot(self, revision: int | None = None, pins: dict[str, int] | None = None) -> Snapshot:
        """某个配置版本的全部配置；pins 指定检查主题用哪个版本（主题名 → 版本号）。"""
        rev = self.revision() if revision is None else revision
        docs: dict[str, dict[str, dict]] = {}
        for doc in self.list(revision=rev):
            docs.setdefault(doc["kind"], {})[doc["name"]] = doc["body"]
        for name, pinned in (pins or {}).items():
            doc = self.get("topic", name, pinned)
            if doc is None or doc["revision"] != pinned:
                raise KeyError(f"检查主题 {name} 没有版本 #{pinned}")
            docs.setdefault("topic", {})[name] = doc["body"]
        return Snapshot(rev, docs)


# ---------------------------------------------------------------- 扫描任务与执行事件

def _marks(values: Sized) -> str:
    """IN (...) / VALUES (...) 中的占位符。"""
    return ",".join("?" * len(values))


# tasks 表与 Task 的对应：列名不同的字段、以 JSON 文本存储的字段；其余字段与列同名
_TASK_RENAMED = {"include": "include_paths", "exclude": "exclude_paths"}
_TASK_JSON = ("include", "exclude", "topics", "dependencies", "topic_revisions", "slicing", "scope", "models",
              "l2_styles")


_QUEUED = "status = 'pending' AND (scheduled_at IS NULL OR scheduled_at <= ?)"     # 排队中（已到开始时间）
# 列表按执行顺序排时的分段：0 执行中、1 排队中、2 定时未到、3 已结束
_STAGE = ("CASE WHEN status = 'running' THEN 0 WHEN status = 'pending' AND (scheduled_at IS NULL "
          "OR julianday(scheduled_at) <= julianday('now')) THEN 1 WHEN status = 'pending' THEN 2 ELSE 3 END")


def _queue_key(iso: str) -> float:
    """排队顺序的默认值：开始时间的秒数（时间无法解析时为 0）。"""
    try:
        moment = datetime.fromisoformat(iso)
    except ValueError:
        return 0.0
    return (moment if moment.tzinfo else moment.replace(tzinfo=UTC)).timestamp()


def _task(row) -> Task:
    data = dict(row)
    data.pop("queue_key", None)
    data["stopping"] = bool(data.pop("cancel_requested")) and data["status"] == "running"
    for field, column in _TASK_RENAMED.items():
        data[field] = data.pop(column)
    for field in _TASK_JSON:
        data[field] = json.loads(data[field])
    return Task.model_validate(data)


def _task_row(task: Task) -> dict:
    return {_TASK_RENAMED.get(k, k): json.dumps(v, ensure_ascii=False) if k in _TASK_JSON else v
            for k, v in task.model_dump(mode="json", exclude={"stopping"}).items()}


class TaskStore:
    def __init__(self, db: Database):
        self.db = db

    def create(self, task: Task) -> Task:
        row = _task_row(task.model_copy(update={"status": "pending"}))
        row["queue_key"] = _queue_key(task.scheduled_at or task.created_at) + task.round * 0.001
        with self.db.connect() as conn:
            conn.execute(f"INSERT INTO tasks ({', '.join(row)}) VALUES ({_marks(row)})", tuple(row.values()))
        return task

    def get(self, task_id: str) -> Task | None:
        with self.db.connect() as conn:
            row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
        return _task(row) if row else None

    def list(self, limit: int = 100, batch: str = "", repo: str = "", status: str = "", kind: str = "") -> list[Task]:
        """最新的在前；给出的条件都要满足（空表示不限）。"""
        where = [(column, value) for column, value in
                 (("eval_batch", batch), ("repo", repo), ("status", status), ("kind", kind)) if value]
        clause = " WHERE " + " AND ".join(f"{column} = ?" for column, _ in where) if where else ""
        with self.db.connect() as conn:
            rows = conn.execute(f"SELECT * FROM tasks{clause} ORDER BY created_at DESC, round LIMIT ?",
                                (*(value for _, value in where), limit)).fetchall()
        return [_task(row) for row in rows]

    def search(self, *, repo: str = "", status: str = "", kind: str = "", created_by: str = "", topic: str = "",
               order: str = "queue", offset: int = 0, limit: int = 20) -> tuple[list[Task], int]:
        """按条件分页查询任务，返回 (本页任务, 总数)。
        order：queue 执行中、排队中、定时的在前，按执行顺序，其余最新的在前；time 全部按创建时间，最新的在前。
        kind：full（全量，不含评测）、incremental（增量）、eval（评测的各轮）。"""
        where, args = [], []
        for column, value in (("repo", repo), ("status", status), ("created_by", created_by)):
            if value:
                where.append(f"{column} = ?")
                args.append(value)
        if kind == "eval":
            where.append("eval_batch IS NOT NULL")
        elif kind:
            where += ["kind = ?", "eval_batch IS NULL"]
            args.append(kind)
        if topic:
            where.append("EXISTS (SELECT 1 FROM json_each(tasks.topics) WHERE value = ?)")
            args.append(topic)
        clause = f" WHERE {' AND '.join(where)}" if where else ""
        with self.db.connect() as conn:
            total = conn.execute(f"SELECT COUNT(*) FROM tasks{clause}", args).fetchone()[0]
            sort = "created_at DESC, round"
            if order == "queue":
                sort = f"{_STAGE}, CASE WHEN {_STAGE} < 3 THEN queue_key END, {sort}"
            rows = conn.execute(f"SELECT * FROM tasks{clause} ORDER BY {sort} LIMIT ? OFFSET ?",
                                (*args, limit, offset)).fetchall()
        return [_task(row) for row in rows], total

    def queue(self) -> list[str]:
        """排队中（已到开始时间）的任务，按执行顺序。"""
        with self.db.connect() as conn:
            rows = conn.execute(f"SELECT id FROM tasks WHERE {_QUEUED} ORDER BY queue_key, round",
                                (now_iso(),)).fetchall()
        return [row[0] for row in rows]

    def move(self, task_id: str, to: str) -> bool:
        """调整排队任务的执行顺序（插队）：to 为 top 排到最前、up 前移一位、down 后移一位。
        只调整排队中的任务之间的先后，不影响执行中和定时未到的。任务不在排队中时返回 False。"""
        with self.db.transaction() as conn:
            rows = conn.execute(f"SELECT id, queue_key FROM tasks WHERE {_QUEUED} ORDER BY queue_key, round",
                                (now_iso(),)).fetchall()
            ids = [row["id"] for row in rows]
            if task_id not in ids:
                return False
            index = ids.index(task_id)
            target = {"top": 0, "up": max(0, index - 1), "down": min(len(ids) - 1, index + 1)}[to]
            ids.insert(target, ids.pop(index))
            previous = None
            for tid, key in zip(ids, sorted(row["queue_key"] for row in rows), strict=True):
                # 沿用原来的这组键，只换分配顺序（相同的键错开一点，保证先后确定）
                previous = key if previous is None else max(key, previous + 1e-3)
                conn.execute("UPDATE tasks SET queue_key = ? WHERE id = ?", (previous, tid))
        return True

    def summary(self) -> dict:
        """全部任务的概况（任务列表页顶部的指标）与筛选项中的创建人。"""
        now = now_iso()
        with self.db.connect() as conn:
            row = conn.execute(
                """SELECT COUNT(*) AS total, SUM(status = 'success') AS success, SUM(status = 'failed') AS failed,
                          SUM(status = 'running') AS running,
                          SUM(status = 'pending' AND (scheduled_at IS NULL OR scheduled_at <= ?)) AS queued,
                          SUM(status = 'pending' AND scheduled_at > ?) AS scheduled,
                          MIN(CASE WHEN status = 'pending' AND scheduled_at > ? THEN scheduled_at END)
                              AS next_scheduled,
                          SUM(eval_batch IS NOT NULL) AS evals
                   FROM tasks""", (now, now, now)).fetchone()
            creators = [r[0] for r in conn.execute("SELECT DISTINCT created_by FROM tasks ORDER BY created_by")]
        return {k: (row[k] or 0) if k != "next_scheduled" else row[k] for k in row.keys()} | {"creators": creators}

    def batches(self, limit: int = 50) -> list[dict]:
        with self.db.connect() as conn:
            rows = conn.execute(
                """SELECT eval_batch AS batch, MIN(name) AS name, MIN(repo) AS repo, MIN(branch) AS branch,
                          MIN(commit_sha) AS commit_sha,
                          MIN(config_revision) AS config_revision, COUNT(*) AS rounds, MIN(created_at) AS created_at,
                          SUM(status IN ('success', 'failed', 'cancelled')) AS finished
                   FROM tasks WHERE eval_batch IS NOT NULL GROUP BY eval_batch ORDER BY created_at DESC LIMIT ?""",
                (limit,),
            ).fetchall()
        return [dict(row) for row in rows]

    def claim_next(self) -> Task | None:
        """按排队顺序取第一个已到开始时间的任务并置为执行中；多个工作线程并发调用也只会有一个拿到。"""
        with self.db.transaction() as conn:
            row = conn.execute(
                f"SELECT * FROM tasks WHERE {_QUEUED} ORDER BY queue_key, round LIMIT 1", (now_iso(),)
            ).fetchone()
            if row is None:
                return None
            conn.execute("UPDATE tasks SET status = 'running', started_at = ? WHERE id = ?", (now_iso(), row["id"]))
        return self.get(row["id"])

    def finish(self, task_id: str, status: str, error: str = "") -> None:
        with self.db.connect() as conn:
            conn.execute(
                "UPDATE tasks SET status = ?, error = ?, finished_at = ? WHERE id = ?",
                (status, error[:4000], now_iso(), task_id),
            )

    def set_commit(self, task_id: str, sha: str, base_sha: str = "", dependencies: list[dict] | None = None,
                   scope: dict | None = None) -> None:
        """记录准备代码时解析出的 commit（主仓、增量基点、各依赖仓）与扫描范围的规模。"""
        with self.db.connect() as conn:
            conn.execute("UPDATE tasks SET commit_sha = ?, base_sha = ?, dependencies = ?, scope = ? WHERE id = ?",
                         (sha, base_sha, json.dumps(dependencies or []), json.dumps(scope or {}), task_id))

    def finished_before(self, cutoff: str) -> list[str]:
        """在 cutoff（UTC ISO 时间）之前结束的任务。"""
        with self.db.connect() as conn:
            rows = conn.execute("SELECT id FROM tasks WHERE status IN ('success', 'failed', 'cancelled') "
                                "AND finished_at < ?", (cutoff,)).fetchall()
        return [row[0] for row in rows]

    def latest_full(self, repo: str, branch: str, before: str) -> Task | None:
        """增量扫描的基线：同一代码仓最近一次成功的全量扫描，优先同一分支。"""
        with self.db.connect() as conn:
            row = conn.execute(
                """SELECT * FROM tasks WHERE repo = ? AND kind = 'full' AND status = 'success' AND created_at <= ?
                   ORDER BY branch = ? DESC, finished_at DESC LIMIT 1""",
                (repo, before, branch),
            ).fetchone()
        return _task(row) if row else None

    def cancel(self, task_id: str) -> str | None:
        """排队中的直接取消；执行中的打上取消标记（运行时同时通知执行中的阶段，见 Runtime.cancel）。返回新状态。"""
        with self.db.transaction() as conn:
            row = conn.execute("SELECT status FROM tasks WHERE id = ?", (task_id,)).fetchone()
            if row is None:
                return None
            if row["status"] == "pending":
                conn.execute(
                    "UPDATE tasks SET status = 'cancelled', finished_at = ? WHERE id = ?", (now_iso(), task_id)
                )
                return "cancelled"
            if row["status"] == "running":
                conn.execute("UPDATE tasks SET cancel_requested = 1 WHERE id = ?", (task_id,))
            return row["status"]

    def delete(self, task_id: str) -> bool:
        """删除已结束的任务及其事件、候选、问题、模型调用记录（外键级联）。人工结论按指纹保存，不删。"""
        with self.db.transaction() as conn:
            return conn.execute(
                "DELETE FROM tasks WHERE id = ? AND status NOT IN ('pending', 'running')", (task_id,)
            ).rowcount > 0

    def cancel_requested(self, task_id: str) -> bool:
        with self.db.connect() as conn:
            row = conn.execute("SELECT cancel_requested FROM tasks WHERE id = ?", (task_id,)).fetchone()
        return bool(row and row[0])

    def recover(self) -> int:
        """服务重启后，把中断的执行中任务放回队列，并清掉中断那次的执行记录（重新执行时从头记录；
        已完成的模型调用有缓存，见 context.ask）。已请求停止的直接标记为已取消。"""
        with self.db.transaction() as conn:
            conn.execute("UPDATE tasks SET status = 'cancelled', finished_at = ? "
                         "WHERE status = 'running' AND cancel_requested = 1", (now_iso(),))
            ids = [r[0] for r in conn.execute("SELECT id FROM tasks WHERE status = 'running'")]
            for table in ("task_events", "candidates", "issues", "model_calls"):
                conn.executemany(f"DELETE FROM {table} WHERE task_id = ?", [(i,) for i in ids])
            conn.executemany("UPDATE tasks SET status = 'pending', started_at = NULL, cancel_requested = 0 "
                             "WHERE id = ?", [(i,) for i in ids])
            return len(ids)

    def add_event(self, task_id: str, stage: str, status: str, message: str = "",
                  duration: float | None = None) -> None:
        with self.db.connect() as conn:
            conn.execute(
                "INSERT INTO task_events (task_id, stage, status, message, duration, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (task_id, stage, status, message[:4000], duration, now_iso()),
            )

    def events(self, task_id: str) -> list[dict]:
        with self.db.connect() as conn:
            rows = conn.execute(
                "SELECT stage, status, message, duration, created_at FROM task_events WHERE task_id = ? ORDER BY id",
                (task_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def stage_durations(self, task_ids: list[str]) -> dict[str, dict[str, float]]:
        """各任务中成功的阶段 → 耗时（秒）。"""
        with self.db.connect() as conn:
            rows = conn.execute(f"SELECT task_id, stage, duration FROM task_events "
                                f"WHERE task_id IN ({_marks(task_ids)}) "
                                "AND status = 'success' AND duration IS NOT NULL", task_ids).fetchall()
        result: dict[str, dict[str, float]] = {}
        for task_id, stage, duration in rows:
            result.setdefault(task_id, {})[stage] = duration
        return result


# ---------------------------------------------------------------- 候选问题、问题、人工结论、模型调用记录

_JSON_FIELDS = ("rule_ids", "sources", "attrs", "evidence", "original", "duplicates")
# 统计只用到的列：不含证据、修复建议、原始结果等大字段，解析快得多
_LIGHT_COLUMNS = ("task_id", "fingerprint", "topic", "category", "file", "line", "title", "rule_ids", "sources",
                  "verdict", "level", "existing", "dismissed", "duplicates")


LEVEL_GROUPS = ("C1", "C2", "C3", "C4")
MANUAL_GROUPS = ("C1", "C2")          # 需要人工确认的等级


def group(issue: dict) -> str:
    """问题的去向：C1–C4 交给用户的等级（L3 未判出、旧数据中的存疑归入 C4）；
    intercepted 被 L3 拦截；existing 增量扫描中上次全量已报出；dismissed 曾被人工驳回且代码没变，不再报。"""
    if issue["existing"]:
        return "existing"
    if issue.get("dismissed") == "skipped":
        return "dismissed"
    if issue["verdict"] == "invalid":
        return "intercepted"
    return issue.get("level") or "C4"


def audited(issue: dict) -> bool:
    """被拦截的问题中按指纹抽查的那部分。"""
    return issue["verdict"] == "invalid" and int(issue["fingerprint"][:8], 16) % 100 < SAMPLE_PERCENT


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
                   rule_ids, sources, attrs, verdict, verdict_reason, evidence, scenario, fix, verdict_model, level,
                   level_rule, original, duplicates, existing, likelihood, impact, dismissed)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                [(task_id, i.fingerprint, i.topic, i.category, i.file, i.line, i.method, i.title, i.reason,
                  json.dumps(i.rule_ids), json.dumps(i.sources), json.dumps(i.attrs, ensure_ascii=False),
                  i.verdict, i.verdict_reason, json.dumps(i.evidence, ensure_ascii=False), i.scenario, i.fix,
                  i.verdict_model, i.level, i.level_rule, json.dumps(i.original, ensure_ascii=False),
                  json.dumps(i.duplicates, ensure_ascii=False), int(i.existing), i.likelihood, i.impact,
                  i.dismissed) for i in issues],
            )

    def issues(self, task_id: str) -> list[dict]:
        """任务的问题列表，附带同一代码仓中该指纹最近一次人工结论、去向（group）与是否抽查（audit）。"""
        return self.issues_by_task([task_id]).get(task_id, [])

    def issues_by_task(self, task_ids: list[str], light: bool = False) -> dict[str, list[dict]]:
        """多个任务的问题列表（一次查询），任务 → 问题，按文件、行号排序；
        light 只取统计用的列（_LIGHT_COLUMNS）且不排序，供统计、评测汇总使用。"""
        columns = ", ".join(f"i.{c}" for c in _LIGHT_COLUMNS) if light else "i.*"
        with self.db.connect() as conn:
            rows = conn.execute(
                f"""SELECT {columns}, r.decision AS review_decision, r.reason AS review_reason,
                          r.comment AS review_comment, r.reviewer AS reviewer
                   FROM issues i JOIN tasks t ON t.id = i.task_id
                   LEFT JOIN reviews r ON r.id = (SELECT MAX(id) FROM reviews
                                                  WHERE repo = t.repo AND fingerprint = i.fingerprint)
                   WHERE i.task_id IN ({_marks(task_ids)}){"" if light else " ORDER BY i.file, i.line"}""",
                task_ids,
            ).fetchall()
        result: dict[str, list[dict]] = {}
        for row in rows:
            data = dict(row)
            for key in _JSON_FIELDS:
                if key in data:
                    data[key] = json.loads(data[key])
            data["existing"] = bool(data["existing"])
            data["group"] = group(data)
            data["audit"] = audited(data)
            result.setdefault(data["task_id"], []).append(data)
        return result

    def candidates(self, task_id: str) -> list[dict]:
        """任务中 L1 / L2 报出的原始候选（去重前），fingerprint 指向合并后的问题。"""
        with self.db.connect() as conn:
            rows = conn.execute("SELECT * FROM candidates WHERE task_id = ? ORDER BY layer, file, line, id",
                                (task_id,)).fetchall()
        return [dict(row) | {"attrs": json.loads(row["attrs"])} for row in rows]

    def fingerprints(self, task_id: str, layer: str | None = None) -> set[str]:
        """任务的问题指纹；指定 layer 时为该层候选的指纹。"""
        return self.fingerprints_by_task([task_id], layer).get(task_id, set())

    def fingerprints_by_task(self, task_ids: list[str], layer: str | None = None) -> dict[str, set[str]]:
        marks = _marks(task_ids)
        sql = (f"SELECT DISTINCT task_id, fingerprint FROM candidates WHERE task_id IN ({marks}) AND layer = ?"
               if layer else f"SELECT task_id, fingerprint FROM issues WHERE task_id IN ({marks})")
        with self.db.connect() as conn:
            rows = conn.execute(sql, [*task_ids, layer] if layer else task_ids).fetchall()
        result: dict[str, set[str]] = {}
        for task_id, fingerprint in rows:
            result.setdefault(task_id, set()).add(fingerprint)
        return result

    def candidate_counts(self, task_ids: list[str]) -> dict[str, dict[str, int]]:
        """各层候选数：{"l1": {"semgrep": 3, ...}, "l2": {"llm": 5}}。"""
        with self.db.connect() as conn:
            rows = conn.execute(f"SELECT layer, source, COUNT(*) FROM candidates WHERE task_id IN ({_marks(task_ids)}) "
                                "GROUP BY layer, source", task_ids).fetchall()
        result: dict[str, dict[str, int]] = {}
        for layer, source, count in rows:
            result.setdefault(layer, {})[source] = count
        return result

    def topic_candidate_counts(self, task_ids: list[str]) -> dict[str, int]:
        """各检查主题的 L1 + L2 候选数。"""
        with self.db.connect() as conn:
            rows = conn.execute(f"SELECT topic, COUNT(*) FROM candidates WHERE task_id IN ({_marks(task_ids)}) "
                                "GROUP BY topic", task_ids).fetchall()
        return dict(rows)

    def issue_location(self, task_id: str, fingerprint: str) -> tuple[str, str, int] | None:
        """任务中某个问题的 (代码仓, 文件, 行号)；不存在时为 None。"""
        with self.db.connect() as conn:
            row = conn.execute("SELECT t.repo, i.file, i.line FROM issues i JOIN tasks t ON t.id = i.task_id "
                               "WHERE i.task_id = ? AND i.fingerprint = ?", (task_id, fingerprint)).fetchone()
        return tuple(row) if row else None

    def add_review(self, repo: str, fingerprint: str, decision: str, reason: str, comment: str, reviewer: str,
                   file: str = "", snippet: str = "") -> None:
        """记一条人工结论（只在同一代码仓内生效，以最近一次为准）；驳回时带上问题所在文件和代码快照。"""
        with self.db.connect() as conn:
            conn.execute(
                "INSERT INTO reviews (repo, fingerprint, decision, reason, comment, reviewer, created_at, file, "
                "snippet) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (repo, fingerprint, decision, reason, comment, reviewer, now_iso(), file, snippet),
            )

    def rejected(self, repo: str) -> dict[str, str]:
        """代码仓中最近一次人工结论为驳回的问题：指纹 → 驳回时的代码快照（旧记录没有快照，为空）。"""
        with self.db.connect() as conn:
            rows = conn.execute(
                "SELECT fingerprint, decision, snippet FROM reviews WHERE id IN "
                "(SELECT MAX(id) FROM reviews WHERE repo = ? GROUP BY fingerprint)", (repo,)).fetchall()
        return {fp: snippet for fp, decision, snippet in rows if decision == "rejected"}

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
        return [{k: v for k, v in row.items() if k != "task_id"} for row in self._call_stats(task_ids, "")]

    def call_stats_by_task(self, task_ids: list[str]) -> dict[str, dict[str, dict]]:
        """各任务分别按层汇总：任务 → 层 → 统计。"""
        result: dict[str, dict[str, dict]] = {}
        for row in self._call_stats(task_ids, "task_id, "):
            result.setdefault(row.pop("task_id"), {})[row["layer"]] = row
        return result

    def _call_stats(self, task_ids: list[str], group_by: str) -> list[dict]:
        with self.db.connect() as conn:
            rows = conn.execute(
                f"""SELECT {group_by}layer, COUNT(*) AS calls, SUM(ok = 0) AS failed, SUM(input_tokens) AS input_tokens,
                           SUM(output_tokens) AS output_tokens, ROUND(SUM(duration), 1) AS duration
                    FROM model_calls WHERE task_id IN ({_marks(task_ids)}) GROUP BY {group_by}layer ORDER BY layer""",
                task_ids,
            ).fetchall()
        return [dict(row) for row in rows]
