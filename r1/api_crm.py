"""F04 客户档案、联系人、电话查看、合并、时间线、回访计划。"""
from __future__ import annotations

from datetime import timedelta

from flask import Blueprint, g, jsonify, request

from . import core, policy
from .api_capture import account_out, account_relation, create_account, find_account, followup_out
from .app import body, idem_key, if_match, page_params, require_auth, text_field
from .core import ApiError

bp = Blueprint("crm_v1", __name__)


def _dept_guard(conn, dept_id: str) -> str:
    """R1.1：公司级必须指定部门；部门成员只能在自己可写部门内操作。"""
    writable = g.policy["writableDepts"]
    if dept_id:
        if g.policy["can"]["companyView"] or g.policy["can"]["adminAll"]:
            if conn.execute("SELECT 1 FROM dept WHERE id=?", (dept_id,)).fetchone() is None:
                raise core.not_found("部门")
            return dept_id
        if dept_id not in writable:
            raise core.not_found("部门")
        return dept_id
    if g.policy["can"]["companyView"] or g.policy["can"]["adminAll"]:
        raise ApiError(422, "FIELD_INVALID", "请指定部门", field="deptId")
    if not writable:
        raise ApiError(403, "FORBIDDEN", "你还没有可写部门的职责")
    if len(writable) == 1:
        return writable[0]
    raise ApiError(422, "FIELD_INVALID", "你有多个可写部门，请指定本次的部门", field="deptId")


def load_account(conn, aid: str):
    row = conn.execute("SELECT * FROM account WHERE id=?", (aid,)).fetchone()
    if row is None:
        raise core.not_found("客户")
    if not policy.sees_dept(row["dept_id"]):
        raise core.not_found("客户")
    return row


def can_edit_account(row) -> bool:
    """本部门主管，或有部门业务资格且为该客户负责人（单独负责项目不等于客户负责人）。"""
    return policy.can_edit_account(g.db.connect(), g.member, row)


def contact_out(settings, row) -> dict:
    out = {"id": row["id"], "version": row["version"], "display": row["display"]}
    if row["job"]:
        out["job"] = row["job"]
    phone = core.decrypt_phone(settings, row["phone_cipher"])
    if phone:
        out["phoneMasked"] = core.mask_phone(phone)
    return out


def _rollup(conn, row) -> dict:
    projects = conn.execute("SELECT * FROM project WHERE account_id=? ORDER BY updated_at DESC",
                            (row["id"],)).fetchall()
    won = [p for p in projects if p["state"] == "won"]
    won_fen = sum(p["won_fen"] or 0 for p in won)
    unknown = sum(1 for p in won if p["won_fen"] is None)
    last_contact = conn.execute(
        "SELECT max(at) m FROM activity WHERE account_id=? AND void_at IS NULL AND kind IN ('visit','contact')",
        (row["id"],)).fetchone()["m"]
    plan = conn.execute("SELECT * FROM followup WHERE account_id=? AND state='open' ORDER BY local_day, id LIMIT 1",
                        (row["id"],)).fetchone()
    contacts = conn.execute("SELECT * FROM contact WHERE account_id=? AND archived_at IS NULL ORDER BY display",
                            (row["id"],)).fetchall()
    out = account_out(conn, row)
    out["wonFen"] = won_fen
    out["unknownWonCount"] = unknown
    if last_contact:
        out["lastContactAt"] = last_contact
    out["projects"] = [{"id": p["id"], "title": p["title"], "state": p["state"], "amountFen": p["amount_fen"],
                        "wonFen": p["won_fen"], "updatedAt": p["updated_at"]} for p in projects]
    out["contacts"] = [contact_out(g.settings, c) for c in contacts]
    out["plan"] = followup_out(plan) if plan else None
    return out


