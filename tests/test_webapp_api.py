"""webapp Flask API 集成测试（v0.1.1 新能力）。

覆盖本轮用户反馈新增/增强的看板 API：
- POST /api/tasks   手动添加（标题校验 / nature→biddable / 返回任务 / remark 保存 / budget 解析）
- GET  /api/tasks   多条件筛选（dept / biddable / nature / status 多值逗号分隔）
- PUT  /api/tasks/<id>    编辑任务（budget_val 随 budget_raw 更新、nature 同步 biddable）
- GET  /api/tasks/<id>    任务详情（任务字段 + progress 时间线）
- /api/report/summary 与 /api/report/export（后端尚未注册时自动 skip，注册后转正）

测试隔离：monkeypatch webapp.app 的 DB_PATH / SEED_PATH / OBSIDIAN_VAULT，
每个测试使用独立临时 SQLite 文件，绝不触碰 webapp/data/tasks.db 与用户 Obsidian。
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

_WEBAPP_APP = Path(__file__).resolve().parents[1] / "webapp" / "app.py"
_spec = importlib.util.spec_from_file_location("yundian_webapp_app", _WEBAPP_APP)
assert _spec and _spec.loader
app_mod = importlib.util.module_from_spec(_spec)
sys.modules["yundian_webapp_app"] = app_mod
_spec.loader.exec_module(app_mod)

LOGIN_JSON = {"username": "admin", "password": "admin123"}


# ---------- helpers ----------

def _route_exists(method: str, rule: str) -> bool:
    """判断指定 method + rule 是否已注册（用于对未完成能力自动 skip）。"""
    return any(r.rule == rule and method in r.methods for r in app_mod.app.url_map.iter_rules())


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
    conn.commit()
    conn.close()


def _insert_progress(task_id, content, name="测试员", ts="2026-08-05 10:00"):
    conn = app_mod.get_db()
    conn.execute(
        "INSERT INTO progress (task_id, name, content, ts) VALUES (?,?,?,?)",
        (task_id, name, content, ts),
    )
    conn.commit()
    conn.close()


def _fetch_task(task_id):
    conn = app_mod.get_db()
    row = conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
    conn.close()
    return dict(row) if row else None


# ---------- fixtures ----------

@pytest.fixture()
def client(tmp_path, monkeypatch):
    """已登录的 test_client + 独立临时 DB（不导入种子、不写 Obsidian）。"""
    monkeypatch.setattr(app_mod, "DB_PATH", tmp_path / "test_tasks.db")
    monkeypatch.setattr(app_mod, "SEED_PATH", tmp_path / "no_seed.json")
    monkeypatch.setattr(app_mod, "OBSIDIAN_VAULT", "")
    app_mod.app.config["TESTING"] = True
    app_mod.init_db()
    c = app_mod.app.test_client()
    resp = c.post("/api/login", json=LOGIN_JSON)
    assert resp.status_code == 200
    return c


# ---------- POST /api/tasks 手动添加 ----------

def test_create_task_rejects_short_title(client):
    r = client.post("/api/tasks", json={"title": "短"})
    assert r.status_code == 400
    assert "至少" in r.get_json()["error"]


def test_create_task_rejects_blank_title(client):
    r = client.post("/api/tasks", json={"title": "   "})
    assert r.status_code == 400


def test_create_task_returns_ok_id_and_task(client):
    r = client.post("/api/tasks", json={"title": "云南省某单位智慧校园建设项目"})
    assert r.status_code == 200
    data = r.get_json()
    assert data["ok"] is True
    assert data["id"].startswith("manual_")
    # 返回完整任务（供前端刷新后展示，问题 #4 详情视图基础）
    task = data["task"]
    assert task["id"] == data["id"]
    assert task["title"] == "云南省某单位智慧校园建设项目"
    assert task["progress"] == []


def test_create_task_nature_maps_biddable(client):
    for nature, expected in (("投标机会", 1), ("结果参考", 0), ("市场情报", 0)):
        r = client.post("/api/tasks", json={"title": f"测试项目-{nature}", "nature": nature})
        assert r.status_code == 200, nature
        row = _fetch_task(r.get_json()["id"])
        assert row["biddable"] == expected, nature
        assert row["nature"] == nature


def test_create_task_invalid_nature_defaults_to_biddable(client):
    r = client.post("/api/tasks", json={"title": "测试项目-异常性质", "nature": "随便写的"})
    assert r.status_code == 200
    row = _fetch_task(r.get_json()["id"])
    assert row["nature"] == "投标机会"
    assert row["biddable"] == 1


def test_create_task_saves_remark_and_parses_budget(client):
    r = client.post("/api/tasks", json={
        "title": "云南省某单位智慧校园建设项目",
        "remark": "客户经理：李工，重点跟进",
        "budget_raw": "120.5万元",
    })
    assert r.status_code == 200
    row = _fetch_task(r.get_json()["id"])
    assert row["remark"] == "客户经理：李工，重点跟进"
    assert row["budget_raw"] == "120.5万元"
    assert row["budget_val"] == pytest.approx(120.5)
    assert row["status"] == "pending"
    assert row["manual"] == 1


def test_create_task_default_dept(client):
    r = client.post("/api/tasks", json={"title": "云南省某单位智慧校园建设项目"})
    assert r.status_code == 200
    assert _fetch_task(r.get_json()["id"])["dept"] == "信息化事业部"


# ---------- GET /api/tasks 多条件筛选 ----------

def test_tasks_requires_login():
    c = app_mod.app.test_client()
    assert c.get("/api/tasks").status_code == 401


def test_tasks_list_returns_progress(client):
    _insert_task("t1")
    _insert_progress("t1", "已电话沟通，预算在走审批")
    r = client.get("/api/tasks")
    assert r.status_code == 200
    tasks = r.get_json()["tasks"]
    assert len(tasks) == 1
    t = tasks[0]
    assert t["id"] == "t1"
    assert t["biddable"] is True
    assert t["progress"][0]["content"] == "已电话沟通，预算在走审批"


def test_tasks_filter_dept(client):
    _insert_task("t1", dept="信息化事业部")
    _insert_task("t2", dept="培训事业部", title="培训中心实训室建设项目")
    r = client.get("/api/tasks?dept=培训事业部")
    assert [t["id"] for t in r.get_json()["tasks"]] == ["t2"]


def test_tasks_filter_biddable(client):
    _insert_task("t1", biddable=1)
    _insert_task("t2", biddable=0, nature="结果参考", title="某项目中标结果公示")
    r = client.get("/api/tasks?biddable=1")
    tasks = r.get_json()["tasks"]
    assert [t["id"] for t in tasks] == ["t1"]
    assert all(t["biddable"] for t in tasks)


def test_tasks_filter_nature(client):
    _insert_task("t1", biddable=1, nature="投标机会")
    _insert_task("t2", biddable=0, nature="结果参考", title="某项目中标结果公示")
    r = client.get("/api/tasks?nature=结果参考")
    assert [t["id"] for t in r.get_json()["tasks"]] == ["t2"]


def test_tasks_filter_status_multi(client):
    """status 逗号分隔多值（问题 #8：某事业部 + 可投标 + 某状态组合筛选的一环）。"""
    _insert_task("t1", status="won", dept="信息化事业部")
    _insert_task("t2", status="bid", dept="信息化事业部")
    _insert_task("t3", status="pending", dept="培训事业部")
    r = client.get("/api/tasks?status=won,bid")
    assert r.status_code == 200
    assert {t["id"] for t in r.get_json()["tasks"]} == {"t1", "t2"}


