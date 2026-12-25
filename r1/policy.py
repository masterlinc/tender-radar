"""R1.1 权限策略层：一人多职、按对象判定、默认拒绝。

设计基线：`标讯雷达-多用户与角色设计-R1.1`（01 设计、02 增量 SQL、03 验收）。

要点：
- 只有 `role_grant` 提供业务权限；`member.role` 仅为过渡显示字段（迁移期兜底见 _legacy）。
- 授权有三种范围：公司级（owner/admin/executive）、部门级（manager/member）、对象级（contributor/finance）。
- 每次授权变化都递增 `member.policy_version` 与 `auth_epoch`，强制旧会话失效。
- 看不到的对象统一 404，能看但无动作权返回 403。
"""
from __future__ import annotations

from datetime import datetime, timezone

from . import core
from .core import ApiError

DUTIES = ("owner", "admin", "executive", "manager", "member", "contributor", "finance")
DUTY_ORG = ("owner", "admin", "executive")
DUTY_DEPT = ("manager", "member")
PRESETS = ("member", "manager", "executive", "admin")  # 邀请预设；owner 走独立交接
COMPANY = "*"  # 公司级标记


# ---------------- 读取有效授权 ----------------


def _now_iso() -> str:
    return core.utc(datetime.now(timezone.utc))


def grants(conn, member_id: str, *, duty: str | None = None) -> list:
    """该成员当前生效的授权行（已按时间窗过滤）。"""
    now = _now_iso()
    rows = conn.execute(
        "SELECT * FROM role_grant WHERE member_id=? AND revoked_at IS NULL"
        " AND starts_at<=? AND (ends_at IS NULL OR ends_at>?)",
        (member_id, now, now),
    ).fetchall()
    if duty:
        return [r for r in rows if r["duty"] == duty]
    return rows


def _legacy(member) -> list[dict]:
    """迁移期兜底：成员一条授权都没有时，按旧 role 推导等价授权（不放大权限）。"""
    role = (member or {}).get("role") or "member"
    dept = (member or {}).get("deptId")
    if role == "admin":
        return [{"duty": "admin", "dept_id": None, "project_id": None, "milestone_id": None}]
    if role == "manager":
        return [{"duty": "manager", "dept_id": dept, "project_id": None, "milestone_id": None}]
    return [{"duty": "member", "dept_id": dept, "project_id": None, "milestone_id": None}]


def snapshot(conn, member) -> dict:
    """一次请求内的权限快照，放在 g.policy。"""
    rows = grants(conn, member["id"])
    used_legacy = False
    if not rows:
        rows = _legacy(member)
        used_legacy = True
    org = {r["duty"] for r in rows if r["duty"] in DUTY_ORG}
    depts: dict[str, set] = {}
    projects: dict[str, str] = {}
    milestones: set[str] = set()
    for r in rows:
        duty = r["duty"]
        if duty in DUTY_ORG:
            continue
        if duty in DUTY_DEPT and r["dept_id"]:
            depts.setdefault(r["dept_id"], set()).add(duty)
        elif duty == "contributor" and r["project_id"]:
            projects[r["project_id"]] = duty
        elif duty == "finance" and r["milestone_id"]:
            milestones.add(r["milestone_id"])
    writable = sorted(d for d, ds in depts.items() if ds & set(DUTY_DEPT))
    return {
        "grants": rows,
        "org": org,
        "depts": depts,
        "projects": projects,
        "milestones": milestones,
        "writableDepts": writable,
        "legacy": used_legacy,
        "policyVersion": (member or {}).get("policyVersion") or 1,
        "can":{"manageMembers": bool(org & {"owner", "admin"}),
               "manageOwner": "owner" in org,
               "viewBusiness": bool(org & {"owner", "executive"}),
               "adminAll": bool(org & {"owner", "admin"}),
               "companyView": bool(org & {"owner", "executive", "admin"})},
    }


# ---------------- 动作判定（供各路由复用） ----------------


def pol() -> dict:
    from flask import g

    p = getattr(g, "policy", None)
    if p is None:
        p = snapshot(g.db.connect(), g.member)
        g.policy = p
    return p


def is_admin_level(p=None) -> bool:
    return (p or pol())["can"]["adminAll"]


def is_owner(p=None) -> bool:
    return "owner" in ((p or pol())["org"])


def sees_company(p=None) -> bool:
    return (p or pol())["can"]["companyView"]


def sees_dept(dept_id: str, p=None) -> bool:
    p = p or pol()
    if p["can"]["companyView"]:
        return True
    return dept_id in p["depts"]


def can_write_dept(dept_id: str, p=None) -> bool:
    p = p or pol()
    return bool((p["depts"].get(dept_id) or set()) & set(DUTY_DEPT))


def is_manager_of(dept_id: str, p=None) -> bool:
    p = p or pol()
    return "manager" in (p["depts"].get(dept_id) or set())


def can_manage_dept(dept_id: str, p=None) -> bool:
    """部门主管，或公司级（owner/admin 可管理一切部门信息面）。"""
    p = p or pol()
    return is_manager_of(dept_id, p) or p["can"]["adminAll"]


