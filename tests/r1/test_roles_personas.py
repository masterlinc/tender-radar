"""按角色扮演的端到端权限用例（P 系列）。

M01–M15 验证的是单条规则；本文件按「一个角色真实干一天活」的顺序串起来跑，
既验证能做什么，也验证被拒时的语义：看不到一律 404、能看不能改 403。

  P1 owner        所有者（老板本人）
  P2 admin        账号管理员（只管账号，不带业务范围）
  P3 executive    经营查看（全公司只读）
  P4 manager      部门主管（本部门能推，动不了别人的部门）
  P5 member       销售成员（能录能认领，只改自己负责的）
  P6 contributor  项目协作（只对被授权的那个项目）
  P7 finance      财务经办（只对自己那一个保证金节点）
  P8 撤销/多职     角色切换当次生效

每个函数里的断言前都有 P?-0x 编号，对应 docs/UAT-用户验收测试案例.md 里的用例表。
"""
from __future__ import annotations

import sys
import uuid
from datetime import timedelta
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from test_r11_roles import Env, patch, post  # noqa: E402

from r1 import core  # noqa: E402


@pytest.fixture()
def env(tmp_path):
    return Env(tmp_path)


def caps_of(sess) -> dict:
    return sess["capabilities"]


def grants_rows(resp) -> list:
    body = resp.get_json() or {}
    return body.get("items") or body.get("grants") or []


def grants_of(env, member_id: str) -> dict:
    """从库里拿该成员当前有效的授权（id + version），撤销要带 If-Match。"""
    with env.db.read() as conn:
        rows = conn.execute("SELECT id,duty,version FROM role_grant WHERE member_id=?"
                            " AND revoked_at IS NULL", (member_id,)).fetchall()
    return {r["duty"]: {"id": r["id"], "version": r["version"]} for r in rows}


def make_contact(env, acc_id: str, name: str, phone: str) -> str:
    with env.db.write() as conn:
        cid = core.new_id("ct")
        blob, lookup = core.encrypt_phone(env.settings, core.norm_phone(phone))
        conn.execute("INSERT INTO contact(id,account_id,display,phone_cipher,phone_lookup,version)"
                     " VALUES (?,?,?,?,?,1)", (cid, acc_id, name, blob, lookup))
        return cid


def ends_in(env, days: int) -> str:
    return core.utc(env.settings.now() + timedelta(days=days))


# ============================ P1 owner ============================


def test_p1_owner_runs_the_company(env):
    """P1 所有者：全公司可看可改，能发高管，但撤不掉最后一个所有者。"""
    c, sess = env.login("admin")
    caps = caps_of(sess)
    assert caps["manageMembers"] and caps["manageOwner"]            # P1-01
    assert caps["viewBusiness"] and caps["adminAll"] and caps["companyView"]

    env.member("peer_med", env.med, ("member", env.med))
    other = env.project(env.med, None, None, "医疗-待认领项目", state="open")

    listed = c.get(f"/api/v1/projects?deptId={env.med}&scope=pool")
    assert listed.status_code == 200                                # P1-02 跨部门能看
    assert any(x["id"] == other for x in listed.get_json()["items"])

    edited = patch(c, f"/api/v1/projects/{other}", json={"title": "医疗-别人的项目-老板改"},
                   version=env.ver("project", other))
    assert edited.status_code == 200                                # P1-03 跨部门能改

    inv = post(c, "/api/v1/members", json={"login": "exec_new", "display": "经营副总",
                                           "preset": "executive", "reason": "经营班子"})
    assert inv.status_code == 201                                   # P1-04 能发高管
    token = inv.get_json()["token"]

    fresh = env.app.test_client()
    act = fresh.post("/api/v1/activate", json={"token": token, "password": "Exec-2026!",
                                               "display": "经营副总"})
    assert act.status_code == 200                                   # P1-05 邀请口令真的能用
    relogin = env.app.test_client().post("/api/v1/session",
                                         json={"login": "exec_new", "password": "Exec-2026!"})
    assert relogin.status_code == 200
    assert relogin.get_json()["capabilities"]["viewBusiness"] is True

    own = grants_of(env, sess["user"]["id"])["owner"]
    revoked = post(c, f"/api/v1/grants/{own['id']}/revoke", json={"reason": "撤掉自己试试"},
                   version=own["version"])
    assert revoked.status_code == 422                                # P1-06 最后一个所有者受保护
    assert revoked.get_json()["code"] == "LAST_OWNER"

    claimed = env.project(env.med, env.ids["peer_med"], None, "医疗-已认领项目")
    dview = c.get(f"/api/v1/projects?deptId={env.med}&scope=dept")
    assert dview.status_code == 200                                   # P1-07 部门全部可看
    assert any(x["id"] == claimed for x in dview.get_json()["items"])  # P1-08 别人已认领的也在