@bp.get("/accounts")
@require_auth
def list_accounts():
    with g.db.read() as conn:
        dept = _dept_guard(conn, request.args.get("deptId"))
        limit, cursor = page_params()
        q = (request.args.get("q") or "").strip()
        scope = request.args.get("scope") or "all"
        cond = ["a.dept_id=?", "a.merged_into IS NULL", "a.archived_at IS NULL"]
        args: list = [dept]
        if scope == "mine":
            cond.append("a.owner_id=?")
            args.append(g.member["id"])
        elif scope == "followup":
            cond.append("a.id IN (SELECT account_id FROM followup WHERE state='open' AND owner_id=?)")
            args.append(g.member["id"])
        if q:
            esc = q.replace("%", "\\%").replace("_", "\\_")
            like = f"%{esc}%"
            cond.append("(a.name LIKE ? ESCAPE '\\' OR a.id IN (SELECT account_id FROM alias WHERE dept_id=?"
                        " AND norm LIKE ? ESCAPE '\\'))")
            args += [like, dept, like]
        cur = core.decode_cursor(g.settings, cursor, {"dept": dept, "q": q, "scope": scope})
        offset = int((cur or {}).get("offset", 0))
        rows = conn.execute(
            f"SELECT a.* FROM account a WHERE {' AND '.join(cond)} ORDER BY a.updated_at DESC, a.id LIMIT ? OFFSET ?",
            (*args, limit + 1, offset)).fetchall()
        more = len(rows) > limit
        rows = rows[:limit]
        items = []
        for r in rows:
            won = conn.execute(
                "SELECT sum(CASE WHEN state='won' THEN 1 ELSE 0 END) w, count(*) c,"
                " sum(CASE WHEN state='won' THEN coalesce(won_fen,0) ELSE 0 END) fen,"
                " sum(CASE WHEN state='won' AND won_fen IS NULL THEN 1 ELSE 0 END) unknown"
                " FROM project WHERE account_id=?", (r["id"],)).fetchone()
            item = account_out(conn, r)
            item["projectCount"] = won["c"]
            item["wonCount"] = won["w"] or 0
            item["wonFen"] = won["fen"] or 0
            item["unknownWonCount"] = won["unknown"] or 0
            plan = conn.execute("SELECT * FROM followup WHERE account_id=? AND state='open' ORDER BY local_day LIMIT 1",
                                (r["id"],)).fetchone()
            if plan:
                item["nextPlan"] = followup_out(plan)
            items.append(item)
        out = {"items": items}
        if more:
            out["nextCursor"] = core.encode_cursor(g.settings, {"dept": dept, "q": q, "scope": scope,
                                                               "offset": offset + limit})
        return jsonify(out)


@bp.get("/accounts/<aid>")
@require_auth
def get_account(aid: str):
    with g.db.read() as conn:
        row = load_account(conn, aid)
        out = _rollup(conn, row)
        plans = conn.execute("SELECT * FROM followup WHERE account_id=? ORDER BY local_day DESC LIMIT 20",
                             (aid,)).fetchall()
        out["followups"] = [followup_out(p) for p in plans]
        acts = conn.execute("SELECT * FROM activity WHERE account_id=? AND void_at IS NULL"
                            " ORDER BY at DESC LIMIT 50", (aid,)).fetchall()
        out["activities"] = [{"id": a["id"], "kind": a["kind"], "body": a["body"], "at": a["at"],
                              "projectId": a["project_id"]} for a in acts]
        return jsonify(out)


@bp.patch("/accounts/<aid>")
@require_auth
def edit_account(aid: str):
    version = if_match()
    idem_key()
    data = body()
    with g.db.write() as conn:
        row = load_account(conn, aid)
        if not can_edit_account(row):
            raise ApiError(403, "FORBIDDEN", "只能修改本人负责的客户")
        if row["merged_into"]:
            raise ApiError(409, "MERGED", "该客户已合并，不能再写")
        if row["version"] != version:
            raise ApiError(409, "VERSION_CONFLICT", "客户已被更新，请刷新后重试",
                           current_version=row["version"])
        sets, args, delta = [], [], []
        if "name" in data:
            name = text_field(data, "name", lo=1, hi=160, required=True)
            sets.append("name=?")
            args.append(name)
            sets.append("norm=?")
            args.append(core.norm_name(name))
            delta.append("name")
        if "note" in data:
            note = text_field(data, "note", lo=1, hi=2000)
            sets.append("note=?")
            args.append(note)
            delta.append("note")
        if "ownerId" in data:
            if not (g.policy["can"]["adminAll"] or policy.is_manager_of(row["dept_id"])):
                raise ApiError(403, "FORBIDDEN", "转交客户需要主管确认")
            owner = text_field(data, "ownerId", lo=1, hi=64, required=True)
            target = conn.execute("SELECT * FROM member WHERE id=?", (owner,)).fetchone()
            if target is None or not target["active"] or target["dept_id"] != row["dept_id"]:
                raise ApiError(422, "FIELD_INVALID", "客户负责人必须是同部门活动成员", field="ownerId")
            sets.append("owner_id=?")
            args.append(owner)
            conn.execute("UPDATE followup SET owner_id=?, version=version+1 WHERE account_id=? AND state='open'",
                         (owner, aid))
            delta.append("ownerId")
        if data.get("archived"):
            openp = conn.execute("SELECT count(*) c FROM followup WHERE account_id=? AND state='open'",
                                 (aid,)).fetchone()["c"]
            live = conn.execute("SELECT count(*) c FROM project WHERE account_id=? AND archived_at IS NULL"
                                " AND state NOT IN ('won','lost','dropped','cancelled')", (aid,)).fetchone()["c"]
            if openp or live:
                raise ApiError(409, "HAS_OPEN_WORK", "客户仍有未结回访或在跟项目，不能归档")
            sets.append("archived_at=?")
            args.append(core.utc(g.now))
            delta.append("archivedAt")
        if not sets:
            raise ApiError(422, "FIELD_INVALID", "没有可更新的字段")
        sets.append("version=version+1")
        sets.append("updated_at=?")
        args.append(core.utc(g.now))
        args.append(aid)
        try:
            conn.execute(f"UPDATE account SET {', '.join(sets)} WHERE id=?", args)
        except Exception as exc:
            raise ApiError(409, "DUPLICATE", "同部门已存在同名客户", field="name") from exc
        core.write_event(conn, g.settings, dept=row["dept_id"], actor=g.member["id"], entity="account",
                         entity_id=aid, kind="edited", version=version + 1, request_id=g.request_id,
                         payload={"keys": delta})
        core.write_audit(conn, g.settings, actor=g.member["id"], dept=row["dept_id"], action="editAccount",
                         object_id=aid, request_id=g.request_id, result="ok", delta_keys=delta)
        fresh = conn.execute("SELECT * FROM account WHERE id=?", (aid,)).fetchone()
        return jsonify(account_out(conn, fresh))


