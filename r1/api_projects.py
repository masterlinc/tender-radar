"""F02 今天与检索、F05 认领、指派、状态机、略过、修订。"""
from __future__ import annotations

import re
import secrets
from datetime import datetime, time, timedelta

from flask import Blueprint, g, jsonify, request

from . import core, policy, rules
from .app import (body, dept_of, idem_key, if_match, page_params, require_auth, text_field)
from .core import ApiError

bp = Blueprint("projects_v1", __name__)

STATES = ("open", "assessing", "registered", "submitted", "won", "lost", "dropped", "cancelled")
NEXT_STATE = {
    "open": ("assessing", "dropped", "cancelled", "registered"),
    "assessing": ("registered", "submitted", "dropped", "cancelled"),
    "registered": ("submitted", "dropped", "cancelled"),
    "submitted": ("won", "lost", "cancelled"),
    "won": ("assessing",),
    "lost": ("assessing",),
    "dropped": ("assessing",),
    "cancelled": ("assessing",),
}
FINAL = ("won", "lost", "dropped", "cancelled")


# ---------------- 序列化 ----------------


def milestone_out(row) -> dict | None:
    if row is None:
        return None
    out = {
        "id": row["id"], "version": row["version"], "projectId": row["project_id"],
        "kind": row["kind"], "label": label_of(row["kind"]), "rawPhrase": row["raw_phrase"],
        "state": row["state"],
    }
    if row["due_at"]:
        out["dueAt"] = row["due_at"]
    for key, field in (("notice_id", "noticeId"), ("confirmed_by", "confirmedBy"),
                       ("completed_by", "completedBy"), ("completed_at", "completedAt"),
                       ("receipt_ref", "receiptRef")):
        if row[key]:
            out[field] = row[key]
    return out


def project_out(conn, row, *, with_next: bool = True) -> dict:
    out = {
        "id": row["id"], "version": row["version"], "deptId": row["dept_id"], "title": row["title"],
        "state": row["state"], "kind": row["kind"], "verification": row["verification"],
        "updatedAt": row["updated_at"], "createdAt": row["created_at"], "origin": row["origin"],
    }
    for key, field in (("code", "code"), ("lot", "lot"), ("buyer_raw", "buyerRaw"),
                       ("amount_raw", "amountRaw"), ("requirements", "requirements"),
                       ("region", "region"), ("source_url", "sourceUrl"),
                       ("owner_id", "ownerId"), ("account_id", "accountId"),
                       ("lead_id", "leadId"), ("archived_at", "archivedAt")):
        if row[key] not in (None, ""):
            out[field] = row[key]
    if row["amount_fen"] is not None:
        out["amountFen"] = row["amount_fen"]
    if row["won_fen"] is not None:
        out["wonFen"] = row["won_fen"]
    if row["score"] is not None:
        out["score"] = row["score"]
    if with_next:
        nxt = conn.execute(
            "SELECT * FROM milestone WHERE project_id=? AND state IN ('candidate','confirmed')"
            " AND due_at IS NOT NULL ORDER BY (state='confirmed') DESC, due_at LIMIT 1", (row["id"],)
        ).fetchone()
        m = milestone_out(nxt)
        if m:
            out["next"] = m
    return out


# ---------------- 权限 ----------------


def load_project(conn, pid: str, *, dept_id: str | None = None):
    row = conn.execute("SELECT * FROM project WHERE id=?", (pid,)).fetchone()
    if row is None:
        raise core.not_found("项目")
    # R1.1：本部门可见，或该项目有你的协作授权；其余一律 404（不泄露存在）
    if not policy.can_view_project(conn, g.member, row):
        raise core.not_found("项目")
    if dept_id and row["dept_id"] != dept_id:
        raise core.not_found("项目")
    return row


def can_write(row) -> bool:
    """本部门主管、或有部门业务资格的负责人、或该项目有效协作授权。"""
    return policy.can_edit_project(g.db.connect(), g.member, row)


def need_write(row) -> None:
    if not can_write(row):
        raise ApiError(403, "FORBIDDEN", "只能修改自己负责的项目")


def _policy_dept(conn) -> str:
    """本次请求作用在哪个部门：明确传入优先；否则用唯一的可写部门；公司级必须指定。"""
    dept = request.args.get("deptId") or (body().get("deptId") if request.method != "GET" else None)
    writable = g.policy["writableDepts"]
    if dept:
        if g.policy["can"]["adminAll"] or g.policy["can"]["companyView"]:
            if conn.execute("SELECT 1 FROM dept WHERE id=?", (dept,)).fetchone() is None:
                raise core.not_found("部门")
            return dept
        if dept not in writable:
            raise core.not_found("部门")
        return dept
    if g.policy["can"]["companyView"] or g.policy["can"]["adminAll"]:
        raise ApiError(422, "FIELD_INVALID", "请指定部门", field="deptId")
    if not writable:
        raise ApiError(403, "FORBIDDEN", "你还没有可写部门的职责，请联系主管授权")
    if len(writable) == 1:
        return writable[0]
    raise ApiError(422, "FIELD_INVALID", "你有多个可写部门，请指定本次的部门", field="deptId")


