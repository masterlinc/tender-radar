"""R1.1 多用户与角色：授权、申请审批、交接、任务与经营汇总。

设计口径（见 标讯雷达-多用户与角色设计-R1.1/03-研发与验收.md）：
- 未知范围 404、越权动作 403、旧版本与交接冲突 409、非法范围 422；
- 权限按对象计算，撤销以关闭旧行实现，延期走撤销后重发；
- 每次授权变化在同事务内递增 policy_version 与 auth_epoch，吊销旧会话。
"""
from __future__ import annotations

import json
import secrets
from datetime import timedelta

from flask import Blueprint, g, jsonify, request

from . import core, policy
from .app import body, idem_key, if_match, page_params, require_auth, text_field
from .core import ApiError

bp = Blueprint("grants_v1", __name__)

PREVIEW_MINUTES = 10
REQUEST_HOURS = 72
HIGH_DUTIES = ("owner", "admin", "executive")


# ---------------- 公共 ----------------


def _member_or_404(conn, mid: str):
    row = conn.execute("SELECT * FROM member WHERE id=?", (mid,)).fetchone()
    if row is None:
        raise core.not_found("成员")
    return row


def _dept_name(conn, did: str | None) -> str:
    if not did:
        return ""
    row = conn.execute("SELECT name FROM dept WHERE id=?", (did,)).fetchone()
    return row["name"] if row else did


def _scope_name(conn, duty: str, dept_id, project_id, milestone_id) -> str:
    if dept_id:
        return _dept_name(conn, dept_id)
    if project_id:
        row = conn.execute("SELECT title FROM project WHERE id=?", (project_id,)).fetchone()
        return row["title"] if row else project_id
    if milestone_id:
        row = conn.execute("SELECT raw_phrase FROM milestone WHERE id=?", (milestone_id,)).fetchone()
        return row["raw_phrase"] if row else milestone_id
    return "全公司" if duty in policy.DUTY_ORG else ""


def _may_see_member(conn, member_row) -> bool:
    """看别人的职责：自己、公司级账号、其所属部门的主管。"""
    if member_row["id"] == g.member["id"]:
        return True
    if g.policy["can"]["manageMembers"]:
        return True
    return policy.is_manager_of(member_row["dept_id"])


def _may_issue(conn, subject, duty: str, dept_id, project_id, milestone_id, ends_at) -> bool:
    """当前账号能否直接把这条职责发给这个人（否则转审批）。"""
    policy.check_scope(duty, dept_id, project_id, milestone_id, ends_at)
    if duty in ("owner",):
        return policy.is_owner() and subject["id"] != g.member["id"]
    if duty in ("admin", "executive"):
        # 高权限只能所有者授予；管理员不能自己升自己
        return policy.is_owner() and subject["id"] != g.member["id"]
    if duty in policy.DUTY_DEPT:
        return policy.can_manage_dept(dept_id) or g.policy["can"]["adminAll"]
    if duty == "contributor":
        row = conn.execute("SELECT * FROM project WHERE id=?", (project_id,)).fetchone()
        if row is None:
            raise core.not_found("项目")
        return policy.can_edit_project(conn, g.member, row) or g.policy["can"]["adminAll"]
    if duty == "finance":
        row = conn.execute(
            "SELECT m.*, p.dept_id AS p_dept, p.owner_id AS p_owner, p.archived_at FROM milestone m"
            " JOIN project p ON p.id=m.project_id WHERE m.id=?", (milestone_id,)).fetchone()
        if row is None:
            raise core.not_found("节点")
        proj = {"dept_id": row["p_dept"], "owner_id": row["p_owner"], "archived_at": row["archived_at"]}
        return policy.can_verify_deposit(conn, g.member, row, proj)
    return False


def _grant_out(conn, row, *, can_revoke: bool) -> dict:
    return {
        "id": row["id"],
        "memberId": row["member_id"],
        "duty": row["duty"],
        "scope": "dept" if row["dept_id"] else "project" if row["project_id"]
        else "milestone" if row["milestone_id"] else "company",
        "scopeId": row["dept_id"] or row["project_id"] or row["milestone_id"],
        "scopeName": _scope_name(conn, row["duty"], row["dept_id"], row["project_id"], row["milestone_id"]),
        "startsAt": row["starts_at"],
        "endsAt": row["ends_at"],
        "revokedAt": row["revoked_at"],
        "issuedBy": row["issued_by"],
        "reason": row["reason"],
        "version": row["version"],
        "canRevoke": can_revoke and row["revoked_at"] is None,
    }


