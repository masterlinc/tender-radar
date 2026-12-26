"""F06 节点与站内提醒、F07 研判、F08 来源与订阅、F09 周报、F10 审计与补偿。"""
from __future__ import annotations

from datetime import date, datetime, timedelta

from urllib.parse import quote

from flask import Blueprint, Response, g, jsonify, request

from . import core, policy, rules
from .api_projects import FINAL, can_write, label_of, load_project, milestone_out, project_out
from .app import body, dept_of, idem_key, if_match, page_params, require_auth, text_field
from .core import ApiError

bp = Blueprint("ops_v1", __name__)


def _manager_any() -> bool:
    """至少在一个部门有主管职责，或公司级账号/治理面。"""
    return bool(g.policy["can"]["adminAll"] or any("manager" in ds for ds in g.policy["depts"].values()))



TOPICS = ("qualification", "experience", "license", "visit", "sample", "deposit", "staff", "other")


# ---------------- F06 节点 ----------------


@bp.post("/projects/<pid>/milestones")
@require_auth
def add_milestone(pid: str):
    version = if_match()
    idem_key()
    data = body()
    kind = text_field(data, "kind", lo=1, hi=16, required=True)
    if kind not in ("document", "signup", "visit", "deposit", "submit", "other"):
        raise ApiError(422, "FIELD_INVALID", "kind 不合法", field="kind")
    phrase = text_field(data, "rawPhrase", lo=1, hi=500, required=True)
    due = data.get("dueAt")
    with g.db.write() as conn:
        row = load_project(conn, pid)
        if not can_write(row):
            raise ApiError(403, "FORBIDDEN", "只能给自己负责的项目加节点")
        if row["state"] in FINAL:
            raise ApiError(422, "BAD_TRANSITION", "已结案项目不能新增节点")
        if row["version"] != version:
            raise ApiError(409, "VERSION_CONFLICT", "项目已被更新，请刷新", current_version=row["version"])
        mid = core.new_id("ms")
        conn.execute("INSERT INTO milestone(id,project_id,notice_id,kind,due_at,raw_phrase,state,version)"
                     " VALUES (?,?,?,?,?,?,'candidate',1)",
                     (mid, pid, data.get("noticeId"), kind, due, phrase))
        conn.execute("UPDATE project SET version=version+1, updated_at=? WHERE id=?", (core.utc(g.now), pid))
        core.write_audit(conn, g.settings, actor=g.member["id"], dept=row["dept_id"], action="addMilestone",
                         object_id=mid, request_id=g.request_id, result="ok", delta_keys=["kind", "rawPhrase"])
        fresh = conn.execute("SELECT * FROM milestone WHERE id=?", (mid,)).fetchone()
        return jsonify(milestone_out(fresh))


def _ladder(conn, row, pid: str, dept: str) -> None:
    """已确认硬节点排提醒：T-7/T-3/T-1 当地 09:00、T-2 小时、到期次日 09:00。"""
    due = core.parse_utc(row["due_at"])
    if due is None:
        return
    owner = conn.execute("SELECT owner_id, lead_id FROM project WHERE id=?", (pid,)).fetchone()
    recipient = owner["owner_id"] or owner["lead_id"]
    if recipient is None:
        mgr = conn.execute("SELECT id FROM member WHERE dept_id=? AND role='manager' AND active=1 LIMIT 1",
                           (dept,)).fetchone()
        recipient = mgr["id"] if mgr else conn.execute(
            "SELECT id FROM member WHERE role='admin' AND active=1 LIMIT 1").fetchone()["id"]
    for slot, when in (("T-7", due - timedelta(days=7)), ("T-3", due - timedelta(days=3)),
                       ("T-1", due - timedelta(days=1)), ("T-2h", due - timedelta(hours=2)),
                       ("T+1", due + timedelta(days=1))):
        target = when.astimezone(core.TZ).replace(hour=9, minute=0, second=0, microsecond=0)
        if slot == "T-2h":
            target = when
        if target < g.now:
            continue
        core.enqueue(conn, g.settings, dept=dept, recipient=recipient, kind="milestone",
                     ref_id=row["id"], ref_version=row["version"], slot=slot,
                     due_at=core.utc(target), payload={"label": label_of(row["kind"])})


