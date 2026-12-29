# code-inspector

面向特定问题类型（当前是多线程）的代码检视平台：L1 工具扫描 + L2 LLM 直扫尽量找全，
L3 Agent 判别有效性，人工最终判断，训练面用重复执行看一致性、用人工结论看有效性。

远程仓库：`git@github.com:2329408386/code-inspector.git`。每次改完直接提交并推送到 origin。

## 运行

所有依赖都在项目目录内，整个目录可以拷到任何位置直接运行；系统只需要 bash、curl、tar、git。

```bash
./run.sh              # 后台启动（nohup + setsid，关掉终端照常运行，默认 :8090），日志 logs/service.out
./run.sh stop|restart|status   # 停止 / 重启 / 查看后台服务（PID 记在 logs/service.pid）
./run.sh run          # 前台运行：下载缺少的依赖后启动；首次启动生成 config/config.json
./run.sh setup        # 只下载依赖并列出版本
./run.sh test -q      # 运行测试；test/test_tools.py 会真实运行 L1 工具
./run.sh lint         # 检查 Python 代码格式（ruff，规则在 pyproject.toml）
```

- `tools/`（不入库）：uv、Python（uv 管理）、JDK 17、Maven、PMD、SpotBugs，
  版本固定在 `src/util/install.py`。删掉某个工具的目录后重新 `./run.sh setup` 即可升级。
- codex / opencode 不放在 tools/，直接用系统安装的版本和它们自己的登录配置（如 ~/.codex）。
- `.venv/`：Python 依赖（含 Semgrep），由 `uv sync` 按 `pyproject.toml` / `uv.lock` 安装；目录移动后 uv 会自动重建。
- `data/`：SQLite 数据库、代码仓镜像、导入的代码（uploads/）、worktree、每个任务的中间文件；`logs/`：日志，每天切分、保留 14 天。

## 配置

- `config/config.json` 只有 `port`、`admin`（没有任何用户时用它创建第一个管理员）、`keep_runs_days`
  （已结束任务在 data/runs 下的中间文件保留天数，默认 30，0 不清理；后台每小时清理一次）和导入代码的上限
  `max_upload_mb`（解压后，默认 500）、`max_upload_files`（默认 50000），不入库、不用环境变量；
  首次启动从 `config.example.json` 生成并填入随机管理员密码。
- 业务配置都在网页的配置中心（表单编辑，带版本），只有三类：
  - 代码仓：地址、默认分支、编译命令、源码依赖仓（地址、分支、放置目录）、默认检查主题、默认扫描 / 排除目录。新建任务时带出，可临时修改（依赖仓可改分支）。
    任务目录布局：data/worktrees/<任务>/<代码仓名>/ 是项目根目录，依赖仓按放置目录相对它检出（可以是 ../xxx 同级目录），不进入扫描范围。
    代码来源可以是 Git 地址，也可以是导入的代码（上传压缩包或选目录）：存成 data/uploads/<编号>.git 本地裸仓库，
    地址写作 `upload:<编号>`，每次导入在 master 上提交一个版本，之后与 Git 地址走同样的流程（建任务时选版本代替分支）。
    依赖仓同样可以导入。代码仓和主题可复制，复制代码仓时导入的代码另存一份；删除代码仓时没有别处在用的导入代码一并删除。
  - 检查主题：L1 / L2 规则（在主题内启用 / 停用）、预筛关键字、驳回原因、提示词、等级定义（C1–C4）与分级规则。
    每次保存是一个版本（可写版本说明），建任务时每个主题可选历史版本；规则可导入导出（导入格式不对时由 L2 模型改写后预览）。
  - 模型：用于 L2 / L3、类型（codex / opencode / OpenAI 兼容接口）、网关、api_key（存服务端，接口不返回，留空不修改）。
- 调优常量（并发、批大小、超时、抽查比例）放在使用它的模块顶部。

## 结构

`main.py` 是入口（日志、FastAPI、后台线程、静态页面）。`src/` 下分四个包，每个文件的职责见 `src/__init__.py`：

