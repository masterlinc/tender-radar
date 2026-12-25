"""webapp v0.5.0 集成测试：F13 截止提醒 days_left / F14 认领与转派。

覆盖本轮（v0.5.0）新增能力（需求 2026-08-05）：
- GET  /api/tasks 与 /api/tasks/<id> 返回 days_left：
  有截止（如 2026年08月10日）返回距截止天数；无截止 / 已过期 / 无法解析返回 None。
- POST /api/tasks/<id>/claim：被指派的 owner / leader 可认领（无 owner 时任何登录用户可认领），
  认领后 owner 更新为当前用户，进展时间线写入“已认领”记录；非指派用户 403；未登录 401。
- POST /api/tasks/<id>/transfer：admin / general_manager / vice_general_manager 或当前 owner 可转派
  主负责人（owner_id=null 取消主责），进展时间线写入转派记录；member（非 owner）403；未登录 401。

测试隔离：与 tests/test_v030.py 一致 —— monkeypatch app 模块的
DB_PATH / SEED_PATH / OBSIDIAN_VAULT，每个测试使用独立临时 SQLite 文件，
绝不触碰 webapp/data/tasks.db 与用户 Obsidian。

后端并行实现（v0.5.0）尚未合入时，未注册端点由 _route_matches 自动 skip，
实现完成后自动转正。days_left 字段用运行时探测（_require_days_left）判断，
后端未返回该字段时跳过对应用例。

工程注意：admin_routes 通过 setup_admin 注入 app 模块（模块级全局单例 _APP_MOD），
本文件在模块加载后立即恢复 _APP_MOD，并在每个测试期间固定指向本文件 app 模块。
"""
from __future__ import annotations

import importlib.util
import sys
from datetime import date, timedelta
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
_spec = importlib.util.spec_from_file_location("yundian_webapp_app_v050", _WEBAPP_APP)
assert _spec and _spec.loader
app_mod = importlib.util.module_from_spec(_spec)
sys.modules["yundian_webapp_app_v050"] = app_mod
_spec.loader.exec_module(app_mod)
# app.py 加载时会执行 setup_admin() 把 admin_routes._APP_MOD 指向本副本；
# 先恢复旧值，避免影响 test_webapp_api 里已加载的 app 模块实例。
_admin_routes._APP_MOD = _prev_app_mod

LOGIN_JSON = {"username": "admin", "password": "admin123"}


# ---------- helpers ----------

def _route_matches(method: str, prefix: str, suffix: str) -> bool:
    """按前缀+后缀匹配带路径参数的 rule（如 /api/tasks/<task_id>/claim，参数名不定）。"""
    return any(
        r.rule.startswith(prefix) and r.rule.endswith(suffix) and method in r.methods
        for r in app_mod.app.url_map.iter_rules()
    )


def _deadline_n_days(n: int) -> str:
    """返回 today + n 天的“2026年08月10日”格式截止文本。"""
    d = date.today() + timedelta(days=n)
    return f"{d.year}年{d.month:02d}月{d.day:02d}日"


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
    # owner/leader 列由后端迁移保证；列存在时才写入，兼容未迁移状态
    person = {k: v for k, v in kw.items()
              if k in ("owner_id", "owner_name", "leader_id", "leader_name")}
    if person:
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(tasks)").fetchall()}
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


def _login(c, username, password="pass1234"):
    resp = c.post("/api/login", json={"username": username, "password": password})
    assert resp.status_code == 200, resp.get_data(as_text=True)
    return c


def _task(client, tid):
    r = client.get(f"/api/tasks/{tid}")
    assert r.status_code == 200, r.get_data(as_text=True)
    return r.get_json()["task"]


def _require_days_left(client):
    """F13 days_left 字段未返回时跳过（后端未实现，防止假失败）。"""
    _insert_task("_dl_probe")
    r = client.get("/api/tasks/_dl_probe")
    if r.status_code != 200 or "days_left" not in r.get_json().get("task", {}):
        pytest.skip("任务响应缺少 days_left 字段（F13 后端未实现）")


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

needs_claim = pytest.mark.skipif(
    not _route_matches("POST", "/api/tasks/", "/claim"),
    reason="POST /api/tasks/<id>/claim 尚未注册（后端待开发）",
)
needs_transfer = pytest.mark.skipif(
    not _route_matches("POST", "/api/tasks/", "/transfer"),
    reason="POST /api/tasks/<id>/transfer 尚未注册（后端待开发）",
)


# ---------- 1. days_left（F13） ----------

