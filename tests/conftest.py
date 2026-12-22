from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.runtime import Runtime
from app.settings import ROOT, Settings

# 与 run.sh 一致：让测试能找到 .venv 与 .tools 中的 L1 工具
os.environ["PATH"] = os.pathsep.join(
    [str(ROOT / ".venv" / "bin"), *map(str, sorted(ROOT.glob(".tools/*/bin"))), os.environ.get("PATH", "")])


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(_env_file=None, data_dir=tmp_path / "data", topics_dir=ROOT / "topics",
                    admin_username="admin", admin_password="admin-pass-1", workers=0)


@pytest.fixture
def runtime(settings: Settings) -> Runtime:
    rt = Runtime(settings)
    rt.start()
    yield rt
    rt.stop()


@pytest.fixture
def client(settings: Settings):
    app = create_app(settings)
    with TestClient(app) as c:
        yield c


def login(client: TestClient, username: str = "admin", password: str = "admin-pass-1") -> dict:
    res = client.post("/api/auth/login", json={"username": username, "password": password})
    assert res.status_code == 200, res.text
    return {"Authorization": f"Bearer {res.json()['token']}"}


@pytest.fixture
def admin(client: TestClient) -> dict:
    return login(client)


@pytest.fixture
def git_repo(tmp_path: Path) -> Path:
    """一个本地 git 仓库，含一个有并发问题的 Java 文件。"""
    repo = tmp_path / "src-repo"
    (repo / "order").mkdir(parents=True)
    (repo / "order" / "OrderCache.java").write_text(
        "package order;\n"
        "\n"
        "import java.util.HashMap;\n"
        "import java.util.Map;\n"
        "\n"
        "@Service\n"
        "public class OrderCache {\n"
        "    private final Map<Long, String> cache = new HashMap<>();\n"
        "\n"
        "    public String get(Long id) {\n"
        "        if (!cache.containsKey(id)) {\n"
        "            cache.put(id, load(id));\n"
        "        }\n"
        "        return cache.get(id);\n"
        "    }\n"
        "\n"
        "    private String load(Long id) { return String.valueOf(id); }\n"
        "}\n",
        encoding="utf-8",
    )
    (repo / "docs").mkdir()
    (repo / "docs" / "Readme.java").write_text("class Readme {}\n", encoding="utf-8")
    env = ["-c", "user.name=test", "-c", "user.email=test@example.com"]
    subprocess.run(["git", "init", "-q", "-b", "master", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", *env, "-C", str(repo), "commit", "-qm", "init"], check=True)
    return repo
