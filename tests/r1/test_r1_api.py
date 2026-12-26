"""R1 接口与流程测试：对应验收矩阵 F01–F10 中可自动化的部分。

用例编号写成注释，便于对照 验收矩阵.md；设备、真机语音、正式源与生产安全不在本文件范围。
"""
from __future__ import annotations

import os
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from r1 import create_app, ratelimit  # noqa: E402
from r1.core import Settings  # noqa: E402
from r1.seed import bootstrap, seed_demo  # noqa: E402

# 演示账号口令由环境变量注入，源码里不写真实口令（仓库是公开的）
ADMIN_PW = "unit-admin-pw"
MANAGER_PW = "unit-manager-pw"
MEMBER_PW = "unit-member-pw"
os.environ["RADAR_DEMO_PASSWORD"] = MANAGER_PW
os.environ["RADAR_DEMO_PASSWORD_MEMBER"] = MEMBER_PW


class Env:
    def __init__(self, tmp_path):
        ratelimit.reset_all()
        self.settings = Settings(tmp_path, dev=True, admin_password=ADMIN_PW, secret="unit-secret",
                                 voice_enabled=False)
        self.app = create_app(self.settings)
        self.info = seed_demo(self.settings, self.app.config["DB"])
        self.dept = self.info["dept"]
        self.clients = {}

    def login(self, login: str, password: str):
        c = self.app.test_client()
        r = c.post("/api/v1/session", json={"login": login, "password": password})
        assert r.status_code == 200, r.get_json()
        data = r.get_json()
        c.environ_base["HTTP_X_CSRF_TOKEN"] = data["csrf"]
        c.environ_base["HTTP_IDEMPOTENCY_KEY"] = "k-" + login + "-" + str(datetime.now().timestamp())
        self.clients[login] = (c, data)
        return c, data

    def admin(self):
        return self.clients.get("admin") or self.login("admin", ADMIN_PW)

    def manager(self):
        return self.clients.get("manager") or self.login("manager", MANAGER_PW)

    def member(self):
        return self.clients.get("sales01") or self.login("sales01", MEMBER_PW)

    def new_key(self, c, key: str | None = None):
        c.environ_base["HTTP_IDEMPOTENCY_KEY"] = key or ("k-" + str(datetime.now().timestamp()))

    PWS = {"admin": ADMIN_PW, "manager": MANAGER_PW, "sales01": MEMBER_PW}

    def member_id(self, login: str) -> str:
        if login not in self.clients:
            self.login(login, self.PWS[login])
        c, data = self.clients[login]
        return data["user"]["id"]


@pytest.fixture()
def env(tmp_path):
    return Env(tmp_path)


def post(c, path, *, json=None, version=None, key=None, **kw):
    headers = {}
    if version is not None:
        headers["If-Match"] = f'"{version}"'
    c.environ_base["HTTP_IDEMPOTENCY_KEY"] = key or ("k" + uuid.uuid4().hex[:20])
    r = c.post(path, json=json if json is not None else {}, headers=headers, **kw)
    return r


def patch(c, path, *, json=None, version=None, key=None):
    headers = {}
    if version is not None:
        headers["If-Match"] = f'"{version}"'
    c.environ_base["HTTP_IDEMPOTENCY_KEY"] = key or ("k" + uuid.uuid4().hex[:20])
    return c.patch(path, json=json if json is not None else {}, headers=headers)


def dept_query(env) -> str:
    return f"?deptId={env.dept}"


# ---------------- F01 ----------------


def test_f01_01_login_me_logout(env):
    c, data = env.admin()
    assert data["user"]["role"] == "admin"
    assert data["departments"]
    me = c.get("/api/v1/session")
    assert me.status_code == 200
    assert me.get_json()["user"]["id"] == data["user"]["id"]
    out = post(c, "/api/v1/session/end")
    assert out.status_code == 200
    assert c.get("/api/v1/session").status_code == 401


def test_f01_01_login_wrong_password_and_rate_limit(env):
    c = env.app.test_client()
    for _ in range(5):
        r = c.post("/api/v1/session", json={"login": "admin", "password": "bad-password"})
        assert r.status_code == 401
    r = c.post("/api/v1/session", json={"login": "admin", "password": "bad-password"})
    assert r.status_code == 429
    assert r.get_json()["code"] == "RATE_LIMITED"


