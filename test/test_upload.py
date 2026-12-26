"""导入代码：压缩包 / 目录上传成版本，导入的代码仓（含依赖仓）走完整流水线，代码仓与主题的复制。"""
import io
import json
import tarfile
import zipfile
from pathlib import Path

from .conftest import login
from .test_pipeline import setup_stages


def zip_of(root: Path, prefix: str = "proj/", extra: dict[str, str] | None = None) -> bytes:
    """把 root 下的文件（不含 .git）打成 zip，放在 prefix 目录下；extra 追加额外的文件。"""
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as zf:
        for path in sorted(root.rglob("*")):
            if path.is_file() and ".git" not in path.relative_to(root).parts:
                zf.write(path, prefix + path.relative_to(root).as_posix())
        for name, text in (extra or {}).items():
            zf.writestr(name, text)
    return out.getvalue()


def send_zip(client, admin, data: bytes, url: str = "", name: str = "proj.zip", note: str = ""):
    return client.post("/api/uploads", headers=admin, files=[("files", (name, data, "application/zip"))],
                       data={"url": url, "note": note})


def send_dir(client, admin, files: dict[str, str], url: str = ""):
    return client.post("/api/uploads", headers=admin,
                       files=[("files", (Path(p).name, text.encode(), "text/plain")) for p, text in files.items()],
                       data={"url": url, "paths": json.dumps(list(files))})


def versions(client, admin, url: str) -> list[dict]:
    return client.get(f"/api/uploads/{url.removeprefix('upload:')}/versions", headers=admin).json()


def test_upload_versions_and_safety(client, git_repo):
    admin = login(client)
    data = zip_of(git_repo, extra={"proj/.git/config": "x", "proj/sub/.svn/entries": "x"})
    first = send_zip(client, admin, data, note="首次")
    assert first.status_code == 200, first.text
    url = first.json()["url"]
    assert first.json()["changed"] and first.json()["files"] == 2        # 去掉顶层目录，跳过 .git / .svn
    [v1] = versions(client, admin, url)
    assert v1["commit"] == first.json()["commit"] and v1["author"] == "admin"
    assert v1["title"] == "proj.zip · 2 个文件" and v1["note"] == "首次"

    again = send_zip(client, admin, data, url)                           # 内容不变：不出新版本
    assert not again.json()["changed"] and again.json()["commit"] == v1["commit"]
    assert len(versions(client, admin, url)) == 1

    res = send_dir(client, admin, {"proj/order/OrderCache.java": "class OrderCache {}\n",
                                   "proj/order/New.java": "class New {}\n"}, url)
    assert res.status_code == 200 and res.json()["changed"] and res.json()["files"] == 2
    assert [v["title"] for v in versions(client, admin, url)] == ["目录 proj · 2 个文件", "proj.zip · 2 个文件"]

    tar = io.BytesIO()
    with tarfile.open(fileobj=tar, mode="w:gz") as tf:
        info = tarfile.TarInfo("../evil.java")
        info.size = 1
        tf.addfile(info, io.BytesIO(b"x"))
    bad = [
        send_zip(client, admin, tar.getvalue(), name="evil.tgz"),           # 路径穿越
        send_dir(client, admin, {"/etc/passwd": "x"}),
        send_zip(client, admin, b"not a zip"),                               # 坏的压缩包
        send_zip(client, admin, data, name="proj.rar"),                      # 不支持的格式
        send_zip(client, admin, data, url="upload:../../x"),                 # 不合法的地址
        send_zip(client, admin, data, url="git@example.com:x.git"),
    ]
    assert [r.status_code for r in bad] == [422] * len(bad), [r.text for r in bad]

    viewer = client.post("/api/users", headers=admin,
                         json={"username": "viewer", "password": "viewer-pass-1", "role": "user"})
    assert viewer.status_code == 200, viewer.text
    assert send_zip(client, login(client, "viewer", "viewer-pass-1"), data).status_code == 403