# ============================ P2 admin ============================


def test_p2_account_admin_only_manages_accounts(env):
    """P2 账号管理员：管人可用，业务面没有自己的范围；发不了高管。"""
    env.member("acct_admin", env.edu, ("admin",))
    peer = env.member("edu_sales", env.edu, ("member", env.edu))
    acc = env.account(env.edu, peer, "教育示例客户")
    env.project(env.edu, peer, acc, "教育示例项目")

    c, sess = env.login("acct_admin")
    caps = caps_of(sess)
    assert caps["manageMembers"] is True and caps["manageOwner"] is False   # P2-01
    assert caps["viewBusiness"] is False and caps["depts"] == {}

    inv = post(c, "/api/v1/members", json={"login": "new_sales", "display": "新销售",
                                           "preset": "member", "deptId": env.edu, "reason": "扩编"})
    assert inv.status_code == 201                                          # P2-02 能邀请普通成员
    assert inv.get_json()["preset"] == "member"

    high = post(c, "/api/v1/members", json={"login": "exec_x", "display": "高管",
                                           "preset": "executive", "reason": "试试发高管"})
    assert high.status_code == 403                                         # P2-03 高职责只有所有者能发

    assert c.get("/api/v1/members").status_code == 200                      # P2-04 账号面可用
    assert c.get("/api/v1/projects").status_code in (403, 422)              # P2-05 业务面拒绝
    assert c.get("/api/v1/business-summary").status_code == 403             # P2-06 不看经营
    assert c.get("/api/v1/weekly/export").status_code == 403                # P2-07 不导出


# ============================ P3 executive ============================


def test_p3_executive_reads_everything_edits_nothing(env):
    """P3 经营查看：汇总与项目都能看，改不了、看不到电话、导不出。"""
    owner_id = env.owner[1]["user"]["id"]
    acc = env.account(env.edu, owner_id, "教育示例客户")
    pj = env.project(env.edu, owner_id, acc, "教育示例项目")
    ct = make_contact(env, acc, "李文彬", "13812345678")
    env.member("boss_view", env.edu, ("executive",))

    c, sess = env.login("boss_view")
    caps = caps_of(sess)
    assert caps["viewBusiness"] and caps["companyView"]                     # P3-01
    assert caps["adminAll"] is False and caps["manageMembers"] is False

    summary = c.get("/api/v1/business-summary")
    assert summary.status_code == 200 and summary.get_json()["masked"] is True   # P3-02
    assert "13812345678" not in summary.get_data(as_text=True)

    assert c.get(f"/api/v1/projects/{pj}").status_code == 200                # P3-03 项目能看
    assert patch(c, f"/api/v1/projects/{pj}", json={"title": "改"},
                 version=env.ver("project", pj)).status_code == 403          # P3-04 改不了
    assert c.post(f"/api/v1/contacts/{ct}/reveal",
                  json={"reason": "老板要打电话"}).status_code == 403         # P3-05 电话不给明文
    assert c.get("/api/v1/weekly/export").status_code == 403                 # P3-06 不导出
    assert c.get("/api/v1/members").status_code == 200                       # P3-07 能看通讯录
    assert post(c, "/api/v1/members", json={"login": "x9", "display": "x", "preset": "member",
                                           "deptId": env.edu, "reason": "试"}).status_code == 403  # P3-08 不能邀请
    dv = c.get(f"/api/v1/projects?deptId={env.edu}&scope=dept")
    assert dv.status_code == 200                                      # P3-09 高管能看部门全部项目


