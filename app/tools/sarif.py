"""SARIF 解析：多数工具都能输出 SARIF，统一从这里转换。"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote


@dataclass
class SarifResult:
    rule: str
    file: str
    line: int
    message: str


def _relative(uri: str, workdir: Path | None) -> str:
    path = unquote(uri.removeprefix("file://"))
    if workdir is not None and path.startswith("/"):
        try:
            return Path(path).resolve().relative_to(workdir.resolve()).as_posix()
        except ValueError:
            return path
    return path.removeprefix("./")


def parse_sarif(doc: dict, workdir: Path | None = None) -> list[SarifResult]:
    results = []
    for run in doc.get("runs", []):
        for item in run.get("results", []):
            locations = item.get("locations") or []
            if not locations:
                continue
            physical = locations[0].get("physicalLocation", {})
            uri = physical.get("artifactLocation", {}).get("uri", "")
            if not uri:
                continue
            results.append(SarifResult(
                rule=item.get("ruleId", ""),
                file=_relative(uri, workdir),
                line=int(physical.get("region", {}).get("startLine", 1)),
                message=item.get("message", {}).get("text", ""),
            ))
    return results
