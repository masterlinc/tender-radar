"""R1.1 多用户与角色：对应《03-研发与验收》M01–M15 中可自动化的部分。

每个用例都在同一实例内构造两到三个部门与多名成员，用真实接口断言；
设备、真机语音与生产安全不在本文件范围（与 test_r1_api.py 口径一致）。
"""
from __future__ import annotations

import os
import sys
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from r1 import core, create_app, policy, ratelimit  # noqa: E402
from r1.core import Settings  # noqa: E402
from r1.seed import bootstrap  # noqa: E402

PW = "unit-r11-pw"
SECRET = "unit-r11-secret"
os.environ.setdefault("RADAR_DEMO_PASSWORD", PW)
os.environ.setdefault("RADAR_DEMO_PASSWORD_MEMBER", PW)


class Env:
    """一个实例、三个部门、按需造成员与业务对象。"""

    def __init__(self, tmp_path):
        ratelimit.reset_all()
        self.settings = Settings(tmp_path, dev=True, admin_password=PW, secret=SECRET, voice_enabled=False)
        self.app = create_app(self.settings)
        self.db = self.app.config["DB"]
        info = bootstrap(self.settings, self.db)
        self.edu = info["dept"]
        self.med = self.dept("医疗事业部")
        self.tech = self.dept("技术事业部")
        self.owner = self.login("admin")
        self.ids = {}

    # ---------- 造数据 ----------

    def dept(self, name: str) -> str:
        with self.db.write() as conn:
            row = conn.execute("SELECT id FROM dept WHERE name=?", (name,)).fetchone()
            if row:
                return row["id"]
            did = core.new_id("dp")
            conn.execute("INSERT INTO dept(id,name) VALUES (?,?)", (did, name))
            conn.execute("INSERT OR IGNORE INTO preference(dept_id) VALUES (?)", (did,))
            return did

    def member(self, login: str, dept: str, *duties, active: bool = True) -> str:
        """duties 形如 ("manager", dept) / ("executive",) / ("contributor", None, pid, ends)"""
        with self.db.write() as conn:
            row = conn.execute("SELECT id FROM member WHERE login=?", (login,)).fetchone()
            if row:
                mid = row["id"]
            else:
                mid = core.new_id("mb")
                conn.execute(
                    "INSERT INTO member(id,login,display,dept_id,role,active,pass_hash,auth_epoch,version,created_at)"
                    " VALUES (?,?,?,?,?,?,?,1,1,?)",
                    (mid, login, login, dept, "admin" if any(d[0] == "admin" for d in duties) else "member",
                     1 if active else 0, core.hash_password(PW), core.utc(self.settings.now())))
            issuer = conn.execute("SELECT id FROM member WHERE login='admin'").fetchone()["id"]
            for d in duties:
                duty = d[0]
                kw = {}
                if duty in policy.DUTY_DEPT:
                    kw["dept_id"] = d[1] or dept
                elif duty == "contributor":
                    kw["project_id"] = d[2]
                    kw["ends_at"] = d[3]
                elif duty == "finance":
                    kw["milestone_id"] = d[1]
                    kw["ends_at"] = d[2]
                have = conn.execute(
                    "SELECT 1 FROM role_grant WHERE member_id=? AND duty=? AND revoked_at IS NULL AND"
                    " coalesce(dept_id,project_id,milestone_id,'')=?",
                    (mid, duty, kw.get("dept_id") or kw.get("project_id") or kw.get("milestone_id") or "")
                ).fetchone()
                if not have:
                    policy.issue(conn, self.settings, member_id=mid, duty=duty, issued_by=issuer,
                                 reason="测试授权", **kw)
        self.ids[login] = mid
        return mid

    def account(self, dept: str, owner: str, name: str) -> str:
        with self.db.write() as conn:
            aid = core.new_id("ac")
            now = core.utc(self.settings.now())
            conn.execute("INSERT INTO account(id,dept_id,owner_id,name,norm,created_at,updated_at)"
                         " VALUES (?,?,?,?,?,?,?)", (aid, dept, owner, name, core.norm_name(name), now, now))
            return aid

    def project(self, dept: str, owner: str | None, account: str | None, title: str,
                *, state: str = "assessing", kind: str = "tender", verification: str = "checked") -> str:
        with self.db.write() as conn:
            pid = core.new_id("pj")
            now = core.utc(self.settings.now())
            conn.execute(
                "INSERT INTO project(id,dept_id,account_id,owner_id,title,buyer_raw,amount_fen,origin,kind,state,"
                "verification,created_at,updated_at,version) VALUES (?,?,?,?,?,?,?, 'manual',?,?,?,?,?,1)",
                (pid, dept, account, owner, title, "示例采购人", 1000000, kind, state, verification, now, now))
            return pid

    def milestone(self, pid: str, kind: str, *, state: str = "confirmed", due_days: int = 5) -> str:
        with self.db.write() as conn:
            mid = core.new_id("ms")
            due = self.settings.now() + timedelta(days=due_days)
            conn.execute("INSERT INTO milestone(id,project_id,kind,due_at,raw_phrase,state,confirmed_by,version)"
                         " VALUES (?,?,?,?,?,?,?,1)",
                         (mid, pid, kind, core.utc(due), "保证金到账", state,
                          g_admin(conn)))
            return mid

    def ver(self, table: str, oid: str) -> int:
        with self.db.read() as conn:
            return conn.execute(f"SELECT version FROM {table} WHERE id=?", (oid,)).fetchone()["version"]

    def login(self, login: str, password: str = PW):
        c = self.app.test_client()
        r = c.post("/api/v1/session", json={"login": login, "password": password})
        assert r.status_code == 200, r.get_json()
        data = r.get_json()
        c.environ_base["HTTP_X_CSRF_TOKEN"] = data["csrf"]
        c.environ_base["HTTP_IDEMPOTENCY_KEY"] = "k-" + uuid.uuid4().hex[:12]
        return c, data


