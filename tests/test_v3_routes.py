"""v3.0 业务路由测试：客户主数据与可见范围、联系人脱敏、时间线、
成单里程碑与证据强制、材料清单、报价版本、事件流埋点。
"""

import importlib.util
import sqlite3
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
APP_FILE = REPO / "webapp" / "app.py"

_spec = importlib.util.spec_from_file_location("yundian_webapp_v3", APP_FILE)
assert _spec and _spec.loader
app_mod = importlib.util.module_from_spec(_spec)
sys.modules["yundian_webapp_v3"] = app_mod
_spec.loader.exec_module(app_mod)

sys.path.insert(0, str(REPO / "webapp"))
import admin_routes  # noqa: E402
import v3_routes  # noqa: E402

ADMIN = {"username": "admin", "password": "admin123"}


class Env:
    def __init__(self, client, user):
        self.client = client
        self.user = user


def _login(client, creds):
    resp = client.post("/api/login", json=creds)
    assert resp.status_code == 200, resp.get_data(as_text=True)
    return client


@pytest.fixture()
def env(tmp_path, monkeypatch):
    """独立临时库 + 已登录 admin 的 test_client。"""
    monkeypatch.setattr(app_mod, "DB_PATH", tmp_path / "v3.db")
    monkeypatch.setattr(app_mod, "SEED_PATH", tmp_path / "no_seed.json")
    monkeypatch.setattr(app_mod, "OBSIDIAN_VAULT", "")
    monkeypatch.setattr(v3_routes, "_APP_MOD", app_mod)
    monkeypatch.setattr(admin_routes, "_APP_MOD", app_mod)
    app_mod.app.config["TESTING"] = True
    app_mod.init_db()
    client = app_mod.app.test_client()
    _login(client, ADMIN)
    return Env(client, {"username": "admin", "display_name": "系统管理员", "role": "admin", "dept": "综合"})


def _add_user(username, role="member", dept="信息化事业部", display_name=""):
    conn = app_mod.get_db()
    conn.execute(
        "INSERT INTO users (username, password_hash, display_name, dept, role, active, created_at) "
        "VALUES (?,?,?,?,?,1,?)",
        (username, app_mod.generate_password_hash("pass1234"), display_name or username, dept, role, "2026-12-01"),
    )
    conn.commit()
    uid = conn.execute("SELECT id FROM users WHERE username=?", (username,)).fetchone()["id"]
    conn.close()
    return uid


def _client_for(username):
    client = app_mod.app.test_client()
    _login(client, {"username": username, "password": "pass1234"})
    return client


def _db():
    return app_mod.get_db()


def _task(env, title="云南省教育厅智慧教育平台建设项目（二期）", buyer="云南省教育厅",
          dept="信息化事业部", budget="860万", deadline="2026年12月26日 09:30"):
    r = env.client.post("/api/tasks", json={"title": title, "buyer": buyer, "dept": dept,
                                            "budget_raw": budget, "deadline": deadline})
    assert r.status_code == 200, r.get_data(as_text=True)
    return r.get_json()["id"]


# ---------- 客户沉淀 ----------

def test_task_creation_sinks_customer_and_event(env):
    tid = _task(env)
    conn = _db()
    row = conn.execute("SELECT customer_id FROM tasks WHERE id=?", (tid,)).fetchone()
    cid = row["customer_id"]
    assert cid, "创建机会时应把采购单位沉淀成客户"
    cust = conn.execute("SELECT * FROM customers WHERE id=?", (cid,)).fetchone()
    assert cust["name"] == "云南省教育厅"
    assert cust["dept"] == "信息化事业部"
    types = {r["type"] for r in conn.execute("SELECT type FROM events WHERE entity='task' AND entity_id=?", (tid,))}
    assert {"task_created"} <= types
    conn.close()


def test_customer_list_contains_rollup(env):
    tid = _task(env)
    env.client.post(f"/api/tasks/{tid}/status", json={"status": "won"})
    r = env.client.get("/api/customers")
    data = r.get_json()
    assert r.status_code == 200 and data["total"] == 1
    item = data["customers"][0]
    assert item["projects"] == 1
    assert item["wins"] == 1
    assert item["won_amount"] == 860.0
    assert "window" in item