def test_tasks_filter_combined(client):
    """组合筛选：事业部 + 可投标 + 状态（问题 #8）。"""
    _insert_task("t1", dept="信息化事业部", biddable=1, status="won")
    _insert_task("t2", dept="信息化事业部", biddable=1, status="bid")
    _insert_task("t3", dept="培训事业部", biddable=1, status="won")
    _insert_task("t4", dept="信息化事业部", biddable=0, status="won", nature="结果参考",
                 title="某项目中标结果公示")
    r = client.get("/api/tasks?dept=信息化事业部&biddable=1&status=won,bid")
    assert r.status_code == 200
    assert {t["id"] for t in r.get_json()["tasks"]} == {"t1", "t2"}


# ---------- GET /api/tasks/<id> 详情 ----------

def test_get_task_detail_returns_task_and_progress(client):
    _insert_task("t1", remark="详情备注")
    _insert_progress("t1", "第一次反馈")
    _insert_progress("t1", "第二次反馈", ts="2026-08-05 11:00")
    r = client.get("/api/tasks/t1")
    assert r.status_code == 200
    task = r.get_json()["task"]
    assert task["id"] == "t1"
    assert task["title"] == "云南省某单位智慧校园建设项目"
    assert task["remark"] == "详情备注"
    assert len(task["progress"]) == 2


def test_get_task_detail_not_found(client):
    r = client.get("/api/tasks/not_exists")
    assert r.status_code == 404
    assert "不存在" in r.get_json()["error"]


# ---------- PUT /api/tasks/<id> 编辑 ----------