@bp.post("/milestones/<mid>/action")
@require_auth
def node_action(mid: str):
    version = if_match()
    idem_key()
    data = body()
    action = text_field(data, "action", lo=1, hi=16, required=True)
    with g.db.write() as conn:
        row = conn.execute("SELECT * FROM milestone WHERE id=?", (mid,)).fetchone()
        if row is None:
            raise core.not_found("节点")
        try:
            proj = load_project(conn, row["project_id"])
        except ApiError as err:
            # 财务经办不需要看整个项目，只按节点授权进入
            if err.status != 404 or not policy.can_verify_deposit(
                    conn, g.member, row, {"dept_id": None, "owner_id": None, "archived_at": None}):
                raise
            proj = conn.execute("SELECT * FROM project WHERE id=?", (row["project_id"],)).fetchone()
        write_all = can_write(proj)
        finance_ok = policy.can_verify_deposit(conn, g.member, row, proj)
        # 财务经办只办自己那个节点，且只能“完成”；其他动作仍需项目写权限
        if not write_all and not (finance_ok and action == "done"):
            raise ApiError(403, "FORBIDDEN", "只能核对本人负责项目的节点")
        if row["version"] != version:
            raise ApiError(409, "VERSION_CONFLICT", "节点已被更新，请刷新", current_version=row["version"])
        now = core.utc(g.now)
        if action == "confirm":
            if row["state"] != "candidate":
                raise ApiError(422, "BAD_TRANSITION", "只有候选节点可以确认")
            if not row["due_at"]:
                raise ApiError(422, "FIELD_INVALID", "确认节点必须有完整日期和时刻", field="dueAt")
            conn.execute("UPDATE milestone SET state='confirmed', confirmed_by=?, version=version+1 WHERE id=?",
                         (g.member["id"], mid))
            fresh = conn.execute("SELECT * FROM milestone WHERE id=?", (mid,)).fetchone()
            _ladder(conn, fresh, row["project_id"], proj["dept_id"])
        elif action == "done":
            if row["state"] != "confirmed":
                raise ApiError(422, "BAD_TRANSITION", "只有已确认节点才能标记完成")
            receipt = text_field(data, "receiptRef", lo=2, hi=160)
            if row["kind"] == "deposit" and not receipt:
                raise ApiError(422, "FIELD_INVALID", "保证金节点必须有到账回执编号或可核实引用",
                               field="receiptRef")
            conn.execute("UPDATE milestone SET state='done', completed_by=?, completed_at=?, receipt_ref=?,"
                         " version=version+1 WHERE id=?", (g.member["id"], now, receipt, mid))
            conn.execute("UPDATE outbox SET state='cancelled' WHERE ref_id=? AND state='pending'", (mid,))
            # 经办完成即收回该节点的财务授权（设计：完成后任务收回）
            for g_row in policy.grants(conn, g.member["id"], duty="finance"):
                if g_row["milestone_id"] == mid:
                    policy.revoke(conn, g.settings, g_row["id"], by=g.member["id"], reason="节点完成，经办权限收回")
        elif action == "void":
            reason = text_field(data, "reason", lo=2, hi=300, required=True)
            if row["state"] not in ("candidate", "confirmed"):
                raise ApiError(422, "BAD_TRANSITION", "只有候选或已确认节点可以作废")
            conn.execute("UPDATE milestone SET state='void', version=version+1 WHERE id=?", (mid,))
            conn.execute("UPDATE outbox SET state='cancelled' WHERE ref_id=? AND state='pending'", (mid,))
            conn.execute("INSERT INTO activity(id,project_id,account_id,actor_id,kind,body,at,request_id)"
                         " VALUES (?,?,?,?,?,?,?,?)",
                         (core.new_id("ac"), row["project_id"], proj["account_id"], g.member["id"],
                          "milestone_void", reason[:2000], now, g.request_id))
        else:
            raise ApiError(422, "FIELD_INVALID", "action 只能是 confirm / done / void", field="action")
        conn.execute("UPDATE project SET version=version+1, updated_at=? WHERE id=?",
                     (now, row["project_id"]))
        core.write_event(conn, g.settings, dept=proj["dept_id"], actor=g.member["id"], entity="milestone",
                         entity_id=mid, kind=f"milestone_{action}", version=row["version"] + 1,
                         request_id=g.request_id, payload={})
        core.write_audit(conn, g.settings, actor=g.member["id"], dept=proj["dept_id"],
                         action=f"node_{action}", object_id=mid, request_id=g.request_id, result="ok",
                         delta_keys=["state"])
        fresh = conn.execute("SELECT * FROM milestone WHERE id=?", (mid,)).fetchone()
        return jsonify(milestone_out(fresh))