def _can_revoke_row(conn, row) -> bool:
    if g.policy["can"]["adminAll"]:
        return True
    if row["issued_by"] == g.member["id"]:
        return True
    if row["duty"] in policy.DUTY_DEPT:
        return policy.is_manager_of(row["dept_id"])
    if row["duty"] == "contributor":
        proj = conn.execute("SELECT * FROM project WHERE id=?", (row["project_id"],)).fetchone()
        return bool(proj and policy.can_edit_project(conn, g.member, proj))
    return policy.is_owner()


# ---------------- 职责查询 ----------------


@bp.get("/members/<mid>/grants")
@require_auth
def list_grants(mid: str):
    with g.db.read() as conn:
        subject = _member_or_404(conn, mid)
        if not _may_see_member(conn, subject):
            raise ApiError(403, "FORBIDDEN", "无权查看该成员的职责")
        rows = conn.execute(
            "SELECT * FROM role_grant WHERE member_id=? ORDER BY revoked_at IS NOT NULL, starts_at DESC, id",
            (mid,)).fetchall()
        items = [_grant_out(conn, r, can_revoke=_can_revoke_row(conn, r)) for r in rows]
        pend = conn.execute(
            "SELECT count(*) c FROM access_request WHERE subject_id=? AND status='pending'", (mid,)).fetchone()["c"]
    return jsonify({"items": items, "pendingRequests": pend,
                    "policyVersion": subject["policy_version"] if "policy_version" in subject.keys() else 1})


# ---------------- 申请与审批 ----------------


def _payload_of(data: dict) -> dict:
    return {
        "duty": text_field(data, "duty", lo=2, hi=16, required=True),
        "scopeId": text_field(data, "scopeId", lo=1, hi=64),
        "endsAt": text_field(data, "endsAt", lo=10, hi=40),
    }


def _resolve_scope(conn, duty: str, scope_id: str | None):
    """scopeId 按职责解释：部门职责→部门，协作→项目，财务→保证金节点。"""
    dept_id = project_id = milestone_id = None
    if duty in policy.DUTY_DEPT:
        if not scope_id:
            raise ApiError(422, "FIELD_INVALID", "部门职责需要 scopeId 指定部门", field="scopeId")
        if conn.execute("SELECT 1 FROM dept WHERE id=?", (scope_id,)).fetchone() is None:
            raise core.not_found("部门")
        dept_id = scope_id
    elif duty == "contributor":
        if not scope_id:
            raise ApiError(422, "FIELD_INVALID", "项目协作需要 scopeId 指定项目", field="scopeId")
        if conn.execute("SELECT 1 FROM project WHERE id=?", (scope_id,)).fetchone() is None:
            raise core.not_found("项目")
        project_id = scope_id
    elif duty == "finance":
        if not scope_id:
            raise ApiError(422, "FIELD_INVALID", "财务经办需要 scopeId 指定保证金节点", field="scopeId")
        if conn.execute("SELECT 1 FROM milestone WHERE id=?", (scope_id,)).fetchone() is None:
            raise core.not_found("节点")
        milestone_id = scope_id
    return dept_id, project_id, milestone_id


