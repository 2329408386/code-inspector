"""提示词模板渲染。主题提示词是 Jinja2 模板，变量由平台固定提供。"""
from __future__ import annotations

from jinja2 import Environment, StrictUndefined

_env = Environment(undefined=StrictUndefined, autoescape=False, trim_blocks=True, lstrip_blocks=True,
                   keep_trailing_newline=True)


def render(template: str, **variables) -> str:
    return _env.from_string(template).render(**variables)