@bp.get("/inbox")
@require_auth
def inbox():
    limit, _c = page_params()
    unread = request.args.get("unread") in ("1", "true", "yes")
    with g.db.read() as conn:
        cond = ["i.recipient=?", "i.withdrawn_at IS NULL"]
        args = [g.member["id"]]
        if unread:
            cond.append("i.read_at IS NULL")
        rows = conn.execute(
            f"SELECT i.*, o.kind AS okind, o.ref_id AS oref FROM inbox i JOIN outbox o ON o.id=i.job_id"
            f" WHERE {' AND '.join(cond)} ORDER BY i.created_at DESC LIMIT ?", (*args, limit)).fetchall()
        return jsonify({"items": [{"id": r["id"], "kind": r["okind"], "refId": r["oref"],
                                   "createdAt": r["created_at"], "readAt": r["read_at"]} for r in rows]})


@bp.post("/inbox/<iid>/read")
@require_auth
def mark_read(iid: str):
    idem_key()
    with g.db.write() as conn:
        row = conn.execute("SELECT * FROM inbox WHERE id=?", (iid,)).fetchone()
        if row is None or row["recipient"] != g.member["id"]:
            raise core.not_found("消息")
        conn.execute("UPDATE inbox SET read_at=COALESCE(read_at,?) WHERE id=?", (core.utc(g.now), iid))
        core.write_audit(conn, g.settings, actor=g.member["id"], dept=g.member["deptId"], action="markRead",
                         object_id=iid, request_id=g.request_id, result="ok")
    return jsonify({"ok": True, "id": iid, "version": 1})


# ---------------- F07 研判 ----------------


def _next_hard(conn, pid: str):
    return conn.execute(
        "SELECT * FROM milestone WHERE project_id=? AND state IN ('confirmed','candidate') AND due_at IS NOT NULL"
        " ORDER BY (state='confirmed') DESC, due_at LIMIT 1", (pid,)).fetchone()


def build_assessment(conn, proj) -> dict:
    pid = proj["id"]
    checks = [{"topic": f["topic"], "excerpt": f["excerpt"], "basis": f["basis"], "verdict": f["verdict"],
               "version": f["version"], **({"reviewerId": f["reviewer_id"]} if f["reviewer_id"] else {}),
               **({"reviewedAt": f["reviewed_at"]} if f["reviewed_at"] else {})}
              for f in conn.execute("SELECT * FROM finding WHERE project_id=? ORDER BY topic", (pid,))]
    verdict = {c["topic"]: c["verdict"] for c in checks}
    nh = _next_hard(conn, pid)
    due = core.parse_utc(nh["due_at"]) if nh else None
    days = (due.astimezone(core.TZ).date() - g.now.astimezone(core.TZ).date()).days if due else None

    pref = conn.execute("SELECT * FROM preference WHERE dept_id=?", (proj["dept_id"],)).fetchone()
    keywords = core.load(pref["keywords"], []) if pref else []
    excluded = core.load(pref["excluded"], []) if pref else []
    hist = conn.execute(
        "SELECT sum(CASE WHEN state='won' THEN 1 ELSE 0 END) won, sum(CASE WHEN state='lost' THEN 1 ELSE 0 END) lost,"
        " count(*) c FROM project WHERE account_id=? AND id<>?",
        (proj["account_id"], pid)).fetchone() if proj["account_id"] else None
    score, factors = rules.score_project(
        amount_fen=proj["amount_fen"], title=proj["title"], requirements=proj["requirements"],
        keywords=keywords, excluded=excluded, days=days,
        won=hist["won"] or 0 if hist else 0, lost=hist["lost"] or 0 if hist else 0,
        account_projects=hist["c"] if hist else 0)

    similar = []
    if pref and pref["ai"]:
        pool = conn.execute(
            "SELECT id, title, requirements, state FROM project WHERE dept_id=? AND id<>? AND archived_at IS NULL"
            " AND state IN ('won','lost') AND verification='checked' ORDER BY updated_at DESC LIMIT 200",
            (proj["dept_id"], pid)).fetchall()
        pairs = [(p["id"], (p["title"] or "") + " " + (p["requirements"] or "")) for p in pool]
        outcome = {p["id"]: p["state"] for p in pool}
        for sid, sim in rules.similarities((proj["title"] or "") + " " + (proj["requirements"] or ""), pairs):
            similar.append({"projectId": sid, "similarity": sim, "outcome": outcome[sid]})

    if proj["kind"] in ("result", "intel"):
        decision, reason = "reference", "结果与情报类公告仅作参考，不进入投标跟进"
        next_step = "阅读原文即可，无需投入"
    elif proj["state"] in ("cancelled", "dropped"):
        decision, reason = "closed", "项目已撤销或放弃，停止新增投入"
        next_step = "如需重新评估，请主管重开"
    elif due and due < g.now and nh["kind"] == "submit" and nh["state"] != "done":
        decision, reason = "closed", "递交节点已过期且未记录完成"
        next_step = "核对原公告是否延期"
    elif any(v == "fail" for t, v in verdict.items() if t in ("qualification", "license", "experience")):
        decision, reason = "hold", "人工已确认硬性资格不满足"
        next_step = "补充证据或放弃"
    elif nh and core.parse_utc(nh["due_at"]) and core.parse_utc(nh["due_at"]) < g.now and nh["state"] == "confirmed":
        decision, reason = "hold", "必需前置节点已过期未完成"
        next_step = "核实是否仍可补办"
    elif proj["verification"] != "checked":
        decision, reason = "verify_source", "来源尚未核实或存在更正，先核主公告"
        next_step = "打开原文核对并记录依据"
    elif any(v == "unknown" for v in verdict.values()) or not verdict:
        decision, reason = "verify_condition", "关键资格条件仍待核对"
        next_step = "逐项核对资质、业绩与保证金"
    elif proj["amount_fen"] is None and not nh:
        decision, reason = "insufficient", "资料不足，只有标题或预算"
        next_step = "补一条最关键的证据（采购文件或截止时间）"
    else:
        decision, reason = "prioritize", "来源已核、无未决硬条件，且有可引用经验"
        next_step = "与负责人核对投入"

    conn_out = {
        "projectId": pid, "projectVersion": proj["version"],
        "engine": "rules-1", "asOf": core.utc(g.now), "decision": decision, "reason": reason,
        "nextStep": next_step,
        "evidence": [{"field": "title", "quote": proj["title"][:200], "start": 0, "end": len(proj["title"]),
                      "source": "manual" if proj["origin"] == "manual" else "notice",
                      **({"sourceId": proj["id"]} if proj["origin"] != "manual" else {})}],
        "checks": checks, "similar": similar, "factors": factors,
    }
    return conn_out, score