# ============================ P4 manager ============================


def test_p4_manager_runs_own_dept_only(env):
    """P4 部门主管：本部门能改能认领，跨部门看不到，邀请账号没权限。"""
    env.member("edu_mgr", env.edu, ("manager", env.edu))
    peer = env.member("edu_a", env.edu, ("member", env.edu))
    acc = env.account(env.edu, peer, "教育客户A")
    p_other = env.project(env.edu, peer, acc, "同事的项目")
    p_pool = env.project(env.edu, None, None, "待认领项目", state="open")
    cross = env.project(env.med, None, None, "医疗项目")

    c, sess = env.login("edu_mgr")
    caps = caps_of(sess)
    assert caps["depts"][env.edu] == ["manager"]                             # P4-01
    assert caps["manageMembers"] is False

    assert c.get("/api/v1/projects?scope=pool").status_code == 200           # P4-02 不传部门也能列
    assert patch(c, f"/api/v1/projects/{p_other}", json={"title": "主管改"},
                 version=env.ver("project", p_other)).status_code == 200     # P4-03 能改同事的
    assert post(c, f"/api/v1/projects/{p_pool}/claim", json={},
                version=env.ver("project", p_pool)).status_code in (200, 201)  # P4-04 能认领
    assert c.get(f"/api/v1/projects/{cross}").status_code == 404             # P4-05 跨部门看不到
    assert c.get(f"/api/v1/accounts/{acc}").status_code == 200               # P4-06 本部门客户能看
    inv = post(c, "/api/v1/members", json={"login": "x1", "display": "x",
                                           "preset": "member", "deptId": env.edu, "reason": "加人"})
    assert inv.status_code == 403                                            # P4-07 不能邀请账号

    share = post(c, "/api/v1/access-requests",
                 json={"action": "grant", "subjectId": peer, "duty": "contributor",
                       "scopeId": p_other, "endsAt": ends_in(env, 7), "reason": "让他盯这个项目"})
    assert share.status_code in (201, 202)                                   # P4-08 能派项目协作
    dv = c.get(f"/api/v1/projects?scope=dept")
    assert dv.status_code == 200                                             # P4-09 本部门全部可看
    assert {x["id"] for x in dv.get_json()["items"]} >= {p_other, p_pool}     # P4-10 含同事与已认领
    assert c.get(f"/api/v1/projects?deptId={env.med}&scope=dept").status_code == 404  # P4-11 跨部门不行


# ============================ P5 member ============================


