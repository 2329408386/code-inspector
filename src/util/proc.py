"""子进程：随任务取消、按时限结束整个进程组。编译、L1 工具、git 拉取与 Agent 会话共用。"""
from __future__ import annotations

import os
import signal
import subprocess
import tempfile
import time
from collections.abc import Callable
from pathlib import Path

POLL_SECONDS = 1.0             # 多久检查一次取消与超时


class Cancelled(Exception):
    """任务已取消。"""


def never() -> bool:
    return False


def kill(process: subprocess.Popen) -> None:
    """结束整个进程组（先 SIGTERM，3 秒没退出再 SIGKILL）；进程需以 start_new_session=True 启动。"""
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(process.pid, sig)
            process.wait(timeout=3)
            return
        except ProcessLookupError:
            return
        except subprocess.TimeoutExpired:
            continue


def wait(process: subprocess.Popen, cancelled: Callable[[], bool], deadline: float) -> tuple[int, str]:
    """等待进程结束，返回 (退出码, done | cancelled | timeout)；取消或超时时结束整个进程组。"""
    while True:
        try:
            return process.wait(timeout=POLL_SECONDS), "done"
        except subprocess.TimeoutExpired:
            pass
        outcome = "cancelled" if cancelled() else "timeout" if time.monotonic() > deadline else ""
        if outcome:
            kill(process)
            return -9, outcome


def run(command: list[str] | str, *, cwd: Path | None = None, timeout: float, cancelled: Callable[[], bool] = never,
        shell: bool = False, env: dict[str, str] | None = None, stdin: bytes | None = None,
        text: bool = True) -> subprocess.CompletedProcess:
    """相当于 subprocess.run(capture_output=True)，但取消时立即结束进程组并抛 Cancelled，超时抛 TimeoutExpired。
    输出先写临时文件，不会因为管道写满而卡住。"""
    if cancelled():
        raise Cancelled
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err, tempfile.TemporaryFile() as given:
        given.write(stdin or b"")
        given.seek(0)
        process = subprocess.Popen(command, cwd=cwd, shell=shell, env=env and {**os.environ, **env}, stdin=given,
                                   stdout=out, stderr=err, start_new_session=True)
        code, outcome = wait(process, cancelled, time.monotonic() + timeout)
        if outcome == "cancelled":
            raise Cancelled
        if outcome == "timeout":
            raise subprocess.TimeoutExpired(command, timeout)
        out.seek(0)
        err.seek(0)
        stdout, stderr = out.read(), err.read()
    if text:
        stdout, stderr = stdout.decode("utf-8", errors="replace"), stderr.decode("utf-8", errors="replace")
    return subprocess.CompletedProcess(command, code, stdout, stderr)