@bp.post("/access-requests")
@require_auth
def create_request():
    idem_key()
    data = body()
    action = text_field(data, "action", lo=3, hi=24) or "grant"
    if action not in ("grant", "revoke", "handover", "owner_transfer", "suspend"):
        raise ApiError(422, "FIELD_INVALID", "action 不合法", field="action")
    subject_id = text_field(data, "subjectId", lo=1, hi=64) or g.member["id"]
    reason = text_field(data, "reason", lo=2, hi=300, required=True)
    pl = _payload_of(data) if action == "grant" else {"raw": data.get("payload") or {}}
    st = g.settings

    with g.db.write() as conn:
        subject = _member_or_404(conn, subject_id)
        if action == "grant":
            duty = pl["duty"]
            dept_id, project_id, milestone_id = _resolve_scope(conn, duty, pl["scopeId"])
            ends_at = pl["endsAt"]
            if duty == "finance" and not ends_at:
                raise ApiError(422, "FIELD_INVALID", "财务经办必须有期限", field="endsAt")
            if duty == "contributor" and not ends_at:
                raise ApiError(422, "FIELD_INVALID", "项目协作必须有期限", field="endsAt")
            # 普通成员不能给自己申请管理权；高权限必须走所有者审批
            direct = _may_issue(conn, subject, duty, dept_id, project_id, milestone_id, ends_at)
            if subject["id"] == g.member["id"] and duty in HIGH_DUTIES:
                direct = False
            if direct:
                gid = policy.issue(conn, st, member_id=subject_id, duty=duty, issued_by=g.member["id"],
                                   reason=reason, dept_id=dept_id, project_id=project_id,
                                   milestone_id=milestone_id, ends_at=ends_at)
                core.write_audit(conn, st, actor=g.member["id"], dept=dept_id or subject["dept_id"],
                                 action="grantDuty", object_id=gid, request_id=g.request_id, result="ok",
                                 delta_keys=["duty", "scope", "endsAt"])
                core.write_event(conn, st, dept=dept_id or subject["dept_id"], actor=g.member["id"],
                                 entity="member", entity_id=subject_id, kind="grant_issued", version=1,
                                 request_id=g.request_id, payload={"duty": duty, "grantId": gid})
                return jsonify({"grantId": gid, "status": "applied"}), 201
            rid = core.new_id("ar")
            exp = g.now + timedelta(hours=REQUEST_HOURS)
            conn.execute(
                "INSERT INTO access_request(id,action,requested_by,subject_id,payload,status,request_id,"
                "created_at,expires_at,version) VALUES (?,?,?,?,?,'pending',?,?,?,1)",
                (rid, action, g.member["id"], subject_id,
                 json.dumps({"duty": duty, "deptId": dept_id, "projectId": project_id,
                             "milestoneId": milestone_id, "endsAt": ends_at}, ensure_ascii=False),
                 g.request_id, core.utc(g.now), core.utc(exp)))
            core.write_audit(conn, st, actor=g.member["id"], dept=dept_id or subject["dept_id"],
                             action="requestGrant", object_id=rid, request_id=g.request_id, result="pending",
                             delta_keys=["duty", "scope"])
        else:
            rid = core.new_id("ar")
            exp = g.now + timedelta(hours=REQUEST_HOURS)
            conn.execute(
                "INSERT INTO access_request(id,action,requested_by,subject_id,payload,status,request_id,"
                "created_at,expires_at,version) VALUES (?,?,?,?,?,'pending',?,?,?,1)",
                (rid, action, g.member["id"], subject_id,
                 json.dumps(pl.get("raw") or {"reason": reason}, ensure_ascii=False),
                 g.request_id, core.utc(g.now), core.utc(exp)))
            core.write_audit(conn, st, actor=g.member["id"], dept=subject["dept_id"], action="request" + action,
                             object_id=rid, request_id=g.request_id, result="pending")
    return jsonify({"requestId": rid, "status": "pending", "expiresAt": core.utc(exp)}), 202


def _request_out(conn, row) -> dict:
    pl = core.load(row["payload"])
    return {
        "id": row["id"], "action": row["action"], "status": row["status"],
        "requestedBy": row["requested_by"], "subjectId": row["subject_id"],
        "duty": pl.get("duty"), "scopeId": pl.get("deptId") or pl.get("projectId") or pl.get("milestoneId"),
        "scopeName": _scope_name(conn, pl.get("duty") or "", pl.get("deptId"), pl.get("projectId"),
                                 pl.get("milestoneId")),
        "endsAt": pl.get("endsAt"), "createdAt": row["created_at"], "expiresAt": row["expires_at"],
        "version": row["version"], "decidedBy": row["decided_by"], "decisionNote": row["decision_note"],
    }


@bp.get("/access-requests")
@require_auth
def list_requests():
    limit, _c = page_params(50)
    status = request.args.get("status") or "pending"
    with g.db.read() as conn:
        cond, args = ["status=?"], [status]
        if not policy.is_owner() and not g.policy["can"]["adminAll"]:
            # 主管可看自己管理范围内成员的申请，其他人只看自己发起的
            managed = [d for d, ds in g.policy["depts"].items() if "manager" in ds]
            if managed:
                cond.append("(requested_by=? OR subject_id IN (SELECT id FROM member WHERE dept_id IN ("
                            + ",".join("?" * len(managed)) + ")))")
                args.extend([g.member["id"], *managed])
            else:
                cond.append("requested_by=?")
                args.append(g.member["id"])
        rows = conn.execute(
            f"SELECT * FROM access_request WHERE {' AND '.join(cond)} ORDER BY created_at DESC LIMIT ?",
            (*args, limit)).fetchall()
        items = [_request_out(conn, r) for r in rows]
    return jsonify({"items": items})


