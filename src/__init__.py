"""code-inspector 后端。依赖方向：api → engine → model / util（model 与 util 不依赖 engine、api）。

api/  HTTP 接口（统一前缀 /api），只做参数校验、权限检查和调用，不含业务逻辑
  deps.py      公共依赖：取运行时、CurrentUser（需要登录）、AdminUser（需要管理员）
  auth.py      登录、退出、当前用户；用户管理（新建、改角色、停用、重置密码）
  configs.py   配置中心：所有配置类型共用一套接口，每次保存生成新的全局配置版本；YAML 导入导出；模型路由健康状态
  tasks.py     扫描任务：新建（全量 / 增量，可用扫描模板）、取消、详情、问题列表；人工判断（按指纹记录结论）
  evals.py     评测：同一 commit、同一配置版本重复执行 N 轮，返回一致性、有效性、成本与 L4 建议

engine/  业务逻辑：扫描流水线、L1 工具、任务执行与训练面
  runtime.py   运行时：组装存储与模型路由池，工作线程领取排队任务；PipelineRunner 按顺序执行阶段并记录事件
  context.py   流水线上下文（任务、配置快照、文件、候选、问题……）与阶段接口 Stage.run(ctx) -> str
  prepare.py   准备代码：镜像 clone、检出 worktree、按包含 / 排除目录生成范围；增量时取改动文件并补上调用方
  l1_scan.py   L1 工具扫描：按绑定把规则分发给各工具，先构建（Infer 接管构建，产物给 SpotBugs 复用）
  tools.py     L1 工具适配器：Semgrep、PMD、SpotBugs、Infer，统一解析 SARIF / 报告并还原文件路径
  slicing.py   代码切片：按主题的预筛关键字跳过无关文件，把源文件切成适合一次 LLM 调用的片段
  l2_scan.py   L2 LLM 直扫：切片 + 规则渲染提示词，并发调用模型，解析固定格式的输出
  dedup.py     归一去重：指纹 = 主题 + 类别 + 文件 + 方法 + 指定 attrs；增量扫描标记上次全量已报出的存量问题
  l3_judge.py  L3 有效性判别：Agent 在只读 worktree 中逐条取证，给出有效 / 存疑 / 无效、证据与修改建议
  evaluation.py 训练面：创建重复执行的评测批次，计算一致性、规则有效率、L3 准确率，生成 L4 建议

model/  数据：数据模型与持久化
  topic.py     检查主题、L1 / L2 规则、规则集
  config.py    配置类型（代码仓、绑定、扫描模板、模型路由）、配置快照与绑定解析（文件 → 适用规则）
  task.py      扫描任务、候选问题、去重后的问题
  store.py     SQLite 存储：用户与会话、配置文档（追加式版本）、任务与事件、问题与人工结论、模型调用记录
  schema.sql   表结构，按 “-- @migration 名称” 分节，启动时执行未执行过的节
  seed.py      首次启动时把 topics/ 下的内置检查主题导入配置中心

util/  公共实现：与具体业务无关，可单独使用
  settings.py  读取 config/config.json；把 tools/ 下的工具加入 PATH；时间与 id
  install.py   下载 JDK、Maven、PMD、SpotBugs、Infer、codex、opencode 到 tools/（./run.sh 调用）
  git.py       镜像 clone、worktree、改动文件、合并基点；可选的 codegraph 索引
  llm.py       模型路由池（并发槽位、失败切换、冷却）、OpenAI 兼容对话接口、JSON 输出解析、提示词渲染
  agent.py     codex / opencode 执行引擎：只读沙箱、流式解析事件与 token、超时与取消
  lang.py      语言切片器（目前是 Java）：按类 / 方法切片、定位某行所在方法、列出声明的类型名
  yamlio.py    YAML 读写（多行文本用块格式，便于网页编辑）
"""