def test_imported_repo_scan_copy_delete(client, git_repo, tmp_path):
    admin = login(client)
    runtime = client.app.state.runtime
    setup_stages(runtime)
    client.put("/api/configs/model/chat-a", headers=admin, json={"body": {
        "use_for": ["l2"], "engine": "chat", "model": "fake", "base_url": "http://fake.local/v1"}})
    url = send_zip(client, admin, zip_of(git_repo)).json()["url"]
    lib = tmp_path / "lib"
    (lib / "src").mkdir(parents=True)
    (lib / "src" / "Util.java").write_text("class Util {}\n", encoding="utf-8")
    dep_url = send_zip(client, admin, zip_of(lib, prefix="lib/"), name="lib.zip").json()["url"]
    deps = [{"url": dep_url, "branch": "dev", "path": "libs/common"}]
    res = client.put("/api/configs/repo/demo", headers=admin,
                     json={"body": {"url": url, "default_branch": "dev", "dependencies": deps}})
    assert res.status_code == 200, res.text
    body = client.get("/api/configs/repo/demo", headers=admin).json()["body"]
    assert body["default_branch"] == "master" and body["dependencies"][0]["branch"] == "master"   # 导入的只有 master
    assert client.put("/api/configs/repo/bad", headers=admin,
                      json={"body": {"url": "upload:zzz"}}).status_code == 422

    v1 = versions(client, admin, url)[0]["commit"]
    full = client.post("/api/tasks", headers=admin, json={"repo": "demo", "commit_sha": v1}).json()
    runtime.execute(full["id"])
    detail = client.get(f"/api/tasks/{full['id']}", headers=admin).json()
    assert detail["task"]["status"] == "success", detail
    assert detail["task"]["commit_sha"] == v1 and detail["task"]["dependencies"][0]["commit"]
    assert any(i["file"] == "order/OrderCache.java" for i in client.get(
        f"/api/tasks/{full['id']}/issues", headers=admin).json())

    # 新版本相对旧版本的增量扫描
    v2 = send_dir(client, admin, {"proj/order/OrderCache.java": (git_repo / "order/OrderCache.java").read_text(),
                                  "proj/docs/Readme.java": "class Readme {}\n",
                                  "proj/order/Counter.java": "class Counter { int n; }\n"}, url).json()["commit"]
    inc = client.post("/api/tasks", headers=admin, json={
        "repo": "demo", "kind": "incremental", "commit_sha": v2, "base_branch": v1}).json()
    runtime.execute(inc["id"])
    events = {e["stage"]: e for e in client.get(f"/api/tasks/{inc['id']}", headers=admin).json()["events"]}
    assert "改动 1 个文件" in events["prepare"]["message"], events
    evals = client.post("/api/evals", headers=admin, json={"repo": "demo", "rounds": 2,
                                                           "scheduled_at": "2099-01-01T00:00:00Z"})
    assert evals.status_code == 200, evals.text
    assert client.post("/api/tasks/estimate", headers=admin, json={"repo": "demo"}).json()["available"]

    # 复制：导入的代码复制一份新的，版本相同
    res = client.post("/api/configs/repo/demo/copy", headers=admin, json={"name": "demo-copy"})
    assert res.status_code == 200, res.text
    copied = client.get("/api/configs/repo/demo-copy", headers=admin).json()["body"]
    assert copied["url"] != url and copied["dependencies"][0]["url"] != dep_url
    assert versions(client, admin, copied["url"]) == versions(client, admin, url)
    assert client.post("/api/configs/repo/demo/copy", headers=admin, json={"name": "demo-copy"}).status_code == 409
    assert client.post("/api/configs/model/chat-a/copy", headers=admin, json={"name": "x"}).status_code == 422
    topic = client.post("/api/configs/topic/concurrency/copy", headers=admin, json={"name": "concurrency-2"})
    assert topic.status_code == 200, topic.text
    rules = client.get("/api/configs/topic/concurrency-2", headers=admin).json()["body"]["l2_rules"]
    assert rules == client.get("/api/configs/topic/concurrency", headers=admin).json()["body"]["l2_rules"]

    # 删除代码仓：没有别的代码仓在用的导入代码一并删除
    uploads = runtime.settings.data_dir / "uploads"
    client.delete("/api/configs/repo/demo", headers=admin)
    remaining = {p.name for p in uploads.iterdir()}
    assert f"{url.removeprefix('upload:')}.git" not in remaining
    assert f"{copied['url'].removeprefix('upload:')}.git" in remaining
