"""电脑端看板（GET /api/v1/stats）与帮助页资源。

看板是一屏看完的数据汇总，最容易出的问题是：数字和列表口径不一致、
分桶日期按 UTC 算（北京时间早上 8 点前算到前一天）、部门没隔离。
"""
from __future__ import annotations

import sys
import uuid
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from r1 import create_app, ratelimit  # noqa: E402
from r1.core import Settings  # noqa: E402
from r1.seed import seed_demo  # noqa: E402

PW = "board-test-pw"


@pytest.fixture()
def env(tmp_path):
    ratelimit.reset_all()
    settings = Settings(tmp_path, dev=True, admin_password=PW, secret="board-secret")
    app = create_app(settings)
    info = seed_demo(settings, app.config["DB"])
    c = app.test_client()
    r = c.post("/api/v1/wx/session", json={"login": "admin", "password": PW})
    assert r.status_code == 200, r.get_json()
    c.environ_base["HTTP_AUTHORIZATION"] = "Bearer " + r.get_json()["token"]
    return {"client": c, "dept": info["dept"], "app": app, "settings": settings,
            "db": app.config["DB"], "info": info}


def get(env, path):
    return env["client"].get(path, headers={"Idempotency-Key": "k-" + uuid.uuid4().hex})


def test_board_requires_login(env):
    """B01 未登录不能看看板：401，前端应跳登录。"""
    c = env["app"].test_client()
    assert c.get(f"/api/v1/stats?deptId={env['dept']}").status_code == 401


def test_board_shape(env):
    """B02 看板一次返回所有块：六张卡 + 阶段分布 + 14 天柱状 + 客户 + 采集。"""
    r = get(env, f"/api/v1/stats?deptId={env['dept']}")
    assert r.status_code == 200, r.get_json()
    d = r.get_json()
    assert set(d["counts"]) == {"newThisWeek", "mineOpen", "pool", "overdueNodes",
                                "weekNodes", "openFollowups", "wonThisWeek"}
    assert len(d["daily"]) == 14, "柱状图要固定 14 天，缺的天补 0"
    # asOf 是 UTC 时间戳，过了北京零点就和"今天"不是同一天，所以另有 today 字段
    assert d["today"] == d["daily"][-1]["day"], "最后一天必须是北京时间的今天"
    assert d["today"] >= d["daily"][0]["day"]
    assert all({"day", "count"} == set(x) for x in d["daily"])
    assert isinstance(d["byState"], list) and isinstance(d["topAccounts"], list)
    assert "pipelineFen" in d["amounts"] and "wonThisWeekFen" in d["amounts"]
    assert d["health"] in {"ok", "partial", "failed", "stale", "running", "disabled"}
    assert d["weekStart"], "要告诉用户本周从哪天算起"


def test_board_counts_match_lists(env):
    """B03 看板数和列表条数同口径：待认领 = 列表 pool 的条数。"""
    d = get(env, f"/api/v1/stats?deptId={env['dept']}").get_json()
    pool = get(env, f"/api/v1/projects?deptId={env['dept']}&scope=pool").get_json()
    assert d["counts"]["pool"] == len(pool["items"]), "看板与列表口径必须一致"
    total_state = sum(x["count"] for x in d["byState"])
    assert total_state >= d["counts"]["pool"], "阶段分布要覆盖所有项目"


def test_board_new_capture_lands_today(env):
    """B04 新存一条线索：本周新增 +1，且落在柱状图今天那一根。"""
    before = get(env, f"/api/v1/stats?deptId={env['dept']}").get_json()
    r = env["client"].post("/api/v1/captures",
                           json={"mode": "lead", "deptId": env["dept"],
                                 "rawText": "今天普洱学院李老师说，下周想看看智慧教室方案，预算60万"},
                           headers={"Idempotency-Key": "k-" + uuid.uuid4().hex})
    assert r.status_code == 201, r.get_json()
    draft = r.get_json()
    r = env["client"].post(f"/api/v1/captures/{draft['id']}/commit", json={},
                           headers={"Idempotency-Key": "k-" + uuid.uuid4().hex,
                                    "If-Match": str(draft["version"])})
    assert r.status_code in (200, 201), r.get_json()

    after = get(env, f"/api/v1/stats?deptId={env['dept']}").get_json()
    assert after["counts"]["newThisWeek"] == before["counts"]["newThisWeek"] + 1
    today = after["today"]
    b = {x["day"]: x["count"] for x in before["daily"]}.get(today, 0)
    a = {x["day"]: x["count"] for x in after["daily"]}[today]
    assert a == b + 1, "北京时间当天的桶要算上新线索（不能按 UTC 算到前一天）"


def test_board_unknown_dept_404(env):
    """B05 部门 id 乱传：404，不泄漏别的部门数据。"""
    assert get(env, "/api/v1/stats?deptId=dp-not-exist").status_code == 404


def test_help_page_served(env):
    """B06 帮助页随首页一起下发：导航有「帮助」，正文讲清三步上手。"""
    html = env["app"].test_client().get("/").get_data(as_text=True)
    assert 'data-view="help"' in html
    assert 'id="view-help"' in html
    assert "三步上手" in html and "口头表达小抄" in html
    assert 'data-view="board"' in html and 'id="view-board"' in html