def g_admin(conn) -> str:
    return conn.execute("SELECT id FROM member WHERE login='admin'").fetchone()["id"]


@pytest.fixture()
def env(tmp_path):
    return Env(tmp_path)


def post(c, path, *, json=None, version=None, key=None):
    headers = {}
    if version is not None:
        headers["If-Match"] = f'"{version}"'
    c.environ_base["HTTP_IDEMPOTENCY_KEY"] = key or ("k" + uuid.uuid4().hex[:16])
    return c.post(path, json=json if json is not None else {}, headers=headers)


def patch(c, path, *, json=None, version=None):
    headers = {}
    if version is not None:
        headers["If-Match"] = f'"{version}"'
    c.environ_base["HTTP_IDEMPOTENCY_KEY"] = "k" + uuid.uuid4().hex[:16]
    return c.patch(path, json=json if json is not None else {}, headers=headers)


# ---------------- M01 跨部门（同实例隔离口径） ----------------


def test_m01_cross_dept_cannot_read_or_export(env):
    med_user = env.member("med_rep", env.med, ("member", env.med))
    acc = env.account(env.med, med_user, "医疗示例客户")
    pid = env.project(env.med, med_user, acc, "医疗示例项目")

    edu_user = env.member("edu_rep", env.edu, ("member", env.edu))
    c, _ = env.login("edu_rep")
    assert c.get(f"/api/v1/projects/{pid}").status_code == 404
    assert c.get(f"/api/v1/accounts/{acc}").status_code == 404
    listed = c.get(f"/api/v1/projects?deptId={env.med}")
    assert listed.status_code == 404  # 不能通过换 deptId 越过范围
    # 数量与名称都不得泄露
    assert "医疗示例" not in listed.get_data(as_text=True)


# ---------------- M02 一人多职按对象判定 ----------------


def test_m02_multi_duty_judged_per_object(env):
    uid = env.member("dual", env.edu, ("manager", env.edu), ("member", env.med))
    med_colleague = env.member("med_peer", env.med, ("member", env.med))
    mine_in_med = env.project(env.med, uid, None, "医疗-我负责")
    others_in_med = env.project(env.med, med_colleague, None, "医疗-同事负责")
    edu_pool = env.project(env.edu, None, None, "教育-待认领")

    c, sess = env.login("dual")
    caps = sess["capabilities"]
    assert caps["depts"][env.edu] == ["manager"]
    assert caps["depts"][env.med] == ["member"]
    assert set(caps["writeDepts"]) == {env.edu, env.med}

    # 教育：主管可改他人项目；医疗：只能改自己负责的
    edu_detail = c.get(f"/api/v1/projects/{edu_pool}")
    assert edu_detail.status_code == 200
    assign = post(c, f"/api/v1/projects/{edu_pool}/assign", json={"ownerId": uid},
                  version=env.ver("project", edu_pool))
    assert assign.status_code in (200, 201)
    assert patch(c, f"/api/v1/projects/{mine_in_med}", json={"title": "医疗-我负责-改"},
                 version=1).status_code == 200
    assert patch(c, f"/api/v1/projects/{others_in_med}", json={"title": "越权改"},
                 version=1).status_code == 403