@bp.get("/projects/<pid>/assessment")
@require_auth
def get_assessment(pid: str):
    with g.db.read() as conn:
        proj = load_project(conn, pid)
        payload, score = build_assessment(conn, proj)
        return jsonify(payload)


@bp.post("/projects/<pid>/check")
@require_auth
def record_check(pid: str):
    version = if_match()
    idem_key()
    data = body()
    topic = text_field(data, "topic", lo=1, hi=32, required=True)
    if topic not in TOPICS:
        raise ApiError(422, "FIELD_INVALID", "topic 不在核对范围内", field="topic")
    verdict = text_field(data, "verdict", lo=1, hi=16, required=True)
    if verdict not in ("unknown", "pass", "fail"):
        raise ApiError(422, "FIELD_INVALID", "verdict 只能是 unknown/pass/fail", field="verdict")
    excerpt = text_field(data, "excerpt", lo=1, hi=500) or "人工核对"
    basis = text_field(data, "basis", lo=1, hi=500) or "人工判断"
    with g.db.write() as conn:
        proj = load_project(conn, pid)
        if not can_write(proj):
            raise ApiError(403, "FORBIDDEN", "只能核对本人负责项目")
        if proj["version"] != version:
            raise ApiError(409, "VERSION_CONFLICT", "项目已被更新，请刷新", current_version=proj["version"])
        exist = conn.execute("SELECT * FROM finding WHERE project_id=? AND topic=?", (pid, topic)).fetchone()
        if exist:
            conn.execute("UPDATE finding SET excerpt=?, basis=?, verdict=?, reviewer_id=?, reviewed_at=?,"
                         " version=version+1 WHERE id=?",
                         (excerpt, basis, verdict, g.member["id"], core.utc(g.now), exist["id"]))
        else:
            conn.execute("INSERT INTO finding(id,project_id,topic,excerpt,basis,verdict,reviewer_id,reviewed_at,version)"
                         " VALUES (?,?,?,?,?,?,?,?,1)",
                         (core.new_id("fd"), pid, topic, excerpt, basis, verdict, g.member["id"],
                          core.utc(g.now)))
        conn.execute("UPDATE project SET version=version+1, updated_at=? WHERE id=?", (core.utc(g.now), pid))
        core.write_audit(conn, g.settings, actor=g.member["id"], dept=proj["dept_id"], action="recordCheck",
                         object_id=pid, request_id=g.request_id, result="ok", delta_keys=[f"check.{topic}"])
        fresh = conn.execute("SELECT * FROM finding WHERE project_id=? AND topic=?", (pid, topic)).fetchone()
        return jsonify({"ok": True, "id": fresh["id"], "version": fresh["version"]})


