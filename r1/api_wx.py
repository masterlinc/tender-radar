"""微信小程序接入层（M1）。

设计口径（与 Web 端严格区分）：
- 小程序是原生客户端，用 Bearer 令牌（不落 Cookie），因此不参与 CSRF 校验；
- 令牌沿用 session_token 表与 auth_epoch 失效规则，只是有效期放宽到 30 天、闲置 7 天失效；
- 业务能力不另开一套：录入仍走 /captures，线索仍走 /projects，权限仍由 policy 快照决定。
- /wx/home 只做「弱网首屏聚合」，不引入新的业务语义。
"""
from __future__ import annotations

import secrets
from datetime import timedelta

from flask import Blueprint, g, jsonify, request

from . import core, ratelimit
from .app import body, require_auth, text_field
from .core import ApiError

bp = Blueprint("wx_v1", __name__)

WX_DAYS = 30  # 令牌绝对有效期


def _ip() -> str:
    return (request.headers.get("X-Forwarded-For") or request.remote_addr or "-").split(",")[0].strip()


def _payload(conn, member_row) -> dict:
    """复用 Web 端的会话载荷，去掉只对浏览器有意义的 csrf。"""
    from .api_auth import _session_payload

    data = _session_payload(conn, member_row)
    data.pop("csrf", None)
    return data


@bp.post("/wx/session")
def wx_login():
    """账号口令换长期令牌。刻意不做 wx.login：先让销售用现有账号跑起来，不依赖 AppSecret。"""
    st = g.settings
    data = body()
    login = text_field(data, "login", lo=1, hi=64, required=True)
    password = text_field(data, "password", lo=1, hi=256, required=True)
    bucket = f"{login.lower()}|{_ip()}"
    if ratelimit.blocked(bucket):
        raise ApiError(429, "RATE_LIMITED", "登录尝试过多，请稍后再试", headers={"Retry-After": "900"})
    with g.db.read() as conn:
        row = conn.execute("SELECT * FROM member WHERE login=?", (login,)).fetchone()
    if row is None or not core.verify_password(password, row["pass_hash"]) or not row["active"]:
        ratelimit.fail(bucket)
        raise ApiError(401, "FORBIDDEN", "账号或密码不正确")
    ratelimit.clear(bucket)

    raw = secrets.token_urlsafe(32)
    now = st.now()
    with g.db.write() as conn:
        ws = conn.execute("SELECT * FROM workspace").fetchone()
        if ws["plan"] in ("closed", "readonly"):
            raise ApiError(403, "FORBIDDEN", "实例已停用或只读，请联系运营")
        if core.parse_utc(ws["expires_at"]) < now:
            raise ApiError(403, "FORBIDDEN", "服务已到期，请联系运营续期")
        conn.execute(
            "INSERT INTO session_token(digest,member_id,purpose,auth_epoch,csrf_digest,last_at,expires_at)"
            " VALUES (?,?,'session',?,?,?,?)",
            (core.digest(raw, st.secret), row["id"], row["auth_epoch"], None,
             core.utc(now), core.utc(now + timedelta(days=WX_DAYS))),
        )
        core.write_audit(conn, st, actor=row["id"], dept=row["dept_id"], action="wxLogin",
                         object_id=row["id"], request_id=g.request_id, result="ok")
    with g.db.read() as conn:
        data = _payload(conn, row)
    data["token"] = raw
    data["tokenExpiresAt"] = core.utc(now + timedelta(days=WX_DAYS))
    resp = jsonify(data)
    resp.headers["Cache-Control"] = "no-store"
    return resp


@bp.get("/wx/session")
@require_auth
def wx_me():
    with g.db.read() as conn:
        row = conn.execute("SELECT * FROM member WHERE id=?", (g.member["id"],)).fetchone()
        data = _payload(conn, row)
    resp = jsonify(data)
    resp.headers["Cache-Control"] = "no-store"
    return resp


@bp.post("/wx/session/end")
@require_auth
def wx_logout():
    st = g.settings
    with g.db.write() as conn:
        conn.execute("UPDATE session_token SET revoked_at=? WHERE digest=?",
                     (core.utc(g.now), g.session["digest"]))
        core.write_audit(conn, st, actor=g.member["id"], dept=g.member["deptId"], action="wxLogout",
                         object_id=g.member["id"], request_id=g.request_id, result="ok")
    return jsonify({"ok": True})