def test_create_customer_validation_and_duplicate(env):
    assert env.client.post("/api/customers", json={"name": "云"}).status_code == 400
    ok = env.client.post("/api/customers", json={"name": "昆明市第一人民医院", "region": "昆明"})
    assert ok.status_code == 201
    dup = env.client.post("/api/customers", json={"name": "昆明市第一人民医院"})
    assert dup.status_code == 409


def test_customer_member_scope(env):
    cid_admin = env.client.post("/api/customers", json={"name": "云南省应急管理厅", "owner": "张三"}).get_json()["customer"]["id"]
    _add_user("lisi", role="member", display_name="李四")
    client = _client_for("lisi")

    lst = client.get("/api/customers").get_json()
    assert lst["total"] == 0, "员工不应看到别人的客户"
    assert client.get(f"/api/customers/{cid_admin}").status_code == 403

    cid_own = client.post("/api/customers", json={"name": "云南交通运输职业学院"}).get_json()["customer"]["id"]
    mine = client.get("/api/customers").get_json()
    assert [c["id"] for c in mine["customers"]] == [cid_own]
    assert client.get(f"/api/customers/{cid_own}").status_code == 200


def test_dept_head_sees_dept_customers(env):
    env.client.post("/api/customers", json={"name": "云南省教育厅", "dept": "信息化事业部"})
    env.client.post("/api/customers", json={"name": "省税务局培训中心", "dept": "培训事业部"})
    _add_user("zhangsan", role="dept_head", dept="信息化事业部", display_name="张三")
    client = _client_for("zhangsan")
    names = [c["name"] for c in client.get("/api/customers").get_json()["customers"]]
    assert "云南省教育厅" in names and "省税务局培训中心" not in names


def test_contact_phone_is_masked_and_encrypted(env):
    cid = env.client.post("/api/customers", json={"name": "盘龙区教育体育局"}).get_json()["customer"]["id"]
    r = env.client.post(f"/api/customers/{cid}/contacts",
                        json={"name": "王主任", "title": "信息中心", "phone": "13812345678"})
    assert r.status_code == 201
    assert r.get_json()["contact"]["phone"] == "138****5678"

    conn = _db()
    stored = conn.execute("SELECT phone_enc FROM contacts WHERE customer_id=?", (cid,)).fetchone()["phone_enc"]
    conn.close()
    assert "13812345678" not in stored, "整号不能明文落库"
    assert v3_routes.decrypt_phone(stored) == "13812345678"

    detail = env.client.get(f"/api/customers/{cid}").get_json()
    assert detail["contacts"][0]["phone"] == "138****5678"


def test_customer_timeline_merges_events_and_opportunities(env):
    tid = _task(env)
    cid = _db().execute("SELECT customer_id FROM tasks WHERE id=?", (tid,)).fetchone()["customer_id"]
    env.client.post(f"/api/tasks/{tid}/status", json={"status": "registered"})
    env.client.post(f"/api/tasks/{tid}/progress", json={"content": "已提交报名材料"})

    data = env.client.get(f"/api/customers/{cid}/timeline").get_json()
    types = [e["type"] for e in data["timeline"]]
    assert "opportunity" in types
    assert "status_changed" in types
    assert "progress_added" in types


def test_status_change_records_from_to(env):
    tid = _task(env)
    env.client.post(f"/api/tasks/{tid}/status", json={"status": "evaluating"})
    conn = _db()
    row = conn.execute(
        "SELECT payload FROM events WHERE entity='task' AND entity_id=? AND type='status_changed' "
        "ORDER BY id DESC LIMIT 1", (tid,)
    ).fetchone()
    conn.close()
    assert '"from": "pending"' in row["payload"] and '"to": "evaluating"' in row["payload"]


# ---------- 成单 ----------

def test_milestones_generate_and_evidence_required(env):
    tid = _task(env)
    gen = env.client.post(f"/api/tasks/{tid}/milestones/generate").get_json()
    assert len(gen["milestones"]) == 7
    labels = [m["label"] for m in gen["milestones"]]
    assert labels[0] == "报名" and labels[-1] == "结果公示"

    mid = gen["milestones"][0]["id"]
    assert env.client.post(f"/api/milestones/{mid}/done", json={}).status_code == 400, "没有证据不能勾选"

    ok = env.client.post(f"/api/milestones/{mid}/done", json={"evidence": "报名回执截图 2026-12-20"})
    assert ok.status_code == 200 and ok.get_json()["milestone"]["done_at"]

    # 幂等：再生成一次不重复建节点
    assert len(env.client.post(f"/api/tasks/{tid}/milestones/generate").get_json()["milestones"]) == 7
    # 重复完成被拒
    assert env.client.post(f"/api/milestones/{mid}/done", json={"evidence": "x"}).status_code == 404
    # 撤销后证据清除
    assert env.client.post(f"/api/milestones/{mid}/undo").status_code == 200
    items = env.client.get(f"/api/tasks/{tid}/milestones").get_json()["milestones"]
    assert items[0]["done"] is False and items[0]["evidence_id"] == ""