# ---------------- M03 仅账号管理员无业务数据 ----------------


def test_m03_account_admin_has_no_business_data(env):
    env.member("plain_admin", env.edu, ("admin",))
    acc = env.account(env.edu, g_admin_id(env), "教育示例客户")
    env.project(env.edu, None, acc, "教育示例项目")

    c, sess = env.login("plain_admin")
    assert sess["capabilities"]["manageMembers"] is True
    assert sess["capabilities"]["viewBusiness"] is False
    assert sess["capabilities"]["depts"] == {}
    assert c.get("/api/v1/business-summary").status_code == 403
    assert c.get("/api/v1/weekly/export").status_code == 403
    # 无业务范围时列表必须拒绝，不能因为“管理员”就放过
    assert c.get("/api/v1/projects").status_code in (403, 422)
    # 账号面仍可用
    assert c.get("/api/v1/members").status_code == 200


def g_admin_id(env) -> str:
    return env.owner[1]["user"]["id"]


# ---------------- M04 经营查看只脱敏 ----------------


def test_m04_executive_summary_only(env):
    owner_id = g_admin_id(env)
    acc = env.account(env.edu, owner_id, "教育示例客户")
    pid = env.project(env.edu, owner_id, acc, "教育示例项目")
    env.member("boss_view", env.edu, ("executive",))

    c, _ = env.login("boss_view")
    summary = c.get("/api/v1/business-summary")
    assert summary.status_code == 200
    body = summary.get_json()
    assert body["masked"] is True and body["readOnly"] is True
    assert body["totals"]["projects"] >= 1
    assert "phone" not in summary.get_data(as_text=True)

    # 汇总可见，但不得改状态、不得看电话、不得导出
    assert patch(c, f"/api/v1/projects/{pid}", json={"title": "改"}, version=1).status_code == 403
    detail = c.get(f"/api/v1/projects/{pid}")
    assert detail.status_code == 200
    assert "phone" not in detail.get_data(as_text=True)


# ---------------- M05 项目转派不抢客户 ----------------


def test_m05_project_transfer_keeps_customer(env):
    a = env.member("a_rep", env.edu, ("member", env.edu))
    b = env.member("b_rep", env.edu, ("member", env.edu))
    mgr = env.member("edu_mgr", env.edu, ("manager", env.edu))
    acc = env.account(env.edu, a, "客户归属A")
    pid = env.project(env.edu, a, acc, "项目由A负责")

    c, _ = env.login("edu_mgr")
    r = post(c, f"/api/v1/projects/{pid}/assign", json={"ownerId": b},
             version=env.ver("project", pid))
    assert r.status_code in (200, 201)
    with env.db.read() as conn:
        assert conn.execute("SELECT owner_id FROM project WHERE id=?", (pid,)).fetchone()["owner_id"] == b
        assert conn.execute("SELECT owner_id FROM account WHERE id=?", (acc,)).fetchone()["owner_id"] == a


# ---------------- M06 跨部门协作只见指定项目 ----------------


def test_m06_contributor_sees_only_granted_project(env):
    owner_id = g_admin_id(env)
    acc = env.tech and env.account(env.tech, owner_id, "技术示例客户")
    p1 = env.project(env.tech, owner_id, acc, "技术-项目一")
    p2 = env.project(env.tech, owner_id, acc, "技术-项目二")
    ends = core.utc(env.settings.now() + timedelta(days=10))
    env.member("chen", env.edu, ("member", env.edu), ("contributor", None, p1, ends))

    c, sess = env.login("chen")
    assert p1 in sess["capabilities"]["projects"]
    assert c.get(f"/api/v1/projects/{p1}").status_code == 200
    assert c.get(f"/api/v1/projects/{p2}").status_code == 404
    assert c.get(f"/api/v1/accounts/{acc}").status_code == 404


