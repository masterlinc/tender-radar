"""F01 身份、部门、角色与套餐。"""
from __future__ import annotations

import secrets
from datetime import timedelta

from flask import Blueprint, g, jsonify, make_response, request

from . import core, policy, ratelimit
from .app import (body, dept_of, idem_key, if_match, page_params, require_auth, require_role,
                  text_field, visible_depts)
from .core import ApiError

bp = Blueprint("auth_v1", __name__)

SESSION_HOURS = 12
TOKEN_HOURS = 24


def _member_dict(member_row) -> dict:
    return {"id": member_row["id"], "login": member_row["login"], "display": member_row["display"],
            "role": member_row["role"], "deptId": member_row["dept_id"],
            "policyVersion": member_row["policy_version"] if "policy_version" in member_row.keys() else 1}


def _scopes(conn, member: dict) -> list[dict]:
    """把有效授权整理成前端能直接渲染的范围描述（对象名称由服务端补全）。"""
    from . import policy

    out = []
    for raw in policy.snapshot(conn, member)["grants"]:
        r = dict(raw)  # 兼容迁移期按旧角色推导、没有 id/ends_at 的行
        duty = r.get("duty")
        dept_id, project_id, milestone_id = r.get("dept_id"), r.get("project_id"), r.get("milestone_id")
        item = {"id": r.get("id"), "duty": duty, "endsAt": r.get("ends_at")}
        if dept_id:
            row = conn.execute("SELECT name FROM dept WHERE id=?", (dept_id,)).fetchone()
            item.update(scope="dept", scopeId=dept_id, scopeName=row["name"] if row else dept_id)
        elif project_id:
            row = conn.execute("SELECT title FROM project WHERE id=?", (project_id,)).fetchone()
            item.update(scope="project", scopeId=project_id, scopeName=row["title"] if row else project_id)
        elif milestone_id:
            row = conn.execute("SELECT raw_phrase FROM milestone WHERE id=?", (milestone_id,)).fetchone()
            item.update(scope="milestone", scopeId=milestone_id,
                        scopeName=row["raw_phrase"] if row else milestone_id)
        else:
            item.update(scope="company", scopeId=None, scopeName="全公司")
        out.append(item)
    return out


def _session_payload(conn, member_row) -> dict:
    from . import policy

    st = g.settings
    ws = conn.execute("SELECT * FROM workspace").fetchone()
    csrf = g.get("csrf_plain") or ""
    if not csrf and g.get("session"):
        # 刷新页面后前端要靠这里的 csrf 继续写；由会话令牌重算，和登录时下发的一致
        csrf = _csrf_for(st, g.session.get("raw") or "")
    member = _member_dict(member_row)
    snap = policy.snapshot(conn, member)
    g.policy = snap
    return {
        "user": {
            "id": member_row["id"],
            "version": member_row["version"],
            "display": member_row["display"],
            "role": member_row["role"],
            "deptId": member_row["dept_id"],
            "active": bool(member_row["active"]),
        },
        "csrf": csrf,
        "team": ws["name"],
        "plan": ws["plan"],
        "seats": ws["seats"],
        "expiresAt": ws["expires_at"],
        # R1.1：页面用 capabilities 控制入口，不再各页自己按 role 猜
        "policyVersion": snap["policyVersion"],
        "defaultDeptId": member_row["dept_id"],
        "scopes": _scopes(conn, member),
        "capabilities": {
            **snap["can"],
            "writeDepts": snap["writableDepts"],
            "depts": {d: sorted(ds) for d, ds in snap["depts"].items()},
            "projects": sorted(snap["projects"]),
            "milestones": sorted(snap["milestones"]),
            "legacy": snap["legacy"],
        },
        "departments": visible_depts(conn, member),
    }


def _csrf_for(st, raw: str) -> str:
    """由会话令牌派生 CSRF 明文：刷新页面后能重算，明文不必落库。"""
    return core.digest(raw + "|csrf", st.secret)[:32]


def _issue_session(conn, member_row) -> tuple[str, str]:
    """新建会话：返回 (raw_token, csrf_plain)。旧会话不删，靠 auth_epoch 与过期失效。"""
    st = g.settings
    raw = secrets.token_urlsafe(32)
    csrf = _csrf_for(st, raw)
    now = st.now()
    conn.execute(
        "INSERT INTO session_token(digest,member_id,purpose,auth_epoch,csrf_digest,last_at,expires_at)"
        " VALUES (?,?,'session',?,?,?,?)",
        (core.digest(raw, st.secret), member_row["id"], member_row["auth_epoch"],
         core.digest(csrf, st.secret), core.utc(now), core.utc(now + timedelta(hours=SESSION_HOURS))),
    )
    return raw, csrf


