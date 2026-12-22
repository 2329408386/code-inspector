"""SARIF 解析：多数工具都能输出 SARIF，统一从这里转换。路径还原交给 PathResolver。"""
from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import unquote


@dataclass
class SarifResult:
    rule: str
    file: str                      # 工具报告的原始路径
    line: int
    message: str


def parse_sarif(doc: dict) -> list[SarifResult]:
    results = []
    for run in doc.get("runs", []):
        for item in run.get("results", []):
            for location in item.get("locations") or []:
                physical = location.get("physicalLocation", {})
                uri = physical.get("artifactLocation", {}).get("uri", "")
                if uri:
                    results.append(SarifResult(
                        rule=item.get("ruleId", ""),
                        file=unquote(uri),
                        line=int(physical.get("region", {}).get("startLine", 1)),
                        message=item.get("message", {}).get("text", ""),
                    ))
                    break
    return results