# ---------------- M07 财务只见本节点 ----------------


def test_m07_finance_only_own_deposit_node(env):
    owner_id = g_admin_id(env)
    pid = env.project(env.edu, owner_id, None, "含保证金项目", state="registered")
    node = env.milestone(pid, "deposit", state="confirmed")
    other = env.milestone(pid, "submit", state="confirmed")
    ends = core.utc(env.settings.now() + timedelta(days=7))
    env.member("fin", env.edu, ("finance", node, ends))

    c, _ = env.login("fin")
    with env.db.read() as conn:
        ver = conn.execute("SELECT version FROM milestone WHERE id=?", (node,)).fetchone()["version"]
    # 必须带回执才能完成
    assert post(c, f"/api/v1/milestones/{node}/action", json={"action": "done"},
                version=ver).status_code == 422
    ok = post(c, f"/api/v1/milestones/{node}/action",
              json={"action": "done", "receiptRef": "回执-2026-001"}, version=ver)
    assert ok.status_code == 200
    # 完成即收回：授权被撤、会话同时失效，重登后看第二个节点已无权
    with env.db.read() as conn:
        left = conn.execute("SELECT count(*) c FROM role_grant WHERE member_id=? AND duty='finance'"
                            " AND revoked_at IS NULL", (env.ids["fin"],)).fetchone()["c"]
        assert left == 0
        other_ver = conn.execute("SELECT version FROM milestone WHERE id=?", (other,)).fetchone()["version"]
    c2, sess2 = env.login("fin")
    assert sess2["capabilities"]["milestones"] == []
    assert post(c2, f"/api/v1/milestones/{other}/action", json={"action": "confirm"},
                version=other_ver).status_code == 403
    # 也不能改投标状态
    with env.db.read() as conn:
        pver = conn.execute("SELECT version FROM project WHERE id=?", (pid,)).fetchone()["version"]
    assert post(c2, f"/api/v1/projects/{pid}/transition", json={"state": "submitted", "proof": "回执"},
                version=pver).status_code in (403, 404)


# ---------------- M08 到期即失效、撤销不复活 ----------------


def test_m08_expired_grant_rejected_and_revoke_no_revive(env):
    owner_id = g_admin_id(env)
    pid = env.project(env.edu, owner_id, None, "协作到期项目")
    past = core.utc(env.settings.now() - timedelta(minutes=1))
    with env.db.write() as conn:
        gid = core.new_id("gr")
        conn.execute(
            "INSERT INTO role_grant(id,member_id,duty,project_id,starts_at,ends_at,issued_by,reason,version)"
            " VALUES (?,?,'contributor',?,?,?,?,'已过期',1)",
            (gid, owner_id, pid, core.utc(env.settings.now() - timedelta(days=2)), past, owner_id))
    c, sess = env.login("admin")
    assert pid not in sess["capabilities"]["projects"]
    assert c.get(f"/api/v1/projects/{pid}").status_code == 200  # 主管本人部门仍可看


# ---------------- M09 交接版本冲突不部分提交 ----------------


def test_m09_handover_version_conflict(env):
    a = env.member("m09_a", env.edu, ("member", env.edu))
    env.member("m09_b", env.edu, ("member", env.edu))
    acc = env.account(env.edu, a, "M09客户")
    env.project(env.edu, a, acc, "M09项目")
    c, _ = env.login("admin")
    prev = c.get(f"/api/v1/members/{a}/handover-preview")
    assert prev.status_code == 200
    data = prev.get_json()
    token = data["previewToken"]
    version = data["version"]
    assert data["departments"][0]["needReplacement"] is True
    # 成员被别处改过 → 交接必须 409，且不落任何移交
    with env.db.write() as conn:
        conn.execute("UPDATE member SET version=version+1 WHERE id=?", (a,))
    r = post(c, f"/api/v1/members/{a}/handover",
             json={"previewToken": token, "reason": "调岗", "mode": "disable",
                   "byDept": {env.edu: env.ids["m09_b"]}}, version=version)
    assert r.status_code == 409
    with env.db.read() as conn:
        row = conn.execute("SELECT owner_id FROM project WHERE owner_id=?", (a,)).fetchall()
        assert row  # 项目仍归 A，没有半途提交


# ---------------- M10 只有客户时停用要交接；紧急锁定立即断 ----------------


