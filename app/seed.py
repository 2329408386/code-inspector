"""内置检查主题：启动时把 topics/ 下的主题导入配置中心。

只导入从未存在过的主题；导入后以网页上的配置为准，删除后也不会再被导入。
主题目录结构：
  topic.yaml        名称、标题、语言、attrs、指纹字段、驳回原因
  prefilter.yaml    预筛关键字（语言 → 关键字列表）
  l1/<工具>.yaml    该工具的规则列表
  l1/semgrep/*.yaml 每个文件是一份 Semgrep 规则，文件名即规则 id
  l2/rules.yaml     L2 规则列表
  prompts/*.md      l2_scan.md、l3_judge.md
"""
from __future__ import annotations

import logging
from pathlib import Path

import yaml

from .domain.config import validate_doc
from .storage.configs import ConfigStore

LOGGER = logging.getLogger(__name__)


def _yaml(path: Path):
    return yaml.safe_load(path.read_text(encoding="utf-8")) if path.exists() else None


def load_topic_dir(path: Path) -> dict:
    body = dict(_yaml(path / "topic.yaml") or {})
    body["prefilter"] = _yaml(path / "prefilter.yaml") or {}

    l1: list[dict] = []
    for file in sorted((path / "l1").glob("*.yaml")):
        l1 += [{**rule, "tool": file.stem} for rule in _yaml(file) or []]
    for file in sorted((path / "l1" / "semgrep").glob("*.yaml")):
        text = file.read_text(encoding="utf-8")
        first = (yaml.safe_load(text) or {}).get("rules", [{}])[0]
        meta = first.get("metadata", {})
        l1.append({"id": file.stem, "tool": "semgrep", "ref": text, "category": meta.get("category", ""),
                   "title": meta.get("title", ""), "severity": meta.get("severity", "medium"),
                   "language": (first.get("languages") or ["java"])[0]})
    body["l1_rules"] = l1
    body["l2_rules"] = _yaml(path / "l2" / "rules.yaml") or []

    prompts = path / "prompts"
    body["prompts"] = {p.stem: p.read_text(encoding="utf-8") for p in sorted(prompts.glob("*.md"))}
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