def readable_depts(conn, p=None) -> list[str]:
    p = p or pol()
    if p["can"]["companyView"]:
        return [r["id"] for r in conn.execute("SELECT id FROM dept").fetchall()]
    return sorted(p["depts"])


def is_plain_member(dept_id: str | None = None, p=None) -> bool:
    p = p or pol()
    if dept_id:
        return set(p["depts"].get(dept_id) or set()) == {"member"}
    return all(ds == {"member"} for ds in p["depts"].values()) and not p["org"] and not p["projects"]


def can_edit_project(conn, member, project_row) -> bool:
    """本部门主管，或有本部门业务资格且为该项目负责人，或该项目有效协作授权。"""
    p = pol()
    dept = project_row["dept_id"]
    if is_manager_of(dept, p) or p["can"]["adminAll"]:
        return True
    if project_row["owner_id"] == member["id"] and can_write_dept(dept, p):
        return True
    return project_row["id"] in p["projects"]


def can_view_project(conn, member, project_row) -> bool:
    if sees_dept(project_row["dept_id"]):
        return True
    return project_row["id"] in pol()["projects"]


def can_claim(conn, member, project_row) -> bool:
    if project_row["owner_id"]:
        return False
    return can_write_dept(project_row["dept_id"])


def can_edit_account(conn, member, acc_row) -> bool:
    """本部门主管，或有部门业务资格且为该客户负责人；单独负责项目不自动获得客户编辑权。"""
    dept = acc_row["dept_id"]
    if is_manager_of(dept) or pol()["can"]["adminAll"]:
        return True
    return acc_row["owner_id"] == member["id"] and can_write_dept(dept)


def can_view_phone(conn, member, acc_row) -> bool:
    """电话只给客户负责人或该部门主管。"""
    return can_edit_account(conn, member, acc_row)


def can_verify_deposit(conn, member, milestone_row, project_row) -> bool:
    """财务经办（指定节点）或本部主管；未指定财务时项目负责人也可办理。"""
    p = pol()
    if milestone_row["id"] in p["milestones"]:
        return True
    if is_manager_of(project_row["dept_id"], p) or p["can"]["adminAll"]:
        return True
    return project_row["owner_id"] == member["id"]


def weekly_projection(conn, member, p=None) -> tuple[str, list[str]]:
    """周报投影：company（经营汇总）/ dept（主管所辖）/ mine（本人）。"""
    p = p or pol()
    if p["can"]["viewBusiness"]:
        return "company", readable_depts(conn, p)
    managed = [d for d, ds in p["depts"].items() if "manager" in ds]
    if managed:
        return "dept", sorted(managed)
    return "mine", sorted(p["depts"])


# ---------------- 写入授权 ----------------


def bump_policy(conn, settings, member_id: str, *, reason: str) -> None:
    """授权变化：policy_version+1 并推进 auth_epoch，旧会话立即失效。"""
    from . import core

    conn.execute(
        "UPDATE member SET policy_version=policy_version+1, auth_epoch=auth_epoch+1,"
        " version=version+1 WHERE id=?",
        (member_id,),
    )
    conn.execute("UPDATE session_token SET revoked_at=? WHERE member_id=? AND purpose='session'"
                 " AND revoked_at IS NULL", (core.utc(settings.now()), member_id))


def check_scope(duty: str, dept_id=None, project_id=None, milestone_id=None, ends_at=None) -> None:
    if duty not in DUTIES:
        raise ApiError(422, "FIELD_INVALID", "职责不合法", field="duty")
    if duty in DUTY_ORG:
        if dept_id or project_id or milestone_id:
            raise ApiError(422, "FIELD_INVALID", "公司级职责不能带部门或对象", field="duty")
        if duty == "owner" and ends_at:
            raise ApiError(422, "FIELD_INVALID", "所有者职责不能设期限", field="endsAt")
        return
    if duty in DUTY_DEPT:
        if not dept_id or project_id or milestone_id:
            raise ApiError(422, "FIELD_INVALID", "部门职责必须且只能指定部门", field="deptId")
        return
    if duty == "contributor":
        if not project_id or dept_id or milestone_id or not ends_at:
            raise ApiError(422, "FIELD_INVALID", "项目协作必须指定项目与期限", field="projectId")
        return
    if duty == "finance":
        if not milestone_id or dept_id or project_id or not ends_at:
            raise ApiError(422, "FIELD_INVALID", "财务经办必须指定保证金节点与期限", field="milestoneId")
        return