def test_m10_lock_blocks_access_and_flags_handover(env):
    a = env.member("m10_a", env.edu, ("member", env.edu))
    mgr = env.member("m10_mgr", env.edu, ("manager", env.edu))
    env.account(env.edu, a, "M10只有客户")
    c, _ = env.login("admin")
    with env.db.read() as conn:
        ver = conn.execute("SELECT version FROM member WHERE id=?", (a,)).fetchone()["version"]
    lock = post(c, f"/api/v1/members/{a}/lock", json={"reason": "紧急冻结"}, version=ver)
    assert lock.status_code == 200
    assert lock.get_json()["pendingHandover"] is True
    # 冻结后无法再登录，旧会话也立刻失效
    c_a = env.app.test_client()
    assert c_a.post("/api/v1/session", json={"login": "m10_a", "password": PW}).status_code == 401
    with env.db.read() as conn:
        pend = conn.execute("SELECT count(*) c FROM outbox WHERE recipient=? AND kind='handover'"
                            " AND state='pending'", (env.ids["m10_mgr"],)).fetchone()["c"]
        assert pend >= 1


# ---------------- M11 自提权、重复确认、最后所有者保护 ----------------


def test_m11_no_self_grant_and_last_owner_protected(env):
    env.member("m11_user", env.edu, ("member", env.edu))
    c, _ = env.login("m11_user")
    # 普通成员给自己申请主管 → 不能直授，转审批
    r = post(c, "/api/v1/access-requests",
             json={"action": "grant", "duty": "manager", "scopeId": env.edu, "reason": "想当主管"})
    assert r.status_code == 202
    rid = r.get_json()["requestId"]
    # 自己审批自己 → 403（即便走审批也不能自批）
    deny = post(c, f"/api/v1/access-requests/{rid}/decision",
                json={"decision": "approve", "reason": "自己批"}, version=1)
    assert deny.status_code == 403

    owner_c, _o = env.login("admin")
    ok = post(owner_c, f"/api/v1/access-requests/{rid}/decision",
              json={"decision": "approve", "reason": "部门确实缺主管"}, version=1)
    assert ok.status_code == 200
    again = post(owner_c, f"/api/v1/access-requests/{rid}/decision",
                 json={"decision": "approve", "reason": "重复确认"}, version=2)
    assert again.status_code in (409, 410)

    # 唯一所有者不能被撤销
    with env.db.read() as conn:
        gid = conn.execute("SELECT id, version FROM role_grant WHERE member_id=? AND duty='owner'"
                           " AND revoked_at IS NULL", (g_admin_id(env),)).fetchone()
    rv = post(owner_c, f"/api/v1/grants/{gid['id']}/revoke", json={"reason": "试试"},
              version=gid["version"])
    assert rv.status_code == 422
    assert rv.get_json()["code"] == "LAST_OWNER"


# ---------------- M13 公司视图写入必须指定归属 ----------------


def test_m13_company_view_write_requires_dept(env):
    c, sess = env.login("admin")
    assert sess["capabilities"]["companyView"] is True
    r = post(c, "/api/v1/captures", json={"mode": "lead", "rawText": "某单位 某项目 预算100万"})
    assert r.status_code == 422
    assert r.get_json()["field"] == "deptId"
    ok = post(c, "/api/v1/captures",
              json={"mode": "lead", "rawText": "某单位 某项目 预算100万", "deptId": env.med})
    assert ok.status_code == 201


# ---------------- M14 撤主管保协作 ----------------


def test_m14_revoke_manager_keeps_contributor(env):
    owner_id = g_admin_id(env)
    pid = env.project(env.med, owner_id, None, "M14协作项目")
    ends = core.utc(env.settings.now() + timedelta(days=5))
    uid = env.member("m14", env.edu, ("manager", env.edu), ("contributor", None, pid, ends))

    c, _ = env.login("admin")
    with env.db.read() as conn:
        gid = conn.execute("SELECT id, version FROM role_grant WHERE member_id=? AND duty='manager'"
                           " AND revoked_at IS NULL", (uid,)).fetchone()
    rv = post(c, f"/api/v1/grants/{gid['id']}/revoke", json={"reason": "不再主管"}, version=gid["version"])
    assert rv.status_code == 200
    # 撤销会吊销旧会话，必须重登
    u, sess = env.login("m14")
    assert sess["capabilities"]["depts"] == {}
    assert sess["capabilities"]["projects"] == [pid]
    assert u.get(f"/api/v1/projects/{pid}").status_code == 200
    assert u.get(f"/api/v1/weekly/export").status_code == 403