# ---------------- F08 订阅与来源 ----------------

ALLOWED_SOURCES = ("ccgp", "yngp", "cebpub")


def _pref_out(row) -> dict:
    return {"keywords": core.load(row["keywords"], []), "extended": core.load(row["extended"], []),
            "excluded": core.load(row["excluded"], []), "sources": core.load(row["sources"], []),
            "matchMode": row["match_mode"], "runTime": row["run_time"], "voice": row["voice"],
            "ai": bool(row["ai"]), "version": row["version"]}


def _pref_row(conn, dept: str):
    row = conn.execute("SELECT * FROM preference WHERE dept_id=?", (dept,)).fetchone()
    if row is None:
        conn.execute("INSERT INTO preference(dept_id) VALUES (?)", (dept,))
        row = conn.execute("SELECT * FROM preference WHERE dept_id=?", (dept,)).fetchone()
    return row


@bp.get("/departments/<did>/preferences")
@require_auth
def get_preferences(did: str):
    with g.db.read() as conn:
        if policy.is_plain_member():
            raise ApiError(403, "FORBIDDEN", "成员不能查看订阅配置")
        if not policy.sees_dept(did):
            raise core.not_found("部门")
        return jsonify(_pref_out(_pref_row(conn, did)))


@bp.put("/departments/<did>/preferences")
@require_auth
def put_preferences(did: str):
    version = if_match()
    idem_key()
    data = body()
    with g.db.write() as conn:
        if not policy.can_write_dept(did) and not g.policy["can"]["adminAll"]:
            raise ApiError(403, "FORBIDDEN", "成员不能修改订阅配置")
        if not policy.sees_dept(did):
            raise core.not_found("部门")
        row = _pref_row(conn, did)
        if row["version"] != version:
            raise ApiError(409, "VERSION_CONFLICT", "订阅配置已被更新，请刷新", current_version=row["version"])
        cur = _pref_out(row)
        merged = dict(cur)
        editable_manager = ("keywords", "excluded", "matchMode", "runTime")
        for key in ("keywords", "extended", "excluded", "matchMode", "runTime", "voice", "ai", "sources"):
            if key not in data:
                continue
            if not g.policy["can"]["adminAll"] and key not in editable_manager:
                if data[key] != cur[key]:
                    raise ApiError(403, "FORBIDDEN", f"{key} 只有管理员可改")
                continue
            merged[key] = data[key]
        def clean_list(val, name):
            if not isinstance(val, list) or not all(isinstance(x, str) for x in val):
                raise ApiError(422, "FIELD_INVALID", f"{name} 必须是字符串数组", field=name)
            out, seen = [], set()
            for x in val:
                for part in x.replace("\n", ",").split(","):
                    p = part.strip()
                    if p and p not in seen:
                        seen.add(p)
                        out.append(p[:64])
            if len(out) > 50:
                raise ApiError(422, "FIELD_INVALID", f"{name} 最多 50 个", field=name)
            return out
        merged["keywords"] = clean_list(merged["keywords"], "keywords")
        merged["extended"] = clean_list(merged["extended"], "extended")
        merged["excluded"] = clean_list(merged["excluded"], "excluded")
        if merged["matchMode"] not in ("any", "all"):
            raise ApiError(422, "FIELD_INVALID", "matchMode 只能是 any / all", field="matchMode")
        if not isinstance(merged["sources"], list) or any(s not in ALLOWED_SOURCES for s in merged["sources"]):
            raise ApiError(422, "FIELD_INVALID", "sources 只能是 ccgp / yngp / cebpub", field="sources")
        if merged["keywords"] and not merged["sources"]:
            raise ApiError(422, "FIELD_INVALID", "有关键词时必须至少启用一个来源", field="sources")
        if merged["voice"] not in ("off", "device", "approved"):
            raise ApiError(422, "FIELD_INVALID", "voice 不合法", field="voice")
        conn.execute(
            "UPDATE preference SET keywords=?, extended=?, excluded=?, sources=?, match_mode=?, run_time=?,"
            " voice=?, ai=?, version=version+1 WHERE dept_id=?",
            (core.jsonb(merged["keywords"]), core.jsonb(merged["extended"]), core.jsonb(merged["excluded"]),
             core.jsonb(merged["sources"]), merged["matchMode"], merged["runTime"], merged["voice"],
             1 if merged["ai"] else 0, did))
        core.write_audit(conn, g.settings, actor=g.member["id"], dept=did, action="putPreferences",
                         object_id=did, request_id=g.request_id, result="ok",
                         delta_keys=list(data.keys()))
        row = conn.execute("SELECT * FROM preference WHERE dept_id=?", (did,)).fetchone()
        return jsonify(_pref_out(row))