# ---------------- 今天 ----------------


def _latest_batch(conn, dept: str):
    row = conn.execute("SELECT batch FROM source_run WHERE dept_id=? ORDER BY started_at DESC, rowid DESC LIMIT 1",
                       (dept,)).fetchone()
    return row["batch"] if row else None


def _planned_at(now, run_time: str):
    """今天计划起批时刻（团队时区）。"""
    try:
        hh, mm = [int(x) for x in str(run_time).split(":")[:2]]
    except Exception:
        hh, mm = 8, 0
    local = now.astimezone(core.TZ)
    return local.replace(hour=hh, minute=mm, second=0, microsecond=0)


def _last_success_at(conn, dept: str, sources: list[str]):
    """最近一个整批成功时间：该批全部启用源都 ok。失败尝试的时间不能拿来充数。"""
    batches = conn.execute(
        "SELECT batch, MAX(started_at) AS started FROM source_run WHERE dept_id=? GROUP BY batch"
        " ORDER BY started DESC", (dept,)).fetchall()
    for b in batches:
        runs = conn.execute("SELECT source,status,finished_at,started_at FROM source_run WHERE dept_id=? AND batch=?",
                            (dept, b["batch"])).fetchall()
        statuses = {r["source"]: r["status"] for r in runs}
        if all(statuses.get(s) == "ok" for s in sources):
            stamps = [r["finished_at"] or r["started_at"] for r in runs]
            return max(stamps)
    return None


def compute_health(conn, dept: str, now) -> dict:
    pref = conn.execute("SELECT * FROM preference WHERE dept_id=?", (dept,)).fetchone()
    sources = core.load(pref["sources"], []) if pref else []
    if not sources:
        return {"health": "disabled", "lastSuccessAt": None}
    last_success = _last_success_at(conn, dept, sources)
    batch = _latest_batch(conn, dept)
    planned = _planned_at(now, pref["run_time"] if pref else "08:00")
    latest = conn.execute(
        "SELECT started_at FROM source_run WHERE dept_id=? ORDER BY started_at DESC LIMIT 1", (dept,)).fetchone()
    latest_at = core.parse_utc(latest["started_at"]) if latest else None
    overdue = now.astimezone(core.TZ) > planned + timedelta(minutes=30)
    today_batch = latest_at is not None and latest_at.astimezone(core.TZ) >= planned
    if batch is None or (overdue and not today_batch):
        return {"health": "stale", "lastSuccessAt": last_success,
                "plannedAt": planned.isoformat()}
    runs = conn.execute("SELECT * FROM source_run WHERE dept_id=? AND batch=?", (dept, batch)).fetchall()
    statuses = {r["source"]: r["status"] for r in runs}
    ok_sources = {s for s, st in statuses.items() if st == "ok"}
    bad = [s for s in sources if statuses.get(s) != "ok"]
    if any(r["status"] == "running" for r in runs):
        health = "running"
    elif not ok_sources:
        health = "failed"
    elif bad:
        health = "partial"
    else:
        health = "ok"
    return {"health": health, "lastSuccessAt": last_success, "plannedAt": planned.isoformat()}


def _has_progress(conn, pid: str, days: int = 5) -> bool:
    since = core.utc(g.now - timedelta(days=days))
    row = conn.execute("SELECT 1 FROM activity WHERE project_id=? AND at>=? AND void_at IS NULL LIMIT 1",
                       (pid, since)).fetchone()
    return row is not None