@bp.post("/access-requests/<rid>/decision")
@require_auth
def decide_request(rid: str):
    version = if_match()
    idem_key()
    data = body()
    decision = text_field(data, "decision", lo=7, hi=7, required=True)
    if decision not in ("approve", "reject"):
        raise ApiError(422, "FIELD_INVALID", "decision 只能是 approve 或 reject", field="decision")
    reason = text_field(data, "reason", lo=2, hi=300, required=True)
    st = g.settings
    with g.db.write() as conn:
        row = conn.execute("SELECT * FROM access_request WHERE id=?", (rid,)).fetchone()
        if row is None:
            raise core.not_found("申请")
        if row["version"] != version:
            raise core.conflict("VERSION_CONFLICT", "申请已被处理，请刷新", current_version=row["version"])
        if row["status"] != "pending":
            raise core.conflict("ALREADY_DECIDED", "该申请已办结，不重复授予")
        if core.parse_utc(row["expires_at"]) < g.now:
            conn.execute("UPDATE access_request SET status='expired', version=version+1 WHERE id=?", (rid,))
            raise ApiError(410, "EXPIRED", "申请已过期，请重新发起")
        subject = _member_or_404(conn, row["subject_id"])
        pl = core.load(row["payload"])
        if decision == "approve":
            duty = pl.get("duty")
            if row["action"] != "grant":
                raise ApiError(422, "FIELD_INVALID", "该类型申请需走对应流程完成", field="action")
            # 审批人必须本身有授予资格，且不能自批
            if subject["id"] == g.member["id"] and duty in HIGH_DUTIES:
                raise ApiError(403, "FORBIDDEN", "不能批准自己的管理权申请")
            if not _may_issue(conn, subject, duty, pl.get("deptId"), pl.get("projectId"),
                              pl.get("milestoneId"), pl.get("endsAt")):
                raise ApiError(403, "FORBIDDEN", "你没有批准该职责的权限")
            gid = policy.issue(conn, st, member_id=subject["id"], duty=duty, issued_by=g.member["id"],
                               reason=reason, dept_id=pl.get("deptId"), project_id=pl.get("projectId"),
                               milestone_id=pl.get("milestoneId"), ends_at=pl.get("endsAt"))
            conn.execute("UPDATE access_request SET status='applied', decided_by=?, decision_note=?,"
                         " decided_at=?, version=version+1 WHERE id=?",
                         (g.member["id"], reason, core.utc(g.now), rid))
            core.write_audit(conn, st, actor=g.member["id"], dept=pl.get("deptId") or subject["dept_id"],
                             action="approveGrant", object_id=gid, request_id=g.request_id, result="ok",
                             delta_keys=["duty", "requestId"])
            return jsonify({"status": "applied", "grantId": gid})
        conn.execute("UPDATE access_request SET status='rejected', decided_by=?, decision_note=?,"
                     " decided_at=?, version=version+1 WHERE id=?",
                     (g.member["id"], reason, core.utc(g.now), rid))
        core.write_audit(conn, st, actor=g.member["id"], dept=subject["dept_id"], action="rejectGrant",
                         object_id=rid, request_id=g.request_id, result="ok")
    return jsonify({"status": "rejected"})


@bp.post("/grants/<gid>/revoke")
@require_auth
def revoke_grant(gid: str):
    version = if_match()
    idem_key()
    data = body()
    reason = text_field(data, "reason", lo=2, hi=300, required=True)
    st = g.settings
    with g.db.write() as conn:
        row = conn.execute("SELECT * FROM role_grant WHERE id=?", (gid,)).fetchone()
        if row is None:
            raise core.not_found("授权")
        if row["version"] != version:
            raise core.conflict("VERSION_CONFLICT", "授权已变更，请刷新", current_version=row["version"])
        if not _can_revoke_row(conn, row):
            raise ApiError(403, "FORBIDDEN", "无权撤销该授权")
        out = policy.revoke(conn, st, gid, by=g.member["id"], reason=reason)
        core.write_audit(conn, st, actor=g.member["id"], dept=row["dept_id"] or g.member["deptId"],
                         action="revokeDuty", object_id=gid, request_id=g.request_id, result="ok",
                         delta_keys=["duty", "reason"])
        core.write_event(conn, st, dept=row["dept_id"] or g.member["deptId"], actor=g.member["id"],
                         entity="member", entity_id=row["member_id"], kind="grant_revoked", version=1,
                         request_id=g.request_id, payload={"duty": row["duty"], "grantId": gid})
    return jsonify(out)


