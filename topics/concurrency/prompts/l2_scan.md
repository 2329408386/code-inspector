请检查下面的代码中是否存在以下{{ topic_title }}问题。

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

## 工具已报出的问题（可作为线索，不必重复）
{% for c in hints %}
- 第 {{ c.line }} 行：{{ c.title }}
{% endfor %}
{% endif %}

## 代码：{{ file }}
```{{ language }}
{{ code }}
```

## 要求
- 宁多勿漏：只要存在现实可能就报告，后续会有专门的复核环节。
- 只报告符合上述规则的问题，rule_id 必须是上面列出的规则 id。
- 行号使用代码左侧标注的行号。

{{ output_format }}
