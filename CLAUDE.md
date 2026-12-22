# code-inspector

面向特定问题类型（当前是多线程）的代码检视平台：L1 工具扫描 + L2 LLM 直扫尽量找全，
L3 Agent 判别有效性，人工最终判断，训练面用重复执行看一致性、用人工结论看有效性。

## 运行

```bash
cp .env.example .env              # 填写初始管理员密码、模型网关
./run.sh                          # 默认端口 8090，可用 PORT 覆盖；PATH 中加入 .venv 与 .tools 的工具
scripts/install-tools.sh          # 安装 L1 工具：JDK 17 + Maven（apt）、Semgrep、PMD、SpotBugs、Infer
.venv/bin/python -m pytest -q     # tests/test_tools_real.py 会真实运行 L1 工具，未安装的自动跳过
```

## 结构

- `app/domain/`：纯数据模型。`topic.py` 检查主题与规则；`config.py` 配置类型与快照（绑定解析）。
- `app/storage/`：SQLite 访问，每次操作一个短连接；表结构在 `migrations/*.sql`，只追加新文件，不改旧文件。
- `app/pipeline/`：流水线阶段，每个阶段一个文件，实现 `Stage.run(ctx) -> str`；顺序在 `runner.default_stages()`。
- `app/tools/`：L1 工具适配器，`@register` 注册并在 `tools/__init__.py` 导入。
- `app/languages/`：语言切片器，同上。
- `app/api/`：接口；`deps.py` 中的 `CurrentUser` 表示需要登录，`AdminUser` 表示需要管理员。
- `app/static/`：原生 JS 前端，无构建步骤；每个页面是 `pages/` 下的一个 ES 模块。
- `topics/<主题>/`：内置检查主题，首次启动导入配置中心，之后以网页配置为准。

## 约定

- 流水线不认识具体问题类型。新增一类问题 = 新增一个主题（规则 + 提示词），不改代码。
- L2 / L3 的输出格式由平台固定，主题特有字段放 `attrs`，由主题的 `attrs` 声明。
- L1 与 L2 规则通过 `category` 对齐，去重指纹 = 主题 + 类别 + 文件 + 方法 + 主题指定的 attrs 字段。
- 配置每次保存都追加新版本，任务记录创建时的配置版本，全程使用该版本的快照。
- 部署参数放 `settings.py`（环境变量前缀 `INSPECTOR_`）；调优常量放在使用它的模块顶部。

## 模型

- 模型路由是配置中心的一种配置（类型 model）：engine 为 chat 的给 L2，codex / opencode 的给 L3。
  未配置时兜底：L2 用 `INSPECTOR_LLM_*`，L3 用本机 codex（~/.codex 的配置）。
- 密钥不进配置库：路由的 api_key_env 指向 .env 中以 `INSPECTOR_KEY_` 开头的变量。
- 失败自动切换路由，连续失败的路由冷却 5 分钟（`llm/registry.py`，状态只在内存中）。
- 每次调用的 token 与耗时写入 model_calls，供任务详情和 L4 统计。

## 待实现

- 增量扫描目前由控制台 / 接口创建；MR webhook 触发与把结果评论回 MR 尚未接入。
- SpotBugs 未加入依赖库 auxclasspath；Infer 要求单条编译命令且 Maven 不能用 -o。
