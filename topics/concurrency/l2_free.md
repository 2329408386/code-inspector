找出下面这段 {{ language }} 代码中所有可能的{{ topic_title }}问题。
{% if focus %}
范围：{{ focus }}。
{% endif %}
尽量找全：真实运行中可能出错的都报出来，拿不准的也报，后续会有人复核。明显不会出问题的不报。
{% if hints %}

静态分析工具在本文件报过这些位置（仅供参考）：
{% for h in hints %}
- 第 {{ h.line }} 行：{{ h.title }}
{% endfor %}
{% endif %}

文件：{{ file }}
```{{ language }}
{{ code }}
```

{{ output_format }}