def test_days_left_future_deadline(client):
    """未来截止（today + 5 天）：列表与详情均返回正确剩余天数。

    后端按 (截止零点 - now).days 向下取整，晚间运行会少 1 天，
    故断言落在 [n-1, n] 区间（任意时刻运行均稳定）。
    """
    _require_days_left(client)
    n = 5
    _insert_task("t1", deadline=_deadline_n_days(n))
    # 详情端点
    t = _task(client, "t1")
    assert t["days_left"] in (n - 1, n)
    assert t["days_left"] >= 0
    # 列表端点
    tasks = client.get("/api/tasks").get_json()["tasks"]
    listed = next(x for x in tasks if x["id"] == "t1")
    assert listed["days_left"] in (n - 1, n)


def test_days_left_example_zero_padded_chinese(client):
    """PRD 示例格式（2026年08月10日，中文零填充）：固定日历日的解析不受运行日期影响。

    原用例写死 2026-08-10，跨过该日期后必然失败；改为固定的远期日历日，
    保留“中文零填充格式可解析 + 日历日差正确”的原意，且长期稳定。
    """
    _require_days_left(client)
    _insert_task("t1", deadline="2099年08月10日")
    dl = _task(client, "t1")["days_left"]
    expected = (date(2099, 8, 10) - date.today()).days
    assert dl in (expected - 1, expected)


def test_days_left_no_deadline_is_none(client):
    """无截止 → days_left 为 None。"""
    _require_days_left(client)
    _insert_task("t1", deadline="")
    assert _task(client, "t1")["days_left"] is None
    tasks = client.get("/api/tasks").get_json()["tasks"]
    assert next(x for x in tasks if x["id"] == "t1")["days_left"] is None


def test_days_left_past_deadline_is_none(client):
    """已过期（昨天）→ days_left 为 None。"""
    _require_days_left(client)
    _insert_task("t1", deadline=_deadline_n_days(-1))
    assert _task(client, "t1")["days_left"] is None


# ---------- 2. claim 认领（F14） ----------

@needs_claim
def test_claim_leader_allowed_and_writes_progress(client):
    """分管领导(leader)可认领：owner 更新为 leader，进展时间线含“已认领”记录。"""
    oid = _insert_user("owner1", display_name="张三")
    lid = _insert_user("leader1", display_name="李四", dept="信息化事业部")
    _insert_task("t1", owner_id=str(oid), owner_name="张三",
                 leader_id=str(lid), leader_name="李四")
    c2 = _login(app_mod.app.test_client(), "leader1")
    r = c2.post("/api/tasks/t1/claim")
    assert r.status_code == 200, r.get_data(as_text=True)
    t = _task(c2, "t1")
    assert t["owner_id"] == str(lid)
    assert t["owner_name"] == "李四"
    assert any("已认领" in (p.get("content") or "") for p in t["progress"])


@needs_claim
def test_claim_owner_allowed(client):
    """已是指派主负责人的用户认领 → 200（幂等，不重复写记录）。"""
    oid = _insert_user("owner1", display_name="张三")
    _insert_task("t1", owner_id=str(oid), owner_name="张三")
    c2 = _login(app_mod.app.test_client(), "owner1")
    r = c2.post("/api/tasks/t1/claim")
    assert r.status_code == 200, r.get_data(as_text=True)
    t = _task(c2, "t1")
    assert t["owner_id"] == str(oid)
    assert not any("已认领" in (p.get("content") or "") for p in t["progress"])


@needs_claim
def test_claim_no_owner_any_login_allowed(client):
    """未指派 owner 的任务：任何登录用户可认领并写入“已认领”记录。"""
    uid = _insert_user("member1", display_name="王五", dept="信息化事业部")
    _insert_task("t1")
    c2 = _login(app_mod.app.test_client(), "member1")
    r = c2.post("/api/tasks/t1/claim")
    assert r.status_code == 200, r.get_data(as_text=True)
    t = _task(c2, "t1")
    assert t["owner_id"] == str(uid)
    assert any("已认领" in (p.get("content") or "") for p in t["progress"])


@needs_claim
def test_claim_unassigned_user_forbidden(client):
    """非被指派用户（member 且不是 owner/leader）认领 → 403。"""
    oid = _insert_user("owner1", display_name="张三")
    _insert_task("t1", owner_id=str(oid), owner_name="张三")
    _insert_user("member1", dept="信息化事业部")
    c2 = _login(app_mod.app.test_client(), "member1")
    r = c2.post("/api/tasks/t1/claim")
    assert r.status_code == 403