@bp.patch("/contacts/<ctid>")
@require_auth
def edit_contact(ctid: str):
    version = if_match()
    idem_key()
    data = body()
    with g.db.write() as conn:
        row = conn.execute("SELECT * FROM contact WHERE id=?", (ctid,)).fetchone()
        if row is None:
            raise core.not_found("联系人")
        acc = load_account(conn, row["account_id"])
        if not can_edit_account(acc):
            raise ApiError(403, "FORBIDDEN", "只能修改本人负责客户的联系人")
        if row["version"] != version:
            raise ApiError(409, "VERSION_CONFLICT", "联系人已被更新，请刷新",
                           current_version=row["version"])
        sets, args, delta = [], [], []
        if "display" in data:
            sets.append("display=?")
            args.append(text_field(data, "display", lo=1, hi=64, required=True))
            delta.append("display")
        if "job" in data:
            sets.append("job=?")
            args.append(text_field(data, "job", lo=1, hi=160))
            delta.append("job")
        if "phone" in data:
            phone = text_field(data, "phone", lo=5, hi=32)
            if phone and conn.execute("SELECT 1 FROM contact WHERE account_id=? AND phone_lookup=? AND id<>?",
                                      (row["account_id"], core.norm_phone(phone), ctid)).fetchone():
                raise ApiError(409, "DUPLICATE", "该客户下已有相同号码的联系人", field="phone")
            blob, lookup = (core.encrypt_phone(g.settings, core.norm_phone(phone)) if phone else (None, None))
            sets += ["phone_cipher=?", "phone_lookup=?"]
            args += [blob, lookup]
            delta.append("phone")
        if data.get("archived"):
            sets.append("archived_at=?")
            args.append(core.utc(g.now))
            delta.append("archivedAt")
        if not sets:
            raise ApiError(422, "FIELD_INVALID", "没有可更新的字段")
        sets.append("version=version+1")
        args.append(ctid)
        conn.execute(f"UPDATE contact SET {', '.join(sets)} WHERE id=?", args)
        conn.execute("UPDATE account SET version=version+1, updated_at=? WHERE id=?",
                     (core.utc(g.now), acc["id"]))
        core.write_audit(conn, g.settings, actor=g.member["id"], dept=acc["dept_id"],
                         action="editContact", object_id=ctid, request_id=g.request_id, result="ok",
                         delta_keys=delta)
        fresh = conn.execute("SELECT * FROM contact WHERE id=?", (ctid,)).fetchone()
        return jsonify(contact_out(g.settings, fresh))


