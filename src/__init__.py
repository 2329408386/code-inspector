"""code-inspector 后端。依赖方向：api → engine → model / util（model 与 util 不依赖 engine、api）。

api/  HTTP 接口（统一前缀 /api），只做参数校验、权限检查和调用，不含业务逻辑
  deps.py      公共依赖：取运行时、CurrentUser（需要登录）、AdminUser（需要管理员）
  auth.py      登录、退出、当前用户；用户管理（新建、改角色、停用、重置密码）
  configs.py   配置中心：代码仓、检查主题、模型共用一套接口，每次保存生成新的全局配置版本；模型可配多个 key（各自并发），密钥不返回；模型测试连接（每个 key 一个结果）与健康状态
  tasks.py     扫描任务：新建（全量 / 增量，默认值取自代码仓）、停止、删除、详情（阶段漏斗）、问题列表；人工判断（按指纹记录结论）
  stats.py     统计：最近若干次扫描的阶段漏斗、按规则统计、模型成本
  evals.py     评测：创建批次（同一 commit、同一配置版本的 N 个任务），返回一致性、有效性、成本与 L4 建议

engine/  业务逻辑：扫描流水线、L1 工具、任务执行与训练面
  runtime.py   运行时：组装存储与模型路由池，工作线程领取排队任务；PipelineRunner 按顺序执行阶段并记录事件
  context.py   流水线上下文（任务、配置快照、文件、候选、问题……）、阶段接口 Stage.run(ctx) -> str；
               各层共用的模型调用 ask()：按引擎分派（chat / Agent）、经模型池分配、输出不合法重试一次、记录成本
  prepare.py   准备代码：镜像 clone、检出 worktree、按包含 / 排除目录生成范围；增量时取改动文件并补上调用方
  l1_scan.py   L1 工具扫描：把任务所选主题中启用的规则分发给各工具；需要字节码的工具先执行一次编译命令
  tools.py     L1 工具适配器：Semgrep、PMD、SpotBugs、Infer（编译后用 javac 采集），统一解析 SARIF / 报告并还原文件路径；
               Infer、SpotBugs 的原文解析出字段与读写方法，转成中文标题和说明
  slicing.py   代码切片：一个文件一片（带行号），按主题的预筛关键字跳过无关文件
  l2_scan.py   L2 LLM 直扫：切片 + 规则渲染提示词，并发调用模型（chat 或 codex / opencode Agent），尽量多发现
  dedup.py     归一去重：指纹 = 主题 + 类别 + 文件 + 方法 + 指定 attrs；增量扫描标记上次全量已报出的存量问题
  l3_judge.py  L3 有效性判别：Agent 在只读 worktree 中逐条取证、拦截非问题；有效必须给出触发场景和严重程度；
               改写中文标题与说明（原文保留）；合并同一根因的问题
  evaluation.py 统计与训练面（纯计算）：阶段漏斗、按规则统计；评测的一致性、L3 准确率、L4 建议

model/  数据：数据模型与持久化
  topic.py     检查主题、L1 / L2 规则（公共字段在 Rule；规则在主题内启用 / 停用）
  config.py    配置类型（代码仓、检查主题、模型）、配置快照（任务所选主题的启用规则、某层可用的模型）
  task.py      扫描任务、候选问题、去重后的问题（含 L3 结论与触发场景）
  store.py     SQLite 存储：用户与会话、配置文档（追加式版本）、任务与事件、问题与人工结论（交给用户 / 存疑 / 拦截 / 抽查）、模型调用记录
  schema.sql   表结构，按 “-- @migration 名称” 分节，启动时执行未执行过的节
  seed.py      把 topics/ 下的内置检查主题导入配置中心；没被人改过的随版本自动更新

util/  公共实现：与具体业务无关，可单独使用
  settings.py  读取 config/config.json（端口、初始管理员）；把 tools/ 下的工具加入 PATH；时间与 id
  install.py   下载 JDK、Maven、PMD、SpotBugs、Infer 到 tools/（./run.sh 调用）；codex / opencode 用系统的
  git.py       镜像 clone、worktree、改动文件、合并基点；codegraph 索引（装了 codegraph 时 L3 使用）
  llm.py       模型池（以“模型 × key”为单位按优先级和每个 key 的并发分配、均匀分摊、失败切换、按 key 冷却）、OpenAI 兼容对话接口、调用结果 Reply、JSON 解析、提示词渲染
  agent.py     codex / opencode 执行引擎：只读沙箱、流式解析事件与 token、超时与取消
  lang.py      语言支持（目前是 Java）：定位某行所在方法（去重指纹）、列出声明的类型名（增量扫描找调用方）
"""