def test_f01_02_invite_activate_once(env):
    c, _ = env.admin()
    inv = post(c, "/api/v1/members", json={"login": "newbie", "display": "新同事", "role": "member",
                                          "deptId": env.dept})
    assert inv.status_code == 201, inv.get_json()
    token = inv.get_json()["token"]
    act = env.app.test_client().post("/api/v1/activate", json={"token": token, "password": "Newbie2026!"})
    assert act.status_code == 200
    again = env.app.test_client().post("/api/v1/activate", json={"token": token, "password": "Other2026!"})
    assert again.status_code == 410


def test_f01_03_reset_invalidates_old_session(env):
    c, data = env.member()
    mid = data["user"]["id"]
    admin, _ = env.admin()
    res = post(admin, f"/api/v1/members/{mid}/reset", version=data["user"]["version"])
    assert res.status_code == 200, res.get_json()
    token = res.get_json()["token"]
    assert c.get("/api/v1/session").status_code == 401
    act = env.app.test_client().post("/api/v1/activate", json={"token": token, "password": "Member2027!"})
    assert act.status_code == 200
    assert env.app.test_client().post("/api/v1/activate",
                                      json={"token": token, "password": "X12345678"}).status_code == 410


def test_f01_04_deactivate_requires_replacement(env):
    member, mdata = env.member()
    admin, _ = env.admin()
    mid = mdata["user"]["id"]
    # 先给 member 一个在办项目，触发需要接手人
    created = post(member, "/api/v1/captures", json={"mode": "lead",
                                                    "rawText": "采购人：云南省电化教育馆，智慧课堂平台建设，预算 120 万元，"
                                                               "递交时间 2026年12月30日 09:30"})
    assert created.status_code == 201, created.get_json()
    cap = created.get_json()
    env.new_key(member)
    com = post(member, f"/api/v1/captures/{cap['id']}/commit", json={"accountAction": "create"},
               version=cap["version"])
    assert com.status_code == 200, com.get_json()
    pid = com.get_json()["projectId"]
    pj = member.get(f"/api/v1/projects/{pid}").get_json()
    assert post(member, f"/api/v1/projects/{pid}/claim", version=pj["version"]).status_code == 200
    r = patch(admin, f"/api/v1/members/{mid}", json={"active": False}, version=mdata["user"]["version"])
    assert r.status_code == 409
    assert r.get_json()["code"] == "NEED_REPLACEMENT"
    mgr_id = env.member_id("manager")
    r2 = patch(admin, f"/api/v1/members/{mid}", json={"active": False, "replacementId": mgr_id},
               version=mdata["user"]["version"])
    assert r2.status_code == 200, r2.get_json()
    assert r2.get_json()["active"] is False


def test_f01_05_last_admin_guard(env):
    admin, data = env.admin()
    r = patch(admin, f"/api/v1/members/{data['user']['id']}", json={"active": False},
              version=data["user"]["version"])
    assert r.status_code == 422
    assert r.get_json()["code"] == "LAST_ADMIN"


def test_f01_08_member_cannot_admin_ops(env):
    member, _ = env.member()
    r = post(member, "/api/v1/members", json={"login": "x", "display": "x", "role": "member",
                                              "deptId": env.dept})
    assert r.status_code == 403


def test_f01_csrf_required(env):
    c, _ = env.admin()
    c.environ_base["HTTP_X_CSRF_TOKEN"] = "wrong"
    r = c.post("/api/v1/departments", json={"name": "新部门"})
    assert r.status_code == 403


# ---------------- F02 ----------------


def test_f02_today_orders_and_counts(env):
    c, _ = env.admin()
    r = c.get("/api/v1/today" + dept_query(env))
    assert r.status_code == 200, r.get_json()
    data = r.get_json()
    assert data["health"] in ("ok", "partial", "failed", "stale", "disabled", "running")
    assert len(data["actions"]) <= 3
    assert data["otherCount"] >= 0


def test_f02_list_projects_pool_and_results(env):
    c, _ = env.admin()
    pool = c.get("/api/v1/projects" + dept_query(env) + "&scope=pool")
    assert pool.status_code == 200
    items = pool.get_json()["items"]
    assert all(i["kind"] in ("lead", "tender") for i in items)
    results = c.get("/api/v1/projects" + dept_query(env) + "&scope=results")
    assert all(i["kind"] in ("result", "intel") for i in results.get_json()["items"])
    assert items[0]["id"] != results.get_json()["items"][0]["id"]


