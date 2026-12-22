"""导入即注册。新增工具：在本目录加一个适配器文件，并在这里导入。"""
from . import infer, pmd, semgrep, spotbugs  # noqa: F401
from .base import REGISTRY, ToolAdapter, ToolJob, ToolResult

__all__ = ["REGISTRY", "ToolAdapter", "ToolJob", "ToolResult"]