# ---------------- 弱网首屏聚合 ----------------


def _dept(ctx_conn) -> str | None:
    """小程序的作用部门：显式参数 > 唯一可写部门 > 可见的第一个部门（只读场景）。"""
    wanted = request.args.get("deptId")
    writable = g.policy["writableDepts"]
    if wanted:
        if ctx_conn.execute("SELECT 1 FROM dept WHERE id=?", (wanted,)).fetchone() is None:
            raise core.not_found("部门")
        return wanted
    if len(writable) == 1:
        return writable[0]
    return writable[0] if writable else None


@bp.get("/wx/home")
@require_auth
def wx_home():
    with g.db.read() as conn:
        dept = _dept(conn)
        dept_name = None
        if dept:
            row = conn.execute("SELECT name FROM dept WHERE id=?", (dept,)).fetchone()
            dept_name = row["name"] if row else dept

        leads = []
        todos = []
        if dept:
            rows = conn.execute(
                "SELECT p.* FROM project p WHERE p.dept_id=? AND p.archived_at IS NULL"
                " AND (p.owner_id=? OR p.owner_id IS NULL)"
                # 自己负责的排前面，其次按评分；否则刚认领的会被高分旧项目压到下面
                " ORDER BY (p.owner_id=?) DESC, IFNULL(p.score,-1) DESC, p.updated_at DESC LIMIT 8",
                (dept, g.member["id"], g.member["id"])
            ).fetchall()
            first_due = {}
            if rows:
                ids = [r["id"] for r in rows]
                marks = ",".join("?" * len(ids))
                for m in conn.execute(
                    f"SELECT project_id, kind, due_at, state FROM milestone WHERE project_id IN ({marks})"
                    " AND state IN ('candidate','confirmed') AND due_at IS NOT NULL"
                    " ORDER BY project_id, (state='confirmed') DESC, due_at", ids
                ).fetchall():
                    first_due.setdefault(m["project_id"], m)
            for r in rows:
                item = {"id": r["id"], "title": r["title"], "amountFen": r["amount_fen"],
                        "state": r["state"], "kind": r["kind"],
                        "buyer": r["buyer_raw"], "updatedAt": r["updated_at"]}
                m = first_due.get(r["id"])
                if m:
                    item["nextDueAt"] = m["due_at"]
                    item["nextKind"] = m["kind"]
                    item["nextState"] = m["state"]
                leads.append(item)

            due_rows = conn.execute(
                "SELECT m.id, m.kind, m.due_at, m.project_id, p.title FROM milestone m"
                " JOIN project p ON p.id=m.project_id WHERE p.dept_id=? AND p.archived_at IS NULL"
                " AND p.owner_id=? AND m.state='confirmed' AND m.due_at IS NOT NULL AND m.due_at<=?"
                " ORDER BY m.due_at LIMIT 5",
                (dept, g.member["id"], core.utc(g.now + timedelta(days=3)))).fetchall()
            for r in due_rows:
                todos.append({"kind": "milestone", "id": r["id"], "label": r["title"],
                              "sub": r["kind"], "dueAt": r["due_at"], "projectId": r["project_id"]})
            plan_rows = conn.execute(
                "SELECT f.id, f.summary, f.local_day, f.account_id, a.name AS aname FROM followup f"
                " JOIN account a ON a.id=f.account_id WHERE f.owner_id=? AND f.state='open'"
                " AND f.local_day<=? ORDER BY f.local_day LIMIT 5",
                (g.member["id"], core.local_day(g.now))).fetchall()
            for r in plan_rows:
                todos.append({"kind": "followup", "id": r["id"], "label": r["aname"],
                              "sub": r["summary"], "accountId": r["account_id"]})
        return jsonify({
            "user": {"id": g.member["id"], "display": g.member["display"], "login": g.member["login"]},
            "dept": {"id": dept, "name": dept_name},
            "departments": [{"id": d, "name": (conn.execute("SELECT name FROM dept WHERE id=?", (d,)).fetchone() or {"name": d})["name"]}
                            for d in g.policy["writableDepts"]],
            "leads": leads,
            "todos": todos,
        })