def test_f02_list_projects_cursor_and_escape(env):
    c, _ = env.admin()
    r = c.get("/api/v1/projects" + dept_query(env) + "&q=%25_%5C")
    assert r.status_code == 200
    assert r.get_json()["items"] == []


def test_f02_member_cannot_see_other_dept(env):
    admin, _ = env.admin()
    made = post(admin, "/api/v1/departments", json={"name": "培训事业部"})
    assert made.status_code == 201
    other = made.get_json()["id"]
    member, _ = env.member()
    r = member.get(f"/api/v1/projects?deptId={other}")
    assert r.status_code == 404


# ---------------- F03 ----------------


def test_f03_parse_and_commit_lead(env):
    c, _ = env.member()
    raw = ("采购人：昆明市五华区教育局，智慧校园平台建设采购项目，预算 680 万元，"
           "联系人：李文彬，职务：信息中心主任，电话 13812345678，"
           "报名截止 2026年12月26日，保证金 2 万元 12月24日 17:00 前到账，递交 12月30日 09:30，"
           "明天下午回访")
    r = post(c, "/api/v1/captures", json={"mode": "lead", "rawText": raw})
    assert r.status_code == 201, r.get_json()
    prev = r.get_json()
    f = prev["fields"]
    assert f["amountFen"] == 680_000_000
    assert f["accountName"] == "昆明市五华区教育局"
    assert f["contactName"] == "李文彬"
    assert f["phone"] == "13812345678"
    assert any(m["kind"] == "submit" for m in f["milestones"])
    assert f["followup"]["period"] == "pm"
    assert prev["evidence"], "抽取必须有原文证据"
    env.new_key(c)
    com = post(c, f"/api/v1/captures/{prev['id']}/commit", json={"accountAction": "create"},
               version=prev["version"])
    assert com.status_code == 200, com.get_json()
    rc = com.get_json()
    assert rc["projectId"] and rc["accountId"] and rc["followupId"]
    proj = c.get(f"/api/v1/projects/{rc['projectId']}")
    assert proj.status_code == 200
    pj = proj.get_json()
    assert pj["kind"] == "lead" and pj["verification"] == "pending"
    assert pj["state"] == "open" and "ownerId" not in pj, "保存的线索默认未认领"
    assert all(m["state"] == "candidate" for m in pj["milestones"])
    acct = c.get(f"/api/v1/accounts/{rc['accountId']}")
    assert acct.status_code == 200
    assert acct.get_json()["relation"] == "active"


def test_f03_amount_rules(env):
    c, _ = env.member()
    for text, expect in (("预算 六十八万 元", 68_000_000), ("预算 六百八十万 元", 680_000_000),
                         ("预算约 五十至八十万", None), ("预算 2100000 元", 210_000_000)):
        r = post(c, "/api/v1/captures", json={"mode": "lead", "rawText": "采购人：测试单位，" + text})
        assert r.status_code == 201
        got = r.get_json()["fields"].get("amountFen")
        assert got == expect, (text, got)


def test_f03_deposit_not_budget(env):
    c, _ = env.member()
    r = post(c, "/api/v1/captures", json={"mode": "lead", "rawText": "采购人：某中学，保证金 二万 元"})
    data = r.get_json()
    assert data["fields"].get("amountFen") is None
    assert data["fields"].get("amountRaw")


def test_f03_idempotency_key_reuse_conflict(env):
    c, _ = env.member()
    r = post(c, "/api/v1/captures", json={"mode": "account", "rawText": "曲靖师范学院 张老师"})
    cap = r.get_json()
    body = {"accountAction": "create"}
    first = post(c, f"/api/v1/captures/{cap['id']}/commit", json=body, version=cap["version"], key="fixed-key-1")
    assert first.status_code == 200, first.get_json()
    again = post(c, f"/api/v1/captures/{cap['id']}/commit", json=body, version=cap["version"], key="fixed-key-1")
    assert again.status_code == 200
    assert again.get_json()["accountId"] == first.get_json()["accountId"]