# ---------------- 交接与紧急锁定 ----------------


def _preview_token(member_row, digest_src: str) -> str:
    raw = json.dumps({"m": member_row["id"], "v": member_row["version"], "h": digest_src,
                      "exp": int((g.now + timedelta(minutes=PREVIEW_MINUTES)).timestamp())},
                     sort_keys=True)
    sig = core.digest(raw, g.settings.secret)[:24]
    return f"{sig}.{raw}"


def _check_preview(token: str, member_row) -> dict:
    try:
        sig, raw = (token or "").split(".", 1)
        if core.digest(raw, g.settings.secret)[:24] != sig:
            raise ValueError
        data = json.loads(raw)
    except Exception:
        raise ApiError(422, "FIELD_INVALID", "预览凭据无效，请重新预览", field="previewToken")
    if data.get("exp", 0) < int(g.now.timestamp()):
        raise ApiError(410, "EXPIRED", "预览已过期（10 分钟），请重新预览")
    if data.get("m") != member_row["id"] or data.get("v") != member_row["version"]:
        raise core.conflict("VERSION_CONFLICT", "成员信息已变化，请重新预览", current_version=member_row["version"])
    return data


def _handover_scan(conn, mid: str) -> dict:
    by_dept: dict[str, dict] = {}

    def bucket(did: str) -> dict:
        if did not in by_dept:
            by_dept[did] = {"deptId": did, "deptName": _dept_name(conn, did), "projects": 0, "accounts": 0,
                            "plans": 0, "milestones": 0, "grants": 0, "outbox": 0}
        return by_dept[did]

    for r in conn.execute("SELECT id, dept_id FROM project WHERE owner_id=? AND archived_at IS NULL", (mid,)):
        bucket(r["dept_id"])["projects"] += 1
    for r in conn.execute("SELECT id, dept_id FROM account WHERE owner_id=? AND merged_into IS NULL"
                          " AND archived_at IS NULL", (mid,)):
        bucket(r["dept_id"])["accounts"] += 1
    for r in conn.execute(
            "SELECT f.id, a.dept_id FROM followup f JOIN account a ON a.id=f.account_id"
            " WHERE f.owner_id=? AND f.state='open'", (mid,)):
        bucket(r["dept_id"])["plans"] += 1
    for r in conn.execute(
            "SELECT g.id, m.project_id, p.dept_id FROM role_grant g LEFT JOIN milestone m ON m.id=g.milestone_id"
            " LEFT JOIN project p ON p.id=m.project_id"
            " WHERE g.member_id=? AND g.revoked_at IS NULL AND (g.duty='finance' OR g.duty='contributor')", (mid,)):
        bucket(r["dept_id"] or "")["grants"] += 1
    for r in conn.execute("SELECT count(*) c FROM outbox WHERE recipient=? AND state IN ('pending','leased')",
                          (mid,)):
        bucket("")["outbox"] += r["c"]
    return by_dept


def _replacement_ok(conn, dept_id: str, rid: str | None) -> bool:
    if not rid:
        return False
    row = conn.execute("SELECT * FROM member WHERE id=?", (rid,)).fetchone()
    if row is None or not row["active"] or row["dept_id"] != dept_id:
        return False
    return conn.execute("SELECT 1 FROM role_grant WHERE member_id=? AND duty IN ('manager','member')"
                        " AND dept_id=? AND revoked_at IS NULL", (rid, dept_id)).fetchone() is not None