- `src/api/`：HTTP 接口，按资源分文件，只做校验、权限和调用。
- `src/engine/`：业务逻辑。流水线每个阶段一个文件（prepare → l1_scan → slicing → l2_scan → dedup → l3_judge），
  阶段顺序在 `runtime.default_stages()`；`tools.py` 是 L1 工具适配器；`evaluation.py` 是训练面（纯计算）。
  L2、L3 调模型都走 `context.ask()`（分派 chat / Agent、模型池分配、输出不合法重试一次、记录成本），
  合法的结果按“log_name + 提示词”缓存在 data/runs/<任务>/<层>/cache/：服务重启后中断的任务从头重跑，已完成的调用直接复用；
  chat 用流式请求（长请求不因连接空闲被网关断开，也兼容直接返回 JSON 的网关）。测试里给 `L2Stage(call)` / `L3Stage(call)` 传假的 `invoke` 即可。
- `src/model/`：数据模型与 SQLite 存储；改表在 `schema.sql` 末尾追加一节 `-- @migration 名称`，已发布的不改。
- `src/util/`：与业务无关的公共实现：配置读取、工具下载、git、模型调用、Agent、语言支持（定位方法、类型名）。

依赖方向：api → engine → model / util，model 与 util 不依赖 engine、api。
其它目录：`web/` 原生 JS 前端（无构建步骤；`lib.js` 公共部件与页面结构，`tasks.js` 任务列表与共用的状态 / 操作，
`taskform.js` 新建扫描 / 评测表单，`taskdetail.js` 任务详情与阶段漏斗，`chart.js` SVG 折线图，`ruleboard.js` 统计页的规则图与维度对比，`findings.js` 任务页的原始候选 / 去重 / 导出弹窗，`guide.js` 使用说明（截图与标注位置在 `web/guide/`，界面改动后用 `node docs/guide-shots.mjs` 重新截图）与内嵌的设计文档，样式全在 `style.css`）；`topics/<主题>/` 内置检查主题，首次启动导入配置中心；`test/` 测试。

## 约定

- 流水线不认识具体问题类型。新增一类问题 = 新增一个主题（规则 + 提示词），不改代码。
- L2 / L3 的输出格式由平台固定，主题特有字段放 `attrs`，由主题的 `attrs` 声明。
- L3 为每个问题改写中文标题和说明（原文存 `original`）；有效的只判断触发难度（`likelihood`）和影响（`impact`），
  等级由 `topic.grade` 按矩阵算出 C1–C4（缺触发场景 / 证据的为 C4），主题的 `levels` 只是说明文字，
  再由主题的 `level_rules`（类别、规则 id、关键字、路径；字段间 AND、字段内 OR）覆盖，命中的记在 `level_rule`；
  同一批中认定为同一根因的合并（`duplicates`）。L3 按“文件 + 主题”分批（各用自己主题的提示词）；判完后，不同主题
  报在同一位置（同一文件、行号相差 ≤ `CROSS_TOPIC_LINES`）的有效问题合并（`merge_across_topics`，保留等级高的，
  其余记入 `duplicates` 并带 topic）。任务统计 `stats.topics` 按主题给出发现、L3 拦截、有效、被合并、最终问题数。
- 任务选项：检视层 `layers`（auto 按主题有没有对应规则 / both / l1 / l2，不跑的阶段记为跳过）、主题版本 `topic_revisions`、
  L2 模式按主题选（`l2_styles`，没有的主题用 `l2_style`，取值用 `Task.style(主题)`；free 极简：不给规则，模型从主题类别中选 category，规则 id 记为 L2-FREE:类别；rules 按规则。
  实测极简的一致性和检出都最好，表单和接口都默认极简；老任务迁移为 rules）、L2 切片 `slicing`（file 整文件 / split 大文件拆分 / methods 按方法组 / merge 小文件合并，拆分的片带类的骨架和原行号，
  合并的片由模型在输出中标出 file）、L2 扫描次数 `l2_passes`（1–5，接口默认 2；同样的调用独立做 N 遍，结果在去重阶段按指纹合并，即取合集）、
  L3 每批问题数 `l3_batch`（1–8，接口默认 4；老任务 8）、
  任务名称 `name`（留空自动生成）、参与的模型 `models`（层 → 模型名，空表示该层全部；`Context.routes` 按它过滤）。
  准备代码后记录扫描规模 `scope`，供预估耗时（`engine/estimate.py`）。L2 / L3 阶段执行期间 `ModelPool.attach` 记录任务在用哪些模型，
  配置中心经 `/api/configs/model-activity` 显示每个模型在支撑几个任务。
- 超时按模型的 `timeout_minutes`（默认 30）。Agent 执行过命令后超时抛 `ModelTimeout`：不换 key、不计冷却，L3 把这批拆成两半各重试一次
  （只拆一次），L2 按普通失败换模型；一条命令都没执行就超时按 `ModelUnavailable` 处理。L3 的“不重复查阅”要求由平台固定拼在输出格式前；不限制查阅数量，以免漏掉调用链长的问题。
