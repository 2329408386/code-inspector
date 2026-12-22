下面是静态扫描在 {{ file }} 中报出的疑似{{ topic_title }}问题。请在当前代码仓中自主查阅代码（只读，可用 git、grep 等命令），逐条判断是否真实存在。
{% if codegraph %}
代码仓已建 codegraph 索引，可用它查调用方和调用链。
{% endif %}

## 判别步骤
1. 并发可达：这段代码能否被多个线程同时执行？查找线程池、定时任务、请求线程、消息监听、单例 Bean 等入口。
   注意 Spring 的 @Scheduled 默认单线程执行；@Async、线程池提交、Web 请求处理是多线程。
2. 对象共享：涉及的字段或对象是否真的跨线程共享？排除局部变量、ThreadLocal、不可变对象、原型作用域 Bean。
3. 已有保护：调用方是否已持有同一把锁？是否使用了并发容器、原子操作？是否只在初始化阶段写入、之后只读？
4. 尝试反驳：找到任意一条有效保护或条件不成立，即判为无效，并在 evidence 中写明依据的位置。
5. 无法确认时判为存疑，不要猜测。

## 待判别的问题
{% for c in candidates %}
- [{{ c.fingerprint }}] 第 {{ c.line }} 行{% if c.method %}（{{ c.method }}）{% endif %}：{{ c.title }}
  {{ c.reason }}{% if c.attrs.get('field') %}；涉及字段：{{ c.attrs['field'] }}{% endif %}

  来源：{{ c.sources | join('、') }}；规则：{{ c.rule_ids | join('、') }}
{% endfor %}

{{ output_format }}
