-- 表结构。每个 “-- @migration 名称” 开始一次迁移，按顺序执行一次；已发布的迁移不再修改，改表就在末尾追加新的一节。

-- @migration 001_init
-- 用户与会话
CREATE TABLE users (
    username TEXT PRIMARY KEY,
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('admin', 'user')),
    disabled INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE TABLE sessions (
    token_digest TEXT PRIMARY KEY,
    username TEXT NOT NULL REFERENCES users (username) ON DELETE CASCADE,
    expires_at TEXT NOT NULL
);

-- 配置文档：每次保存追加一行，revision 即全局配置版本号
CREATE TABLE config_docs (
    revision INTEGER PRIMARY KEY,
    kind TEXT NOT NULL,
    name TEXT NOT NULL,
    body TEXT NOT NULL,
    deleted INTEGER NOT NULL DEFAULT 0,
    author TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX idx_config_docs_key ON config_docs (kind, name, revision);

-- 扫描任务
CREATE TABLE tasks (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL CHECK (kind IN ('full', 'incremental')),
    repo TEXT NOT NULL,
    branch TEXT NOT NULL,
    commit_sha TEXT NOT NULL DEFAULT '',
    base_branch TEXT NOT NULL DEFAULT '',     -- 增量扫描：对比的目标分支
    base_sha TEXT NOT NULL DEFAULT '',
    include_paths TEXT NOT NULL DEFAULT '[]',
    exclude_paths TEXT NOT NULL DEFAULT '[]',
    rulesets TEXT NOT NULL DEFAULT '[]',
    config_revision INTEGER NOT NULL,
    eval_batch TEXT,
    round INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL CHECK (status IN ('pending', 'running', 'success', 'failed', 'cancelled')),
    cancel_requested INTEGER NOT NULL DEFAULT 0,
    error TEXT NOT NULL DEFAULT '',
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT
);
CREATE INDEX idx_tasks_status ON tasks (status, created_at);
CREATE INDEX idx_tasks_batch ON tasks (eval_batch);

CREATE TABLE task_events (
    id INTEGER PRIMARY KEY,
    task_id TEXT NOT NULL REFERENCES tasks (id) ON DELETE CASCADE,
    stage TEXT NOT NULL,
    status TEXT NOT NULL,
    message TEXT NOT NULL DEFAULT '',
    duration REAL,
    created_at TEXT NOT NULL
);
CREATE INDEX idx_task_events_task ON task_events (task_id, id);

-- L1 / L2 原始结果
CREATE TABLE candidates (
    id INTEGER PRIMARY KEY,
    task_id TEXT NOT NULL REFERENCES tasks (id) ON DELETE CASCADE,
    layer TEXT NOT NULL,
    source TEXT NOT NULL,
    topic TEXT NOT NULL,
    rule_id TEXT NOT NULL,
    category TEXT NOT NULL,
    file TEXT NOT NULL,
    line INTEGER NOT NULL,
    method TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL,
    reason TEXT NOT NULL DEFAULT '',
    attrs TEXT NOT NULL DEFAULT '{}',
    fingerprint TEXT NOT NULL DEFAULT ''
);
CREATE INDEX idx_candidates_task ON candidates (task_id);

-- 去重后的问题与 L3 结论
CREATE TABLE issues (
    task_id TEXT NOT NULL REFERENCES tasks (id) ON DELETE CASCADE,
    fingerprint TEXT NOT NULL,
    topic TEXT NOT NULL,
    category TEXT NOT NULL,
    file TEXT NOT NULL,
    line INTEGER NOT NULL,
    method TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL,
    reason TEXT NOT NULL DEFAULT '',
    rule_ids TEXT NOT NULL DEFAULT '[]',
    sources TEXT NOT NULL DEFAULT '[]',
    attrs TEXT NOT NULL DEFAULT '{}',
    verdict TEXT CHECK (verdict IN ('valid', 'uncertain', 'invalid')),
    verdict_reason TEXT NOT NULL DEFAULT '',
    evidence TEXT NOT NULL DEFAULT '[]',
    fix TEXT NOT NULL DEFAULT '',
    verdict_model TEXT NOT NULL DEFAULT '',
    existing INTEGER NOT NULL DEFAULT 0,          -- 增量扫描中，上次全量已报出（存量）
    PRIMARY KEY (task_id, fingerprint)
);

-- 人工结论：按指纹关联，跨轮次、跨版本复用
CREATE TABLE reviews (
    id INTEGER PRIMARY KEY,
    fingerprint TEXT NOT NULL,
    decision TEXT NOT NULL CHECK (decision IN ('confirmed', 'rejected')),
    reason TEXT NOT NULL DEFAULT '',
    comment TEXT NOT NULL DEFAULT '',
    reviewer TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX idx_reviews_fingerprint ON reviews (fingerprint, id);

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

-- @migration 003_topics_scenario
-- 规则集、绑定去掉后，任务直接记录检查主题
ALTER TABLE tasks RENAME COLUMN rulesets TO topics;
-- L3 判为有效时给出的触发场景与后果
ALTER TABLE issues ADD COLUMN scenario TEXT NOT NULL DEFAULT '';

-- @migration 004_issue_readability
-- L3 给出的严重程度；被 L3 改写前的原始标题与说明；合并进来的同一根因问题
ALTER TABLE issues ADD COLUMN severity TEXT CHECK (severity IN ('high', 'medium', 'low'));
ALTER TABLE issues ADD COLUMN original TEXT NOT NULL DEFAULT '{}';
ALTER TABLE issues ADD COLUMN duplicates TEXT NOT NULL DEFAULT '[]';

-- @migration 005_schedule
-- 定时扫描：到了这个时间（UTC）才开始执行；为空表示立即执行
ALTER TABLE tasks ADD COLUMN scheduled_at TEXT;

-- @migration 006_dependencies
-- 源码依赖仓：本次任务用的地址、分支、放置目录与实际 commit
ALTER TABLE tasks ADD COLUMN dependencies TEXT NOT NULL DEFAULT '[]';

-- @migration 007_trigger
-- L3 的严重程度改为触发难度：common = 高发（正常使用就会触发），rare = 偶发（需要特定时序、配置或负载）
ALTER TABLE issues ADD COLUMN trigger TEXT CHECK (trigger IN ('common', 'rare'));
UPDATE issues SET trigger = CASE severity WHEN 'high' THEN 'common' WHEN 'medium' THEN 'rare' END;
ALTER TABLE issues DROP COLUMN severity;
-- @migration 008_levels
-- L3 的触发难度改为等级 C1 致命 / C2 严重 / C3 一般 / C4 提示；存疑和未判出的归入 C4；level_rule 记录覆盖等级的分级规则
ALTER TABLE issues ADD COLUMN level TEXT CHECK (level IN ('C1', 'C2', 'C3', 'C4'));
ALTER TABLE issues ADD COLUMN level_rule TEXT NOT NULL DEFAULT '';
UPDATE issues SET level = CASE
    WHEN verdict = 'valid' AND trigger = 'common' THEN 'C2'
    WHEN verdict = 'valid' THEN 'C3'
    WHEN verdict = 'invalid' THEN NULL
    ELSE 'C4' END;
ALTER TABLE issues DROP COLUMN trigger;
-- @migration 009_task_options
-- 任务选项：跑哪些层、检查主题的版本、L2 切片策略；准备代码后记录扫描范围的规模（供预估耗时）
ALTER TABLE tasks ADD COLUMN layers TEXT NOT NULL DEFAULT 'auto';
ALTER TABLE tasks ADD COLUMN topic_revisions TEXT NOT NULL DEFAULT '{}';
ALTER TABLE tasks ADD COLUMN slicing TEXT NOT NULL DEFAULT '{"strategy": "file", "max_lines": 0}';
ALTER TABLE tasks ADD COLUMN scope TEXT NOT NULL DEFAULT '{}';
-- 配置版本说明（如“精简规则 v2”），建任务选择主题版本时显示
ALTER TABLE config_docs ADD COLUMN note TEXT NOT NULL DEFAULT '';
-- @migration 010_l2_style
-- L2 模式：rules 按规则检查 / free 极简（不给规则，模型自己找主题范围内的所有问题）
ALTER TABLE tasks ADD COLUMN l2_style TEXT NOT NULL DEFAULT 'rules';
-- @migration 011_task_name_models
-- 任务名称（未填时自动生成）；任务选择参与的模型（层 → 模型名列表，空表示全部）
ALTER TABLE tasks ADD COLUMN name TEXT NOT NULL DEFAULT '';
ALTER TABLE tasks ADD COLUMN models TEXT NOT NULL DEFAULT '{}';

-- @migration 012_l2_passes
-- L2 扫描次数（同一批切片独立扫 N 次取合集）；老任务按 1 次
ALTER TABLE tasks ADD COLUMN l2_passes INTEGER NOT NULL DEFAULT 1;

-- @migration 013_l3_batch
-- L3 每次会话最多判别几个问题；老任务按当时固定的 8 个
ALTER TABLE tasks ADD COLUMN l3_batch INTEGER NOT NULL DEFAULT 8;

-- @migration 014_grading_dismiss
-- 定级拆成两项判断：触发难度、影响（等级由程序按矩阵计算）
ALTER TABLE issues ADD COLUMN likelihood TEXT NOT NULL DEFAULT '';
ALTER TABLE issues ADD COLUMN impact TEXT NOT NULL DEFAULT '';
-- 曾被人工驳回：skipped 代码没变、不再报（不送 L3）；changed 代码已改动、照常报出
ALTER TABLE issues ADD COLUMN dismissed TEXT NOT NULL DEFAULT '';
-- 人工结论只在同一代码仓内生效；驳回时记下问题所在文件和代码快照（前后各 2 行去掉空白后的哈希）
ALTER TABLE reviews ADD COLUMN repo TEXT NOT NULL DEFAULT '';
ALTER TABLE reviews ADD COLUMN file TEXT NOT NULL DEFAULT '';
ALTER TABLE reviews ADD COLUMN snippet TEXT NOT NULL DEFAULT '';
-- 旧结论原先跨代码仓共用：给出现过该指纹的每个代码仓各复制一份（保持先后顺序），再删掉没有代码仓的
INSERT INTO reviews (fingerprint, decision, reason, comment, reviewer, created_at, repo)
    SELECT r.fingerprint, r.decision, r.reason, r.comment, r.reviewer, r.created_at, x.repo
    FROM reviews r
    JOIN (SELECT DISTINCT i.fingerprint, t.repo FROM issues i JOIN tasks t ON t.id = i.task_id) x
        ON x.fingerprint = r.fingerprint
    WHERE r.repo = '' ORDER BY r.id, x.repo;
DELETE FROM reviews WHERE repo = '';
DROP INDEX idx_reviews_fingerprint;
CREATE INDEX idx_reviews_repo ON reviews (repo, fingerprint, id);

-- @migration 015_queue_key
-- 排队顺序：数字小的先执行。默认为开始时间（定时任务为定时时间，否则为创建时间）的秒数，插队时调整
ALTER TABLE tasks ADD COLUMN queue_key REAL NOT NULL DEFAULT 0;
UPDATE tasks SET queue_key = COALESCE((julianday(COALESCE(scheduled_at, created_at)) - 2440587.5) * 86400, 0)
    + round * 0.001;

-- @migration 016_l2_styles
-- 每个检查主题单独选 L2 模式（主题 → free / rules）；没有的主题用 l2_style
ALTER TABLE tasks ADD COLUMN l2_styles TEXT NOT NULL DEFAULT '{}';
