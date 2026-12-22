"""部署参数：只放部署方需要提供的值。调优常量（超时、并发、阈值）放在各模块里。"""
from __future__ import annotations

from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="INSPECTOR_", env_file=ROOT / ".env", extra="ignore")

    data_dir: Path = ROOT / "data"
    topics_dir: Path = ROOT / "topics"
    # 首次启动且没有任何用户时，用它创建管理员；密码为空则不创建
    admin_username: str = "admin"
    admin_password: str = ""
    # L2 使用的 OpenAI 兼容网关；为空时跳过 L2
    llm_base_url: str = ""
    llm_api_key: str = ""
    llm_model: str = ""
    # L3 前在 worktree 中建 codegraph 索引，供 Agent 检索调用关系
    codegraph_enabled: bool = False
    # 同时执行的扫描任务数；0 表示不启动工作线程（测试用）
    workers: int = 2

    @property
    def db_path(self) -> Path:
        return self.data_dir / "inspector.db"