def test_update_task_edits_fields_and_budget(client):
    _insert_task("t1", budget_raw="100万", budget_val=100.0)
    r = client.put("/api/tasks/t1", json={
        "title": "更新后的项目名称",
        "budget_raw": "200万",
        "remark": "编辑后的备注",
        "deadline": "2026-09-30",
        "status": "evaluating",
    })
    assert r.status_code == 200
    data = r.get_json()
    assert data["ok"] is True
    row = _fetch_task("t1")
    assert row["title"] == "更新后的项目名称"
    assert row["budget_raw"] == "200万"
    assert row["budget_val"] == pytest.approx(200.0)  # budget_val 随 budget_raw 更新
    assert row["remark"] == "编辑后的备注"
    assert row["deadline"] == "2026-09-30"
    assert row["status"] == "evaluating"


def test_update_task_nature_syncs_biddable(client):
    _insert_task("t1", biddable=1, nature="投标机会")
    r = client.put("/api/tasks/t1", json={"nature": "结果参考"})
    assert r.status_code == 200
    row = _fetch_task("t1")
    assert row["nature"] == "结果参考"
    assert row["biddable"] == 0


def test_update_task_invalid_budget_clears_value(client):
    _insert_task("t1", budget_raw="100万", budget_val=100.0)
    r = client.put("/api/tasks/t1", json={"budget_raw": "预算待定"})
    assert r.status_code == 200
    row = _fetch_task("t1")
    assert row["budget_raw"] == "预算待定"
    assert row["budget_val"] is None


def test_update_task_rejects_short_title(client):
    _insert_task("t1")
    r = client.put("/api/tasks/t1", json={"title": "短"})
    assert r.status_code == 400


def test_update_task_rejects_invalid_status(client):
    _insert_task("t1")
    r = client.put("/api/tasks/t1", json={"status": "nonsense"})
    assert r.status_code == 400


def test_update_task_no_fields(client):
    _insert_task("t1")
    r = client.put("/api/tasks/t1", json={})
    assert r.status_code == 400


def test_update_task_not_found(client):
    r = client.put("/api/tasks/not_exists", json={"title": "任意合法项目标题"})
    assert r.status_code == 404


# ---------- 报表摘要 / 导出（后端注册后转正） ----------

needs_report_summary = pytest.mark.skipif(
    not _route_exists("GET", "/api/report/summary"),
    reason="/api/report/summary 尚未注册（后端待开发）",
)
needs_report_export = pytest.mark.skipif(
    not _route_exists("GET", "/api/report/export"),
    reason="/api/report/export 尚未注册（后端待开发）",
)


@needs_report_summary
def test_report_summary_shape(client):
    _insert_task("t1", biddable=1, status="won", budget_raw="100万", budget_val=100.0)
    r = client.get("/api/report/summary")
    assert r.status_code == 200
    data = r.get_json()
    assert "kpi" in data
    assert data["kpi"]["total"] >= 1
    assert data["kpi"]["bid_count"] >= 1


@needs_report_export
def test_report_export_returns_text(client):
    _insert_task("t1", title="导出测试项目")
    r = client.get("/api/report/export")
    assert r.status_code == 200
    assert "text/plain" in r.content_type
    assert "导出测试项目" in r.get_data(as_text=True)


# ---------- DELETE /api/tasks/<id> 删除 ----------

def test_delete_task_removes_task_and_progress(client):
    """删除任务及其进展，任务列表不再包含。"""
    _insert_task("del1", title="云南省待删除项目")
    _insert_progress("del1", "张三", "值得跟进")
    r = client.delete("/api/tasks/del1")
    assert r.status_code == 200
    assert r.get_json()["ok"] is True
    assert _fetch_task("del1") is None  # 任务已删除
    conn = app_mod.get_db()
    n = conn.execute("SELECT COUNT(*) AS c FROM progress WHERE task_id='del1'").fetchone()["c"]
    conn.close()
    assert n == 0  # 进展一并清除


def test_delete_task_requires_login(tmp_path, monkeypatch):
    """未登录删除 → 401。"""
    monkeypatch.setattr(app_mod, "DB_PATH", tmp_path / "t.db")
    monkeypatch.setattr(app_mod, "SEED_PATH", tmp_path / "no_seed.json")
    monkeypatch.setattr(app_mod, "OBSIDIAN_VAULT", "")
    app_mod.app.config["TESTING"] = True
    app_mod.init_db()
    c = app_mod.app.test_client()
    _insert_task("del2", title="云南省待删除项目2")
    assert c.delete("/api/tasks/del2").status_code == 401


def test_delete_task_not_found(client):
    """删除不存在的任务 → 404。"""
    r = client.delete("/api/tasks/no_such_task")
    assert r.status_code == 404