@bp.get("/members/<mid>/handover-preview")
@require_auth
def handover_preview(mid: str):
    with g.db.read() as conn:
        subject = _member_or_404(conn, mid)
        if not (g.policy["can"]["manageMembers"] or policy.is_manager_of(subject["dept_id"])):
            raise ApiError(403, "FORBIDDEN", "只有主管或管理员可以发起交接")
        scan = _handover_scan(conn, mid)
        preview = []
        for did, row in scan.items():
            if not did:
                continue
            cands = conn.execute(
                "SELECT m.id, m.display FROM member m JOIN role_grant g ON g.member_id=m.id"
                " WHERE m.active=1 AND m.id<>? AND g.dept_id=? AND g.revoked_at IS NULL"
                " AND g.duty IN ('manager','member') ORDER BY m.display", (mid, did)).fetchall()
            row["candidates"] = [{"id": c["id"], "display": c["display"]} for c in cands]
            row["needReplacement"] = bool(row["projects"] or row["accounts"] or row["plans"])
            preview.append(row)
        token = _preview_token(subject, str(len(preview)))
    return jsonify({"memberId": mid, "version": subject["version"], "departments": preview,
                    "previewToken": token, "expiresInSeconds": PREVIEW_MINUTES * 60})


@bp.post("/members/<mid>/handover")
@require_auth
def handover(mid: str):
    version = if_match()
    idem_key()
    data = body()
    token = text_field(data, "previewToken", lo=8, hi=4096, required=True)
    reason = text_field(data, "reason", lo=2, hi=300, required=True)
    mode = text_field(data, "mode", lo=2, hi=8) or "disable"
    if mode not in ("disable", "move"):
        raise ApiError(422, "FIELD_INVALID", "mode 只能是 disable 或 move", field="mode")
    by_dept = data.get("byDept") or {}
    if not isinstance(by_dept, dict):
        raise ApiError(422, "FIELD_INVALID", "byDept 必须是部门到接手人的映射", field="byDept")
    st = g.settings
    counts = {"projects": 0, "accounts": 0, "plans": 0, "grants": 0, "outbox": 0}
    with g.db.write() as conn:
        subject = _member_or_404(conn, mid)
        if subject["version"] != version:
            raise core.conflict("VERSION_CONFLICT", "成员已被修改，请重新预览", current_version=subject["version"])
        if not (g.policy["can"]["manageMembers"] or policy.is_manager_of(subject["dept_id"])):
            raise ApiError(403, "FORBIDDEN", "只有主管或管理员可以发起交接")
        _check_preview(token, subject)
        scan = _handover_scan(conn, mid)
        target_dept = subject["dept_id"]
        if mode == "move":
            target_dept = text_field(data, "targetDeptId", lo=1, hi=64, required=True)
            if conn.execute("SELECT 1 FROM dept WHERE id=?", (target_dept,)).fetchone() is None:
                raise core.not_found("部门")
            if not (g.policy["can"]["manageMembers"] or policy.is_manager_of(target_dept)):
                raise ApiError(403, "FORBIDDEN", "无权把成员移入该部门")
        now = core.utc(g.now)
        for did, row in scan.items():
            if not did:
                continue
            repl = by_dept.get(did)
            if row["projects"] or row["accounts"] or row["plans"]:
                if not _replacement_ok(conn, did, repl):
                    raise ApiError(409, "NEED_REPLACEMENT",
                                   f"部门 {row['deptName']} 还有在办业务，必须指定该部门的有效接手人",
                                   current_version=subject["version"])
                counts["projects"] += conn.execute(
                    "UPDATE project SET owner_id=?, version=version+1, updated_at=? WHERE owner_id=?"
                    " AND dept_id=? AND archived_at IS NULL", (repl, now, mid, did)).rowcount
                counts["accounts"] += conn.execute(
                    "UPDATE account SET owner_id=?, version=version+1, updated_at=? WHERE owner_id=?"
                    " AND dept_id=? AND merged_into IS NULL AND archived_at IS NULL",
                    (repl, now, mid, did)).rowcount
                counts["plans"] += conn.execute(
                    "UPDATE followup SET owner_id=?, version=version+1 WHERE owner_id=? AND state='open'"
                    " AND account_id IN (SELECT id FROM account WHERE dept_id=?)", (repl, mid, did)).rowcount
                core.enqueue(conn, st, dept=did, recipient=repl, kind="handover", ref_id=mid,
                             ref_version=subject["version"], slot=f"handover-{did}", due_at=now,
                             payload={"from": subject["display"], "dept": did})
        # 部门职责随人走：disable 撤掉部门职责，move 时改到新部门（撤销后重发）
        for g_row in policy.grants(conn, mid):
            if g_row["duty"] in policy.DUTY_DEPT:
                policy.revoke(conn, st, g_row["id"], by=g.member["id"], reason="交接撤销部门职责")
                counts["grants"] += 1
        if mode == "move":
            policy.issue(conn, st, member_id=mid, duty="member", dept_id=target_dept, issued_by=g.member["id"],
                         reason=f"调岗：{reason}")
        conn.execute("UPDATE member SET dept_id=?, active=?, auth_epoch=auth_epoch+1, version=version+1"
                     ", policy_version=policy_version+1 WHERE id=?",
                     (target_dept, 0 if mode == "disable" else 1, mid))
        conn.execute("UPDATE session_token SET revoked_at=? WHERE member_id=? AND revoked_at IS NULL",
                     (now, mid))
        counts["outbox"] += conn.execute(
            "UPDATE outbox SET state='cancelled' WHERE recipient=? AND state IN ('pending','leased')",
            (mid,)).rowcount
        audit_id = core.new_id("au")
        core.write_audit(conn, st, actor=g.member["id"], dept=subject["dept_id"], action="handover",
                         object_id=mid, request_id=g.request_id, result="ok",
                         delta_keys=["projects", "accounts", "plans", "grants", "mode"])
        cur = conn.execute("SELECT * FROM member WHERE id=?", (mid,)).fetchone()
    return jsonify({"memberId": mid, "version": cur["version"], "active": bool(cur["active"]),
                    "deptId": cur["dept_id"], "mode": mode, "counts": counts, "auditId": audit_id})