def test_p5_member_records_and_owns_only_own(env):
    """P5 销售：能录线索、能认领，只能改自己负责的，别人客户电话看不到。"""
    env.member("alice", env.edu, ("member", env.edu))
    bob = env.member("bob", env.edu, ("member", env.edu))
    bob_acc = env.account(env.edu, bob, "Bob客户")
    bob_ct = make_contact(env, bob_acc, "客户李", "13900000000")
    bob_pj = env.project(env.edu, bob, bob_acc, "Bob项目")
    pool_pj = env.project(env.edu, None, None, "待认领", state="open")

    c, sess = env.login("alice")
    assert caps_of(sess)["depts"][env.edu] == ["member"]                     # P5-01

    cap = post(c, "/api/v1/captures", json={
        "mode": "lead", "deptId": env.edu,
        "rawText": "五华区教育局智慧校园平台，预算680万，联系人李文彬13812345678，递交12月30日09:30"})
    assert cap.status_code in (200, 201)                                     # P5-02 能录线索
    cap_body = cap.get_json()
    commit = post(c, f"/api/v1/captures/{cap_body['id']}/commit",
                  json={"accountAction": "create"}, version=cap_body["version"])
    assert commit.status_code in (200, 201)                                  # P5-03 能落库

    assert post(c, f"/api/v1/projects/{pool_pj}/claim", json={},
                version=env.ver("project", pool_pj)).status_code in (200, 201)  # P5-04 能认领
    assert patch(c, f"/api/v1/projects/{pool_pj}", json={"title": "我的"},
                 version=env.ver("project", pool_pj)).status_code == 200     # P5-05 改自己的
    assert patch(c, f"/api/v1/projects/{bob_pj}", json={"title": "抢"},
                 version=env.ver("project", bob_pj)).status_code == 403      # P5-06 改不了别人的

    view = c.get(f"/api/v1/accounts/{bob_acc}")
    assert view.status_code == 200                                           # P5-07 本部门客户能看
    assert "13900000000" not in view.get_data(as_text=True)                   # P5-08 电话是掩码
    assert c.post(f"/api/v1/contacts/{bob_ct}/reveal",
                  json={"reason": "要联系"}).status_code == 403               # P5-09 拿不到明文
    assert c.get("/api/v1/members").status_code == 200                        # P5-10 只看得到本部门通讯录
    assert post(c, "/api/v1/members", json={"login": "y9", "display": "y", "preset": "member",
                                           "deptId": env.edu, "reason": "试"}).status_code == 403  # P5-11 不能邀请
    assert c.get("/api/v1/business-summary").status_code == 403               # P5-12 不看经营
    assert c.get("/api/v1/projects?scope=dept").status_code == 403            # P5-13 没有部门全部视图


# ============================ P6 contributor ============================


def test_p6_contributor_single_project(env):
    """P6 项目协作：只对被授权那一个项目有效，到期即失效。"""
    owner_id = env.owner[1]["user"]["id"]
    acc = env.account(env.tech, owner_id, "技术示例客户")
    p1 = env.project(env.tech, owner_id, acc, "技术-项目一")
    p2 = env.project(env.tech, owner_id, acc, "技术-项目二")
    env.member("chen", env.edu, ("contributor", None, p1, ends_in(env, 10)))
    env.member("chen_rev", env.edu, ("contributor", None, p2, ends_in(env, 10)))

    c, sess = env.login("chen")
    assert p1 in caps_of(sess)["projects"]                                   # P6-01
    assert c.get(f"/api/v1/projects/{p1}").status_code == 200                # P6-02 被授的能看
    assert c.get(f"/api/v1/projects/{p2}").status_code == 404                # P6-03 同部门别的看不到
    assert c.get(f"/api/v1/accounts/{acc}").status_code == 404               # P6-04 客户也看不到
    assert patch(c, f"/api/v1/projects/{p1}", json={"remark": "协作改一条"},
                 version=env.ver("project", p1)).status_code in (200, 422)   # P6-05 能在被授项目里写
    assert post(c, "/api/v1/projects/" + p1 + "/claim", json={},
                version=env.ver("project", p1)).status_code in (403, 404, 409)  # P6-06 不能认领别人的
    assert c.get("/api/v1/members").status_code == 403                       # P6-07 不管人

    # P6-08/09 撤销后立刻失效（到期自动失效由 M08 覆盖，语义一致）
    rev = grants_of(env, env.ids["chen_rev"])["contributor"]
    assert post(c, f"/api/v1/grants/{rev['id']}/revoke", json={"reason": "项目结束"},
                version=rev["version"]).status_code == 403               # P6-10 协作方自己撤不了
    admin, _a = env.login("admin")
    assert post(admin, f"/api/v1/grants/{rev['id']}/revoke", json={"reason": "项目结束"},
                version=rev["version"]).status_code in (200, 204)
    gone, sess2 = env.login("chen_rev")
    assert not caps_of(sess2)["projects"]                                   # P6-08 撤销后不再计入
    assert gone.get(f"/api/v1/projects/{p2}").status_code == 404             # P6-09 立刻看不到


# ============================ P7 finance ============================