def _set_cookie(resp, raw: str) -> None:
    st = g.settings
    resp.set_cookie(st.cookie_name, raw, httponly=True, samesite="Lax",
                    secure=not st.dev, path="/", max_age=SESSION_HOURS * 3600)


@bp.post("/session")
def login():
    st = g.settings
    data = body()
    login = text_field(data, "login", lo=1, hi=64, required=True)
    password = text_field(data, "password", lo=1, hi=256, required=True)
    ip = request.remote_addr or "-"
    bucket = f"{login.lower()}|{ip}"
    if ratelimit.blocked(bucket):
        raise ApiError(429, "RATE_LIMITED", "登录尝试过多，请稍后再试", headers={"Retry-After": "900"})
    with g.db.read() as conn:
        row = conn.execute("SELECT * FROM member WHERE login=?", (login,)).fetchone()
    if row is None or not core.verify_password(password, row["pass_hash"]) or not row["active"]:
        ratelimit.fail(bucket)
        raise ApiError(401, "FORBIDDEN", "账号或密码不正确")
    ratelimit.clear(bucket)
    with g.db.write() as conn:
        ws = conn.execute("SELECT * FROM workspace").fetchone()
        if ws["plan"] in ("closed", "readonly"):
            raise ApiError(403, "FORBIDDEN", "实例已停用或只读，请联系运营")
        if core.parse_utc(ws["expires_at"]) < st.now():
            raise ApiError(403, "FORBIDDEN", "服务已到期，请联系运营续期")
        raw, csrf = _issue_session(conn, row)
    g.csrf_plain = csrf
    with g.db.read() as conn:
        payload = _session_payload(conn, row)
    resp = make_response(jsonify(payload))
    _set_cookie(resp, raw)
    return resp


@bp.get("/session")
@require_auth
def me():
    with g.db.read() as conn:
        row = conn.execute("SELECT * FROM member WHERE id=?", (g.member["id"],)).fetchone()
        payload = _session_payload(conn, row)
    # 刷新后的会话也能拿到同一个 csrf（由会话令牌重算），否则页面一刷新就写不了
    st = g.settings
    csrf = _csrf_for(st, g.session.get("raw") or "")
    if core.digest(csrf, st.secret) != (g.session or {}).get("csrf"):
        # 旧版本签发、规则已变的会话：直接作废，让前端重新登录，避免"看着登录了却写不了"
        with g.db.write() as conn:
            conn.execute("UPDATE session_token SET revoked_at=? WHERE digest=?",
                         (core.utc(st.now()), g.session["digest"]))
        raise ApiError(401, "LOGIN_REQUIRED", "会话已失效，请重新登录")
    payload["csrf"] = csrf
    resp = make_response(jsonify(payload))
    resp.headers["Cache-Control"] = "no-store"
    return resp


@bp.post("/session/end")
@require_auth
def logout():
    idem_key()
    with g.db.write() as conn:
        conn.execute("UPDATE session_token SET revoked_at=? WHERE digest=?",
                     (core.utc(g.now), g.session["digest"]))
        core.write_audit(conn, g.settings, actor=g.member["id"], dept=g.member["deptId"],
                         action="logout", object_id=g.member["id"], request_id=g.request_id,
                         result="ok")
    resp = make_response(jsonify({"ok": True}))
    resp.delete_cookie(g.settings.cookie_name, path="/")
    return resp


