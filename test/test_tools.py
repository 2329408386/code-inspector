"""真实运行 L1 工具（未安装的工具自动跳过）。用一个最小的 Maven 项目验证规则能命中、路径能还原。

工具由 ./run.sh setup 下载到 tools/，conftest 把它们加入 PATH。
"""
import shutil
from pathlib import Path

import pytest

from src.engine.tools import REGISTRY, ToolAdapter, ToolJob
from src.model.seed import load_topic_dir
from src.model.topic import L1Rule
from src.util.settings import ROOT

POM = """<project xmlns="http://maven.apache.org/POM/4.0.0">
  <modelVersion>4.0.0</modelVersion>
  <groupId>demo</groupId><artifactId>demo</artifactId><version>1</version>
  <properties>
    <maven.compiler.source>17</maven.compiler.source><maven.compiler.target>17</maven.compiler.target>
    <project.build.sourceEncoding>UTF-8</project.build.sourceEncoding>
  </properties>
</project>
"""

SOURCE = """package demo;

import java.text.SimpleDateFormat;
import java.util.HashMap;
import java.util.Map;
import java.util.concurrent.locks.Lock;
import java.util.concurrent.locks.ReentrantLock;

public class Demo {
    private static final SimpleDateFormat FMT = new SimpleDateFormat("yyyy-MM-dd");
    private static Demo instance;
    private final Map<String, String> cache = new HashMap<>();
    private volatile int hits;
    private int count;
    private final Lock lock = new ReentrantLock();

    public static Demo get() {
        if (instance == null) {
            synchronized (Demo.class) {
                if (instance == null) {
                    instance = new Demo();
                }
            }
        }
        return instance;
    }

    public String load(String key) {
        if (!cache.containsKey(key)) {
            cache.put(key, key.toUpperCase());
        }
        hits++;
        return cache.get(key);
    }

    public synchronized void inc() { count++; }
    public int read() { return count; }
    public synchronized void write(int v) { count = v; }

    public void leak() {
        lock.lock();
        if (count > 0) {
            return;
        }
        lock.unlock();
    }

    public String format(java.util.Date d) { return FMT.format(d); }
}
"""

FILE = "src/main/java/demo/Demo.java"


def topic_rules(tool: str) -> list[L1Rule]:
    rules = load_topic_dir(ROOT / "topics" / "concurrency")["l1_rules"]
    return [L1Rule(**rule) for rule in rules if rule["tool"] == tool]


@pytest.fixture
def project(tmp_path: Path) -> Path:
    (tmp_path / "src/main/java/demo").mkdir(parents=True)
    (tmp_path / "pom.xml").write_text(POM, encoding="utf-8")
    (tmp_path / FILE).write_text(SOURCE, encoding="utf-8")
    return tmp_path


def run_tool(tool: str, project: Path, tmp_path: Path, build: str = "mvn -q -DskipTests compile"):
    adapter: ToolAdapter = REGISTRY[tool]
    job = ToolJob(project, [FILE], topic_rules(tool), tmp_path / "out" / tool, build)
    if reason := adapter.unavailable_reason(job):
        pytest.skip(reason)
    return {r.rule_id: r for r in adapter.run(job)}


def maven_ready(project: Path) -> None:
    import subprocess

    if not shutil.which("mvn"):
        pytest.skip("未安装 mvn")
    # 先编译一次，确认 Maven 可用并把插件下载到本地仓库
    proc = subprocess.run(["mvn", "-q", "-DskipTests", "compile"], cwd=project, capture_output=True, text=True,
                          timeout=900)
    if proc.returncode != 0:
        pytest.skip(f"Maven 编译失败：{proc.stdout[-500:]}")
    subprocess.run(["mvn", "-q", "clean"], cwd=project, capture_output=True, timeout=300)


def test_semgrep(project, tmp_path):
    found = run_tool("semgrep", project, tmp_path)
    assert found["check-then-act-map"].file == FILE and found["check-then-act-map"].line == 29


def test_pmd(project, tmp_path):
    found = run_tool("pmd", project, tmp_path)
    assert found["PMD-DoubleCheckedLocking"].file == FILE
    assert "PMD-UnsynchronizedStaticFormatter" in found


def test_spotbugs(project, tmp_path):
    maven_ready(project)
    import subprocess

    subprocess.run(["mvn", "-q", "-DskipTests", "compile"], cwd=project, check=True, timeout=600)
    found = run_tool("spotbugs", project, tmp_path)
    assert found, "SpotBugs 没有报出任何问题"
    assert all(r.file == FILE for r in found.values())
    assert "SB-VO_VOLATILE_INCREMENT" in found or "SB-IS2_INCONSISTENT_SYNC" in found


def test_infer(project, tmp_path):
    maven_ready(project)
    import subprocess

    subprocess.run(["mvn", "-q", "-DskipTests", "compile"], cwd=project, check=True, timeout=600)
    found = run_tool("infer", project, tmp_path)
    assert found, "Infer 没有报出任何问题"
    assert all(r.file == FILE for r in found.values())
