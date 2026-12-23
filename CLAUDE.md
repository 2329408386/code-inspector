# code-inspector

面向特定问题类型（当前是多线程）的代码检视平台：L1 工具扫描 + L2 LLM 直扫尽量找全，
L3 Agent 判别有效性，人工最终判断，训练面用重复执行看一致性、用人工结论看有效性。

远程仓库：`git@github.com:2329408386/code-inspector.git`。每次改完直接提交并推送到 origin。

## 运行

所有依赖都在项目目录内，整个目录可以拷到任何位置直接运行；系统只需要 bash、curl、tar、git。

```bash
./run.sh              # 下载缺少的依赖后启动服务（默认 :8090）；首次启动生成 config/config.json
./run.sh setup        # 只下载依赖并列出版本
./run.sh test -q      # 运行测试；test/test_tools.py 会真实运行 L1 工具
```

- `tools/`（不入库）：uv、Python（uv 管理）、JDK 17、Maven、PMD、SpotBugs、Infer、codex、opencode，
  版本固定在 `src/util/install.py`。删掉某个工具的目录后重新 `./run.sh setup` 即可升级。
- `.venv/`：Python 依赖（含 Semgrep），由 `uv sync` 按 `pyproject.toml` / `uv.lock` 安装；目录移动后 uv 会自动重建。
- `data/`：SQLite 数据库、代码仓镜像、worktree、每个任务的中间文件；`logs/`：日志，每天切分、保留 14 天。

## 配置

- 只有 `config/config.json`（不用环境变量、不用 .env），不入库；首次启动从 `config.example.json` 生成并填入随机管理员密码。
  - `admin`：没有任何用户时用它创建第一个管理员，之后在“用户”页面管理。
  - `llm`：L2 的默认网关；`keys`：模型路由引用的密钥（名称 → 密钥）。
  - `workers`：同时执行的任务数；`codegraph`：L3 前是否建 codegraph 索引。
- 规则、主题、代码仓、绑定、模型路由等业务配置都在网页的配置中心，带版本；调优常量放在使用它的模块顶部。

## 结构

`main.py` 是入口（日志、FastAPI、后台线程、静态页面）。`src/` 下分四个包，每个文件的职责见 `src/__init__.py`：

- `src/api/`：HTTP 接口，按资源分文件，只做校验、权限和调用。
- `src/engine/`：业务逻辑。流水线每个阶段一个文件（prepare → l1_scan → slicing → l2_scan → dedup → l3_judge），
  阶段顺序在 `runtime.default_stages()`；`tools.py` 是 L1 工具适配器；`evaluation.py` 是训练面。
- `src/model/`：数据模型与 SQLite 存储；改表在 `schema.sql` 末尾追加一节 `-- @migration 名称`，已发布的不改。
- `src/util/`：与业务无关的公共实现：配置读取、工具下载、git、模型调用、Agent、语言切片、YAML。

依赖方向：api → engine → model / util，model 与 util 不依赖 engine、api。
其它目录：`web/` 原生 JS 前端（无构建步骤）；`topics/<主题>/` 内置检查主题，首次启动导入配置中心；`test/` 测试。

## 约定

- 流水线不认识具体问题类型。新增一类问题 = 新增一个主题（规则 + 提示词），不改代码。
- L2 / L3 的输出格式由平台固定，主题特有字段放 `attrs`，由主题的 `attrs` 声明。
- L1 与 L2 规则通过 `category` 对齐，去重指纹 = 主题 + 类别 + 文件 + 方法 + 主题指定的 attrs 字段。
- 配置每次保存都追加新版本，任务记录创建时的配置版本，全程使用该版本的快照。
- 接口权限：`CurrentUser` 需要登录，`AdminUser` 需要管理员。依赖版本全部 `==` 固定；注释、文档、提交信息用中文。

## 模型

- 模型路由是配置中心的一种配置（类型 model）：engine 为 chat 的给 L2，codex / opencode 的给 L3。
  未配置时兜底：L2 用 config.json 的 `llm`，L3 用本机 codex（~/.codex 的登录与配置）。
- 密钥不进配置库：路由的 `key` 是 config.json 中 `keys` 的名称（小写短名，像真实密钥的值会被拒绝）。
- 失败自动切换路由，连续失败的路由冷却 5 分钟（`src/util/llm.py`，状态只在内存中）。
- 每次调用的 token 与耗时写入 model_calls，供任务详情和 L4 统计。

## 待实现

- 增量扫描目前由控制台 / 接口创建；MR webhook 触发与把结果评论回 MR 尚未接入。
- SpotBugs 未加入依赖库 auxclasspath；Infer 要求单条编译命令且 Maven 不能用 -o。