@bp.post("/contacts/<ctid>/reveal")
@require_auth
def reveal_phone(ctid: str):
    idem_key()
    data = body()
    reason = text_field(data, "reason", lo=2, hi=200, required=True)
    with g.db.write() as conn:
        row = conn.execute("SELECT * FROM contact WHERE id=?", (ctid,)).fetchone()
        if row is None:
            raise core.not_found("联系人")
        acc = load_account(conn, row["account_id"])
        if not can_edit_account(acc):
            raise ApiError(403, "FORBIDDEN", "只有客户负责人、主管或管理员可查看完整电话")
        phone = core.decrypt_phone(g.settings, row["phone_cipher"])
        if not phone:
            raise ApiError(404, "NOT_FOUND", "该联系人没有登记电话")
        core.write_audit(conn, g.settings, actor=g.member["id"], dept=acc["dept_id"],
                         action="revealPhone", object_id=ctid, request_id=g.request_id, result="ok",
                         delta_keys=["phone"])
        return jsonify({"phone": phone, "reason": reason})


@bp.post("/accounts/<aid>/merge")
@require_auth
def merge_accounts(aid: str):
    version = if_match()
    idem_key()
    data = body()
    target_id = text_field(data, "targetId", lo=1, hi=64, required=True)
    target_version = data.get("targetVersion")
    if not (g.policy["can"]["adminAll"]
            or any("manager" in ds for ds in g.policy["depts"].values())):
        raise ApiError(403, "FORBIDDEN", "合并客户需要主管或管理员")
    with g.db.write() as conn:
        src = load_account(conn, aid)
        dst = load_account(conn, target_id)
        if src["id"] == dst["id"]:
            raise ApiError(422, "FIELD_INVALID", "不能与自身合并", field="targetId")
        if src["dept_id"] != dst["dept_id"]:
            raise ApiError(422, "FIELD_INVALID", "不能跨部门合并", field="targetId")
        if src["version"] != version:
            raise ApiError(409, "VERSION_CONFLICT", "来源客户已被更新，请刷新",
                           current_version=src["version"])
        if target_version and dst["version"] != target_version:
            raise ApiError(409, "VERSION_CONFLICT", "目标客户已被更新，请刷新",
                           current_version=dst["version"])
        if src["merged_into"] or dst["merged_into"]:
            raise ApiError(409, "MERGED", "存在已合并的档案，请先人工处理")
        dup = conn.execute("SELECT count(*) c FROM followup WHERE account_id IN (?,?) AND state='open'"
                           " GROUP BY owner_id HAVING c>1", (src["id"], dst["id"])).fetchall()
        if dup:
            raise ApiError(409, "PLAN_EXISTS", "两个档案存在同一负责人的未结回访，请先处理")
        now = core.utc(g.now)
        conn.execute("UPDATE project SET account_id=?, version=version+1 WHERE account_id=?", (dst["id"], src["id"]))
        conn.execute("UPDATE contact SET account_id=?, version=version+1 WHERE account_id=?", (dst["id"], src["id"]))
        conn.execute("UPDATE activity SET account_id=? WHERE account_id=?", (dst["id"], src["id"]))
        conn.execute("UPDATE followup SET account_id=?, version=version+1 WHERE account_id=?",
                     (dst["id"], src["id"]))
        conn.execute("INSERT OR IGNORE INTO alias(dept_id,norm,account_id,confirmed_by) VALUES (?,?,?,?)",
                     (src["dept_id"], src["norm"], dst["id"], g.member["id"]))
        conn.execute("UPDATE alias SET account_id=? WHERE account_id=?", (dst["id"], src["id"]))
        conn.execute("UPDATE account SET merged_into=?, archived_at=?, version=version+1 WHERE id=?",
                     (dst["id"], now, src["id"]))
        conn.execute("UPDATE account SET version=version+1, updated_at=? WHERE id=?", (now, dst["id"]))
        core.write_audit(conn, g.settings, actor=g.member["id"], dept=src["dept_id"], action="mergeAccounts",
                         object_id=src["id"], request_id=g.request_id, result="ok",
                         delta_keys=["mergedInto", "targetId"])
        fresh = conn.execute("SELECT * FROM account WHERE id=?", (dst["id"],)).fetchone()
        return jsonify(account_out(conn, fresh))


