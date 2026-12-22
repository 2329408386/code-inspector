"""可选的 codegraph 索引：在 worktree 中建一次索引，供 L3 Agent 检索调用关系。

只是检索加速：命令缺失、超时或失败都只返回原因，不影响扫描任务。
"""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

COMMAND = "codegraph"
TIMEOUT_SECONDS = 1800


def build_index(worktree: Path) -> str | None:
    """成功返回 None，失败返回原因。"""
    if shutil.which(COMMAND) is None:
        return "未安装 codegraph"
    try:
        proc = subprocess.run([COMMAND, "init"], cwd=worktree, capture_output=True, text=True,
                              timeout=TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        return f"codegraph init 超时（{TIMEOUT_SECONDS}s）"
    except OSError as exc:
        return f"codegraph 无法启动：{exc}"
    if proc.returncode != 0:
        return f"codegraph init 失败：{(proc.stderr or proc.stdout).strip()[-300:]}"
    return None