@bp.get("/today")
@require_auth
def today():
    with g.db.read() as conn:
        dept = _policy_dept(conn)
        health = compute_health(conn, dept, g.now)
        actions: list[dict] = []
        today_day = core.local_day(g.now)

        rows = conn.execute(
            "SELECT m.*, p.title AS ptitle, p.dept_id AS pdept FROM milestone m JOIN project p ON p.id=m.project_id"
            " WHERE p.dept_id=? AND p.archived_at IS NULL AND m.state='confirmed'"
            " AND (p.owner_id=? OR ?='1') ORDER BY m.due_at", (dept, g.member["id"],
                                                               "1" if (g.policy["can"]["adminAll"] or g.policy["depts"].get(dept)) else "0")
        ).fetchall()
        overdue, due_today, upcoming = [], [], []
        for r in rows:
            due = core.parse_utc(r["due_at"])
            if due is None:
                continue
            days = (due.astimezone(core.TZ).date() - g.now.astimezone(core.TZ).date()).days
            item = {"kind": "milestone", "targetId": r["id"], "label": f"{r['ptitle']}·{label_of(r['kind'])}",
                    "dueAt": r["due_at"], "projectId": r["project_id"]}
            if days < 0:
                overdue.append(item)
            elif days == 0:
                due_today.append(item)
            elif days <= 3:
                upcoming.append(item)

        plans = conn.execute(
            "SELECT f.*, a.name AS aname FROM followup f JOIN account a ON a.id=f.account_id"
            " WHERE f.owner_id=? AND f.state='open' ORDER BY f.local_day, f.id", (g.member["id"],)
        ).fetchall()
        plan_overdue, plan_today = [], []
        for p in plans:
            if p["local_day"] < today_day:
                plan_overdue.append({"kind": "followup", "targetId": p["id"],
                                     "label": f"回访 {p['aname']}·{p['summary']}",
                                     "dueAt": p["due_at"] or None, "accountId": p["account_id"]})
            elif p["local_day"] == today_day:
                plan_today.append({"kind": "followup", "targetId": p["id"],
                                   "label": f"回访 {p['aname']}·{p['summary']}",
                                   "dueAt": p["due_at"] or None, "accountId": p["account_id"]})
        verify = conn.execute(
            "SELECT id,title FROM project WHERE dept_id=? AND archived_at IS NULL AND verification='changed'"
            " AND (owner_id=? OR ?='1') ORDER BY updated_at DESC LIMIT 5",
            (dept, g.member["id"], "1" if (g.policy["can"]["adminAll"] or g.policy["depts"].get(dept)) else "0"),
        ).fetchall()
        verify_items = [{"kind": "verify", "targetId": r["id"], "label": f"核对更正 {r['title']}",
                         "projectId": r["id"]} for r in verify]

        stale_days = int((g.now - timedelta(days=5)).timestamp())
        stale = conn.execute(
            "SELECT id,title FROM project WHERE dept_id=? AND owner_id=? AND archived_at IS NULL"
            " AND state IN ('assessing','registered') AND updated_at<? ORDER BY score DESC, updated_at LIMIT 5",
            (dept, g.member["id"], core.utc(g.now - timedelta(days=5))),
        ).fetchall()
        stale_items = [{"kind": "review", "targetId": r["id"], "label": f"补进展 {r['title']}",
                        "projectId": r["id"]} for r in stale if not _has_progress(conn, r["id"])]

        pool = conn.execute(
            "SELECT id,title,updated_at FROM project WHERE dept_id=? AND archived_at IS NULL AND owner_id IS NULL"
            " AND kind IN ('lead','tender') AND state='open' ORDER BY updated_at DESC LIMIT 5", (dept,)
        ).fetchall()
        claim_items = [{"kind": "claim", "targetId": r["id"], "label": f"待认领 {r['title']}",
                        "projectId": r["id"]} for r in pool]

        for bucket in (overdue, due_today, plan_overdue, plan_today, upcoming, verify_items, stale_items, claim_items):
            for item in bucket:
                if item["targetId"] not in {a["targetId"] for a in actions}:
                    actions.append(item)
        unread = conn.execute("SELECT count(*) c FROM inbox WHERE recipient=? AND read_at IS NULL"
                              " AND withdrawn_at IS NULL", (g.member["id"],)).fetchone()["c"]
        shown = actions[:3]
        return jsonify({
            "asOf": core.utc(g.now),
            "health": health["health"],
            "actions": shown,
            "unread": unread,
            "otherCount": max(0, len(actions) - len(shown)),
            "lastSuccessAt": health["lastSuccessAt"],
        })


def label_of(kind: str) -> str:
    return {"document": "获取文件", "signup": "报名", "visit": "踏勘", "deposit": "保证金",
            "submit": "递交", "need": "需求时间", "visit_followup": "回访", "other": "其他"}.get(kind, kind)


# ---------------- 看板（一次拿齐，别让前端翻十几页拼数据） ----------------

STATE_LABEL = {"open": "跟进中", "assessing": "研判中", "registered": "已报名",
               "submitted": "已递交", "won": "中标", "lost": "未中",
               "dropped": "已放弃", "cancelled": "已取消"}