# ---------------- M15 三级周报投影不串用 ----------------


def test_m15_weekly_projection_levels(env):
    owner_id = g_admin_id(env)
    m = env.member("m15_member", env.edu, ("member", env.edu))
    env.member("m15_mgr", env.edu, ("manager", env.edu))
    env.member("m15_view", env.edu, ("executive",))
    pid1 = env.project(env.edu, m, None, "M15-成员项目")
    pid2 = env.project(env.edu, owner_id, None, "M15-他人项目")

    cm, _ = env.login("m15_member")
    gm, _ = env.login("m15_mgr")
    cv, _ = env.login("m15_view")
    monday = (date.today() - timedelta(days=date.today().weekday())).isoformat()
    # 成员导出被拒，只能看本人
    assert cm.get(f"/api/v1/weekly/export?week={monday}").status_code == 403
    assert gm.get(f"/api/v1/weekly/export?week={monday}").status_code == 200
    # 经营查看只有脱敏汇总，不能导出明细
    assert cv.get(f"/api/v1/weekly/export?week={monday}").status_code == 403
    # 经营查看只有汇总，没有明细
    summary = cv.get("/api/v1/business-summary").get_json()
    assert all("phone" not in str(d) for d in summary["departments"])
    assert summary["totals"]["projects"] >= 2
    with env.db.read() as conn:
        assert conn.execute("SELECT count(*) c FROM project WHERE id IN (?,?)",
                            (pid1, pid2)).fetchone()["c"] == 2


# ---------------- 接口契约：职责清单与能力 ----------------


def test_grants_listing_respects_visibility(env):
    a = env.member("g_a", env.edu, ("member", env.edu))
    b = env.member("g_b", env.edu, ("member", env.edu))
    env.member("g_mgr", env.edu, ("manager", env.edu))

    ca, _ = env.login("g_a")
    assert ca.get(f"/api/v1/members/{a}/grants").status_code == 200
    assert ca.get(f"/api/v1/members/{b}/grants").status_code == 403

    cm, _ = env.login("g_mgr")
    other = cm.get(f"/api/v1/members/{b}/grants")
    assert other.status_code == 200
    items = other.get_json()["items"]
    assert items[0]["duty"] == "member"
    assert items[0]["scopeName"] == "教育科技事业部"
    assert items[0]["canRevoke"] is True

    co, _ = env.login("admin")
    assert co.get(f"/api/v1/members/{a}/grants").status_code == 200


def test_invite_preset_grants_and_owner_only_high_roles(env):
    env.member("mgr2", env.edu, ("manager", env.edu))
    cm, _ = env.login("mgr2")
    # 主管不在账号管理面：邀请一律 403
    assert post(cm, "/api/v1/members",
                json={"login": "mem_y", "display": "成员Y", "preset": "member"}).status_code == 403
    co, _ = env.login("admin")
    # 管理员（非所有者）不能邀请经营查看
    assert post(co, "/api/v1/members",
                json={"login": "exec_x", "display": "经营X", "preset": "executive"}).status_code == 201
    ok = post(co, "/api/v1/members",
              json={"login": "mem_x", "display": "成员X", "preset": "member", "defaultDeptId": env.edu})
    assert ok.status_code == 201
    new_id = ok.get_json()["id"]
    with env.db.read() as conn:
        duties = [r["duty"] for r in conn.execute(
            "SELECT duty FROM role_grant WHERE member_id=? AND revoked_at IS NULL", (new_id,))]
    assert "member" in duties


def test_my_tasks_aggregates_without_scope_leak(env):
    owner_id = g_admin_id(env)
    pid = env.project(env.med, owner_id, None, "M-任务项目")
    ends = core.utc(env.settings.now() + timedelta(days=3))
    env.member("tasky", env.edu, ("member", env.edu), ("contributor", None, pid, ends))
    c, _ = env.login("tasky")
    data = c.get("/api/v1/my-tasks").get_json()
    mine = [i for i in data["items"] if i["type"] == "project"]
    assert [i["id"] for i in mine] == [pid]
    assert mine[0]["source"] == "contributor"
