"""部署配置：只有 config/config.json（端口、初始管理员、中间文件保留天数、导入代码的上限），用 pydantic 校验。

调优常量不放这里，放在使用它的模块顶部。

首次启动时 config.json 不存在，会从 config.example.json 复制一份，并生成随机的管理员密码。
扫描工具都在项目内的 tools/ 目录（./run.sh 自动下载），use_tools() 把它们加入 PATH。
"""
from __future__ import annotations

import json
import logging
import os
import secrets
import uuid
from datetime import UTC, datetime
from pathlib import Path

from pydantic import BaseModel, Field

ROOT = Path(__file__).resolve().parents[2]
CONFIG_FILE = ROOT / "config" / "config.json"
EXAMPLE_FILE = ROOT / "config" / "config.example.json"
TOOLS_DIR = ROOT / "tools"

LOGGER = logging.getLogger(__name__)


class AdminConfig(BaseModel):
    """没有任何用户时，用它创建第一个管理员；之后在“用户”页面管理账号。"""

    username: str = "admin"
    password: str = ""


class Settings(BaseModel):
    """config.json 只有端口、初始管理员、中间文件保留天数和导入代码的上限；代码仓、检查主题、模型都在网页的配置中心。"""

    port: int = 8090
    admin: AdminConfig = AdminConfig()
    # 已结束任务的中间文件（data/runs 下的模型调用日志与缓存）保留天数，0 表示不清理；扫描结果在数据库中，不受影响
    keep_runs_days: int = Field(30, ge=0)
    # 导入代码（上传压缩包或目录）的上限：解压后的总大小、文件数
    max_upload_mb: int = Field(500, ge=1)
    max_upload_files: int = Field(50000, ge=1)
    # 以下不写在 config.json 中，测试时覆盖
    worker: bool = True            # 是否启动执行任务的工作线程（只有一个，同一时间只跑一个任务）
    data_dir: Path = ROOT / "data"
    topics_dir: Path = ROOT / "topics"

    @property
    def db_path(self) -> Path:
        return self.data_dir / "inspector.db"


def load_settings(path: Path = CONFIG_FILE) -> Settings:
    """读取并校验配置；不存在时从示例生成。缺字段用默认值，类型错误直接抛异常，让启动失败。"""
    if not path.exists():
        data = json.loads(EXAMPLE_FILE.read_text(encoding="utf-8"))
        data["admin"]["password"] = secrets.token_urlsafe(12)
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        path.chmod(0o600)
        LOGGER.info("已生成 %s，初始管理员账号和密码见该文件的 admin 一节", path)
    return Settings.model_validate(json.loads(path.read_text(encoding="utf-8")))


def agent_bin_dirs(home: Path = Path.home()) -> list[Path]:
    """系统 Agent CLI 的常见安装目录：安装器通常只把它们写进交互式 shell 的 PATH，服务用 nohup 等方式启动时会找不到。
    依次为 opencode 安装脚本、pip / pipx、npm 自定义全局目录、nvm 管理的各版本 Node（新版本优先，带有 node 本身）。"""
    def version(path: Path) -> tuple[int, ...]:
        return tuple(int(n) for n in path.parent.name.lstrip("v").split(".") if n.isdigit())

    nvm = sorted((home / ".nvm" / "versions" / "node").glob("*/bin"), key=version, reverse=True)
    return [home / ".opencode" / "bin", home / ".local" / "bin", home / ".npm-global" / "bin", *nvm]


def use_tools(tools_dir: Path = TOOLS_DIR) -> None:
    """把 tools/ 下各工具的 bin 目录加入 PATH（最前），Agent CLI 的安装目录加到最后；设置 JAVA_HOME / MAVEN_HOME。"""
    bins = sorted(str(p) for p in tools_dir.glob("*/bin") if p.is_dir())
    path = os.environ.get("PATH", "").split(os.pathsep)
    extra = [str(p) for p in agent_bin_dirs() if p.is_dir() and str(p) not in path]
    os.environ["PATH"] = os.pathsep.join([*bins, *path, *extra])
    for name, var in (("jdk", "JAVA_HOME"), ("maven", "MAVEN_HOME")):
        if (tools_dir / name / "bin").is_dir():
            os.environ[var] = str(tools_dir / name)


def now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def new_id() -> str:
    return uuid.uuid4().hex[:16]