@bp.get("/stats")
@require_auth
def stats():
    with g.db.read() as conn:
        dept = _policy_dept(conn)
        now = g.now
        lday = now.astimezone(core.TZ).date()
        week_start = lday - timedelta(days=lday.weekday())
        week_from = core.utc(datetime.combine(week_start, time(0, 0), tzinfo=core.TZ))
        all_scope = "1" if (g.policy["can"]["adminAll"] or g.policy["depts"].get(dept)) else "0"
        mid = g.member["id"]
        base = "p.dept_id=? AND p.archived_at IS NULL"

        by_state = [{"state": r["state"], "label": STATE_LABEL.get(r["state"], r["state"]),
                     "count": r["c"], "amountFen": r["amt"] or 0}
                    for r in conn.execute(
            f"SELECT p.state, COUNT(*) c, SUM(IFNULL(p.amount_fen,0)) amt FROM project p"
            f" WHERE {base} AND p.kind IN ('lead','tender') GROUP BY p.state", (dept,)).fetchall()]

        mine_open = conn.execute(
            f"SELECT COUNT(*) c FROM project p WHERE {base} AND p.owner_id=?"
            " AND p.state IN ('open','assessing','registered','submitted')", (dept, mid)).fetchone()["c"]
        pool = conn.execute(
            f"SELECT COUNT(*) c FROM project p WHERE {base} AND p.owner_id IS NULL"
            " AND p.kind IN ('lead','tender') AND p.state='open'"
            " AND p.id NOT IN (SELECT project_id FROM dismissal WHERE user_id=?)", (dept, mid)).fetchone()["c"]
        new_week = conn.execute(
            f"SELECT COUNT(*) c FROM project p WHERE {base} AND p.created_at>=?"
            " AND p.kind IN ('lead','tender')", (dept, week_from)).fetchone()["c"]
        won_week = conn.execute(
            f"SELECT COUNT(*) c, SUM(IFNULL(p.won_fen,0)) amt FROM project p WHERE {base}"
            " AND p.state='won' AND p.updated_at>=?", (dept, week_from)).fetchone()
        pipeline = conn.execute(
            f"SELECT SUM(IFNULL(p.amount_fen,0)) amt FROM project p WHERE {base}"
            " AND p.state IN ('open','assessing','registered','submitted')", (dept,)).fetchone()["amt"] or 0

        overdue = conn.execute(
            "SELECT COUNT(*) c FROM milestone m JOIN project p ON p.id=m.project_id"
            " WHERE p.dept_id=? AND p.archived_at IS NULL AND m.state='confirmed' AND m.due_at<?"
            " AND (p.owner_id=? OR ?='1')", (dept, core.utc(now), mid, all_scope)).fetchone()["c"]
        week_nodes = conn.execute(
            "SELECT COUNT(*) c FROM milestone m JOIN project p ON p.id=m.project_id"
            " WHERE p.dept_id=? AND p.archived_at IS NULL AND m.state='confirmed'"
            " AND m.due_at>=? AND m.due_at<? AND (p.owner_id=? OR ?='1')",
            (dept, week_from, core.utc(datetime.combine(week_start + timedelta(days=7), time(0, 0), tzinfo=core.TZ)),
             mid, all_scope)).fetchone()["c"]
        follow_open = conn.execute(
            "SELECT COUNT(*) c FROM followup WHERE owner_id=? AND state='open'", (mid,)).fetchone()["c"]

        # 近 14 天新增：按北京日期分桶，前端直接画柱状
        days: list[dict] = []
        rows = conn.execute(
            f"SELECT date(p.created_at,'+8 hours') d, COUNT(*) c FROM project p WHERE {base}"
            " AND p.kind IN ('lead','tender') AND p.created_at>=? GROUP BY d",
            (dept, core.utc(datetime.combine(lday - timedelta(days=13), time(0, 0), tzinfo=core.TZ)))).fetchall()
        counts = {r["d"]: r["c"] for r in rows}
        for i in range(13, -1, -1):
            d = (lday - timedelta(days=i)).isoformat()
            days.append({"day": d, "count": counts.get(d, 0)})

        top = [{"name": r["name"], "projects": r["c"], "wonFen": r["w"] or 0}
               for r in conn.execute(
            f"SELECT COALESCE(a.name,p.buyer_raw,'未填单位') name, COUNT(*) c,"
            " SUM(IFNULL(p.won_fen,0)) w FROM project p LEFT JOIN account a ON a.id=p.account_id"
            f" WHERE {base} AND p.kind IN ('lead','tender','result')"
            " GROUP BY COALESCE(a.id,p.buyer_raw) ORDER BY c DESC, w DESC LIMIT 6", (dept,)).fetchall()]

        health = compute_health(conn, dept, now)
        return jsonify({
            "asOf": core.utc(now),
            # asOf 是 UTC，跨过北京零点后它和"今天"不是同一天。
            # 前端要标今天那根柱子、测试要断言当天的桶，都得用这个北京日期。
            "today": lday.isoformat(),
            "weekStart": week_start.isoformat(),
            "counts": {
                "newThisWeek": new_week, "mineOpen": mine_open, "pool": pool,
                "overdueNodes": overdue, "weekNodes": week_nodes, "openFollowups": follow_open,
                "wonThisWeek": won_week["c"] or 0,
            },
            "amounts": {"pipelineFen": pipeline, "wonThisWeekFen": won_week["amt"] or 0},
            "byState": by_state,
            "daily": days,
            "topAccounts": top,
            "health": health["health"],
            "lastSuccessAt": health["lastSuccessAt"],
        })


# ---------------- 列表 ----------------


def _escape_like(q: str) -> str:
    return q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