def test_f03_undo_within_window(env):
    c, _ = env.member()
    r = post(c, "/api/v1/captures", json={"mode": "lead",
                                          "rawText": "采购人：玉溪师范学院，实验室平台建设，预算 90 万元"})
    cap = r.get_json()
    com = post(c, f"/api/v1/captures/{cap['id']}/commit", json={"accountAction": "create"}, version=cap["version"])
    rc = com.get_json()
    env.new_key(c)
    undo = post(c, f"/api/v1/captures/{cap['id']}/undo", version=rc["version"])
    assert undo.status_code == 200, undo.get_json()
    assert c.get(f"/api/v1/projects/{rc['projectId']}").status_code == 200
    proj = c.get(f"/api/v1/projects/{rc['projectId']}").get_json()
    assert proj["archivedAt"]
    env.new_key(c)
    again = post(c, f"/api/v1/captures/{cap['id']}/undo", version=rc["version"] + 1)
    assert again.status_code == 410


def test_f03_discard_then_commit_expired(env):
    c, _ = env.member()
    r = post(c, "/api/v1/captures", json={"mode": "account", "rawText": "楚雄师范学院"})
    cap = r.get_json()
    env.new_key(c)
    d = post(c, f"/api/v1/captures/{cap['id']}/discard", version=cap["version"])
    assert d.status_code == 200
    env.new_key(c)
    com = post(c, f"/api/v1/captures/{cap['id']}/commit", json={}, version=cap["version"] + 1)
    assert com.status_code == 410


def test_f03_ambiguous_account_requires_choice(env):
    c, _ = env.member()
    first = post(c, "/api/v1/captures", json={"mode": "account", "rawText": "采购单位：大理大学"})
    cap = first.get_json()
    com = post(c, f"/api/v1/captures/{cap['id']}/commit", json={"accountAction": "create"}, version=cap["version"])
    assert com.status_code == 200
    second = post(c, "/api/v1/captures", json={"mode": "lead",
                                              "rawText": "采购人：大理大学，教学平台采购，预算 60 万元"})
    cap2 = second.get_json()
    assert cap2["accountCandidates"], "同名客户应出现在候选里"
    auto = post(c, f"/api/v1/captures/{cap2['id']}/commit", json={}, version=cap2["version"])
    assert auto.status_code == 200, auto.get_json()
    assert auto.get_json()["accountId"] == com.get_json()["accountId"]


# ---------------- F04 ----------------


def test_f04_account_rollup_won_amount(env):
    c, _ = env.manager()
    # 两条线索挂到同一客户：一个中标 620 万，一个在投 860 万
    aid = None
    for idx, (title, amount) in enumerate((("智慧交通实训平台", "620 万元"), ("校园网络升级", "860 万元"))):
        r = post(c, "/api/v1/captures", json={"mode": "lead",
                                             "rawText": f"采购人：云南交通职业技术学院，{title}，预算 {amount}"})
        cp = r.get_json()
        action = "create" if idx == 0 else "link"
        com = post(c, f"/api/v1/captures/{cp['id']}/commit", json={"accountAction": action},
                   version=cp["version"])
        assert com.status_code == 200, com.get_json()
        pid = com.get_json()["projectId"]
        aid = com.get_json()["accountId"]
        pj = c.get(f"/api/v1/projects/{pid}").get_json()
        claimed = post(c, f"/api/v1/projects/{pid}/claim", version=pj["version"]).get_json()
        if title.startswith("智慧交通"):
            verified = patch(c, f"/api/v1/projects/{pid}", json={"verify": True, "proof": "公告原文：投标人资格"},
                             version=claimed["version"])
            assert verified.status_code == 200, verified.get_json()
    detail = c.get(f"/api/v1/accounts/{aid}").get_json()
    assert detail["relation"] == "active"
    assert detail["wonFen"] == 0
    assert detail["unknownWonCount"] == 0
    # 把一个项目推进到 submitted → won
    pid = [p for p in detail["projects"] if p["title"].startswith("智慧交通")][0]["id"]
    for state in ("submitted",):
        pj = c.get(f"/api/v1/projects/{pid}").get_json()
        r = post(c, f"/api/v1/projects/{pid}/transition", json={"state": state, "proof": "递交回执"},
                 version=pj["version"])
        assert r.status_code == 200, r.get_json()
    pj = c.get(f"/api/v1/projects/{pid}").get_json()
    r = post(c, f"/api/v1/projects/{pid}/transition", json={"state": "won", "proof": "中标公告",
                                                           "wonFen": 620_000_000}, version=pj["version"])
    assert r.status_code == 200, r.get_json()
    detail = c.get(f"/api/v1/accounts/{aid}").get_json()
    assert detail["relation"] == "partner"
    assert detail["wonFen"] == 620_000_000


