"""内置检查主题与 YAML 读写。

启动时把 topics/ 下的主题导入配置中心：只导入从未存在过的主题，导入后以网页上的配置为准，删除后也不会再被导入。
主题目录：
  topic.yaml    名称、标题、语言、attrs、指纹字段、驳回原因、预筛关键字
  l1.yaml       L1 工具规则（每条带 tool；Semgrep 规则的 ref 是规则 YAML 全文）
  l2.yaml       L2 规则
  l2_scan.md    L2 提示词模板
  l3_judge.md   L3 提示词模板
"""
from __future__ import annotations

import logging
from pathlib import Path

import yaml

from .models import validate_doc
from .store import ConfigStore

LOGGER = logging.getLogger(__name__)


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


def load_topic_dir(path: Path) -> dict:
    def read(name: str) -> str:
        file = path / name
        return file.read_text(encoding="utf-8") if file.exists() else ""

    body = dict(yaml.safe_load(read("topic.yaml")) or {})
    body["l1_rules"] = yaml.safe_load(read("l1.yaml")) or []
    body["l2_rules"] = yaml.safe_load(read("l2.yaml")) or []
    body["prompts"] = {"l2_scan": read("l2_scan.md"), "l3_judge": read("l3_judge.md")}
    return body


def seed_topics(configs: ConfigStore, topics_dir: Path) -> list[str]:
    imported = []
    if not topics_dir.exists():
        return imported
    for directory in sorted(p for p in topics_dir.iterdir() if (p / "topic.yaml").exists()):
        body = load_topic_dir(directory)
        name = body.pop("name", directory.name)
        if configs.known("topic", name):
            continue
        validate_doc("topic", name, body)
        configs.save("topic", name, body, "system")
        ruleset = f"{name}-default"
        if not configs.known("ruleset", ruleset):
            configs.save("ruleset", ruleset, {"topic": name, "l1": [], "l2": []}, "system")
        imported.append(name)
        LOGGER.info("已导入内置检查主题 %s", name)
    return imported