@bp.get("/projects")
@require_auth
def list_projects():
    with g.db.read() as conn:
        dept = _policy_dept(conn)
        limit, cursor = page_params()
        scope = request.args.get("scope") or "pool"
        state = request.args.get("state")
        kind = request.args.get("kind")
        sort = request.args.get("sort") or "priority"
        q = (request.args.get("q") or "").strip()
        owner = request.args.get("ownerId")
        account = request.args.get("accountId")
        source = request.args.get("source")

        cond = ["p.dept_id=?", "p.archived_at IS NULL"]
        args: list = [dept]
        if scope == "mine":
            cond.append("p.owner_id=?")
            args.append(g.member["id"])
        elif scope == "results":
            cond.append("p.kind IN ('result','intel')")
        elif scope == "dismissed":
            cond.append("p.id IN (SELECT project_id FROM dismissal WHERE user_id=?)")
            args.append(g.member["id"])
        elif scope == "dept":
            # 本部门全部项目（含已认领、各阶段）：主管、账号管理员、公司级可见；普通成员看不到
            if not (policy.can_manage_dept(dept) or g.policy["can"]["companyView"]):
                raise ApiError(403, "FORBIDDEN", "只有本部门主管及以上可以查看部门全部项目")
        else:  # pool
            cond.append("p.owner_id IS NULL AND p.kind IN ('lead','tender') AND p.state='open'")
            cond.append("p.id NOT IN (SELECT project_id FROM dismissal WHERE user_id=?)")
            args.append(g.member["id"])
        if state:
            if state not in STATES:
                raise ApiError(422, "FIELD_INVALID", "state 不合法", field="state")
            cond.append("p.state=?")
            args.append(state)
        if kind:
            cond.append("p.kind=?")
            args.append(kind)
        if owner:
            cond.append("p.owner_id=?")
            args.append(owner)
        if account:
            cond.append("p.account_id=?")
            args.append(account)
        if source:
            cond.append("p.id IN (SELECT project_id FROM notice WHERE dept_id=? AND source=?)")
            args += [dept, source]
        if q:
            like = f"%{_escape_like(q)}%"
            cond.append("(p.title LIKE ? ESCAPE '\\' OR IFNULL(p.buyer_raw,'') LIKE ? ESCAPE '\\'"
                        " OR IFNULL(p.requirements,'') LIKE ? ESCAPE '\\')")
            args += [like, like, like]

        scope_sig = {"dept": dept, "scope": scope, "state": state, "kind": kind, "sort": sort,
                     "q": q, "owner": owner, "account": account, "source": source}
        cur = core.decode_cursor(g.settings, cursor, scope_sig)
        order = {
            "priority": "IFNULL(p.score,-1) DESC, p.updated_at DESC, p.id ASC",
            "due": "(SELECT MIN(due_at) FROM milestone m WHERE m.project_id=p.id AND m.state='confirmed') ASC, p.id ASC",
            "updated": "p.updated_at DESC, p.id ASC",
            "amount": "IFNULL(p.amount_fen,-1) DESC, p.id ASC",
        }.get(sort, "IFNULL(p.score,-1) DESC, p.updated_at DESC, p.id ASC")
        sql = (f"SELECT p.* FROM project p WHERE {' AND '.join(cond)} ORDER BY {order} LIMIT ? OFFSET ?")
        offset = int((cur or {}).get("offset", 0))
        rows = conn.execute(sql, (*args, limit + 1, offset)).fetchall()
        has_more = len(rows) > limit
        rows = rows[:limit]
        items = [project_out(conn, r, with_next=False) for r in rows]
        # 补 next（批量一次取）
        if rows:
            ids = [r["id"] for r in rows]
            marks = ",".join("?" * len(ids))
            nxt = conn.execute(
                f"SELECT * FROM milestone WHERE project_id IN ({marks}) AND state IN ('candidate','confirmed')"
                " AND due_at IS NOT NULL ORDER BY project_id, (state='confirmed') DESC, due_at", ids
            ).fetchall()
            first: dict[str, dict] = {}
            for m in nxt:
                first.setdefault(m["project_id"], milestone_out(m))
            for item in items:
                if item["id"] in first:
                    item["next"] = first[item["id"]]
        next_cursor = None
        if has_more:
            next_cursor = core.encode_cursor(g.settings, {"scope": scope_sig, "offset": offset + limit})
        return jsonify({"items": items, "nextCursor": next_cursor} if next_cursor else {"items": items})


@bp.get("/projects/<pid>")
@require_auth
def get_project(pid: str):
    with g.db.read() as conn:
        row = load_project(conn, pid)
        out = project_out(conn, row)
        out["milestones"] = [milestone_out(m) for m in conn.execute(
            "SELECT * FROM milestone WHERE project_id=? ORDER BY IFNULL(due_at,''), id", (pid,)).fetchall()]
        out["notices"] = [{"id": n["id"], "source": n["source"], "rev": n["rev"], "url": n["url"],
                           "receivedAt": n["received_at"], "body": n["body"],
                           "publishedAt": n["published_at"]}
                          for n in conn.execute("SELECT * FROM notice WHERE project_id=? ORDER BY rev DESC, received_at DESC",
                                                (pid,)).fetchall()]
        out["activities"] = [
            {"id": a["id"], "kind": a["kind"], "body": a["body"], "at": a["at"],
             "actor": (conn.execute("SELECT display FROM member WHERE id=?", (a["actor_id"],)).fetchone()
                       or {"display": ""})["display"]}
            for a in conn.execute(
                "SELECT * FROM activity WHERE project_id=? AND void_at IS NULL"
                " ORDER BY at DESC LIMIT 10", (pid,)).fetchall()
        ]
        acct = None
        if row["account_id"]:
            a = conn.execute("SELECT * FROM account WHERE id=?", (row["account_id"],)).fetchone()
            if a:
                acct = {"id": a["id"], "name": a["name"], "ownerId": a["owner_id"]}
        out["account"] = acct
        # 负责人只给 id 的话，界面上会直接露出 mb2d5767…，看不出是谁
        if row["owner_id"]:
            own = conn.execute("SELECT display FROM member WHERE id=?", (row["owner_id"],)).fetchone()
            out["ownerName"] = (own["display"] if own else "") or ""
        return jsonify(out)


