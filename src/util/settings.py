"""部署配置：只有 config/config.json（不用环境变量），用 pydantic 校验；调优常量放在使用它的模块顶部。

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


class ServerConfig(BaseModel):
    host: str = "0.0.0.0"
    port: int = 8090


class AdminConfig(BaseModel):
    """没有任何用户时，用它创建第一个管理员；之后改密码在“用户”页面操作。"""

    username: str = "admin"
    password: str = ""


class LlmConfig(BaseModel):
    """L2 默认使用的 OpenAI 兼容网关；配置中心没有 chat 模型路由时使用，为空则跳过 L2。"""

    base_url: str = ""
    api_key: str = ""
    model: str = ""


class Settings(BaseModel):
    server: ServerConfig = ServerConfig()
    admin: AdminConfig = AdminConfig()
    llm: LlmConfig = LlmConfig()
    # 模型路由引用的密钥：名称 → 密钥。配置中心只保存名称（路由的 key 字段），密钥不进数据库
    keys: dict[str, str] = Field(default_factory=dict)
    workers: int = 2               # 同时执行的扫描任务数；0 表示不启动工作线程（测试用）
    codegraph: bool = False        # L3 前在 worktree 中建 codegraph 索引，供 Agent 检索调用关系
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


def use_tools(tools_dir: Path = TOOLS_DIR) -> None:
    """把 tools/ 下各工具的 bin 目录加入 PATH，并设置 JAVA_HOME / MAVEN_HOME。"""
    bins = sorted(str(p) for p in tools_dir.glob("*/bin") if p.is_dir())
    os.environ["PATH"] = os.pathsep.join([*bins, os.environ.get("PATH", "")])
    for name, var in (("jdk", "JAVA_HOME"), ("maven", "MAVEN_HOME")):
        if (tools_dir / name / "bin").is_dir():
            os.environ[var] = str(tools_dir / name)


def now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def new_id() -> str:
    return uuid.uuid4().hex[:16]