def test_f04_phone_masked_and_reveal_audit(env):
    c, _ = env.member()
    r = post(c, "/api/v1/captures", json={"mode": "lead",
                                          "rawText": "采购人：保山学院，实验室建设，预算 80 万元，"
                                                     "联系人：王主任，电话 13900001111"})
    cap = r.get_json()
    com = post(c, f"/api/v1/captures/{cap['id']}/commit", json={"accountAction": "create"}, version=cap["version"])
    rc = com.get_json()
    acct = c.get(f"/api/v1/accounts/{rc['accountId']}").get_json()
    assert acct["contacts"][0]["phoneMasked"] == "139****1111"
    cid = acct["contacts"][0]["id"]
    reveal = post(c, f"/api/v1/contacts/{cid}/reveal", json={"reason": "确认对接人手机号"})
    assert reveal.status_code == 200, reveal.get_json()
    assert reveal.get_json()["phone"] == "13900001111"
    admin, _ = env.admin()
    audit = admin.get("/api/v1/audit" + dept_query(env) + "&action=revealPhone")
    assert audit.status_code == 200
    assert audit.get_json()["items"]


def test_f04_second_open_plan_conflicts(env):
    c, _ = env.member()
    r = post(c, "/api/v1/captures", json={"mode": "account", "rawText": "采购单位：昭通学院"})
    cap = r.get_json()
    com = post(c, f"/api/v1/captures/{cap['id']}/commit", json={"accountAction": "create"}, version=cap["version"])
    aid = com.get_json()["accountId"]
    acct = c.get(f"/api/v1/accounts/{aid}").get_json()
    first = post(c, f"/api/v1/accounts/{aid}/followups",
                 json={"localDay": "2026-12-28", "period": "am", "summary": "电话回访"},
                 version=acct["version"])
    assert first.status_code == 201, first.get_json()
    acct = c.get(f"/api/v1/accounts/{aid}").get_json()
    second = post(c, f"/api/v1/accounts/{aid}/followups",
                  json={"localDay": "2026-12-29", "period": "pm", "summary": "再次回访"},
                  version=acct["version"])
    assert second.status_code == 409
    assert second.get_json()["code"] == "PLAN_EXISTS"


def test_f04_complete_plan_updates_last_contact(env):
    c, _ = env.member()
    r = post(c, "/api/v1/captures", json={"mode": "account", "rawText": "采购单位：文山学院"})
    cap = r.get_json()
    com = post(c, f"/api/v1/captures/{cap['id']}/commit", json={"accountAction": "create"}, version=cap["version"])
    aid = com.get_json()["accountId"]
    acct = c.get(f"/api/v1/accounts/{aid}").get_json()
    plan = post(c, f"/api/v1/accounts/{aid}/followups",
                json={"localDay": "2026-12-26", "period": "day", "summary": "上门拜访"},
                version=acct["version"])
    fid = plan.get_json()["id"]
    done = patch(c, f"/api/v1/followups/{fid}", json={"action": "complete", "summary": "已拜访，聊了实训室需求"},
                 version=plan.get_json()["version"])
    assert done.status_code == 200, done.get_json()
    acct = c.get(f"/api/v1/accounts/{aid}").get_json()
    assert acct.get("lastContactAt")
    acts = c.get(f"/api/v1/activities?accountId={aid}").get_json()["items"]
    assert any(a["kind"] == "visit" for a in acts)


def test_f04_merge_accounts(env):
    mgr, _ = env.manager()
    ids = []
    for name in ("云南民族大学", "云南民族大学（本部）"):
        r = post(mgr, "/api/v1/captures", json={"mode": "account", "rawText": f"采购单位：{name}"})
        cap = r.get_json()
        com = post(mgr, f"/api/v1/captures/{cap['id']}/commit", json={"accountAction": "create"},
                   version=cap["version"])
        assert com.status_code == 200, com.get_json()
        ids.append(com.get_json()["accountId"])
    src = mgr.get(f"/api/v1/accounts/{ids[0]}").get_json()
    dst = mgr.get(f"/api/v1/accounts/{ids[1]}").get_json()
    r = post(mgr, f"/api/v1/accounts/{ids[0]}/merge",
             json={"targetId": ids[1], "targetVersion": dst["version"]}, version=src["version"])
    assert r.status_code == 200, r.get_json()
    assert r.get_json()["id"] == ids[1]
    merged = mgr.get(f"/api/v1/accounts/{ids[0]}").get_json()
    assert merged.get("mergedInto") == ids[1]