- L1 与 L2 规则通过 `category` 对齐，去重指纹 = 主题 + 类别 + 文件 + 方法 + 主题指定的 attrs 字段。
- 配置每次保存都追加新版本，任务记录创建时的配置版本，全程使用该版本的快照。
- 接口权限：`CurrentUser` 需要登录，`AdminUser` 需要管理员。依赖版本全部 `==` 固定；注释、文档、提交信息用中文。
- 代码格式：Python 与 JS 每行不超过 120 字符，Python 提交前 `./run.sh lint` 无告警；导入放文件开头（测试也一样）。
  前端不引入构建工具和格式化依赖；一个语句写不下时按参数折行，不在一行里写多条语句。
- 测试按被测部分分文件：test_api（接口）、test_pipeline（流水线，假模型）、test_engine（引擎单元）、
  test_util（公共实现）、test_upload（导入代码与复制）、test_tools（真实运行 L1 工具）；多个文件共用的数据放 conftest.py。

## 目标与统计

- L1、L2 尽量多发现（宁多勿漏）；L2 只看本文件就能排除的非问题不报，减少 L3 的无效复核；L3 尽量拦截非问题，只把有效且说得清触发场景的问题交给用户。
- 问题分组（`store.group`）：C1 致命 / C2 严重 / C3 一般 / C4 提示（含判别失败）/ 已拦截（invalid）/ 存量（增量扫描）/
  已驳回（`dismissed`：同一代码仓中最近一次被人工驳回，且驳回时那几行代码的快照还在，不送 L3、不计入有效率）。
  人工结论按“代码仓 + 指纹”记录；驳回必须选原因、写理由（至少 5 个字），代码改动后（快照找不到）重新报出。
  人工介入的只有 C1、C2，有效率按 C1、C2 计。已拦截的按指纹抽查约 10%（`SAMPLE_PERCENT`），人工复核用来统计误拦截。
- 阶段漏斗与按规则统计在 `evaluation.funnel` / `rule_stats`，任务详情和“统计”页共用；`evaluation.compare` 按切片策略 /
  主题版本 / 检视层对比稳定性（评测批次内一致性）、拦截率、误报率、问题密度与耗时。

## 模型

- 配置中心的“模型”：每个只用于 L2 或 L3 其中一层（旧配置启动时由 `seed.migrate_models` 拆分）；
  chat（OpenAI 兼容接口）只能用于 L2，L3 必须是 codex / opencode。一个都没配时，L2、L3 都用本机 codex（~/.codex 的登录与配置）。
- 模型全局共用，不按代码仓绑定。同一层有多个时（`ModelPool.call`）：按优先级（数字小的优先，同级按名称）
  选并发没满的，满了溢出到下一个；调用失败换下一个；连续失败 2 次的冷却 5 分钟（状态只在内存中）。
- 每个 key 有忙时、闲时两个并发（默认 2 / 4）；忙时为周一至周五 9~21 点、周六 9~18 点（`config.BUSY_HOURS`，
  服务器本地时间），到点自动切换。同一时间只执行一个任务（一个工作线程），其余排队。
- 排队顺序：`tasks.queue_key` 小的先执行（默认为开始时间的秒数）；插队（`TaskStore.move`）只在排队中的任务之间
  重新分配这组键。任务列表默认按执行顺序：执行中、排队中、定时未到的在前，其余按创建时间。
- 停止任务（`Runtime.cancel`）：写取消标记并置位内存中的取消信号；所有子进程走 `util/proc.run`（取消即杀进程组），
  chat 调用在后台线程等网关、取消即放弃，模型池排队的调用被 `wake` 唤醒后退出。新增长耗时操作要接 `ctx.cancelled`。
- 配置中心可“测试连接”（`Runtime.probe_model`），用表单当前内容发一条最简单的请求。
- codex / opencode 用系统安装的；`use_tools()` 会把 ~/.opencode/bin、~/.local/bin、npm 全局目录、
  nvm 的 node 目录加到 PATH 末尾，这样服务不从交互式 shell 启动也能找到。
- 每次调用的 token 与耗时写入 model_calls，供任务详情和 L4 统计。

## 待实现

- 增量扫描目前由控制台 / 接口创建；MR webhook 触发与把结果评论回 MR 尚未接入。
- SpotBugs 未加入依赖库 auxclasspath。