# ---------------- 认领、指派、状态 ----------------


@bp.post("/projects/<pid>/claim")
@require_auth
def claim(pid: str):
    version = if_match()
    idem_key()
    st = g.settings
    with g.db.write() as conn:
        row = conn.execute("SELECT * FROM project WHERE id=?", (pid,)).fetchone()
        if row is None or not policy.can_view_project(conn, g.member, row):
            raise core.not_found("项目")
        if row["version"] != version:
            raise ApiError(409, "VERSION_CONFLICT", "项目已被更新，请刷新后重试",
                           current_version=row["version"])
        if row["owner_id"]:
            raise ApiError(409, "ALREADY_CLAIMED", "该项目已有人跟进",
                           candidates=[row["owner_id"]])
        if row["kind"] not in ("lead", "tender") or row["state"] not in ("open", "assessing") \
                or row["archived_at"]:
            raise ApiError(422, "BAD_TRANSITION", "该项目不在可认领范围")
        cur = conn.execute(
            "UPDATE project SET owner_id=?, state='assessing', version=version+1, updated_at=?"
            " WHERE id=? AND version=? AND owner_id IS NULL", (g.member["id"], core.utc(g.now), pid, version)
        )
        if cur.rowcount == 0:
            raise ApiError(409, "ALREADY_CLAIMED", "该项目刚被他人认领")
        core.write_event(conn, st, dept=row["dept_id"], actor=g.member["id"], entity="project",
                         entity_id=pid, kind="claimed", version=version + 1, request_id=g.request_id,
                         payload={"ownerId": g.member["id"]})
        core.write_audit(conn, st, actor=g.member["id"], dept=row["dept_id"], action="claim",
                         object_id=pid, request_id=g.request_id, result="ok", delta_keys=["ownerId", "state"])
        fresh = conn.execute("SELECT * FROM project WHERE id=?", (pid,)).fetchone()
        return jsonify(project_out(conn, fresh))


@bp.post("/projects/<pid>/assign")
@require_auth
def assign(pid: str):
    version = if_match()
    idem_key()
    data = body()
    owner_id = text_field(data, "ownerId", lo=1, hi=64, required=True)
    reason = text_field(data, "reason", lo=1, hi=500)
    st = g.settings
    with g.db.write() as conn:
        row = load_project(conn, pid)
        # R1.1：转派项目不改客户负责人；普通成员只能转出自己负责的项目
        if not can_write(row):
            raise ApiError(403, "FORBIDDEN", "只能转出自己负责或主管分派的项目")
        if not (g.policy["can"]["adminAll"] or policy.is_manager_of(row["dept_id"])) \
                and row["owner_id"] != g.member["id"]:
            raise ApiError(403, "FORBIDDEN", "只能转出自己负责的项目")
        if row["version"] != version:
            raise ApiError(409, "VERSION_CONFLICT", "项目已被更新，请刷新后重试",
                           current_version=row["version"])
        target = conn.execute("SELECT * FROM member WHERE id=?", (owner_id,)).fetchone()
        if target is None or not target["active"] or target["dept_id"] != row["dept_id"]:
            raise ApiError(422, "FIELD_INVALID", "接手人必须是同部门活动成员", field="ownerId")
        state = row["state"]
        if state in ("open",) and row["kind"] in ("lead", "tender"):
            state = "assessing"
        conn.execute("UPDATE project SET owner_id=?, state=?, version=version+1, updated_at=? WHERE id=?",
                     (owner_id, state, core.utc(g.now), pid))
        if row["owner_id"]:
            core.enqueue(conn, st, dept=row["dept_id"], recipient=row["owner_id"], kind="transferred",
                         ref_id=pid, ref_version=version + 1, slot="transfer",
                         due_at=core.utc(g.now), payload={"to": owner_id})
        core.write_event(conn, st, dept=row["dept_id"], actor=g.member["id"], entity="project",
                         entity_id=pid, kind="assigned", version=version + 1, request_id=g.request_id,
                         payload={"from": row["owner_id"], "to": owner_id, "reason": reason})
        core.write_audit(conn, st, actor=g.member["id"], dept=row["dept_id"], action="assign",
                         object_id=pid, request_id=g.request_id, result="ok",
                         delta_keys=["ownerId", "state"])
        fresh = conn.execute("SELECT * FROM project WHERE id=?", (pid,)).fetchone()
        return jsonify(project_out(conn, fresh))


