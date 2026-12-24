"""内置检查主题导入。

启动时把 topics/ 下的主题导入配置中心。没人在网页上改过的内置主题随代码更新；改过或删除过的以网页为准。
主题目录：
  topic.yaml    名称、标题、语言、attrs、指纹字段、驳回原因、预筛关键字
  l1.yaml       L1 工具规则（每条带 tool；Semgrep 规则的 ref 是规则 YAML 全文）
  l2.yaml       L2 规则
  l2_scan.md    L2 提示词模板（按规则）
  l2_free.md    L2 极简模式提示词模板（不给规则，可选）
  l3_judge.md   L3 提示词模板
"""
from __future__ import annotations

import logging
from pathlib import Path

import yaml

from .config import validate_doc
from .store import ConfigStore

LOGGER = logging.getLogger(__name__)


def load_topic_dir(path: Path) -> dict:
    def read(name: str) -> str:
        file = path / name
        return file.read_text(encoding="utf-8") if file.exists() else ""

    body = dict(yaml.safe_load(read("topic.yaml")) or {})
    body["l1_rules"] = yaml.safe_load(read("l1.yaml")) or []
    body["l2_rules"] = yaml.safe_load(read("l2.yaml")) or []
    body["prompts"] = {"l2_scan": read("l2_scan.md"), "l3_judge": read("l3_judge.md"), "l2_free": read("l2_free.md")}
    return body


def seed_topics(configs: ConfigStore, topics_dir: Path) -> list[str]:
    """导入或更新内置主题，返回有变化的主题名。

    从未存在过的导入；最新版本仍是 system 写入的（没人在网页上改过）且内容有变化的，随代码更新；
    在网页上改过或删除过的不再动。
    """
    changed = []
    if not topics_dir.exists():
        return changed
    for directory in sorted(p for p in topics_dir.iterdir() if (p / "topic.yaml").exists()):
        body = load_topic_dir(directory)
        name = body.pop("name", directory.name)
        body = validate_doc("topic", name, body).model_dump(exclude={"name"})
        current = configs.latest("topic", name)
        if current and (current["author"] != "system" or current["deleted"] or current["body"] == body):
            continue
        configs.save("topic", name, body, "system")
        changed.append(name)
        LOGGER.info("已导入内置检查主题 %s", name)
    return changed
