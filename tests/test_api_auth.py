from .conftest import login


def test_login_and_permissions(client, admin):
    assert client.get("/health").json() == {"ok": True}
    assert client.get("/api/tasks").status_code == 401
    assert client.post("/api/auth/login", json={"username": "admin", "password": "wrong"}).status_code == 401
    assert client.get("/api/auth/me", headers=admin).json()["role"] == "admin"

    # 管理员可以创建多个管理员和普通用户
    assert client.post("/api/users", headers=admin, json={"username": "ops", "password": "ops-pass-1", "role": "admin"}).status_code == 200
    assert client.post("/api/users", headers=admin, json={"username": "dev", "password": "dev-pass-1"}).status_code == 200
    ops = login(client, "ops", "ops-pass-1")
    dev = login(client, "dev", "dev-pass-1")

    assert client.put("/api/configs/repo/backend", headers=ops, json={"yaml": "url: https://x/y.git"}).status_code == 200
    assert client.get("/api/configs/repo", headers=dev).status_code == 200
    assert client.put("/api/configs/repo/backend", headers=dev, json={"yaml": "url: z"}).status_code == 403
    assert client.get("/api/users", headers=dev).status_code == 403

    # 停用后会话失效
    assert client.put("/api/users/dev", headers=admin, json={"disabled": True}).status_code == 200
    assert client.get("/api/auth/me", headers=dev).status_code == 401
    # 不能停用自己
    assert client.put("/api/users/admin", headers=admin, json={"disabled": True}).status_code == 400

    client.post("/api/auth/logout", headers=ops)
    assert client.get("/api/auth/me", headers=ops).status_code == 401


def test_config_api_validation_and_yaml(client, admin):
    bad = client.put("/api/configs/repo/backend", headers=admin, json={"yaml": "default_branch: main"})
    assert bad.status_code == 422 and "url" in bad.json()["detail"]
    assert client.put("/api/configs/repo/bad name", headers=admin, json={"yaml": "url: x"}).status_code == 422
    assert client.get("/api/configs/nope", headers=admin).status_code == 404

    topic = client.get("/api/configs/topic/concurrency", headers=admin).json()
    assert "l2_scan: |" in topic["yaml"]            # 多行文本用块格式

    exported = client.get("/api/configs/export", headers=admin).text
    res = client.post("/api/configs/import", headers=admin, json={"yaml": exported})
    assert res.status_code == 200 and res.json()["saved"] >= 2