@bp.post("/projects/<pid>/transition")
@require_auth
def transition(pid: str):
    version = if_match()
    idem_key()
    data = body()
    state = text_field(data, "state", lo=1, hi=16, required=True)
    reason = text_field(data, "reason", lo=1, hi=500)
    proof = text_field(data, "proof", lo=1, hi=500)
    won_fen = data.get("wonFen")
    st = g.settings
    with g.db.write() as conn:
        row = load_project(conn, pid)
        need_write(row)
        if state not in STATES:
            raise ApiError(422, "FIELD_INVALID", "状态不合法", field="state")
        if row["version"] != version:
            raise ApiError(409, "VERSION_CONFLICT", "项目已被更新，请刷新后重试",
                           current_version=row["version"])
        if state not in NEXT_STATE[row["state"]]:
            raise ApiError(422, "BAD_TRANSITION", f"不能从 {row['state']} 直接变为 {state}")
        if state in ("registered", "submitted", "won", "lost") and row["kind"] != "tender":
            raise ApiError(422, "BAD_TRANSITION", "只有核实为投标机会的项目才能记录投标动作")
        if state in ("won", "lost") and not proof:
            raise ApiError(422, "FIELD_INVALID", "记录结果必须提供依据", field="proof")
        if row["state"] in FINAL:
            if not (g.policy["can"]["adminAll"] or policy.is_manager_of(row["dept_id"])):
                raise ApiError(403, "FORBIDDEN", "结案后重开需要主管确认")
            if not reason:
                raise ApiError(422, "FIELD_INVALID", "重开需要填写纠错原因", field="reason")
        if state == "won" and won_fen is not None:
            if not isinstance(won_fen, int) or won_fen < 0:
                raise ApiError(422, "FIELD_INVALID", "wonFen 必须是非负整数（分）", field="wonFen")
        cur = conn.execute(
            "UPDATE project SET state=?, won_fen=?, version=version+1, updated_at=? WHERE id=? AND version=?",
            (state, (won_fen if state == "won" else (None if row["state"] in FINAL else row["won_fen"])),
             core.utc(g.now), pid, version),
        )
        if cur.rowcount == 0:
            raise ApiError(409, "VERSION_CONFLICT", "项目已被他人更新，请刷新后重试")
        body_text = reason or proof or f"状态改为 {state}"
        conn.execute(
            "INSERT INTO activity(id,project_id,account_id,actor_id,kind,body,at,request_id)"
            " VALUES (?,?,?,?,?,?,?,?)",
            (core.new_id("ac"), pid, row["account_id"], g.member["id"], "state",
             body_text[:2000], core.utc(g.now), g.request_id),
        )
        if state in ("won", "lost") and row["account_id"]:
            conn.execute("UPDATE account SET version=version+1, updated_at=? WHERE id=?",
                         (core.utc(g.now), row["account_id"]))
        core.write_event(conn, st, dept=row["dept_id"], actor=g.member["id"], entity="project",
                         entity_id=pid, kind="state_changed", version=version + 1,
                         request_id=g.request_id, payload={"from": row["state"], "to": state,
                                                           "wonFen": won_fen})
        core.write_audit(conn, st, actor=g.member["id"], dept=row["dept_id"], action="transition",
                         object_id=pid, request_id=g.request_id, result="ok", delta_keys=["state"])
        fresh = conn.execute("SELECT * FROM project WHERE id=?", (pid,)).fetchone()
        return jsonify(project_out(conn, fresh))


@bp.post("/projects/<pid>/dismiss")
@require_auth
def dismiss(pid: str):
    idem_key()
    data = body()
    hidden = data.get("hidden", True)
    if not isinstance(hidden, bool):
        raise ApiError(422, "FIELD_INVALID", "hidden 必须是布尔", field="hidden")
    with g.db.write() as conn:
        row = load_project(conn, pid)
        if row["owner_id"]:
            raise ApiError(409, "ALREADY_CLAIMED", "已派人的项目不能略过")
        if hidden:
            conn.execute("INSERT OR REPLACE INTO dismissal(user_id,project_id,at) VALUES (?,?,?)",
                         (g.member["id"], pid, core.utc(g.now)))
        else:
            conn.execute("DELETE FROM dismissal WHERE user_id=? AND project_id=?", (g.member["id"], pid))
        core.write_audit(conn, g.settings, actor=g.member["id"], dept=row["dept_id"],
                         action="dismiss", object_id=pid, request_id=g.request_id, result="ok")
    return jsonify({"ok": True, "id": pid, "version": row["version"]})