def issue(conn, settings, *, member_id: str, duty: str, issued_by: str, reason: str,
          dept_id: str | None = None, project_id: str | None = None,
          milestone_id: str | None = None, ends_at: str | None = None) -> str:
    """发放一条有效授权；同范围旧授权先封存（设计：撤销后重发，不原地改）。"""
    from . import core

    check_scope(duty, dept_id, project_id, milestone_id, ends_at)
    now = core.utc(settings.now())
    if not reason or not reason.strip():
        raise ApiError(422, "FIELD_INVALID", "必须填写授权原因", field="reason")
    key = dept_id or project_id or milestone_id or ""
    old = conn.execute(
        "SELECT * FROM role_grant WHERE member_id=? AND duty=? AND coalesce(dept_id,project_id,milestone_id,'')=?"
        " AND revoked_at IS NULL", (member_id, duty, key)).fetchone()
    if old:
        if (old["ends_at"] or None) == (ends_at or None):
            return old["id"]  # 幂等：同范围同期限视为已授
        revoke(conn, settings, old["id"], by=issued_by, reason="重新签发前封存")
    gid = core.new_id("gr")
    conn.execute(
        "INSERT INTO role_grant(id,member_id,duty,dept_id,project_id,milestone_id,starts_at,ends_at,"
        "issued_by,reason,version) VALUES (?,?,?,?,?,?,?,?,?,?,1)",
        (gid, member_id, duty, dept_id, project_id, milestone_id, now, ends_at or None, issued_by, reason.strip()),
    )
    if duty == "owner":
        # 所有者唯一：把此前所有有效 owner 置为撤销
        conn.execute("UPDATE role_grant SET revoked_at=?, revoked_by=? WHERE duty='owner'"
                     " AND revoked_at IS NULL AND id<>?", (now, issued_by, gid))
    bump_policy(conn, settings, member_id, reason=reason)
    return gid


def revoke(conn, settings, grant_id: str, *, by: str, reason: str) -> dict:
    from . import core

    row = conn.execute("SELECT * FROM role_grant WHERE id=?", (grant_id,)).fetchone()
    if row is None:
        raise ApiError(404, "NOT_FOUND", "授权不存在")
    if row["revoked_at"]:
        return {"id": grant_id, "revoked": False, "remaining": _remaining(conn, row["member_id"])}
    if row["duty"] == "owner":
        owners = conn.execute("SELECT count(*) c FROM role_grant WHERE duty='owner' AND revoked_at IS NULL"
                              ).fetchone()["c"]
        if owners <= 1:
            raise ApiError(422, "LAST_OWNER", "不能撤销唯一的企业所有者，请先转移所有权")
    conn.execute("UPDATE role_grant SET revoked_at=?, revoked_by=?, version=version+1 WHERE id=?",
                 (core.utc(settings.now()), by, grant_id))
    bump_policy(conn, settings, row["member_id"], reason=reason or "撤销授权")
    return {"id": grant_id, "revoked": True, "remaining": _remaining(conn, row["member_id"])}


def _remaining(conn, member_id: str) -> list[dict]:
    rows = grants(conn, member_id)
    return [{"duty": r["duty"], "deptId": r["dept_id"], "projectId": r["project_id"],
             "milestoneId": r["milestone_id"], "endsAt": r["ends_at"]} for r in rows]


def ensure_owner(conn, settings) -> None:
    """保证有且仅有一位有效所有者；迁移后若没有，把最早的管理员提升为所有者。"""
    from . import core

    owners = conn.execute("SELECT count(*) c FROM role_grant WHERE duty='owner' AND revoked_at IS NULL"
                          ).fetchone()["c"]
    if owners:
        return
    row = conn.execute("SELECT * FROM member WHERE role='admin' AND active=1 ORDER BY created_at, id LIMIT 1").fetchone()
    if row is None:
        row = conn.execute("SELECT * FROM member WHERE active=1 ORDER BY created_at, id LIMIT 1").fetchone()
    if row is None:
        return
    issue(conn, settings, member_id=row["id"], duty="owner", issued_by=row["id"],
          reason="R1.1 迁移：指定首位企业所有者")


def migrate_legacy(conn, settings) -> int:
    """旧三角色 → 授权行（幂等）。只对尚无任何授权的成员执行。"""
    from . import core

    rows = conn.execute("SELECT * FROM member").fetchall()
    made = 0
    for m in rows:
        have = conn.execute("SELECT count(*) c FROM role_grant WHERE member_id=?", (m["id"],)).fetchone()["c"]
        if have:
            continue
        target = {"admin": "admin", "manager": "manager", "member": "member"}.get(m["role"], "member")
        if target in DUTY_DEPT:
            dept = m["dept_id"]
            if dept is None:
                continue
            issue(conn, settings, member_id=m["id"], duty=target, dept_id=dept, issued_by=m["id"],
                  reason="R1.1 迁移：旧角色映射")
        else:
            issue(conn, settings, member_id=m["id"], duty=target, issued_by=m["id"],
                  reason="R1.1 迁移：旧角色映射")
            if target == "admin":
                # 旧管理员原本能写全公司；迁移不放全局写权，只按其在管客户与项目补部门范围。
                depts = [r["dept_id"] for r in conn.execute(
                    "SELECT DISTINCT dept_id FROM project WHERE owner_id=?"
                    " UNION SELECT DISTINCT dept_id FROM account WHERE owner_id=?", (m["id"], m["id"]))]
                for dept in depts:
                    if not dept:
                        continue
                    issue(conn, settings, member_id=m["id"], duty="manager", dept_id=dept,
                          issued_by=m["id"], reason="R1.1 迁移：按在管客户与项目补业务范围（可撤销）")
        made += 1
    ensure_owner(conn, settings)
    return made