@bp.post("/activate")
def activate():
    """接受邀请或使用重置口令设置新凭据；同一口令只能用一次。"""
    data = body()
    token = text_field(data, "token", lo=8, hi=256, required=True)
    password = text_field(data, "password", lo=8, hi=128, required=True)
    display = text_field(data, "display", lo=1, hi=64)
    st = g.settings
    with g.db.write() as conn:
        row = conn.execute(
            "SELECT * FROM session_token WHERE digest=? AND purpose IN ('invite','reset')",
            (core.digest(token, st.secret),),
        ).fetchone()
        if row is None:
            raise ApiError(410, "EXPIRED", "口令无效或已使用，请联系管理员重发")
        if row["revoked_at"]:
            raise ApiError(410, "EXPIRED", "口令已使用或已作废")
        if core.parse_utc(row["expires_at"]) < g.now:
            conn.execute("UPDATE session_token SET revoked_at=? WHERE digest=?", (core.utc(g.now), row["digest"]))
            raise ApiError(410, "EXPIRED", "口令已过期，请联系管理员重发")
        member = conn.execute("SELECT * FROM member WHERE id=?", (row["member_id"],)).fetchone()
        if member is None:
            raise ApiError(410, "EXPIRED", "账号不存在")
        conn.execute("UPDATE member SET pass_hash=?, display=COALESCE(?,display), auth_epoch=auth_epoch+1,"
                     " version=version+1 WHERE id=?",
                     (core.hash_password(password), display, member["id"]))
        conn.execute("UPDATE session_token SET revoked_at=? WHERE digest=?", (core.utc(g.now), row["digest"]))
        conn.execute("UPDATE session_token SET revoked_at=? WHERE member_id=? AND purpose='session'"
                     " AND revoked_at IS NULL", (core.utc(g.now), member["id"]))
        core.write_audit(conn, st, actor=member["id"], dept=member["dept_id"], action="activate",
                         object_id=member["id"], request_id=g.request_id, result="ok")
    return jsonify({"ok": True, "id": member["id"], "version": member["version"] + 1})


@bp.post("/departments")
@require_role("admin")
def add_department():
    idem_key()
    data = body()
    name = text_field(data, "name", lo=2, hi=160, required=True)
    with g.db.write() as conn:
        if conn.execute("SELECT 1 FROM dept WHERE name=?", (name,)).fetchone():
            raise ApiError(409, "DUPLICATE", "部门名称已存在", field="name")
        did = core.new_id("dp")
        conn.execute("INSERT INTO dept(id,name) VALUES (?,?)", (did, name))
        core.write_audit(conn, g.settings, actor=g.member["id"], dept=did, action="addDept",
                         object_id=did, request_id=g.request_id, result="ok", delta_keys=["name"])
    return jsonify({"ok": True, "id": did}), 201


@bp.get("/members")
@require_auth
def members():
    limit, cursor = page_params()
    cond, args = ["m.active IS NOT NULL"], []
    if policy.is_plain_member():
        # 普通成员只看自己（设计：不能靠列表拼出别人的职责）
        cond.append("m.id=?")
        args.append(g.member["id"])
    elif not g.policy["can"]["manageMembers"]:
        # 部门主管只看自己可管理的部门
        depts = policy.readable_depts(g.db.connect())
        if not depts:
            raise ApiError(403, "FORBIDDEN", "没有可查看的成员范围")
        cond.append("m.dept_id IN (" + ",".join("?" * len(depts)) + ")")
        args.extend(depts)
    with g.db.read() as conn:
        rows = conn.execute(
            f"SELECT * FROM member m WHERE {' AND '.join(cond)} ORDER BY m.created_at, m.id LIMIT ?",
            (*args, limit),
        ).fetchall()
        items = []
        for r in rows:
            md = {"id": r["id"], "role": r["role"], "deptId": r["dept_id"]}
            snap = policy.snapshot(conn, md)
            duties = [{"duty": g_row["duty"],
                       "scopeId": g_row["dept_id"] or g_row["project_id"] or g_row["milestone_id"],
                       "endsAt": g_row["ends_at"]} for g_row in snap["grants"]]
            items.append({"id": r["id"], "version": r["version"], "display": r["display"],
                          "role": r["role"], "deptId": r["dept_id"], "defaultDeptId": r["dept_id"],
                          "active": bool(r["active"]), "policyVersion": snap["policyVersion"],
                          "duties": duties, "legacy": snap["legacy"]})
    return jsonify({"items": items})


def _outstanding(conn, member_id: str) -> dict:
    projects = conn.execute("SELECT count(*) c FROM project WHERE owner_id=? AND archived_at IS NULL", (member_id,)).fetchone()["c"]
    plans = conn.execute("SELECT count(*) c FROM followup WHERE owner_id=? AND state='open'", (member_id,)).fetchone()["c"]
    return {"projects": projects, "plans": plans}