@bp.get("/source-runs")
@require_auth
def source_runs():
    limit, _c = page_params(50)
    with g.db.read() as conn:
        dept = request.args.get("deptId") or (g.policy["writableDepts"] or [None])[0] or g.member["deptId"]
        if not policy.sees_dept(dept):
            raise core.not_found("部门")
        cond, args = ["dept_id=?"], [dept]
        if request.args.get("source"):
            cond.append("source=?")
            args.append(request.args["source"])
        rows = conn.execute(
            f"SELECT * FROM source_run WHERE {' AND '.join(cond)} ORDER BY started_at DESC LIMIT ?",
            (*args, limit)).fetchall()
        items = []
        for r in rows:
            item = {"id": r["id"], "batch": r["batch"], "source": r["source"], "status": r["status"],
                    "startedAt": r["started_at"], "fetched": r["fetched"], "matched": r["matched"],
                    "added": r["added"], "changed": r["changed"]}
            if r["err_code"]:
                item["errCode"] = r["err_code"]
            if r["finished_at"]:
                item["finishedAt"] = r["finished_at"]
            items.append(item)
        return jsonify({"items": items})


@bp.post("/source-runs")
@require_auth
def retry_source():
    idem_key()
    data = body()
    if not _manager_any():
        raise ApiError(403, "FORBIDDEN", "重采需要主管或管理员")
    with g.db.write() as conn:
        dept = dept_of(conn, data.get("deptId"))
        pref = _pref_row(conn, dept)
        sources = core.load(pref["sources"], [])
        if not sources:
            raise ApiError(409, "SOURCE_DISABLED", "本部门未启用任何来源，当前为手动提供线索模式")
        batch = f"retry-{core.new_id()[:10]}"
        for src in sources:
            conn.execute(
                "INSERT INTO source_run(id,dept_id,batch,source,status,started_at) VALUES (?,?,?,?,'queued',?)",
                (core.new_id("sr"), dept, batch, src, core.utc(g.now)))
            core.enqueue(conn, g.settings, dept=dept, recipient=g.member["id"], kind="source",
                         ref_id=batch, ref_version=1, slot=f"retry-{src}", due_at=core.utc(g.now),
                         payload={"source": src})
        core.write_audit(conn, g.settings, actor=g.member["id"], dept=dept, action="retrySource",
                         object_id=batch, request_id=g.request_id, result="ok")
    return jsonify({"batch": batch}), 202


# ---------------- F09 周报 ----------------


def _norm_week(week: str) -> str:
    """任意日期归一到所在周的周一。

    前端算默认值时很容易给出周日（比如 2026-12-20），严格报「week 必须是周一」
    只会让用户点开周报就看到一句技术错误，不如直接归一到那一周。
    """
    try:
        d = date.fromisoformat(week)
    except ValueError as exc:
        raise ApiError(422, "FIELD_INVALID", "week 必须是 YYYY-MM-DD", field="week") from exc
    return (d - timedelta(days=d.weekday())).isoformat()


def _week_bounds(week: str) -> tuple[datetime, datetime]:
    try:
        d = date.fromisoformat(week)
    except ValueError as exc:
        raise ApiError(422, "FIELD_INVALID", "week 必须是 YYYY-MM-DD", field="week") from exc
    if d.weekday() != 0:
        raise ApiError(422, "FIELD_INVALID", "week 必须是周一", field="week")
    start = datetime(d.year, d.month, d.day, tzinfo=core.TZ)
    return start.astimezone(core.timezone.utc), (start + timedelta(days=7)).astimezone(core.timezone.utc)