@bp.get("/activities")
@require_auth
def activities():
    with g.db.read() as conn:
        limit, cursor = page_params()
        pid = request.args.get("projectId")
        aid = request.args.get("accountId")
        if not pid and not aid:
            raise ApiError(422, "FIELD_INVALID", "需要 projectId 或 accountId")
        cond, args = ["void_at IS NULL"], []
        if pid:
            load_account  # 保持导入
            row = conn.execute("SELECT * FROM project WHERE id=?", (pid,)).fetchone()
            if row is None or not policy.can_view_project(conn, g.member, row):
                raise core.not_found("项目")
            cond.append("project_id=?")
            args.append(pid)
        if aid:
            acc = load_account(conn, aid)
            cond.append("account_id=?")
            args.append(acc["id"])
        offset = 0
        rows = conn.execute(
            f"SELECT * FROM activity WHERE {' AND '.join(cond)} ORDER BY at DESC, id LIMIT ? OFFSET ?",
            (*args, limit, offset)).fetchall()
        return jsonify({"items": [{"id": a["id"], "kind": a["kind"], "body": a["body"], "at": a["at"],
                                   "projectId": a["project_id"], "accountId": a["account_id"],
                                   "actorId": a["actor_id"]} for a in rows]})


@bp.get("/followups")
@require_auth
def list_followups():
    with g.db.read() as conn:
        limit, _cursor = page_params()
        day = request.args.get("day")
        owner = request.args.get("ownerId")
        cond, args = ["f.state='open'"], []
        if day:
            cond.append("f.local_day<=?")
            args.append(day)
        depts = policy.readable_depts(conn)
        if owner:
            if owner != g.member["id"] and not (g.policy["org"] or
                                                [d for d, ds in g.policy["depts"].items() if "manager" in ds]):
                raise ApiError(403, "FORBIDDEN", "只能查看自己的回访")
            cond.append("f.owner_id=?")
            args.append(owner)
        elif policy.is_plain_member():
            cond.append("f.owner_id=?")
            args.append(g.member["id"])
        if not g.policy["can"]["companyView"]:
            if not depts:
                raise ApiError(403, "FORBIDDEN", "没有可查看的部门")
            cond.append("a.dept_id IN (" + ",".join("?" * len(depts)) + ")")
            args.extend(depts)
        rows = conn.execute(
            f"SELECT f.* FROM followup f JOIN account a ON a.id=f.account_id WHERE {' AND '.join(cond)}"
            " ORDER BY f.local_day, f.id LIMIT ?", (*args, limit)).fetchall()
        return jsonify({"items": [followup_out(r) for r in rows]})


@bp.post("/accounts/<aid>/followups")
@require_auth
def add_followup(aid: str):
    version = if_match()
    idem_key()
    data = body()
    local_day = text_field(data, "localDay", lo=10, hi=10, required=True)
    period = text_field(data, "period", lo=1, hi=8, required=True)
    if period not in ("day", "am", "pm", "exact"):
        raise ApiError(422, "FIELD_INVALID", "period 不合法", field="period")
    summary = text_field(data, "summary", lo=1, hi=300, required=True)
    due_at = data.get("dueAt")
    if period == "exact" and not due_at:
        raise ApiError(422, "FIELD_INVALID", "约定时刻必须给出 dueAt", field="dueAt")
    with g.db.write() as conn:
        acc = load_account(conn, aid)
        if acc["version"] != version:
            raise ApiError(409, "VERSION_CONFLICT", "客户已被更新，请刷新", current_version=acc["version"])
        if acc["merged_into"]:
            raise ApiError(409, "MERGED", "该客户已合并，不能再建回访")
        exist = conn.execute("SELECT * FROM followup WHERE account_id=? AND owner_id=? AND state='open'",
                             (aid, g.member["id"])).fetchone()
        if exist:
            raise ApiError(409, "PLAN_EXISTS", "该客户已有未结回访，请改期或先完成",
                           current_version=exist["version"], candidates=[exist["id"]])
        fid = core.new_id("fu")
        try:
            conn.execute(
                "INSERT INTO followup(id,account_id,owner_id,local_day,period,due_at,summary,state,version)"
                " VALUES (?,?,?,?,?,?,?,'open',1)",
                (fid, aid, g.member["id"], local_day, period, due_at, summary))
        except Exception as exc:
            raise ApiError(409, "PLAN_EXISTS", "该客户已有未结回访") from exc
        conn.execute("UPDATE account SET version=version+1, updated_at=? WHERE id=?", (core.utc(g.now), aid))
        core.enqueue(conn, g.settings, dept=acc["dept_id"], recipient=g.member["id"], kind="followup",
                     ref_id=fid, ref_version=1, slot="plan", due_at=due_at or core.utc(g.now),
                     payload={"summary": summary})
        core.write_audit(conn, g.settings, actor=g.member["id"], dept=acc["dept_id"], action="addFollowup",
                         object_id=fid, request_id=g.request_id, result="ok")
        row = conn.execute("SELECT * FROM followup WHERE id=?", (fid,)).fetchone()
        return jsonify(followup_out(row)), 201