@bp.post("/members")
@require_role("admin")
def invite():
    idem_key()
    data = body()
    login = text_field(data, "login", lo=2, hi=64, required=True)
    display = text_field(data, "display", lo=1, hi=64, required=True)
    preset = text_field(data, "preset", lo=2, hi=16) or text_field(data, "role", lo=1, hi=16) or "member"
    dept_id = text_field(data, "defaultDeptId", lo=1, hi=64) or text_field(data, "deptId", lo=1, hi=64)
    reason = text_field(data, "reason", lo=2, hi=300) or "邀请开通"
    if preset not in policy.PRESETS:
        raise ApiError(422, "FIELD_INVALID", "preset 只能是 member / manager / executive / admin", field="preset")
    if preset in ("executive", "admin") and not policy.is_owner():
        raise ApiError(403, "FORBIDDEN", "经营查看与账号管理员只能由企业所有者邀请")
    st = g.settings
    with g.db.write() as conn:
        if dept_id:
            if conn.execute("SELECT 1 FROM dept WHERE id=?", (dept_id,)).fetchone() is None:
                raise core.not_found("部门")
            if not policy.sees_dept(dept_id):
                raise core.not_found("部门")
        elif preset in ("executive", "admin"):
            # 公司级账号也要有默认归属部门（不是权限），取第一个部门或调用者的可写部门
            row = conn.execute("SELECT id FROM dept ORDER BY id LIMIT 1").fetchone()
            dept_id = row["id"]
        else:
            dept_id = dept_of(conn, None)
        if conn.execute("SELECT 1 FROM member WHERE login=?", (login,)).fetchone():
            raise ApiError(409, "DUPLICATE", "登录名已被使用", field="login")
        ws = conn.execute("SELECT * FROM workspace").fetchone()
        active = conn.execute("SELECT count(*) c FROM member WHERE active=1").fetchone()["c"]
        pending = conn.execute("SELECT count(*) c FROM session_token WHERE purpose='invite' AND revoked_at IS NULL"
                               " AND expires_at>?", (core.utc(g.now),)).fetchone()["c"]
        if active + pending >= ws["seats"]:
            raise ApiError(409, "SEATS_EXCEEDED", "在用席位与未激活邀请已达上限")
        mid = core.new_id("mb")
        legacy_role = {"member": "member", "manager": "manager", "admin": "admin"}.get(preset, "member")
        if preset == "executive":
            legacy_role = "admin"
        conn.execute("INSERT INTO member(id,login,display,dept_id,role,active,pass_hash,auth_epoch,version,created_at)"
                     " VALUES (?,?,?,?,?,1,NULL,1,1,?)",
                     (mid, login, display, dept_id, legacy_role, core.utc(g.now)))
        # 初始授权：开着就生效，不做“无职责的账号”
        if preset in policy.DUTY_DEPT:
            policy.issue(conn, st, member_id=mid, duty=preset, dept_id=dept_id, issued_by=g.member["id"],
                         reason=reason)
        else:
            policy.issue(conn, st, member_id=mid, duty=preset, issued_by=g.member["id"], reason=reason)
        raw = secrets.token_urlsafe(24)
        expires = g.now + timedelta(hours=TOKEN_HOURS)
        conn.execute("INSERT INTO session_token(digest,member_id,purpose,auth_epoch,last_at,expires_at)"
                     " VALUES (?,?,'invite',1,?,?)",
                     (core.digest(raw, st.secret), mid, core.utc(g.now), core.utc(expires)))
        core.write_audit(conn, st, actor=g.member["id"], dept=dept_id, action="invite", object_id=mid,
                         request_id=g.request_id, result="ok", delta_keys=["login", "preset", "deptId"])
    return jsonify({"id": mid, "token": raw, "expiresAt": core.utc(expires),
                    "preset": preset, "deptId": dept_id}), 201