def test_milestones_overdue_flag(env):
    tid = _task(env, deadline="2026年1月2日 09:00")  # 早于今天，报名等节点必然逾期
    items = env.client.post(f"/api/tasks/{tid}/milestones/generate").get_json()["milestones"]
    assert items[0]["overdue"] is True and items[0]["overdue_days"] > 0


def test_materials_checklist_and_submit(env):
    tid = _task(env)
    data = env.client.get(f"/api/tasks/{tid}/materials").get_json()
    assert data["total"] == 12 and data["done"] == 0

    bad = env.client.post(f"/api/tasks/{tid}/materials", json={"name": "财务与纳税证明"})
    assert bad.status_code == 400
    good = env.client.post(f"/api/tasks/{tid}/materials",
                           json={"name": "财务与纳税证明", "evidence": "扫描件 2026-12-20"})
    assert good.status_code == 201

    after = env.client.get(f"/api/tasks/{tid}/materials").get_json()
    assert after["done"] == 1
    done_item = [m for m in after["materials"] if m["done"]][0]
    assert done_item["name"] == "财务与纳税证明"


def test_quotes_version_and_task_total(env):
    tid = _task(env)
    assert env.client.post(f"/api/tasks/{tid}/quotes", json={"version": "v1"}).status_code == 400
    r = env.client.post(f"/api/tasks/{tid}/quotes", json={"version": "v3", "total": 860, "cost": 620})
    assert r.status_code == 201
    items = env.client.get(f"/api/tasks/{tid}/quotes").get_json()["quotes"]
    assert items[0]["version"] == "v3" and items[0]["total"] == 860
    conn = _db()
    assert conn.execute("SELECT quote_total FROM tasks WHERE id=?", (tid,)).fetchone()["quote_total"] == 860
    conn.close()


def test_customers_page_served(env):
    r = env.client.get("/customers")
    assert r.status_code == 200
    assert "客户台账" in r.get_data(as_text=True)
    assert app_mod.app.test_client().get("/customers").status_code == 302


def test_deal_routes_require_login(env):
    client = app_mod.app.test_client()
    assert client.get("/api/customers").status_code == 401
    assert client.get("/api/tasks/x/milestones").status_code == 401


def test_backfill_customers_moves_legacy_rows(tmp_path):
    """历史机会没有 customer_id 时，backfill 能补出客户并回填。"""
    from yundian.storage.customers import backfill_customers

    db = tmp_path / "legacy.db"
    conn = sqlite3.connect(db)
    conn.executescript(
        """
        CREATE TABLE tasks (id TEXT PRIMARY KEY, buyer TEXT DEFAULT '', dept TEXT DEFAULT '',
                            owner_name TEXT DEFAULT '', customer_id TEXT DEFAULT '');
        CREATE TABLE customers (id TEXT PRIMARY KEY, name TEXT NOT NULL, alias TEXT DEFAULT '',
                                region TEXT DEFAULT '', dept TEXT DEFAULT '', owner TEXT DEFAULT '',
                                temperature TEXT DEFAULT '', cycle_days INTEGER,
                                created_at TEXT DEFAULT '', updated_at TEXT DEFAULT '');
        INSERT INTO tasks (id, buyer, dept) VALUES ('t1', '云南省教育厅', '信息化事业部');
        INSERT INTO tasks (id, buyer, dept) VALUES ('t2', '云南省教育厅', '信息化事业部');
        """
    )
    conn.commit()
    stats = backfill_customers(conn)
    assert stats == {"customers_created": 1, "tasks_linked": 2}
    assert conn.execute("SELECT COUNT(*) FROM customers").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM tasks WHERE customer_id <> ''").fetchone()[0] == 2
    # 再跑一次不重复建客户
    assert backfill_customers(conn) == {"customers_created": 0, "tasks_linked": 0}
    conn.close()
