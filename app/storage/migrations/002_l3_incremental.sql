-- 增量扫描：对比的基线分支与 commit
ALTER TABLE tasks ADD COLUMN base_branch TEXT NOT NULL DEFAULT '';
ALTER TABLE tasks ADD COLUMN base_sha TEXT NOT NULL DEFAULT '';

-- L3 结论的补充信息
ALTER TABLE issues ADD COLUMN fix TEXT NOT NULL DEFAULT '';
ALTER TABLE issues ADD COLUMN verdict_model TEXT NOT NULL DEFAULT '';
-- 增量扫描中，上次全量已报出的问题（存量）
ALTER TABLE issues ADD COLUMN existing INTEGER NOT NULL DEFAULT 0;

-- 每次模型调用（L2 直扫、L3 Agent）的成本记录，供 L4 统计
CREATE TABLE model_calls (
    id INTEGER PRIMARY KEY,
    task_id TEXT NOT NULL REFERENCES tasks (id) ON DELETE CASCADE,
    layer TEXT NOT NULL,
    label TEXT NOT NULL,
    route TEXT NOT NULL,
    engine TEXT NOT NULL,
    model TEXT NOT NULL,
    ok INTEGER NOT NULL,
    error TEXT NOT NULL DEFAULT '',
    input_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    duration REAL NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
CREATE INDEX idx_model_calls_task ON model_calls (task_id);