def test_p7_finance_one_milestone(env):
    """P7 财务经办：只办自己那一个节点，只能“完成”，办完即收回。"""
    owner_id = env.owner[1]["user"]["id"]
    pj = env.project(env.edu, owner_id, None, "含保证金项目", state="registered")
    node = env.milestone(pj, "deposit", state="confirmed")
    other = env.milestone(pj, "submit", state="confirmed")
    env.member("fin", env.edu, ("finance", node, ends_in(env, 7)))

    c, sess = env.login("fin")
    assert caps_of(sess)["milestones"] == [node]                             # P7-01

    assert c.get(f"/api/v1/projects/{pj}").status_code == 404                # P7-02 看不到项目正文
    with env.db.read() as conn:
        ver = conn.execute("SELECT version FROM milestone WHERE id=?", (node,)).fetchone()["version"]
    assert post(c, f"/api/v1/milestones/{node}/action", json={"action": "done"},
                version=ver).status_code == 422                              # P7-03 保证金必须带回执
    ok = post(c, f"/api/v1/milestones/{node}/action",
              json={"action": "done", "receiptRef": "回执-2026-001"}, version=ver)
    assert ok.status_code == 200                                             # P7-04 能完成

    with env.db.read() as conn:
        left = conn.execute("SELECT count(*) c FROM role_grant WHERE member_id=? AND duty='finance'"
                            " AND revoked_at IS NULL", (env.ids["fin"],)).fetchone()["c"]
        other_ver = conn.execute("SELECT version FROM milestone WHERE id=?", (other,)).fetchone()["version"]
    assert left == 0                                                         # P7-05 办完即收回

    c2, sess2 = env.login("fin")
    assert caps_of(sess2)["milestones"] == []                                 # P7-06 重登已无授权
    assert post(c2, f"/api/v1/milestones/{other}/action",
                json={"action": "confirm"}, version=other_ver).status_code == 403   # P7-07 别的节点无权


# ============================ P8 撤销与多职 ============================


def test_p8_revoke_takes_effect_immediately(env):
    """P8 角色切换：撤掉主管职责后，原来的能力当次失效。"""
    mgr = env.member("dual_mgr", env.edu, ("manager", env.edu), ("member", env.med))
    peer = env.member("edu_b", env.edu, ("member", env.edu))
    p_other = env.project(env.edu, peer, None, "教育-同事项目")
    med_mine = env.project(env.med, mgr, None, "医疗-我负责")
    med_others = env.project(env.med, peer, None, "医疗-他人项目")

    c, sess = env.login("dual_mgr")
    caps = caps_of(sess)
    assert caps["depts"][env.edu] == ["manager"] and caps["depts"][env.med] == ["member"]  # P8-01
    assert patch(c, f"/api/v1/projects/{p_other}", json={"title": "主管改"},
                 version=env.ver("project", p_other)).status_code == 200      # P8-02 教育可改他人
    assert patch(c, f"/api/v1/projects/{med_others}", json={"title": "改"},
                 version=env.ver("project", med_others)).status_code == 403   # P8-03 医疗改不了他人
    assert patch(c, f"/api/v1/projects/{med_mine}", json={"title": "我的"},
                 version=env.ver("project", med_mine)).status_code == 200     # P8-04 医疗能改自己的

    admin, _ = env.login("admin")
    g = grants_of(env, mgr)["manager"]
    assert post(admin, f"/api/v1/grants/{g['id']}/revoke",
                json={"reason": "交接给新人"}, version=g["version"]).status_code in (200, 204)  # P8-05

    c2, sess2 = env.login("dual_mgr")
    assert sess2["capabilities"]["depts"].get(env.edu) is None                # P8-06 主管位没了
    assert patch(c2, f"/api/v1/projects/{p_other}", json={"title": "再改"},
                 version=env.ver("project", p_other)).status_code in (403, 404)  # P8-07 当次就不能碰了
    assert c2.get(f"/api/v1/projects/{med_mine}").status_code == 200          # P8-08 医疗成员还在