@bp.post("/members/<mid>/lock")
@require_auth
def lock_member(mid: str):
    version = if_match()
    idem_key()
    data = body()
    reason = text_field(data, "reason", lo=2, hi=300, required=True)
    st = g.settings
    with g.db.write() as conn:
        subject = _member_or_404(conn, mid)
        if subject["version"] != version:
            raise core.conflict("VERSION_CONFLICT", "成员已被修改，请刷新", current_version=subject["version"])
        if subject["id"] == g.member["id"]:
            raise ApiError(403, "FORBIDDEN", "不能锁定自己")
        grants = policy.grants(conn, mid)
        protected = {r["duty"] for r in grants} & {"owner", "admin", "executive"}
        if protected and not policy.is_owner():
            raise ApiError(403, "FORBIDDEN", "该账号属受保护身份，只能由企业所有者处理")
        if not protected:
            if not (g.policy["can"]["adminAll"] or policy.is_manager_of(subject["dept_id"])):
                raise ApiError(403, "FORBIDDEN", "只能锁定自己管理范围内的成员")
        now = core.utc(g.now)
        conn.execute("UPDATE member SET active=0, auth_epoch=auth_epoch+1, version=version+1,"
                     " policy_version=policy_version+1 WHERE id=?", (mid,))
        conn.execute("UPDATE session_token SET revoked_at=? WHERE member_id=? AND revoked_at IS NULL", (now, mid))
        conn.execute("UPDATE outbox SET state='cancelled' WHERE recipient=? AND state IN ('pending','leased')",
                     (mid,))
        managers = [r["member_id"] for r in conn.execute(
            "SELECT member_id FROM role_grant WHERE duty='manager' AND dept_id=? AND revoked_at IS NULL"
            " AND member_id<>?", (subject["dept_id"], mid))]
        for m in managers:
            core.enqueue(conn, st, dept=subject["dept_id"], recipient=m, kind="handover", ref_id=mid,
                         ref_version=subject["version"] + 1, slot="lock", due_at=now,
                         payload={"locked": subject["display"], "reason": reason})
        core.write_audit(conn, st, actor=g.member["id"], dept=subject["dept_id"], action="lockMember",
                         object_id=mid, request_id=g.request_id, result="ok", delta_keys=["active"])
        cur = conn.execute("SELECT * FROM member WHERE id=?", (mid,)).fetchone()
    return jsonify({"memberId": mid, "version": cur["version"], "active": False,
                    "pendingHandover": True})


# ---------------- 我的任务 / 经营汇总 ----------------


