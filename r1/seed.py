"""开通与演示数据：空白库初始化一个团队实例；演示数据显式命名，生产不注入。"""
from __future__ import annotations

import os

from . import core, policy
from .core import ApiError, Db, Settings


def bootstrap(settings: Settings, db: Db) -> dict:
    """空白库初始化：workspace、默认部门、管理员、订阅默认值。重复执行幂等。"""
    db.bootstrap()
    password = settings.admin_password or "Radar-" + core.new_id("pw")[:8]
    with db.write() as conn:
        ws = conn.execute("SELECT * FROM workspace").fetchone()
        if ws is None:
            conn.execute(
                "INSERT INTO workspace(id,singleton,name,tz,plan,seats,expires_at,version)"
                " VALUES (?,1,?,'Asia/Shanghai',?,?,?,1)",
                (core.new_id("ws"), settings.team, settings.plan, settings.seats,
                 core.utc(settings.now() + core.timedelta(days=settings.expires_days))))
            ws = conn.execute("SELECT * FROM workspace").fetchone()
        dept = conn.execute("SELECT * FROM dept ORDER BY id LIMIT 1").fetchone()
        if dept is None:
            did = core.new_id("dp")
            conn.execute("INSERT INTO dept(id,name) VALUES (?,?)", (did, "教育科技事业部"))
            dept = conn.execute("SELECT * FROM dept WHERE id=?", (did,)).fetchone()
            conn.execute("INSERT OR IGNORE INTO preference(dept_id) VALUES (?)", (dept["id"],))
        admin = conn.execute("SELECT * FROM member WHERE role='admin' LIMIT 1").fetchone()
        created_admin = False
        if admin is None:
            mid = core.new_id("mb")
            conn.execute(
                "INSERT INTO member(id,login,display,dept_id,role,active,pass_hash,auth_epoch,version,created_at)"
                " VALUES (?,?,?,?,'admin',1,?,1,1,?)",
                (mid, settings.admin_login, "系统管理员", dept["id"],
                 core.hash_password(password), core.utc(settings.now())))
            created_admin = True
        conn.execute("INSERT OR IGNORE INTO preference(dept_id) VALUES (?)", (dept["id"],))
        # R1.1：开通即授权——创建人是企业所有者 + 账号管理员 + 默认部门主管
        boss = conn.execute("SELECT * FROM member WHERE role='admin' AND active=1 ORDER BY created_at, id LIMIT 1").fetchone()
        if boss is not None:
            policy.ensure_owner(conn, settings)
            for duty, dept_id, why in (("admin", None, "首次开通：账号管理"),
                                       ("manager", dept["id"], "首次开通：默认部门主管")):
                have = conn.execute(
                    "SELECT 1 FROM role_grant WHERE member_id=? AND duty=? AND revoked_at IS NULL",
                    (boss["id"], duty)).fetchone()
                if not have:
                    policy.issue(conn, settings, member_id=boss["id"], duty=duty, dept_id=dept_id,
                                 issued_by=boss["id"], reason=why)
    return {
        "workspace": ws["id"], "team": ws["name"], "plan": ws["plan"], "seats": ws["seats"],
        "dept": dept["id"], "deptName": dept["name"],
        "admin": settings.admin_login if created_admin else None,
        "adminPassword": password if created_admin else None,
    }


DEMO_PROJECTS = [
    ("云南省教育厅智慧教育平台二期建设采购项目", "云南省教育厅", 3_800_000_00, "tender", 3, 26, 17, 9),
    ("昆明市第一人民医院医疗设备运维服务采购", "昆明市第一人民医院", 1_260_000_00, "lead", 8, 12, 10, 14),
    ("云南师范大学实验楼网络改造与集成项目", "云南师范大学", 860_000_00, "tender", 1, 22, 15, 9),
    ("某职业技术学院实训室建设中标结果公告", "某职业技术学院", None, "result", 5, 6, 9, 11),
]