@needs_claim
def test_claim_requires_login(tmp_path, monkeypatch):
    """未登录调用 claim → 401。"""
    monkeypatch.setattr(app_mod, "DB_PATH", tmp_path / "t.db")
    monkeypatch.setattr(app_mod, "SEED_PATH", tmp_path / "no_seed.json")
    monkeypatch.setattr(app_mod, "OBSIDIAN_VAULT", "")
    app_mod.app.config["TESTING"] = True
    app_mod.init_db()
    c = app_mod.app.test_client()
    assert c.post("/api/tasks/t1/claim").status_code == 401


# ---------- 3. transfer 转派（F14） ----------

@needs_transfer
def test_transfer_admin_allowed_and_updates_owner(client):
    """admin 转派：owner 更新为目标用户，进展时间线含转派记录。"""
    _insert_user("old_owner", display_name="张三")
    new_id = _insert_user("new_owner", display_name="赵六", dept="信息化事业部")
    _insert_task("t1", owner_id="old_owner_id_placeholder", owner_name="")
    # 先用 assign 语义落库真实 owner（直接写字符串 id 保持与后端一致：owner_id 存用户 id 字符串）
    conn = app_mod.get_db()
    conn.execute("UPDATE tasks SET owner_id=?, owner_name=? WHERE id=?",
                 ("2", "张三", "t1"))  # admin=1，old_owner=2
    conn.commit()
    conn.close()
    r = client.post("/api/tasks/t1/transfer", json={"owner_id": new_id})
    assert r.status_code == 200, r.get_data(as_text=True)
    t = _task(client, "t1")
    assert t["owner_id"] == str(new_id)
    assert t["owner_name"] == "赵六"
    assert any("转派" in (p.get("content") or "") for p in t["progress"])


@needs_transfer
def test_transfer_gm_allowed(client):
    """总经理可转派主负责人。"""
    oid = _insert_user("owner1", display_name="张三")
    new_id = _insert_user("new_owner", display_name="赵六", dept="信息化事业部")
    _insert_task("t1", owner_id=str(oid), owner_name="张三")
    _insert_user("gm1", role="general_manager")
    c2 = _login(app_mod.app.test_client(), "gm1")
    r = c2.post("/api/tasks/t1/transfer", json={"owner_id": new_id})
    assert r.status_code == 200, r.get_data(as_text=True)
    assert _task(c2, "t1")["owner_id"] == str(new_id)


@needs_transfer
def test_transfer_current_owner_allowed(client):
    """当前主负责人本人可转派他人。"""
    oid = _insert_user("owner1", display_name="张三")
    new_id = _insert_user("new_owner", display_name="赵六", dept="信息化事业部")
    _insert_task("t1", owner_id=str(oid), owner_name="张三")
    c2 = _login(app_mod.app.test_client(), "owner1")
    r = c2.post("/api/tasks/t1/transfer", json={"owner_id": new_id})
    assert r.status_code == 200, r.get_data(as_text=True)
    assert _task(c2, "t1")["owner_id"] == str(new_id)


@needs_transfer
def test_transfer_member_forbidden(client):
    """member（非 owner）转派 → 403。"""
    oid = _insert_user("owner1", display_name="张三")
    _insert_task("t1", owner_id=str(oid), owner_name="张三")
    _insert_user("member1", dept="信息化事业部")
    c2 = _login(app_mod.app.test_client(), "member1")
    r = c2.post("/api/tasks/t1/transfer", json={"owner_id": 1})
    assert r.status_code == 403


@needs_transfer
def test_transfer_cancel_owner(client):
    """转派 owner_id=null → 取消主负责人，owner 清空且写入取消记录。"""
    oid = _insert_user("owner1", display_name="张三")
    _insert_task("t1", owner_id=str(oid), owner_name="张三")
    r = client.post("/api/tasks/t1/transfer", json={"owner_id": None})
    assert r.status_code == 200, r.get_data(as_text=True)
    t = _task(client, "t1")
    assert not t["owner_id"] and not t["owner_name"]
    assert any("取消" in (p.get("content") or "") for p in t["progress"])


@needs_transfer
def test_transfer_requires_login(tmp_path, monkeypatch):
    """未登录调用 transfer → 401。"""
    monkeypatch.setattr(app_mod, "DB_PATH", tmp_path / "t.db")
    monkeypatch.setattr(app_mod, "SEED_PATH", tmp_path / "no_seed.json")
    monkeypatch.setattr(app_mod, "OBSIDIAN_VAULT", "")
    app_mod.app.config["TESTING"] = True
    app_mod.init_db()
    c = app_mod.app.test_client()
    assert c.post("/api/tasks/t1/transfer", json={"owner_id": 1}).status_code == 401