def build_weekly(conn, dept: str, week: str) -> dict:
    start, end = _week_bounds(week)
    rows = conn.execute("SELECT * FROM project WHERE dept_id=?", (dept,)).fetchall()
    effective = set()
    won = lost = 0
    items = []
    for r in rows:
        evs = conn.execute("SELECT * FROM event WHERE dept_id=? AND entity='project' AND entity_id=? AND at>=? AND at<?",
                           (dept, r["id"], core.utc(start), core.utc(end))).fetchall()
        acted = any(e["event_kind"] in ("state_changed", "edited", "claimed", "assigned") for e in evs)
        progressed = conn.execute(
            "SELECT 1 FROM activity WHERE project_id=? AND at>=? AND at<? AND void_at IS NULL LIMIT 1",
            (r["id"], core.utc(start), core.utc(end))).fetchone() is not None
        if r["owner_id"] and (acted or progressed):
            effective.add(r["id"])
            for e in evs:
                if e["event_kind"] == "state_changed":
                    payload = core.load(e["payload"], {})
                    if payload.get("to") == "won":
                        won += 1
                    elif payload.get("to") == "lost":
                        lost += 1
            items.append({"projectId": r["id"], "title": r["title"], "state": r["state"],
                          "ownerId": r["owner_id"] or None,
                          "summary": "；".join(sorted({e["event_kind"] for e in evs})) or "本周有实质进展"})
    open_plans = conn.execute("SELECT count(*) c FROM followup f JOIN account a ON a.id=f.account_id"
                              " WHERE a.dept_id=? AND f.state='open'", (dept,)).fetchone()["c"]
    overdue = 0
    for m in conn.execute("SELECT m.* FROM milestone m JOIN project p ON p.id=m.project_id"
                          " WHERE p.dept_id=? AND m.state='confirmed'", (dept,)).fetchall():
        due = core.parse_utc(m["due_at"])
        if due and due < g.now and due < end:
            overdue += 1
    snap = conn.execute("SELECT * FROM snapshot WHERE dept_id=? AND week=? ORDER BY rev DESC LIMIT 1",
                        (dept, week)).fetchone()
    base = {"week": week, "deptId": dept, "asOf": core.utc(g.now),
            "effectiveProjects": len(effective), "won": won, "lost": lost,
            "openFollowups": open_plans, "overdue": overdue, "items": items}
    if snap and core.parse_utc(snap["as_of"]) < start:
        stored = core.load(snap["data"], {})
        base.update(stored)
        base["rev"] = snap["rev"]
        base["asOf"] = snap["as_of"]
    else:
        base["rev"] = 0
    return base


@bp.get("/weekly")
@require_auth
def weekly():
    # 默认取本周周一：直接拿今天会撞「week 必须是周一」，用户点周报就报错
    week = _norm_week(request.args.get("week")
                      or (date.today() - timedelta(days=date.today().weekday())).isoformat())
    with g.db.read() as conn:
        dept = dept_of(conn, request.args.get("deptId"))
        data = build_weekly(conn, dept, week)
        conn.execute("INSERT OR IGNORE INTO snapshot(id,dept_id,week,rev,data,as_of) VALUES (?,?,?,?,?,?)",
                     (core.new_id("sn"), dept, week, 0, core.jsonb({k: v for k, v in data.items()
                                                                    if k not in ('deptId', 'week', 'rev', 'asOf')}),
                      core.utc(g.now))) if data["rev"] == 0 else None
        return jsonify(data)