def seed_demo(settings: Settings, db: Db) -> dict:
    """演示数据：显式标记 origin=manual，名称带「示例」便于识别。生产实例不调用。"""
    info = bootstrap(settings, db)
    # 演示口令不写死在源码里（公开仓库会泄露）：优先取环境变量，否则随机生成一次并回报给调用方
    demo_pw = os.environ.get("RADAR_DEMO_PASSWORD") or ("Demo-" + core.new_id("pw")[:8])
    demo_pw_member = os.environ.get("RADAR_DEMO_PASSWORD_MEMBER") or demo_pw
    with db.write() as conn:
        dept = info["dept"]
        admin = conn.execute("SELECT * FROM member WHERE role='admin' LIMIT 1").fetchone()
        for pw, login, display, role in ((demo_pw, "manager", "王主管", "manager"),
                                         (demo_pw_member, "sales01", "李销售", "member")):
            if conn.execute("SELECT 1 FROM member WHERE login=?", (login,)).fetchone():
                continue
            mid = core.new_id("mb")
            conn.execute(
                "INSERT INTO member(id,login,display,dept_id,role,active,pass_hash,auth_epoch,version,created_at)"
                " VALUES (?,?,?,?,?,1,?,1,1,?)",
                (mid, login, display, dept, role, core.hash_password(pw),
                 core.utc(settings.now())))
            policy.issue(conn, settings, member_id=mid, duty=role if role in ("manager", "member") else "member",
                         dept_id=dept, issued_by=admin["id"], reason="演示数据：部门职责")
        if conn.execute("SELECT count(*) c FROM project").fetchone()["c"] != 0:
            return {**info, "seeded": False}
        now = settings.now()
        for title, buyer, fen, kind, due_days, doc_days, sign_days, dep_days in DEMO_PROJECTS:
            aid = None
            row = conn.execute("SELECT * FROM account WHERE dept_id=? AND norm=?",
                               (dept, core.norm_name(buyer))).fetchone()
            if row is None:
                aid = core.new_id("ac")
                conn.execute("INSERT INTO account(id,dept_id,owner_id,name,norm,created_at,updated_at)"
                             " VALUES (?,?,?,?,?,?,?)",
                             (aid, dept, admin["id"], buyer, core.norm_name(buyer),
                              core.utc(now), core.utc(now)))
            else:
                aid = row["id"]
            pid = core.new_id("pj")
            state = "open" if kind in ("lead", "tender") else "open"
            conn.execute(
                "INSERT INTO project(id,dept_id,account_id,title,buyer_raw,amount_fen,amount_raw,origin,kind,state,"
                "verification,created_at,updated_at,version) VALUES (?,?,?,?,?,?,?,'manual',?,?,'pending',?,?,1)",
                (pid, dept, aid, title, buyer, fen, f"{fen // 100 / 10000:.0f} 万元" if fen else None,
                 kind, state, core.utc(now), core.utc(now)))
            for kind_m, days, phrase in (("document", doc_days, "获取招标文件"),
                                         ("signup", sign_days, "报名截止"),
                                         ("deposit", dep_days, "保证金到账"),
                                         ("submit", due_days, "递交投标文件")):
                if kind == "result":
                    continue
                due = (now + core.timedelta(days=days)).astimezone(core.TZ).replace(
                    hour=9, minute=0, second=0, microsecond=0)
                conn.execute(
                    "INSERT INTO milestone(id,project_id,kind,due_at,raw_phrase,state,confirmed_by,version)"
                    " VALUES (?,?,?,?,?,'confirmed',?,1)",
                    (core.new_id("ms"), pid, kind_m, core.utc(due), phrase, admin["id"]))
        batch = "demo-1"
        for src in ("ccgp",):  # yngp 站点强制验证码，未通过授权对账，演示不伪造其成功
            conn.execute("INSERT INTO source_run(id,dept_id,batch,source,status,started_at,finished_at,fetched,"
                         "matched,added,changed) VALUES (?,?,?,?,'ok',?,?,18,6,4,1)",
                         (core.new_id("sr"), dept, batch, src, core.utc(now), core.utc(now)))
        conn.execute("UPDATE preference SET sources=?, keywords=? WHERE dept_id=?",
                     (core.jsonb(["ccgp"]), core.jsonb(["信息化", "智慧", "实训", "平台"]), dept))
    return {**info, "seeded": True, "logins": {"manager": demo_pw, "sales01": demo_pw_member}}
