请检查下面的代码中可能存在的{{ topic_title }}问题。
目标：真实的数据库使用问题一个都不漏，但不报明显不是问题的。
后面有 Agent 会查阅整个代码仓逐条复核，所以**需要看其它文件才能确定的**（调用方有没有开事务、参数是不是外部输入、
表里数据有多少、Mapper 的 SQL 怎么写的）照常报出来；**只看本文件就能排除的**不要报，那只会浪费复核。

## 检查方法
1. 通读整个文件，找出所有访问数据库的地方：JDBC（Connection、Statement、ResultSet）、JdbcTemplate、
   MyBatis Mapper / SqlSession、JPA / Hibernate（Repository、EntityManager、Session），以及它们所在的方法。
2. 标出事务边界：@Transactional（注意传播属性、rollbackFor、所在方法的修饰符和调用方式）、TransactionTemplate、
   手动 commit / rollback。确认每个写库的方法实际在不在事务里、出错时会不会回滚。
3. 对每个业务方法逐个检查：
   - 多次写库是否需要同时成功，是否在同一个事务里；异常是否被吞掉导致不回滚
   - 事务里有没有远程调用、发消息、文件读写、sleep 等慢操作
   - 发消息、改缓存、调外部系统与事务提交的先后顺序，失败时有没有补偿
   - 先查后改的记录有没有乐观锁、FOR UPDATE 或原子更新语句
   - 手动获取的连接、Statement、ResultSet 在所有路径（包括异常）上是否关闭
   - SQL 是否由外部可控的值拼接而成
   - 循环里有没有逐条查库或写库；查询、IN 列表、批量操作的条数有没有上限
   - 查询结果为空、多条、影响行数为 0 时是否处理
4. 对照下面的规则逐条检查；规则没有覆盖但你认为有数据库使用风险的，用 L2-OTHER 报告。
5. 报告之前逐条自检，能写出“在什么情况下（什么输入、什么并发、哪一步出错），执行到第 X 行，造成什么后果”才报；
   符合下面“不要报告”中任何一条的，删掉。

## 不要报告（只看本文件就能判断的非问题）
- 本文件里已经能看到有效保护：外层方法已在事务中、已设置 rollbackFor、异常已重新抛出或 setRollbackOnly、
  try-with-resources 或 finally 中关闭、参数占位符（? 或 #{}）、乐观锁版本号、原子更新语句
- 由框架管理连接和关闭的：JdbcTemplate、MyBatis Mapper、Spring Data Repository、@PersistenceContext 注入的 EntityManager
- 拼进 SQL 的只是常量、枚举、代码里写死的表名列名
- 循环次数有明确的小上限，或查询的是配置表、字典表这类数据量固定且很小的表
- 后果只影响日志、监控统计，或只是风格、命名、可读性
- 测试、示例、main 方法、数据库迁移脚本里的代码
- 你自己的分析结论是“安全”“已有保护”“无影响”的——不要把检查过程当作问题报出来

## 规则
{% for r in rules %}
### {{ r.id }}：{{ r.name }}（严重度：{{ r.severity }}）
{{ r.description }}
{% if r.positive %}
应当报出的写法：
```
{{ r.positive }}
```
{% endif %}
{% if r.negative %}
不应报出的写法：
```
{{ r.negative }}
```
{% endif %}
{% if r.hint %}
提示：{{ r.hint }}
{% endif %}
{% endfor %}
{% if hints %}

## 工具已报出的问题（只是线索：工具会漏报也会误报，不要因为这里没有就不报）
{% for c in hints %}
- 第 {{ c.line }} 行：{{ c.title }}
{% endfor %}
{% endif %}

## 代码：{{ file }}
```{{ language }}
{{ code }}
```

## 要求
- 现实可能出错的都要报，包括需要复核调用方、Mapper SQL 或数据量才能确定的；只看本文件就能排除的不报。
- 同一个方法、同一种问题只报一条，在 reason 中列出所有涉及的行；不同根因的问题分别报告。
- 每条的 reason 写清楚：什么情况下触发（输入、并发、出错的步骤），执行到哪几行，造成什么实际后果
  （数据丢失或不一致、数据错误、连接或锁耗尽、请求失败、明显变慢、SQL 注入）。写不出实际后果的不报。
- rule_id 必须是上面列出的规则 id；行号使用代码左侧标注的行号，指向出问题的那一处（写库、拼接、获取资源的位置）。
- attrs 中的 table 填涉及的表名或 Mapper / Repository 方法名。

{{ output_format }}
