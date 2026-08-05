"""v0.4.0 部门数据隔离测试。

规则：员工(member)只能看自己事业部的项目；事业部负责人(dept_head)及以上
（副总经理/总经理/董事长/系统管理员）可看全部项目数据。
覆盖：GET /api/tasks、/api/report、/api/report/summary、/api/report/by-person。
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

_WEBAPP_APP = Path(__file__).resolve().parents[1] / "webapp" / "app.py"
_WEBAPP_DIR = _WEBAPP_APP.parent
if str(_WEBAPP_DIR) not in sys.path:
    sys.path.insert(0, str(_WEBAPP_DIR))

import admin_routes as _admin_routes  # noqa: E402

_prev_app_mod = _admin_routes._APP_MOD
_spec = importlib.util.spec_from_file_location("yundian_webapp_app_v040", _WEBAPP_APP)
assert _spec and _spec.loader
app_mod = importlib.util.module_from_spec(_spec)
sys.modules["yundian_webapp_app_v040"] = app_mod
_spec.loader.exec_module(app_mod)
_admin_routes._APP_MOD = _prev_app_mod

from werkzeug.security import generate_password_hash  # noqa: E402


def _insert_task(tid, title, dept, **kw):
    conn = app_mod.get_db()
    conn.execute(
        "INSERT OR IGNORE INTO tasks (id,title,dept,sub,url,budget_raw,budget_val,deadline,buyer,qual,biddable,supplier,pub_date,status,nature,remark,manual,owner_id,owner_name,leader_id,leader_name) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (tid, title, dept, kw.get("sub", ""), kw.get("url", ""), kw.get("budget_raw", ""),
         kw.get("budget_val"), kw.get("deadline", ""), kw.get("buyer", ""), kw.get("qual", ""),
         kw.get("biddable", 1), kw.get("supplier", ""), kw.get("pub_date", "2026-08-05"),
         kw.get("status", "pending"), kw.get("nature", "投标机会"), kw.get("remark", ""), 0,
         kw.get("owner_id"), kw.get("owner_name"), kw.get("leader_id"), kw.get("leader_name")),
    )
    conn.commit()
    conn.close()


def _create_user(username, role, dept, password="pass1234"):
    conn = app_mod.get_db()
    conn.execute(
        "INSERT INTO users (username, password_hash, display_name, dept, role, active, created_at) VALUES (?,?,?,?,?,1,?)",
        (username, generate_password_hash(password), username, dept, role, "2026-08-05 00:00"),
    )
    conn.commit()
    conn.close()


@pytest.fixture(autouse=True)
def _pin_app_mod():
    """admin_routes._APP_MOD 是模块级全局单例；本文件测试期间固定指向本文件 app 模块，结束后恢复。"""
    prev = _admin_routes._APP_MOD
    _admin_routes.setup_admin(app_mod)
    yield
    _admin_routes._APP_MOD = prev


@pytest.fixture()
def env(tmp_path, monkeypatch):
    """临时 DB + 种子数据（3 部门任务 + 各角色用户）。"""
    monkeypatch.setattr(app_mod, "DB_PATH", tmp_path / "iso.db")
    monkeypatch.setattr(app_mod, "SEED_PATH", tmp_path / "no_seed.json")
    monkeypatch.setattr(app_mod, "OBSIDIAN_VAULT", "")
    app_mod.app.config["TESTING"] = True
    app_mod.init_db()
    _insert_task("t1", "信息化项目A", "信息化事业部", budget_val=100)
    _insert_task("t2", "培训项目B", "培训事业部", budget_val=200)
    _insert_task("t3", "教育项目C", "教育研究院", budget_val=300)
    _create_user("staff_xx", "member", "信息化事业部")
    _create_user("head_xx", "dept_head", "培训事业部")
    _create_user("gm_xx", "general_manager", "综合")
    c = app_mod.app.test_client()
    return c


def _login(c, username):
    r = c.post("/api/login", json={"username": username, "password": "pass1234"})
    assert r.status_code == 200, r.get_json()


def test_member_sees_only_own_dept(env):
    """员工只看本部门：信息化员工只见信息化项目。"""
    _login(env, "staff_xx")
    d = env.get("/api/tasks").get_json()
    depts = {t["dept"] for t in d["tasks"]}
    assert depts == {"信息化事业部"}
    assert len(d["tasks"]) == 1


def test_member_cannot_see_other_dept_even_with_param(env):
    """员工即使请求其它部门参数也被强制限定本部门。"""
    _login(env, "staff_xx")
    d = env.get("/api/tasks?dept=培训事业部").get_json()
    depts = {t["dept"] for t in d["tasks"]}
    assert depts == {"信息化事业部"}


def test_dept_head_sees_all(env):
    """事业部负责人可看全部。"""
    _login(env, "head_xx")
    d = env.get("/api/tasks").get_json()
    assert len(d["tasks"]) == 3


def test_gm_sees_all(env):
    """总经理可看全部。"""
    _login(env, "gm_xx")
    d = env.get("/api/tasks").get_json()
    assert len(d["tasks"]) == 3


def test_admin_sees_all(env):
    """系统管理员可看全部。"""
    r = env.post("/api/login", json={"username": "admin", "password": "admin123"})
    assert r.status_code == 200
    d = env.get("/api/tasks").get_json()
    assert len(d["tasks"]) == 3


def test_member_report_scoped(env):
    """员工基础报表只含本部门。"""
    _login(env, "staff_xx")
    d = env.get("/api/report?nature=bid&period=all").get_json()
    assert d["kpi"]["total"] == 1


def test_member_summary_scoped(env):
    """员工报表摘要只含本部门。"""
    _login(env, "staff_xx")
    r = env.get("/api/report/summary")
    assert r.status_code == 200
    d = r.get_json()
    assert d["kpi"]["total"] == 1
    assert "信息化事业部" in d["summary"]


def test_member_by_person_scoped(env):
    """员工按人统计只含本部门任务。"""
    _insert_task("t4", "信息化项目D", "信息化事业部", budget_val=50, owner_id="1", owner_name="系统管理员")
    _insert_task("t5", "培训项目E", "培训事业部", budget_val=60, owner_id="1", owner_name="系统管理员")
    _login(env, "staff_xx")
    d = env.get("/api/report/by-person").get_json()
    # 员工只见信息化：t1(未指派) + t4(信息化,负责人系统管理员)；培训的 t5 被隔离
    owner = next((p for p in d["owners"] if p["name"] == "系统管理员"), None)
    assert owner is not None
    assert owner["count"] == 1
    assert owner["budget"] == 50.0


def test_member_without_dept_sees_nothing(env, tmp_path, monkeypatch):
    """员工未设置部门 → 看不到任何项目。"""
    monkeypatch.setattr(app_mod, "DB_PATH", tmp_path / "iso2.db")
    monkeypatch.setattr(app_mod, "SEED_PATH", tmp_path / "no_seed.json")
    monkeypatch.setattr(app_mod, "OBSIDIAN_VAULT", "")
    app_mod.app.config["TESTING"] = True
    app_mod.init_db()
    _insert_task("t1", "信息化项目A", "信息化事业部")
    _create_user("nodept", "member", "")
    c = app_mod.app.test_client()
    _login(c, "nodept")
    d = c.get("/api/tasks").get_json()
    assert d["tasks"] == []