@bp.get("/my-tasks")
@require_auth
def my_tasks():
    limit, _c = page_params(50)
    me = g.member["id"]
    items: dict[tuple, dict] = {}
    with g.db.read() as conn:
        for r in conn.execute(
                "SELECT p.id, p.title, p.state, p.dept_id, p.owner_id FROM project p"
                " WHERE p.owner_id=? AND p.archived_at IS NULL ORDER BY p.updated_at DESC LIMIT ?", (me, limit)):
            items[("project", r["id"])] = {"type": "project", "id": r["id"], "title": r["title"],
                                           "state": r["state"], "deptId": r["dept_id"], "source": "owner"}
        for r in conn.execute(
                "SELECT p.id, p.title, p.state, p.dept_id FROM project p JOIN role_grant g"
                " ON g.project_id=p.id WHERE g.member_id=? AND g.duty='contributor' AND g.revoked_at IS NULL"
                " AND (g.ends_at IS NULL OR g.ends_at>?) AND p.archived_at IS NULL LIMIT ?",
                (me, core.utc(g.now), limit)):
            items.setdefault(("project", r["id"]), {"type": "project", "id": r["id"], "title": r["title"],
                                                    "state": r["state"], "deptId": r["dept_id"],
                                                    "source": "contributor"})
        for r in conn.execute(
                "SELECT m.id, m.raw_phrase AS title, m.state, p.id AS pid, p.title AS ptitle, p.dept_id"
                " FROM milestone m JOIN project p ON p.id=m.project_id JOIN role_grant g ON g.milestone_id=m.id"
                " WHERE g.member_id=? AND g.duty='finance' AND g.revoked_at IS NULL"
                " AND (g.ends_at IS NULL OR g.ends_at>?) AND p.archived_at IS NULL LIMIT ?",
                (me, core.utc(g.now), limit)):
            items[("milestone", r["id"])] = {"type": "milestone", "id": r["id"], "title": r["title"],
                                             "state": r["state"], "deptId": r["dept_id"],
                                             "project": {"id": r["pid"], "title": r["ptitle"]},
                                             "source": "finance"}
        for r in conn.execute(
                "SELECT f.id, f.summary, f.due_at, f.state, a.dept_id FROM followup f JOIN account a"
                " ON a.id=f.account_id WHERE f.owner_id=? AND f.state='open' ORDER BY f.local_day LIMIT ?",
                (me, limit)):
            items[("followup", r["id"])] = {"type": "followup", "id": r["id"], "title": r["summary"],
                                            "state": r["state"], "dueAt": r["due_at"],
                                            "deptId": r["dept_id"], "source": "owner"}
    return jsonify({"items": list(items.values())[:limit]})


@bp.get("/business-summary")
@require_auth
def business_summary():
    if not g.policy["can"]["viewBusiness"]:
        raise ApiError(403, "FORBIDDEN", "只有经营查看职责可以看汇总")
    with g.db.read() as conn:
        rows = conn.execute("SELECT id, name FROM dept ORDER BY name").fetchall()
        out = []
        for d in rows:
            proj = conn.execute(
                "SELECT count(*) c, coalesce(sum(amount_fen),0) s FROM project WHERE dept_id=?"
                " AND archived_at IS NULL", (d["id"],)).fetchone()
            acc = conn.execute("SELECT count(*) c FROM account WHERE dept_id=? AND merged_into IS NULL"
                               " AND archived_at IS NULL", (d["id"],)).fetchone()["c"]
            mem = conn.execute("SELECT count(*) c FROM member WHERE dept_id=? AND active=1",
                               (d["id"],)).fetchone()["c"]
            open_plan = conn.execute(
                "SELECT count(*) c FROM followup f JOIN account a ON a.id=f.account_id"
                " WHERE a.dept_id=? AND f.state='open'", (d["id"],)).fetchone()["c"]
            # 经营查看只有脱敏汇总：不给电话、联系人、原文
            out.append({"deptId": d["id"], "deptName": d["name"], "projects": proj["c"],
                        "amountFen": proj["s"], "accounts": acc, "members": mem, "openPlans": open_plan})
        totals = {"projects": sum(r["projects"] for r in out), "amountFen": sum(r["amountFen"] for r in out),
                  "accounts": sum(r["accounts"] for r in out), "members": sum(r["members"] for r in out),
                  "openPlans": sum(r["openPlans"] for r in out)}
    return jsonify({"departments": out, "totals": totals, "masked": True, "readOnly": True})