@bp.patch("/members/<mid>")
@require_role("admin")
def update_member(mid: str):
    version = if_match()
    idem_key()
    data = body()
    st = g.settings
    delta = []
    with g.db.write() as conn:
        row = conn.execute("SELECT * FROM member WHERE id=?", (mid,)).fetchone()
        if row is None:
            raise ApiError(404, "NOT_FOUND", "成员不存在")
        if row["version"] != version:
            raise ApiError(409, "VERSION_CONFLICT", "成员已被修改，请刷新后重试",
                           current_version=row["version"])
        new_dept = data.get("deptId", row["dept_id"])
        new_role = data.get("role", row["role"])
        new_active = data.get("active", bool(row["active"]))
        replacement = data.get("successorId") or data.get("replacementId")
        if new_role not in ("admin", "manager", "member"):
            raise ApiError(422, "FIELD_INVALID", "角色不合法", field="role")
        admins = conn.execute("SELECT count(*) c FROM member WHERE role='admin' AND active=1").fetchone()["c"]
        if row["role"] == "admin" and row["active"] and (not new_active or new_role != "admin") and admins <= 1:
            raise ApiError(422, "LAST_ADMIN", "不能停用或降级最后一位有效管理员")
        if new_dept != row["dept_id"]:
            if not new_active:
                raise ApiError(422, "FIELD_INVALID", "停用成员不能同时切换部门", field="deptId")
            repl = conn.execute("SELECT * FROM member WHERE id=?", (replacement or "",)).fetchone()
            if repl is None or repl["dept_id"] != new_dept or not repl["active"]:
                raise ApiError(422, "FIELD_INVALID", "切换部门必须指定目标部门的有效接手人",
                               field="replacementId")
        if not new_active:
            work = _outstanding(conn, mid)
            if (work["projects"] or work["plans"]) and not replacement:
                raise ApiError(409, "NEED_REPLACEMENT", "该成员还有在办项目或未结回访，请指定同部门接手人")
            if replacement:
                repl = conn.execute("SELECT * FROM member WHERE id=?", (replacement,)).fetchone()
                if repl is None or not repl["active"] or repl["dept_id"] != row["dept_id"]:
                    raise ApiError(422, "FIELD_INVALID", "接手人必须是同部门活动成员", field="replacementId")
                conn.execute("UPDATE project SET owner_id=?, version=version+1, updated_at=? WHERE owner_id=?"
                             " AND archived_at IS NULL", (replacement, core.utc(g.now), mid))
                conn.execute("UPDATE followup SET owner_id=?, version=version+1 WHERE owner_id=? AND state='open'",
                             (replacement, mid))
                delta += ["ownerId", "followupOwnerId"]
                core.enqueue(conn, st, dept=row["dept_id"], recipient=replacement, kind="handover",
                             ref_id=mid, ref_version=row["version"], slot="handover",
                             due_at=core.utc(g.now), payload={"from": row["display"]})
        sets, args = [], []
        for key, val, name in (("active", 1 if new_active else 0, "active"), ("role", new_role, "role"),
                               ("dept_id", new_dept, "deptId")):
            if (key == "active" and bool(row["active"]) == new_active) or row[key] == val:
                continue
            sets.append(f"{key}=?")
            args.append(val)
            delta.append(name)
        if sets:
            conn.execute(f"UPDATE member SET {', '.join(sets)}, version=version+1, auth_epoch=auth_epoch+1"
                         f" WHERE id=?", (*args, mid))
        if not new_active or new_role != row["role"]:
            conn.execute("UPDATE session_token SET revoked_at=? WHERE member_id=? AND revoked_at IS NULL",
                         (core.utc(g.now), mid))
        cur = conn.execute("SELECT * FROM member WHERE id=?", (mid,)).fetchone()
        core.write_audit(conn, st, actor=g.member["id"], dept=row["dept_id"], action="updateMember",
                         object_id=mid, request_id=g.request_id, result="ok", delta_keys=delta)
        core.write_event(conn, st, dept=row["dept_id"], actor=g.member["id"], entity="member",
                         entity_id=mid, kind="member_updated", version=cur["version"],
                         request_id=g.request_id, payload={"keys": delta})
    return jsonify({"id": cur["id"], "version": cur["version"], "display": cur["display"],
                    "role": cur["role"], "deptId": cur["dept_id"], "active": bool(cur["active"])})


@bp.post("/members/<mid>/reset")
@require_role("admin")
def reset_member(mid: str):
    version = if_match()
    idem_key()
    st = g.settings
    with g.db.write() as conn:
        row = conn.execute("SELECT * FROM member WHERE id=?", (mid,)).fetchone()
        if row is None:
            raise ApiError(404, "NOT_FOUND", "成员不存在")
        if row["version"] != version:
            raise ApiError(409, "VERSION_CONFLICT", "成员已被修改，请刷新后重试",
                           current_version=row["version"])
        conn.execute("UPDATE member SET auth_epoch=auth_epoch+1, version=version+1, pass_hash=NULL WHERE id=?",
                     (mid,))
        conn.execute("UPDATE session_token SET revoked_at=? WHERE member_id=? AND revoked_at IS NULL",
                     (core.utc(g.now), mid))
        raw = secrets.token_urlsafe(24)
        expires = g.now + timedelta(hours=TOKEN_HOURS)
        conn.execute("INSERT INTO session_token(digest,member_id,purpose,auth_epoch,last_at,expires_at)"
                     " VALUES (?,?,'reset',?,?,?)",
                     (core.digest(raw, st.secret), mid, row["auth_epoch"] + 1, core.utc(g.now),
                      core.utc(expires)))
        core.write_audit(conn, st, actor=g.member["id"], dept=row["dept_id"], action="resetMember",
                         object_id=mid, request_id=g.request_id, result="ok")
    return jsonify({"token": raw, "expiresAt": core.utc(expires)})