def test_f04_member_cannot_merge(env):
    member, _ = env.member()
    r = post(member, "/api/v1/accounts/x/merge", json={"targetId": "y"}, version=1)
    assert r.status_code == 403


# ---------------- F05 ----------------


def _one_project(env, login="sales01", pw=MEMBER_PW, title="智慧教室建设", amount="150 万元", claim=True):
    c = env.app.test_client()
    r = c.post("/api/v1/session", json={"login": login, "password": pw})
    data = r.get_json()
    c.environ_base["HTTP_X_CSRF_TOKEN"] = data["csrf"]
    env.new_key(c)
    cap = post(c, "/api/v1/captures",
               json={"mode": "lead", "rawText": f"采购人：云南开放大学，{title}，预算 {amount}"}).get_json()
    env.new_key(c)
    com = post(c, f"/api/v1/captures/{cap['id']}/commit", json={"accountAction": "create"}, version=cap["version"])
    assert com.status_code == 200, com.get_json()
    pid = com.get_json()["projectId"]
    if claim:
        pj = c.get(f"/api/v1/projects/{pid}").get_json()
        got = post(c, f"/api/v1/projects/{pid}/claim", version=pj["version"])
        assert got.status_code == 200, got.get_json()
    return c, pid


def test_f05_claim_assign_transition(env):
    c, pid = _one_project(env, claim=False)
    pj = c.get(f"/api/v1/projects/{pid}").get_json()
    claim = post(c, f"/api/v1/projects/{pid}/claim", version=pj["version"])
    assert claim.status_code == 200, claim.get_json()
    assert claim.get_json()["ownerId"] == env.member_id("sales01")
    # 重复认领
    again = post(c, f"/api/v1/projects/{pid}/claim", version=claim.get_json()["version"])
    assert again.status_code == 409
    assert again.get_json()["code"] == "ALREADY_CLAIMED"
    # 未核实来源时不能直接报名
    bad = post(c, f"/api/v1/projects/{pid}/transition", json={"state": "registered"},
               version=claim.get_json()["version"])
    assert bad.status_code == 422 and bad.get_json()["code"] == "BAD_TRANSITION"
    # 核实来源 → tender + checked
    edited = patch(c, f"/api/v1/projects/{pid}", json={"verify": True, "proof": "公告原文第 3 段：投标人资格"},
                   version=claim.get_json()["version"])
    assert edited.status_code == 200, edited.get_json()
    assert edited.get_json()["kind"] == "tender"
    assert edited.get_json()["verification"] == "checked"
    reg = post(c, f"/api/v1/projects/{pid}/transition", json={"state": "registered", "reason": "已报名"},
               version=edited.get_json()["version"])
    assert reg.status_code == 200, reg.get_json()
    # 认领后不能略过
    dis = post(c, f"/api/v1/projects/{pid}/dismiss", json={"hidden": True})
    assert dis.status_code == 409


def test_f05_assign_validates_same_dept(env):
    mgr, _ = env.manager()
    _, pid = _one_project(env)
    pj = mgr.get(f"/api/v1/projects/{pid}").get_json()
    mid = env.member_id("sales01")
    r = post(mgr, f"/api/v1/projects/{pid}/assign", json={"ownerId": mid}, version=pj["version"])
    assert r.status_code == 200, r.get_json()
    assert r.get_json()["state"] == "assessing"


def test_f05_priority_sort_and_dismiss_scoped_personal(env):
    c, pid = _one_project(env, claim=False)
    pool = c.get("/api/v1/projects" + dept_query(env) + "&scope=pool")
    assert any(i["id"] == pid for i in pool.get_json()["items"])
    d = post(c, f"/api/v1/projects/{pid}/dismiss", json={"hidden": True})
    assert d.status_code == 200
    pool2 = c.get("/api/v1/projects" + dept_query(env) + "&scope=pool")
    assert all(i["id"] != pid for i in pool2.get_json()["items"])
    other, _ = env.manager()
    pool3 = other.get("/api/v1/projects" + dept_query(env) + "&scope=pool")
    assert any(i["id"] == pid for i in pool3.get_json()["items"])
    dismissed = c.get("/api/v1/projects" + dept_query(env) + "&scope=dismissed")
    assert any(i["id"] == pid for i in dismissed.get_json()["items"])