@bp.get("/weekly/export")
@require_auth
def export_weekly():
    # 默认取本周周一：直接拿今天会撞「week 必须是周一」，用户点周报就报错
    week = _norm_week(request.args.get("week")
                      or (date.today() - timedelta(days=date.today().weekday())).isoformat())
    proj, _depts = policy.weekly_projection(g.db.connect(), g.member)
    # 经营查看只有脱敏汇总（M04：禁止导出）；导出要部门主管或账号管理
    if proj == "mine" or (proj == "company" and not g.policy["can"]["adminAll"] and not g.policy["depts"]):
        raise ApiError(403, "FORBIDDEN", "导出周报需要主管或管理员")
    with g.db.write() as conn:
        dept = dept_of(conn, request.args.get("deptId"))
        data = build_weekly(conn, dept, week)
        dept_row = conn.execute("SELECT name FROM dept WHERE id=?", (dept,)).fetchone()
        lines = [f"# {dept_row['name']} 周报 {week}（rev {data['rev']}）", "",
                 f"- 截至：{data['asOf']}", f"- 有效跟进项目：{data['effectiveProjects']}",
                 f"- 中标 / 未中：{data['won']} / {data['lost']}",
                 f"- 未结回访：{data['openFollowups']}", f"- 逾期硬节点：{data['overdue']}", "",
                 "| 项目 | 状态 | 本周摘要 |", "| --- | --- | --- |"]
        for it in data["items"]:
            title = it["title"].replace("|", "\\|").replace("\n", " ")
            summary = (it.get("summary") or "").replace("|", "\\|").replace("\n", " ")[:120]
            lines.append(f"| {title} | {it['state']} | {summary} |")
        core.write_audit(conn, g.settings, actor=g.member["id"], dept=dept, action="exportWeekly",
                         object_id=week, request_id=g.request_id, result="ok")
    filename = f"{dept_row['name']}-{week}-r{data['rev']}.md"
    ascii_name = f"weekly-{week}-r{data['rev']}.md"
    return Response("\n".join(lines), content_type="text/markdown; charset=utf-8",
                    headers={"Content-Disposition":
                             f"attachment; filename=\"{ascii_name}\"; "
                             f"filename*=UTF-8''{quote(filename)}"})


# ---------------- F10 审计与失败队列 ----------------


@bp.get("/audit")
@require_auth
def audit():
    if not _manager_any():
        raise ApiError(403, "FORBIDDEN", "审计日志仅主管与管理员可查")
    limit, _c = page_params(50)
    with g.db.read() as conn:
        cond, args = [], []
        if not g.policy["can"]["companyView"]:
            depts = policy.readable_depts(conn)
            cond.append("dept_id IN (" + ",".join("?" * len(depts)) + ")")
            args.extend(depts)
        if request.args.get("objectId"):
            cond.append("object_id=?")
            args.append(request.args["objectId"])
        if request.args.get("action"):
            cond.append("action=?")
            args.append(request.args["action"])
        where = f"WHERE {' AND '.join(cond)}" if cond else ""
        rows = conn.execute(f"SELECT * FROM audit {where} ORDER BY at DESC LIMIT ?", (*args, limit)).fetchall()
        return jsonify({"items": [{"at": r["at"], "action": r["action"], "objectId": r["object_id"],
                                   "result": r["result"], "actorId": r["actor_id"],
                                   "requestId": r["request_id"], "deltaKeys": r["delta_keys"]}
                                  for r in rows]})


@bp.get("/jobs")
@require_auth
def jobs():
    if not _manager_any():
        raise ApiError(403, "FORBIDDEN", "失败队列仅主管与管理员可查")
    limit, _c = page_params(50)
    with g.db.read() as conn:
        cond = ["state IN ('dead','pending','leased')"]
        args: list = []
        if not g.policy["can"]["companyView"]:
            depts = policy.readable_depts(conn)
            cond.append("dept_id IN (" + ",".join("?" * len(depts)) + ")")
            args.extend(depts)
        rows = conn.execute(
            f"SELECT * FROM outbox WHERE {' AND '.join(cond)} ORDER BY due_at LIMIT ?", (*args, limit)).fetchall()
        return jsonify({"items": [{"id": r["id"], "kind": r["kind"], "state": r["state"],
                                   "attempts": r["attempts"], "dueAt": r["due_at"],
                                   "refId": r["ref_id"], "lastError": r["last_error"]} for r in rows]})


@bp.post("/jobs/<jid>/retry")
@require_auth
def retry_job(jid: str):
    idem_key()
    data = body()
    reason = text_field(data, "reason", lo=2, hi=200, required=True)
    if not _manager_any():
        raise ApiError(403, "FORBIDDEN", "补偿需要主管或管理员")
    with g.db.write() as conn:
        row = conn.execute("SELECT * FROM outbox WHERE id=?", (jid,)).fetchone()
        if row is None:
            raise core.not_found("任务")
        if not policy.sees_dept(row["dept_id"]):
            raise core.not_found("任务")
        conn.execute("UPDATE outbox SET state='pending', attempts=0, lease_until=NULL, due_at=? WHERE id=?",
                     (core.utc(g.now), jid))
        core.write_audit(conn, g.settings, actor=g.member["id"], dept=row["dept_id"], action="retryJob",
                         object_id=jid, request_id=g.request_id, result="ok", delta_keys=["state"])
    return jsonify({"ok": True, "id": jid, "version": 1}), 202