@bp.patch("/projects/<pid>")
@require_auth
def edit_project(pid: str):
    version = if_match()
    idem_key()
    data = body()
    st = g.settings
    with g.db.write() as conn:
        row = load_project(conn, pid)
        need_write(row)
        if row["version"] != version:
            raise ApiError(409, "VERSION_CONFLICT", "项目已被更新，请刷新后重试",
                           current_version=row["version"])
        sets, args, delta = [], [], []
        simple = {"title": ("title", 1, 200), "amountRaw": ("amount_raw", 1, 160),
                  "requirements": ("requirements", 1, 2000), "sourceUrl": ("source_url", 8, 2048),
                  "code": ("code", 1, 64), "lot": ("lot", 1, 64), "region": ("region", 1, 64),
                  "buyerRaw": ("buyer_raw", 1, 160)}
        for key, (col, lo, hi) in simple.items():
            if key in data:
                val = text_field(data, key, lo=lo, hi=hi)
                if key == "sourceUrl" and not re.match(r"^https?://", val):
                    raise ApiError(422, "FIELD_INVALID", "sourceUrl 必须以 http/https 开头", field="sourceUrl")
                sets.append(f"{col}=?")
                args.append(val or None)
                delta.append(key)
        if "amountFen" in data:
            fen = data["amountFen"]
            if not isinstance(fen, int) or fen < 0:
                raise ApiError(422, "FIELD_INVALID", "amountFen 必须是非负整数（分）", field="amountFen")
            sets.append("amount_fen=?")
            args.append(fen)
            delta.append("amountFen")
        verify = data.get("verify")
        if verify:
            if not data.get("proof"):
                raise ApiError(422, "FIELD_INVALID", "核实来源必须提供依据 proof", field="proof")
            sets += ["kind='tender'", "verification='checked'"]
            delta += ["kind", "verification"]
        if "verification" in data and not verify:
            v = data["verification"]
            if v not in ("pending", "checked", "changed", "withdrawn"):
                raise ApiError(422, "FIELD_INVALID", "verification 不合法", field="verification")
            sets.append("verification=?")
            args.append(v)
            delta.append("verification")
        if "state" in data and data["state"] != row["state"]:
            raise ApiError(422, "BAD_TRANSITION", "状态变更请走 transition 接口")
        if not sets:
            raise ApiError(422, "FIELD_INVALID", "没有可更新的字段")
        sets.append("version=version+1")
        sets.append("updated_at=?")
        args.append(core.utc(g.now))
        args.append(pid)
        conn.execute(f"UPDATE project SET {', '.join(sets)} WHERE id=?", args)
        if data.get("proof"):
            conn.execute("INSERT INTO activity(id,project_id,account_id,actor_id,kind,body,at,request_id)"
                         " VALUES (?,?,?,?,?,?,?,?)",
                         (core.new_id("ac"), pid, row["account_id"], g.member["id"], "verify",
                          str(data["proof"])[:2000], core.utc(g.now), g.request_id))
        core.write_event(conn, st, dept=row["dept_id"], actor=g.member["id"], entity="project",
                         entity_id=pid, kind="edited", version=version + 1, request_id=g.request_id,
                         payload={"keys": delta})
        core.write_audit(conn, st, actor=g.member["id"], dept=row["dept_id"], action="editProject",
                         object_id=pid, request_id=g.request_id, result="ok", delta_keys=delta)
        fresh = conn.execute("SELECT * FROM project WHERE id=?", (pid,)).fetchone()
        return jsonify(project_out(conn, fresh))


@bp.post("/projects/batch")
@require_auth
def batch():
    idem_key()
    data = body()
    action = data.get("action")
    ids = data.get("ids") or []
    if action not in ("dismiss", "claim"):
        raise ApiError(422, "FIELD_INVALID", "action 只能是 dismiss 或 claim", field="action")
    if not isinstance(ids, list) or not ids or len(ids) > 50:
        raise ApiError(422, "FIELD_INVALID", "ids 必须为 1 至 50 个", field="ids")
    results = []
    with g.db.write() as conn:
        for pid in ids:
            row = conn.execute("SELECT * FROM project WHERE id=?", (pid,)).fetchone()
            if row is None or not policy.can_view_project(conn, g.member, row):
                results.append({"id": pid, "result": "not_found"})
                continue
            if action == "dismiss":
                if row["owner_id"]:
                    results.append({"id": pid, "result": "already_claimed"})
                    continue
                conn.execute("INSERT OR REPLACE INTO dismissal(user_id,project_id,at) VALUES (?,?,?)",
                             (g.member["id"], pid, core.utc(g.now)))
                results.append({"id": pid, "result": "ok"})
            else:
                if row["owner_id"]:
                    results.append({"id": pid, "result": "already_claimed"})
                    continue
                if row["kind"] not in ("lead", "tender") or row["state"] != "open":
                    results.append({"id": pid, "result": "bad_state"})
                    continue
                conn.execute("UPDATE project SET owner_id=?, state='assessing', version=version+1,"
                             " updated_at=? WHERE id=? AND owner_id IS NULL",
                             (g.member["id"], core.utc(g.now), pid))
                results.append({"id": pid, "result": "ok"})
    return jsonify({"items": results})
