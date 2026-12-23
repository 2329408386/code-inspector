"""YAML 读写：多行文本（规则全文、提示词）用块格式输出，便于在网页上编辑。"""
from __future__ import annotations

import yaml


class _Dumper(yaml.SafeDumper):
    pass


# 多行文本（规则全文、提示词）用块格式输出，便于在网页上编辑
_Dumper.add_representer(str, lambda dumper, value: dumper.represent_scalar(
    "tag:yaml.org,2002:str", value, style="|" if "\n" in value else None))


def dump_yaml(data) -> str:
    return yaml.dump(data, Dumper=_Dumper, allow_unicode=True, sort_keys=False, width=120)


def load_yaml(text: str):
    try:
        return yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ValueError(f"YAML 格式错误：{exc}") from exc
