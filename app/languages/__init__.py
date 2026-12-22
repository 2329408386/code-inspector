"""导入即注册。新增语言：在本目录加一个切片器文件，并在这里导入。"""
from . import java  # noqa: F401
from .base import Slicer, Unit, for_file, numbered

__all__ = ["Slicer", "Unit", "for_file", "numbered"]