@bp.patch("/followups/<fid>")
@require_auth
def edit_plan(fid: str):
    version = if_match()
    idem_key()
    data = body()
    action = text_field(data, "action", lo=1, hi=16, required=True)
    with g.db.write() as conn:
        row = conn.execute("SELECT * FROM followup WHERE id=?", (fid,)).fetchone()
        if row is None:
            raise core.not_found("回访")
        acc = load_account(conn, row["account_id"])
        if row["owner_id"] != g.member["id"] and not policy.is_manager_of(acc["dept_id"]) \
                and not g.policy["can"]["adminAll"]:
            raise ApiError(403, "FORBIDDEN", "只能处理自己的回访")
        if row["version"] != version:
            raise ApiError(409, "VERSION_CONFLICT", "回访已被更新，请刷新", current_version=row["version"])
        if row["state"] != "open":
            raise ApiError(409, "EXPIRED", "该回访已结束")
        now = core.utc(g.now)
        if action == "complete":
            body_text = text_field(data, "summary", lo=1, hi=300) or row["summary"]
            conn.execute("UPDATE followup SET state='done', version=version+1 WHERE id=?", (fid,))
            conn.execute("INSERT INTO activity(id,project_id,account_id,actor_id,kind,body,at,request_id)"
                         " VALUES (?,?,?,?,?,?,?,?)",
                         (core.new_id("ac"), row["project_id"], row["account_id"], g.member["id"], "visit",
                          body_text[:2000], now, g.request_id))
            conn.execute("UPDATE account SET version=version+1, updated_at=? WHERE id=?",
                         (now, row["account_id"]))
            nxt = data.get("next")
            if nxt:
                nid = core.new_id("fu")
                conn.execute(
                    "INSERT INTO followup(id,account_id,project_id,owner_id,local_day,period,due_at,summary,state,version)"
                    " VALUES (?,?,?,?,?,?,?,?,'open',1)",
                    (nid, row["account_id"], row["project_id"], row["owner_id"], nxt.get("localDay"),
                     nxt.get("period") or "day", nxt.get("dueAt"), (nxt.get("summary") or "回访")[:300]))
                data["followupId"] = nid
        elif action == "cancel":
            conn.execute("UPDATE followup SET state='cancelled', version=version+1 WHERE id=?", (fid,))
        elif action == "reschedule":
            local_day = text_field(data, "localDay", lo=10, hi=10, required=True)
            period = text_field(data, "period", lo=1, hi=8) or row["period"]
            conn.execute("UPDATE followup SET local_day=?, period=?, due_at=?, version=version+1 WHERE id=?",
                         (local_day, period, data.get("dueAt") if period == "exact" else None, fid))
        elif action == "transfer":
            if not (g.policy["can"]["adminAll"] or policy.is_manager_of(acc["dept_id"])):
                raise ApiError(403, "FORBIDDEN", "改派他人需要主管确认")
            owner = text_field(data, "ownerId", lo=1, hi=64, required=True)
            target = conn.execute("SELECT * FROM member WHERE id=?", (owner,)).fetchone()
            if target is None or not target["active"] or target["dept_id"] != acc["dept_id"]:
                raise ApiError(422, "FIELD_INVALID", "接收人必须是同部门活动成员", field="ownerId")
            if conn.execute("SELECT 1 FROM followup WHERE account_id=? AND owner_id=? AND state='open'",
                            (row["account_id"], owner)).fetchone():
                raise ApiError(409, "PLAN_EXISTS", "接收人在该客户下已有未结回访")
            conn.execute("UPDATE followup SET owner_id=?, version=version+1 WHERE id=?", (owner, fid))
        else:
            raise ApiError(422, "FIELD_INVALID", "action 不合法", field="action")
        conn.execute("UPDATE outbox SET state='cancelled' WHERE ref_id=? AND state='pending'", (fid,))
        core.write_audit(conn, g.settings, actor=g.member["id"], dept=acc["dept_id"], action="editPlan",
                         object_id=fid, request_id=g.request_id, result="ok", delta_keys=["state"])
        fresh = conn.execute("SELECT * FROM followup WHERE id=?", (fid,)).fetchone()
        out = followup_out(fresh)
        if data.get("followupId"):
            out["nextFollowupId"] = data["followupId"]
        return jsonify(out)
