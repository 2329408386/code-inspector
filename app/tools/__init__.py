"""导入即注册。新增工具：在本目录加一个适配器文件，并在这里导入。

SpotBugs、Infer、PMD 的适配器待实现；没有适配器的工具，其规则在 L1 阶段会被跳过并记录原因。
"""
from . import semgrep  # noqa: F401
from .base import REGISTRY, ToolAdapter, ToolResult

__all__ = ["REGISTRY", "ToolAdapter", "ToolResult"]