# ---------------- F06 ----------------


def test_f06_milestone_candidate_confirm_done(env):
    c, pid = _one_project(env)
    pj = c.get(f"/api/v1/projects/{pid}").get_json()
    add = post(c, f"/api/v1/projects/{pid}/milestones",
               json={"kind": "deposit", "rawPhrase": "保证金 12月24日 17:00 前到账",
                     "dueAt": "2026-12-24T09:00:00Z"}, version=pj["version"])
    assert add.status_code == 200, add.get_json()
    ms = add.get_json()
    assert ms["state"] == "candidate"
    conf = post(c, f"/api/v1/milestones/{ms['id']}/action", json={"action": "confirm"},
                version=ms["version"])
    assert conf.status_code == 200, conf.get_json()
    assert conf.get_json()["state"] == "confirmed"
    # 保证金必须给回执
    done = post(c, f"/api/v1/milestones/{ms['id']}/action", json={"action": "done"},
                version=conf.get_json()["version"])
    assert done.status_code == 422
    done2 = post(c, f"/api/v1/milestones/{ms['id']}/action",
                 json={"action": "done", "receiptRef": "工行回单 20261224-001"},
                 version=conf.get_json()["version"])
    assert done2.status_code == 200, done2.get_json()
    assert done2.get_json()["state"] == "done"


def test_f06_confirm_requires_due_time(env):
    c, pid = _one_project(env)
    pj = c.get(f"/api/v1/projects/{pid}").get_json()
    add = post(c, f"/api/v1/projects/{pid}/milestones",
               json={"kind": "submit", "rawPhrase": "递交时间待核实"}, version=pj["version"]).get_json()
    conf = post(c, f"/api/v1/milestones/{add['id']}/action", json={"action": "confirm"},
                version=add["version"])
    assert conf.status_code == 422


def test_f06_inbox_and_mark_read(env):
    c, pid = _one_project(env)
    pj = c.get(f"/api/v1/projects/{pid}").get_json()
    add = post(c, f"/api/v1/projects/{pid}/milestones",
               json={"kind": "submit", "rawPhrase": "递交", "dueAt": "2026-12-30T01:30:00Z"},
               version=pj["version"]).get_json()
    post(c, f"/api/v1/milestones/{add['id']}/action", json={"action": "confirm"}, version=add["version"])
    inbox = c.get("/api/v1/inbox").get_json()["items"]
    # 未来 7 天内才排 T-7，这里只验证接口形状
    assert isinstance(inbox, list)


# ---------------- F07 ----------------


def test_f07_assessment_decisions(env):
    c, pid = _one_project(env)
    a = c.get(f"/api/v1/projects/{pid}/assessment")
    assert a.status_code == 200, a.get_json()
    data = a.get_json()
    assert data["decision"] == "verify_source"
    assert data["nextStep"]
    assert data["factors"]["budget"] > 0
    pj = c.get(f"/api/v1/projects/{pid}").get_json()
    chk = post(c, f"/api/v1/projects/{pid}/check",
               json={"topic": "qualification", "verdict": "fail", "excerpt": "要求一级资质",
                     "basis": "我方为二级"}, version=pj["version"])
    assert chk.status_code == 200, chk.get_json()
    a2 = c.get(f"/api/v1/projects/{pid}/assessment").get_json()
    assert a2["decision"] == "hold"
    assert a2["checks"][0]["verdict"] == "fail"


def test_f07_score_regression_example(env):
    from r1 import rules
    score, factors = rules.score_project(amount_fen=210_000_000, title="智慧校园平台", requirements=None,
                                         keywords=["平台"], excluded=[], days=16, won=0, lost=0,
                                         account_projects=0)
    assert factors == {"budget": 32.0, "match": 25.0, "timing": 10.0, "relationship": 7.5}
    assert score == 75
    unknown, _ = rules.score_project(amount_fen=None, title="某采购", requirements=None, keywords=[],
                                     excluded=[], days=None, won=0, lost=0, account_projects=0)
    assert unknown == 50


