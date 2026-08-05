"""webapp v0.3.0 集成测试：6 级角色 / 项目指派 / 按人统计报表。

覆盖本轮（v0.3.0）新增能力（需求 2026-08-05）：
- POST /api/tasks/<id>/assign：admin / general_manager / vice_general_manager 可指派
  项目主负责人(owner)与分管领导(leader)，member 403；不存在的用户 400；任务不存在 404；
  指派后任务详情含 owner_id/owner_name/leader_id/leader_name，传 null 可取消指派。
- GET  /api/users/options：返回活跃用户（含 role_label），未登录 401。
- PUT  /api/users/<uid>：admin 修改 display_name/dept/role（6 角色），member 403，
  默认 admin 账号不可降级。
- GET  /api/report/by-person：按 owner_name/leader_name 聚合 count/budget/by_status/deadline_7d，
  按 count 降序；空数据返回空数组。

测试隔离：与 tests/test_webapp_api.py 一致 —— monkeypatch app 模块的
DB_PATH / SEED_PATH / OBSIDIAN_VAULT，每个测试使用独立临时 SQLite 文件，
绝不触碰 webapp/data/tasks.db 与用户 Obsidian。

后端并行实现（v0.3.0）尚未合入时，未注册端点由 _route_exists / _route_matches
自动 skip，实现完成后自动转正。

工程注意：admin_routes 通过 setup_admin 注入 app 模块（模块级全局单例 _APP_MOD），
test_webapp_api.py 与本文件各加载一份 app 模块实例；为避免全局单例互相污染，
本文件在模块加载后立即恢复 _APP_MOD，并在每个测试期间固定指向本文件 app 模块。
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

_WEBAPP_APP = Path(__file__).resolve().parents[1] / "webapp" / "app.py"
_WEBAPP_DIR = _WEBAPP_APP.parent
# 与 app.py 自身的做法一致，确保可直接 import webapp.admin_routes
if str(_WEBAPP_DIR) not in sys.path:
    sys.path.insert(0, str(_WEBAPP_DIR))

# ---- 加载 app 模块（独立副本，与 test_webapp_api 的模块实例互不覆盖 DB 路径）----
import admin_routes as _admin_routes  # noqa: E402

_prev_app_mod = _admin_routes._APP_MOD
_spec = importlib.util.spec_from_file_location("yundian_webapp_app_v030", _WEBAPP_APP)
assert _spec and _spec.loader
app_mod = importlib.util.module_from_spec(_spec)
sys.modules["yundian_webapp_app_v030"] = app_mod
_spec.loader.exec_module(app_mod)
# app.py 加载时会执行 setup_admin() 把 admin_routes._APP_MOD 指向本副本；
# 先恢复旧值，避免影响 test_webapp_api 里已加载的 app 模块实例。
_admin_routes._APP_MOD = _prev_app_mod

LOGIN_JSON = {"username": "admin", "password": "admin123"}


# ---------- helpers ----------

def _route_exists(method: str, rule: str) -> bool:
    """判断指定 method + 精确 rule 是否已注册（参考 tests/test_webapp_api.py）。"""
    return any(r.rule == rule and method in r.methods for r in app_mod.app.url_map.iter_rules())


def _route_matches(method: str, prefix: str, suffix: str) -> bool:
    """按前缀+后缀匹配带路径参数的 rule（如 /api/tasks/<task_id>/assign，参数名不定）。"""
    return any(
        r.rule.startswith(prefix) and r.rule.endswith(suffix) and method in r.methods
        for r in app_mod.app.url_map.iter_rules()
    )


def _route_put_user() -> bool:
    """是否存在 PUT /api/users/<uid>（排除 /api/users/options 等固定路径）。"""
    return any(
        r.rule.startswith("/api/users/") and r.rule != "/api/users/options" and "PUT" in r.methods
        for r in app_mod.app.url_map.iter_rules()
    )


def _task_person_cols(conn=None) -> set:
    close = conn is None
    conn = conn or app_mod.get_db()
    try:
        return {r["name"] for r in conn.execute("PRAGMA table_info(tasks)").fetchall()}
    finally:
        if close:
            conn.close()


def _require_person_cols():
    """后端A 的 tasks 迁移（owner/leader 4 列）未合入时跳过，防止假失败。"""
    cols = _task_person_cols()
    if not {"owner_id", "owner_name", "leader_id", "leader_name"} <= cols:
        pytest.skip("tasks 表缺少 owner/leader 列（后端A 迁移未完成）")


def _insert_task(tid="t1", title="云南省某单位智慧校园建设项目", dept="信息化事业部",
                 biddable=1, status="pending", nature="投标机会",
                 budget_raw="100万", budget_val=100.0, remark="", **kw):
    conn = app_mod.get_db()
    conn.execute(
        "INSERT INTO tasks (id,title,dept,sub,url,budget_raw,budget_val,deadline,buyer,qual,biddable,supplier,pub_date,status,nature,remark,manual) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (tid, title, dept, kw.get("sub", ""), kw.get("url", ""), budget_raw, budget_val,
         kw.get("deadline", ""), kw.get("buyer", ""), kw.get("qual", ""), biddable,
         kw.get("supplier", ""), kw.get("pub_date", "2026-08-01"), status, nature, remark,
         kw.get("manual", 0)),
    )
    # owner/leader 列由后端A 迁移保证；列存在时才写入，兼容未迁移状态
    person = {k: v for k, v in kw.items()
              if k in ("owner_id", "owner_name", "leader_id", "leader_name")}
    if person:
        cols = _task_person_cols(conn)
        sets = {k: v for k, v in person.items() if k in cols}
        if sets:
            assigns = ", ".join(f"{k}=?" for k in sets)
            conn.execute(f"UPDATE tasks SET {assigns} WHERE id=?", (*sets.values(), tid))
    conn.commit()
    conn.close()


def _insert_user(username, password="pass1234", role="member", display_name="",
                 dept="综合", active=1):
    conn = app_mod.get_db()
    conn.execute(
        "INSERT INTO users (username, password_hash, display_name, dept, role, active, created_at) "
        "VALUES (?,?,?,?,?,?,?)",
        (username, app_mod.generate_password_hash(password), display_name or username,
         dept, role, active, app_mod.datetime.now().strftime("%Y-%m-%d %H:%M")),
    )
    conn.commit()
    uid = conn.execute("SELECT id FROM users WHERE username=?", (username,)).fetchone()["id"]
    conn.close()
    return uid


def _fetch_user(uid):
    conn = app_mod.get_db()
    row = conn.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
    conn.close()
    return dict(row) if row else None


def _login(c, username, password="pass1234"):
    resp = c.post("/api/login", json={"username": username, "password": password})
    assert resp.status_code == 200, resp.get_data(as_text=True)
    return c


# ---------- fixtures ----------

@pytest.fixture(autouse=True)
def _pin_app_mod():
    """admin_routes._APP_MOD 是模块级全局单例；本文件测试期间固定指向本文件 app 模块，结束后恢复。"""
    prev = _admin_routes._APP_MOD
    _admin_routes.setup_admin(app_mod)
    yield
    _admin_routes._APP_MOD = prev


@pytest.fixture()
def client(tmp_path, monkeypatch):
    """已登录 admin 的 test_client + 独立临时 DB（不导入种子、不写 Obsidian）。"""
    monkeypatch.setattr(app_mod, "DB_PATH", tmp_path / "test_tasks.db")
    monkeypatch.setattr(app_mod, "SEED_PATH", tmp_path / "no_seed.json")
    monkeypatch.setattr(app_mod, "OBSIDIAN_VAULT", "")
    app_mod.app.config["TESTING"] = True
    app_mod.init_db()
    c = app_mod.app.test_client()
    resp = c.post("/api/login", json=LOGIN_JSON)
    assert resp.status_code == 200
    return c


# ---------- 未注册端点自动 skip（后端实现后转正） ----------

needs_assign = pytest.mark.skipif(
    not _route_matches("POST", "/api/tasks/", "/assign"),
    reason="POST /api/tasks/<id>/assign 尚未注册（后端待开发）",
)
needs_options = pytest.mark.skipif(
    not _route_exists("GET", "/api/users/options"),
    reason="GET /api/users/options 尚未注册（后端待开发）",
)
needs_put_user = pytest.mark.skipif(
    not _route_put_user(),
    reason="PUT /api/users/<uid> 尚未注册（后端待开发）",
)
needs_by_person = pytest.mark.skipif(
    not _route_exists("GET", "/api/report/by-person"),
    reason="GET /api/report/by-person 尚未注册（后端待开发）",
)


# ---------- 1. assign 权限 ----------

@needs_assign
def test_assign_member_forbidden(client, tmp_path, monkeypatch):
    """member 调用 assign → 403。"""
    _require_person_cols()
    _insert_task("t1")
    _insert_user("member1", role="member")
    c2 = _login(app_mod.app.test_client(), "member1")
    r = c2.post("/api/tasks/t1/assign", json={"owner_id": 2})
    assert r.status_code == 403


@needs_assign
def test_assign_admin_allowed(client, tmp_path, monkeypatch):
    """admin（当前登录用户）调用 assign → 200。"""
    _require_person_cols()
    _insert_task("t1")
    oid = _insert_user("owner1", display_name="张三")
    r = client.post("/api/tasks/t1/assign", json={"owner_id": oid})
    assert r.status_code == 200


@needs_assign
def test_assign_gm_and_vgm_allowed(client, tmp_path, monkeypatch):
    """总经理 / 副总经理调用 assign → 200。"""
    _require_person_cols()
    _insert_task("t1")
    oid_gm = _insert_user("gm1", role="general_manager")
    oid_vgm = _insert_user("vgm1", role="vice_general_manager")
    c_gm = _login(app_mod.app.test_client(), "gm1")
    assert c_gm.post("/api/tasks/t1/assign", json={"owner_id": oid_gm}).status_code == 200
    c_vgm = _login(app_mod.app.test_client(), "vgm1")
    assert c_vgm.post("/api/tasks/t1/assign", json={"owner_id": oid_vgm}).status_code == 200


# ---------- 2. assign 更新 / 取消 ----------

@needs_assign
def test_assign_sets_owner_and_leader(client, tmp_path, monkeypatch):
    """指派 owner/leader 后，任务详情含 4 个字段且名称为用户 display_name。"""
    _require_person_cols()
    _insert_task("t1")
    oid = _insert_user("owner1", display_name="张三", dept="信息化事业部")
    lid = _insert_user("leader1", display_name="李四")
    r = client.post("/api/tasks/t1/assign", json={"owner_id": oid, "leader_id": lid})
    assert r.status_code == 200
    t = client.get("/api/tasks/t1").get_json()["task"]
    assert t["owner_id"] == str(oid)  # 后端约定 owner_id/leader_id 存用户 id 字符串
    assert t["owner_name"] == "张三"
    assert t["leader_id"] == str(lid)
    assert t["leader_name"] == "李四"


@needs_assign
def test_assign_cancel_clears_owner_and_leader(client, tmp_path, monkeypatch):
    """传 null 取消指派，owner/leader 全部清空。"""
    _require_person_cols()
    _insert_task("t1")
    oid = _insert_user("owner1", display_name="张三")
    lid = _insert_user("leader1", display_name="李四")
    assert client.post("/api/tasks/t1/assign",
                       json={"owner_id": oid, "leader_id": lid}).status_code == 200
    r = client.post("/api/tasks/t1/assign", json={"owner_id": None, "leader_id": None})
    assert r.status_code == 200
    t = client.get("/api/tasks/t1").get_json()["task"]
    assert not t["owner_id"] and not t["owner_name"]
    assert not t["leader_id"] and not t["leader_name"]


# ---------- 3. assign 校验 ----------

@needs_assign
def test_assign_rejects_unknown_user(client, tmp_path, monkeypatch):
    """不存在的 user_id → 400。"""
    _require_person_cols()
    _insert_task("t1")
    r = client.post("/api/tasks/t1/assign", json={"owner_id": 99999})
    assert r.status_code == 400


@needs_assign
def test_assign_task_not_found(client, tmp_path, monkeypatch):
    """任务不存在 → 404（即使请求里的用户合法）。"""
    _require_person_cols()
    oid = _insert_user("owner1", display_name="张三")
    r = client.post("/api/tasks/not_exists/assign", json={"owner_id": oid})
    assert r.status_code == 404


# ---------- 4. /api/users/options ----------

@needs_options
def test_users_options_active_users_with_role_label(client, tmp_path, monkeypatch):
    """返回活跃用户且每项含 role_label；停用用户不返回。"""
    _insert_user("u1", display_name="张三", role="dept_head", dept="信息化事业部")
    _insert_user("u2", role="member")
    _insert_user("u3", role="member", active=0)
    r = client.get("/api/users/options")
    assert r.status_code == 200
    users = r.get_json()["users"]
    names = [u["name"] for u in users]  # options 用 name（display_name 或 username）
    assert "张三" in names and "u2" in names
    assert "u3" not in names  # 停用用户不返回
    for u in users:
        assert "role_label" in u and u["role_label"]
    admin = next(u for u in users if u["role"] == "admin")
    assert admin["role_label"] == "系统管理员"


@needs_options
def test_users_options_requires_login(tmp_path, monkeypatch):
    """未登录 → 401。"""
    monkeypatch.setattr(app_mod, "DB_PATH", tmp_path / "t.db")
    monkeypatch.setattr(app_mod, "SEED_PATH", tmp_path / "no_seed.json")
    monkeypatch.setattr(app_mod, "OBSIDIAN_VAULT", "")
    app_mod.app.config["TESTING"] = True
    app_mod.init_db()
    c = app_mod.app.test_client()
    assert c.get("/api/users/options").status_code == 401


# ---------- 5. PUT /api/users/<uid> ----------

@needs_put_user
def test_put_user_admin_updates_role_and_name(client, tmp_path, monkeypatch):
    """admin 可修改 role（member→dept_head）与 display_name。"""
    uid = _insert_user("u1", role="member", display_name="旧名字")
    r = client.put(f"/api/users/{uid}", json={"role": "dept_head", "display_name": "新名字"})
    assert r.status_code == 200
    row = _fetch_user(uid)
    assert row["role"] == "dept_head"
    assert row["display_name"] == "新名字"


@needs_put_user
def test_put_user_member_forbidden(client, tmp_path, monkeypatch):
    """member 调用 PUT /api/users/<uid> → 403。"""
    uid = _insert_user("u1", role="member")
    c2 = _login(app_mod.app.test_client(), "u1")
    r = c2.put(f"/api/users/{uid}", json={"role": "dept_head"})
    assert r.status_code == 403


@needs_put_user
def test_put_user_admin_not_demotable(client, tmp_path, monkeypatch):
    """默认 admin 账号不可降级。"""
    admin_id = next(u["id"] for u in client.get("/api/users").get_json()["users"]
                    if u["username"] == "admin")
    r = client.put(f"/api/users/{admin_id}", json={"role": "member"})
    assert r.status_code == 400


# ---------- 6. /api/report/by-person ----------

@needs_by_person
def test_report_by_person_aggregates_by_owner(client, tmp_path, monkeypatch):
    """按 owner_name 聚合 count/budget，按 count 降序，含 by_status/deadline_7d。"""
    _require_person_cols()
    _insert_task("t1", owner_id="2", owner_name="张三", leader_id="3", leader_name="李四",
                 budget_val=100.0, status="pending")
    _insert_task("t2", owner_id="2", owner_name="张三", leader_id="4", leader_name="王五",
                 budget_val=200.0, status="won")
    _insert_task("t3", owner_id="5", owner_name="赵六", leader_id="3", leader_name="李四",
                 budget_val=50.0, status="pending")
    r = client.get("/api/report/by-person")
    assert r.status_code == 200
    data = r.get_json()
    owners = data["owners"]
    # 按 count 降序：张三 2 条 > 赵六 1 条
    assert [o["name"] for o in owners] == ["张三", "赵六"]
    zs = owners[0]
    assert zs["count"] == 2
    assert zs["budget"] == pytest.approx(300.0)
    assert zs["by_status"].get("pending") == 1
    assert zs["by_status"].get("won") == 1
    assert zs["deadline_7d"] == 0  # 两条任务 deadline 均为空
    zhao = owners[1]
    assert zhao["count"] == 1
    assert zhao["budget"] == pytest.approx(50.0)


@needs_by_person
def test_report_by_person_empty(client, tmp_path, monkeypatch):
    """空数据返回空数组。"""
    _require_person_cols()
    r = client.get("/api/report/by-person")
    assert r.status_code == 200
    assert r.get_json()["owners"] == []