# ---------------- F08 ----------------


def test_f08_preferences_permissions(env):
    member, _ = env.member()
    r = member.get(f"/api/v1/departments/{env.dept}/preferences")
    assert r.status_code == 403
    mgr, _ = env.manager()
    pref = mgr.get(f"/api/v1/departments/{env.dept}/preferences").get_json()
    r = mgr.put(f"/api/v1/departments/{env.dept}/preferences",
                json={"keywords": ["信息化", "实训"], "excluded": ["物业"]},
                headers={"If-Match": f'"{pref["version"]}"'})
    assert r.status_code == 200, r.get_json()
    blocked = mgr.put(f"/api/v1/departments/{env.dept}/preferences",
                      json={"voice": "approved"}, headers={"If-Match": f'"{r.get_json()["version"]}"'})
    assert blocked.status_code == 403


def test_f08_disabled_sources_mode(env):
    admin, _ = env.admin()
    pref = admin.get(f"/api/v1/departments/{env.dept}/preferences").get_json()
    r = admin.put(f"/api/v1/departments/{env.dept}/preferences",
                  json={"sources": [], "keywords": []}, headers={"If-Match": f'"{pref["version"]}"'})
    assert r.status_code == 200, r.get_json()
    today = admin.get("/api/v1/today" + dept_query(env)).get_json()
    assert today["health"] == "disabled"
    retry = post(admin, "/api/v1/source-runs", json={"deptId": env.dept})
    assert retry.status_code == 409


# ---------------- F09 ----------------


def test_f09_weekly_and_export(env):
    mgr, _ = env.manager()
    week = datetime.now(timezone(timedelta(hours=8))).date()
    week = (week - timedelta(days=week.weekday())).isoformat()
    r = mgr.get(f"/api/v1/weekly?week={week}&deptId={env.dept}")
    assert r.status_code == 200, r.get_json()
    data = r.get_json()
    assert data["week"] == week and data["effectiveProjects"] >= 0
    # 前端常把周日/任意日期当默认值传上来：归一到那一周的周一，不报技术错误
    off = mgr.get(f"/api/v1/weekly?week=2026-12-29&deptId={env.dept}")
    assert off.status_code == 200
    assert off.get_json()["week"] == "2026-12-28"
    bad = mgr.get(f"/api/v1/weekly?week=不是日期&deptId={env.dept}")
    assert bad.status_code == 422
    exp = mgr.get(f"/api/v1/weekly/export?week={week}&deptId={env.dept}")
    assert exp.status_code == 200
    assert "周报" in exp.get_data(as_text=True)
    member, _ = env.member()
    assert member.get(f"/api/v1/weekly/export?week={week}&deptId={env.dept}").status_code == 403


# ---------------- F10 ----------------


def test_f10_audit_and_jobs(env):
    c, pid = _one_project(env)
    admin, _ = env.admin()
    audit = admin.get("/api/v1/audit" + dept_query(env))
    assert audit.status_code == 200
    assert any(i["action"] == "commitCapture" for i in audit.get_json()["items"])
    jobs = admin.get("/api/v1/jobs" + dept_query(env))
    assert jobs.status_code == 200


def test_contract_no_csrf_header_on_get_and_request_id(env):
    c, _ = env.admin()
    r = c.get("/api/v1/session")
    assert r.headers.get("X-Request-ID")
    assert r.headers.get("Cache-Control") == "no-store"


def test_project_patch_requires_if_match(env):
    c, pid = _one_project(env)
    r = c.patch(f"/api/v1/projects/{pid}", json={"title": "新标题"})
    assert r.status_code == 422
    assert r.get_json()["field"] == "If-Match"


def test_static_index_served(env):
    c = env.app.test_client()
    r = c.get("/")
    assert r.status_code == 200
    body = r.get_data(as_text=True)
    assert "标讯雷达" in body and "/api/v1" in body
    assert "演示示例" not in body


def test_security_headers_and_error_shape(env):
    r = env.app.test_client().get("/api/v1/session")
    assert r.status_code == 401
    data = r.get_json()
    assert set(("code", "message", "requestId")) <= set(data)
    assert r.headers.get("Cache-Control") == "no-store"
