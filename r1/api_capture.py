"""F03 一次口述到一次保存：草稿解析、幂等提交、限时撤销、丢弃。"""
from __future__ import annotations

import secrets
from datetime import date, datetime, timedelta

from flask import Blueprint, g, jsonify, request

from . import ai_extract, asr, core, rules
from .app import (body, dept_of, idem_key, if_match, require_auth, text_field)
from .api_projects import load_project, milestone_out, project_out
import re

from .core import ApiError

bp = Blueprint("capture_v1", __name__)

def node_due(node: dict) -> str | None:
    """把候选节点落成具体时刻：有明确时刻用它，只有日期就补当天 09:00（本地时区）。

    原先只有「1月8日 9:30」这种带时刻的才写 due_at，「1月8日报名」会变成无日期节点，
    导致「今天要做」「逾期」两侧都看不到它——这是移动端录入最主要的场景。
    """
    if node.get("dueAt"):
        return node["dueAt"]
    raw = node.get("dateDay")
    if not raw:
        return None
    try:
        d = date.fromisoformat(str(raw)[:10])
    except ValueError:
        return None
    return core.utc(datetime(d.year, d.month, d.day, 9, 0, tzinfo=core.TZ))


DRAFT_MINUTES = 15
UNDO_SECONDS = 10


# ---------------- 客户辅助 ----------------


def find_account(conn, dept: str, name: str):
    n = core.norm_name(name)
    if not n:
        return None
    return conn.execute("SELECT * FROM account WHERE dept_id=? AND norm=? AND archived_at IS NULL"
                        " AND merged_into IS NULL ORDER BY discriminator LIMIT 1", (dept, n)).fetchone()


def similar_accounts(conn, dept: str, name: str, limit: int = 5) -> list:
    n = core.norm_name(name)
    rows = conn.execute("SELECT * FROM account WHERE dept_id=? AND archived_at IS NULL AND merged_into IS NULL",
                        (dept,)).fetchall()
    hits = []
    for r in rows:
        if r["norm"] == n:
            hits.append((r, 1.0))
            continue
        if n and (n in r["norm"] or r["norm"] in n) and min(len(n), len(r["norm"])) >= 4:
            hits.append((r, 0.8))
        else:
            alias = conn.execute("SELECT 1 FROM alias WHERE dept_id=? AND norm=? AND account_id=?",
                                 (dept, n, r["id"])).fetchone()
            if alias:
                hits.append((r, 0.9))
    hits.sort(key=lambda x: (-x[1], x[0]["name"]))
    return hits[:limit]


def account_out(conn, row) -> dict:
    out = {"id": row["id"], "version": row["version"], "deptId": row["dept_id"], "name": row["name"],
           "ownerId": row["owner_id"], "updatedAt": row["updated_at"],
           "relation": account_relation(conn, row)}
    if row["note"]:
        out["note"] = row["note"]
    if row["discriminator"]:
        out["discriminator"] = row["discriminator"]
    if row["merged_into"]:
        out["mergedInto"] = row["merged_into"]
    if row["archived_at"]:
        out["archivedAt"] = row["archived_at"]
    return out


def account_relation(conn, row) -> str:
    stats = conn.execute(
        "SELECT sum(CASE WHEN state='won' THEN 1 ELSE 0 END) won, count(*) total FROM project"
        " WHERE account_id=? AND archived_at IS NULL", (row["id"],)).fetchone()
    if stats["won"]:
        return "partner"
    if stats["total"]:
        return "active"
    return "potential"


def create_account(conn, dept: str, name: str, owner: str, *, discriminator: str = "") -> str:
    aid = core.new_id("ac")
    now = core.utc(g.now)
    conn.execute("INSERT INTO account(id,dept_id,owner_id,name,norm,discriminator,created_at,updated_at)"
                 " VALUES (?,?,?,?,?,?,?,?)",
                 (aid, dept, owner, name[:160], core.norm_name(name), discriminator, now, now))
    core.write_event(conn, g.settings, dept=dept, actor=owner, entity="account", entity_id=aid,
                     kind="created", version=1, request_id=g.request_id, payload={"name": name})
    core.write_audit(conn, g.settings, actor=owner, dept=dept, action="createAccount", object_id=aid,
                     request_id=g.request_id, result="ok", delta_keys=["name"])
    return aid


def touch_account(conn, aid: str) -> None:
    conn.execute("UPDATE account SET version=version+1, updated_at=? WHERE id=?", (core.utc(g.now), aid))


# ---------------- 草稿 ----------------


def _draft_out(conn, row) -> dict:
    fields = core.load(row["fields"], {})
    preview = {
        "id": row["id"], "version": row["version"], "expiresAt": row["expires_at"],
        "fields": fields.get("data", {}), "evidence": fields.get("evidence", []),
        "issues": fields.get("issues", []), "accountCandidates": [], "projectCandidates": [],
    }
    name = (fields.get("data") or {}).get("accountName")
    if name:
        preview["accountCandidates"] = [account_out(conn, r) for r, _s in
                                        similar_accounts(conn, row["dept_id"], name)]
    for cand in fields.get("duplicates", []):
        p = conn.execute("SELECT * FROM project WHERE id=?", (cand,)).fetchone()
        if p:
            preview["projectCandidates"].append(project_out(conn, p, with_next=False))
    plan = conn.execute("SELECT * FROM followup WHERE author_id_hint IS NULL AND 0").fetchone() if False else None
    account = fields.get("accountId") or row["account_id"]
    if account:
        plan = conn.execute("SELECT * FROM followup WHERE account_id=? AND owner_id=? AND state='open'",
                            (account, g.member["id"])).fetchone()
    if plan:
        preview["existingPlan"] = followup_out(plan)
    return preview


def followup_out(row) -> dict:
    out = {"id": row["id"], "version": row["version"], "accountId": row["account_id"],
           "ownerId": row["owner_id"], "localDay": row["local_day"], "period": row["period"],
           "summary": row["summary"], "state": row["state"]}
    if row["due_at"]:
        out["dueAt"] = row["due_at"]
    if row["project_id"]:
        out["projectId"] = row["project_id"]
    return out


@bp.post("/captures")
@require_auth
def parse_capture():
    idem_key()
    data = body()
    mode = text_field(data, "mode", lo=1, hi=16, required=True)
    if mode not in ("lead", "account", "contact", "visit", "progress"):
        raise ApiError(422, "FIELD_INVALID", "mode 不合法", field="mode")
    raw = text_field(data, "rawText", lo=1, hi=20000, required=True)
    channel = text_field(data, "channel", lo=1, hi=16) or "text"
    if channel not in ("text", "device", "approved"):
        raise ApiError(422, "FIELD_INVALID", "channel 不合法", field="channel")
    if channel == "approved":
        if not data.get("consentAt"):
            raise ApiError(422, "FIELD_INVALID", "使用授权转写必须带本次同意时间", field="consentAt")
        if not data.get("transcriptionId"):
            raise ApiError(422, "FIELD_INVALID", "缺少转写结果引用", field="transcriptionId")
    account_id = text_field(data, "accountId", lo=1, hi=64)
    project_id = text_field(data, "projectId", lo=1, hi=64)
    st = g.settings
    with g.db.write() as conn:
        dept = dept_of(conn, data.get("deptId"))
        if project_id:
            load_project(conn, project_id)
        if account_id:
            a = conn.execute("SELECT * FROM account WHERE id=? AND dept_id=?", (account_id, dept)).fetchone()
            if a is None:
                raise core.not_found("客户")
        norm, _mapping = rules.normalize(raw)
        fields, ev, issues = rules.extract(norm, g.now, mode=mode)
        # DeepSeek 语义补全：只补规则没拿到的字段，日期金额仍以规则为准；
        # 未配置 Key 或模型异常时静默降级，不影响录入。
        fields, issues, _ai_used = ai_extract.enrich(norm, mode, fields, issues, g.now)
        if mode == "account":
            fields.pop("milestones", None)
            fields.pop("title", None)
        if mode == "progress":
            fields = {"body": norm[:2000]}
            if account_id:
                fields["accountName"] = conn.execute("SELECT name FROM account WHERE id=?",
                                                     (account_id,)).fetchone()["name"]
            issues = []
        if mode == "visit":
            fields.pop("milestones", None)
            fields.pop("title", None)
            if not account_id:
                issues.append("MISSING_ACCOUNT")
        if mode == "contact":
            if not account_id:
                issues.append("MISSING_ACCOUNT")
            fields = {k: v for k, v in fields.items() if k in ("contactName", "job", "phone")}
            if not fields.get("contactName"):
                issues.append("CONTACT_CHOICE")
        duplicates: list[str] = []
        if mode in ("lead", "progress") and fields.get("title"):
            pool = conn.execute(
                "SELECT * FROM project WHERE dept_id=? AND archived_at IS NULL"
                " AND updated_at>=? AND (code IS NOT NULL OR dedupe_key IS NOT NULL)",
                (dept, core.utc(g.now - timedelta(days=90)))).fetchall()
            for p in pool:
                if fields.get("code") and p["code"] == fields["code"]:
                    duplicates.append(p["id"])
                elif account_id and p["account_id"] == account_id and p["dedupe_key"] and \
                        p["dedupe_key"] == core.norm_name(fields["title"]):
                    duplicates.append(p["id"])
            if duplicates:
                issues.append("DUPLICATE_PROJECT")
        cid = core.new_id("cp")
        expires = g.now + timedelta(minutes=DRAFT_MINUTES)
        payload = {"data": fields, "evidence": ev, "issues": issues, "duplicates": duplicates,
                   "accountId": account_id, "projectId": project_id}
        conn.execute(
            "INSERT INTO capture(id,author_id,dept_id,mode,raw_text,fields,provider,consent_at,project_id,"
            "account_id,state,created_at,expires_at,version) VALUES (?,?,?,?,?,?,?,?,?,?,'draft',?,?,1)",
            (cid, g.member["id"], dept, mode, raw, core.jsonb(payload), channel,
             data.get("consentAt"), project_id, account_id, core.utc(g.now), core.utc(expires)))
        core.write_audit(conn, st, actor=g.member["id"], dept=dept, action="parseCapture",
                         object_id=cid, request_id=g.request_id, result="ok")
        row = conn.execute("SELECT * FROM capture WHERE id=?", (cid,)).fetchone()
        return jsonify(_draft_out(conn, row)), 201


def _load_capture(conn, cid: str):
    row = conn.execute("SELECT * FROM capture WHERE id=?", (cid,)).fetchone()
    if row is None or row["author_id"] != g.member["id"]:
        raise core.not_found("草稿")
    return row


@bp.post("/captures/<cid>/commit")
@require_auth
def commit_capture(cid: str):
    version = if_match()
    key = idem_key()
    data = body()
    st = g.settings
    digest = core.canonical_body(data, request.headers.get("If-Match"))
    with g.db.write() as conn:
        cached = core.idem_check(conn, st, g.member["id"], "commitCapture", key, digest)
        if cached:
            return jsonify(cached["reply"]), cached["status"]
        row = _load_capture(conn, cid)
        if row["state"] != "draft":
            if row["state"] == "undone":
                raise ApiError(410, "UNDONE", "该草稿已撤销，请重新发起")
            raise ApiError(410, "EXPIRED", "草稿已提交或过期，请用页面文本重新生成")
        if core.parse_utc(row["expires_at"]) < g.now:
            conn.execute("UPDATE capture SET state='expired' WHERE id=?", (cid,))
            raise ApiError(410, "EXPIRED", "草稿已过期，请重新生成")
        if row["version"] != version:
            raise ApiError(409, "VERSION_CONFLICT", "草稿已被修改，请刷新后重试",
                           current_version=row["version"])
        stored = core.load(row["fields"], {})
        fields = dict(stored.get("data") or {})
        for k in data.get("clear") or []:
            if k in fields and k not in ("title",):
                fields.pop(k, None)
        for k, v in (data.get("fields") or {}).items():
            if v is not None:
                fields[k] = v
        dept = row["dept_id"]
        mode = row["mode"]

        project_id = stored.get("projectId")
        account_id = stored.get("accountId")
        duplicates = stored.get("duplicates") or []

        # 项目模式重复处理
        if project_id and mode in ("lead",):
            raise ApiError(422, "FIELD_INVALID", "线索模式不接受既有项目")
        if duplicates and mode == "lead":
            action = data.get("duplicate")
            if action not in ("new_lot", "append"):
                raise ApiError(409, "DUPLICATE_PROJECT", "疑似重复项目，请选择追加进展或另建标包",
                               candidates=duplicates)
            dup_id = data.get("duplicateId") or duplicates[0]
            if dup_id not in duplicates:
                raise ApiError(404, "NOT_FOUND", "候选项目不存在或无权访问")
            if action == "append":
                body_text = fields.get("body") or row["raw_text"]
                act_id = core.new_id("ac")
                target = conn.execute("SELECT * FROM project WHERE id=?", (dup_id,)).fetchone()
                conn.execute("INSERT INTO activity(id,project_id,account_id,actor_id,kind,body,at,request_id)"
                             " VALUES (?,?,?,?,?,?,?,?)",
                             (act_id, dup_id, target["account_id"], g.member["id"], "progress",
                              body_text[:2000], core.utc(g.now), g.request_id))
                conn.execute("UPDATE project SET version=version+1, updated_at=? WHERE id=?",
                             (core.utc(g.now), dup_id))
                receipt = {"captureId": cid, "version": row["version"] + 1, "activityId": act_id,
                           "undoUntil": core.utc(g.now + timedelta(seconds=UNDO_SECONDS)),
                           "projectId": dup_id, "warning": "APPENDED_EXISTING"}
                if target["account_id"]:
                    receipt["accountId"] = target["account_id"]
                _finish_capture(conn, row, receipt, snapshot={"project": dup_id, "activity": act_id,
                                                              "activities": [act_id], "created": []})
                core.idem_store(conn, st, g.member["id"], "commitCapture", key, digest, 200, receipt)
                return jsonify(receipt)
            # new_lot：必须给不同 lot
            lot = fields.get("lot")
            target = conn.execute("SELECT * FROM project WHERE id=?", (dup_id,)).fetchone()
            if not lot or (target["lot"] and core.norm_name(lot) == core.norm_name(target["lot"])):
                raise ApiError(422, "FIELD_INVALID", "另建标包必须填写与已有项目不同的包号", field="lot")

        created: list[tuple[str, str]] = []

        # 1. 客户
        account_action = data.get("accountAction")
        if mode in ("lead", "account", "visit", "contact") and fields.get("accountName"):
            name = fields["accountName"]
            existing = find_account(conn, dept, name)
            if account_action == "create":
                disc = text_field(data, "discriminator", lo=1, hi=64) or ""
                if existing and not disc:
                    raise ApiError(422, "FIELD_INVALID", "同名客户已存在，需给出区分词", field="discriminator")
                account_id = create_account(conn, dept, name, g.member["id"], discriminator=disc)
                created.append(("account", account_id))
            elif account_action == "link" or (existing and not account_action):
                if account_action == "link":
                    target = data.get("accountId") or (existing["id"] if existing else None)
                    acc = conn.execute("SELECT * FROM account WHERE id=? AND dept_id=?",
                                       (target, dept)).fetchone()
                    if acc is None:
                        raise ApiError(404, "NOT_FOUND", "客户不存在或无权访问")
                    if data.get("accountVersion") and acc["version"] != data["accountVersion"]:
                        raise ApiError(409, "VERSION_CONFLICT", "客户已被更新，请刷新后重选",
                                       current_version=acc["version"])
                    account_id = acc["id"]
                else:
                    account_id = existing["id"]
                if data.get("saveAlias") and existing:
                    try:
                        conn.execute("INSERT OR IGNORE INTO alias(dept_id,norm,account_id,confirmed_by)"
                                     " VALUES (?,?,?,?)", (dept, core.norm_name(name), account_id,
                                                           g.member["id"]))
                    except Exception:
                        pass
            elif account_action == "skip":
                account_id = None
            else:
                cands = [r["id"] for r, s in similar_accounts(conn, dept, name) if s >= 0.8]
                if cands and not existing:
                    raise ApiError(409, "AMBIGUOUS_ACCOUNT", "存在相近客户，请选择关联、新建或仅存线索",
                                   candidates=cands)
                if account_id is None:
                    account_id = create_account(conn, dept, name, g.member["id"])
                    created.append(("account", account_id))
            if account_id:
                fields["accountName"] = conn.execute("SELECT name FROM account WHERE id=?",
                                                     (account_id,)).fetchone()["name"]

        # 2. 联系人
        contact_id = data.get("contactId")
        if mode in ("lead", "contact", "visit") and fields.get("contactName") and account_id:
            if fields.get("contactName"):
                exist_c = conn.execute("SELECT * FROM contact WHERE account_id=? AND display=? AND archived_at IS NULL",
                                       (account_id, fields["contactName"])).fetchone()
                phone = fields.get("phone")
                if exist_c and data.get("confirmContact"):
                    contact_id = exist_c["id"]
                    if phone and not exist_c["phone_cipher"]:
                        blob, lookup = core.encrypt_phone(st, core.norm_phone(phone))
                        conn.execute("UPDATE contact SET phone_cipher=?, phone_lookup=?, version=version+1"
                                     " WHERE id=?", (blob, lookup, exist_c["id"]))
                        created.append(("contact_phone", exist_c["id"]))
                elif exist_c and not data.get("confirmContact"):
                    contact_id = exist_c["id"]
                elif not exist_c:
                    contact_id = core.new_id("ct")
                    blob = lookup = None
                    if phone:
                        blob, lookup = core.encrypt_phone(st, core.norm_phone(phone))
                    try:
                        conn.execute("INSERT INTO contact(id,account_id,display,job,phone_cipher,phone_lookup,version)"
                                     " VALUES (?,?,?,?,?,?,1)",
                                     (contact_id, account_id, fields["contactName"][:64],
                                      (fields.get("job") or None), blob, lookup))
                        created.append(("contact", contact_id))
                    except Exception:
                        contact_id = None

        # 3. 项目
        created_project = False
        if mode == "lead":
            # 护栏：语音没听清、只有口水话时不能存成一条垃圾线索
            _title = (fields.get("title") or "").strip()
            _substance = (fields.get("amountFen") or fields.get("milestones") or fields.get("accountName")
                          or fields.get("contactName") or fields.get("requirements"))
            _filler = re.sub(r"[嗯额啊哦呃唔那个就是这样的然后嘛呢吧\W_]+", "", _title)
            if len(_filler) < 4 and not _substance:
                raise ApiError(422, "NEED_DETAIL", "这段没听清具体内容，请补充单位或事由再说一遍",
                               field="rawText")
            project_id = core.new_id("pj")
            title = (_title or "待补标题")[:200]
            conn.execute(
                "INSERT INTO project(id,dept_id,owner_id,account_id,title,buyer_raw,lot,code,region,amount_fen,"
                "amount_raw,requirements,origin,kind,state,verification,source_url,dedupe_key,created_at,updated_at,version)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,'manual','lead','open','pending',?,?,?,?,1)",
                (project_id, dept, None, account_id, title, fields.get("buyerRaw") or fields.get("accountName"),
                 fields.get("lot"), fields.get("code"), fields.get("region"), fields.get("amountFen"),
                 fields.get("amountRaw"), fields.get("requirements"), fields.get("sourceUrl"),
                 core.norm_name(title), core.utc(g.now), core.utc(g.now)))
            created_project = True
            created.append(("project", project_id))
            for node in fields.get("milestones") or []:
                mid = core.new_id("ms")
                conn.execute(
                    "INSERT INTO milestone(id,project_id,kind,due_at,raw_phrase,state,version)"
                    " VALUES (?,?,?,?,?,'candidate',1)",
                    (mid, project_id, node.get("kind") or "other", node_due(node),
                     (node.get("rawPhrase") or "原文未给时间")[:500]))
                created.append(("milestone", mid))

        # 4. 回访
        followup_id = None
        plan = fields.get("followup")
        if plan and account_id:
            existing_plan = conn.execute("SELECT * FROM followup WHERE account_id=? AND owner_id=? AND state='open'",
                                         (account_id, g.member["id"])).fetchone()
            if existing_plan:
                action = data.get("planAction") or "keep"
                if action == "replace":
                    if data.get("planVersion") and existing_plan["version"] != data["planVersion"]:
                        raise ApiError(409, "VERSION_CONFLICT", "回访计划已被修改，请刷新",
                                       current_version=existing_plan["version"])
                    conn.execute("UPDATE followup SET state='cancelled', version=version+1 WHERE id=?",
                                 (existing_plan["id"],))
                    created.append(("plan_cancel", existing_plan["id"]))
                    followup_id = _new_plan(conn, account_id, project_id, plan)
                    created.append(("followup", followup_id))
                else:
                    followup_id = existing_plan["id"]
            else:
                followup_id = _new_plan(conn, account_id, project_id, plan)
                created.append(("followup", followup_id))

        # 5. 活动
        body_text = fields.get("body") or row["raw_text"]
        act_id = core.new_id("ac")
        kind = {"lead": "progress", "account": "note", "contact": "contact", "visit": "visit",
                "progress": "progress"}[mode]
        conn.execute("INSERT INTO activity(id,project_id,account_id,contact_id,actor_id,kind,body,at,request_id)"
                     " VALUES (?,?,?,?,?,?,?,?,?)",
                     (act_id, project_id, account_id, contact_id, g.member["id"], kind,
                      body_text[:2000], core.utc(g.now), g.request_id))
        created.append(("activity", act_id))
        if mode == "visit" and account_id:
            conn.execute("UPDATE account SET version=version+1, updated_at=? WHERE id=?",
                         (core.utc(g.now), account_id))
        if project_id:
            conn.execute("UPDATE project SET version=version+1, updated_at=? WHERE id=?", (core.utc(g.now), project_id))

        receipt = {"captureId": cid, "version": row["version"] + 1, "activityId": act_id,
                   "undoUntil": core.utc(g.now + timedelta(seconds=UNDO_SECONDS))}
        if account_id:
            receipt["accountId"] = account_id
        if project_id:
            receipt["projectId"] = project_id
        if contact_id:
            receipt["contactId"] = contact_id
        if followup_id:
            receipt["followupId"] = followup_id
        issues = stored.get("issues") or []
        if not account_id and mode != "progress":
            receipt["warning"] = "NO_ACCOUNT"
        elif followup_id and plan and data.get("planAction") in (None, "keep"):
            receipt["warning"] = "PLAN_KEPT"
        elif "DUPLICATE_PROJECT" in issues and not duplicates:
            receipt["warning"] = "SOURCE_UNVERIFIED"
        _finish_capture(conn, row, receipt, snapshot={"created": created, "activity": act_id,
                                                     "project": project_id, "account": account_id})
        core.idem_store(conn, st, g.member["id"], "commitCapture", key, digest, 200, receipt)
        return jsonify(receipt)


def _new_plan(conn, account_id: str, project_id: str | None, plan: dict) -> str:
    fid = core.new_id("fu")
    period = plan.get("period") or "day"
    if period not in ("day", "am", "pm", "exact"):
        period = "day"
    due = plan.get("dueAt")
    if period == "exact" and not due:
        raise ApiError(422, "FIELD_INVALID", "约定时刻必须给出时间", field="followup.dueAt")
    if period != "exact":
        due = None
    conn.execute(
        "INSERT INTO followup(id,account_id,project_id,owner_id,local_day,period,due_at,summary,state,version)"
        " VALUES (?,?,?,?,?,?,?,?,'open',1)",
        (fid, account_id, project_id, g.member["id"], plan.get("localDay") or core.local_day(g.now),
         period, due, (plan.get("summary") or "回访")[:300]))
    core.enqueue(conn, g.settings, dept=g.member["deptId"], recipient=g.member["id"], kind="followup",
                 ref_id=fid, ref_version=1, slot="plan", due_at=due or core.utc(g.now),
                 payload={"summary": plan.get("summary") or "回访"})
    return fid


def _encrypt_snapshot(settings, data: dict) -> bytes:
    raw = core.jsonb(data).encode()
    key = settings.phone_key
    stream = b"".join(hashlib_sha(key, i) for i in range((len(raw) // 32) + 1))
    return bytes(a ^ b for a, b in zip(raw, stream))


def hashlib_sha(key: bytes, i: int) -> bytes:
    import hashlib

    return hashlib.sha256(key + bytes([i])).digest()


def _decrypt_snapshot(settings, blob: bytes | None) -> dict:
    if not blob:
        return {}
    key = settings.phone_key
    stream = b"".join(hashlib_sha(key, i) for i in range((len(blob) // 32) + 1))
    raw = bytes(a ^ b for a, b in zip(blob, stream))
    return core.load(raw.decode(errors="replace"), {})


CREATE_TABLES = {"account": "account", "contact": "contact", "project": "project",
                 "milestone": "milestone", "followup": "followup"}


def _finish_capture(conn, row, receipt: dict, snapshot: dict) -> None:
    st = g.settings
    versions = {}
    for kind, oid in snapshot.get("created", []):
        table = CREATE_TABLES.get(kind)
        if not table:
            continue
        cur = conn.execute(f"SELECT version FROM {table} WHERE id=?", (oid,)).fetchone()
        if cur:
            versions[f"{kind}:{oid}"] = cur["version"]
    snapshot["versions"] = versions
    conn.execute(
        "UPDATE capture SET state='saved', project_id=?, account_id=?, version=version+1,"
        " undo_until=?, undo_cipher=? WHERE id=?",
        (receipt.get("projectId"), receipt.get("accountId"), receipt["undoUntil"],
         _encrypt_snapshot(st, snapshot), row["id"]))
    core.write_event(conn, st, dept=row["dept_id"], actor=g.member["id"], entity="capture",
                     entity_id=row["id"], kind="saved", version=row["version"] + 1,
                     request_id=g.request_id, payload={"mode": row["mode"]})
    core.write_audit(conn, st, actor=g.member["id"], dept=row["dept_id"], action="commitCapture",
                     object_id=row["id"], request_id=g.request_id, result="ok",
                     delta_keys=list(receipt.keys()))


@bp.post("/captures/<cid>/undo")
@require_auth
def undo_capture(cid: str):
    version = if_match()
    idem_key()
    st = g.settings
    with g.db.write() as conn:
        row = _load_capture(conn, cid)
        if row["state"] == "undone":
            raise ApiError(410, "UNDONE", "该次保存已撤销")
        if row["state"] != "saved":
            raise ApiError(410, "EXPIRED", "该草稿没有可撤销的保存")
        if row["version"] != version:
            raise ApiError(409, "VERSION_CONFLICT", "草稿状态已变化，请刷新",
                           current_version=row["version"])
        until = core.parse_utc(row["undo_until"])
        if until is None or g.now > until:
            raise ApiError(410, "EXPIRED", "已超过可撤销时间，请联系主管按审计处理")
        snap = _decrypt_snapshot(st, row["undo_cipher"])
        versions = snap.get("versions") or {}
        for kind, oid in snap.get("created", []):
            if kind == "account":
                cur = conn.execute("SELECT version FROM account WHERE id=?", (oid,)).fetchone()
                if cur and cur["version"] != versions.get(f"account:{oid}", 1):
                    raise ApiError(409, "VERSION_CONFLICT", "客户已被他人修改，无法撤销")
                conn.execute("UPDATE account SET archived_at=?, version=version+1 WHERE id=?",
                             (core.utc(g.now), oid))
            elif kind == "contact":
                conn.execute("DELETE FROM contact WHERE id=?", (oid,))
            elif kind == "project":
                cur = conn.execute("SELECT version FROM project WHERE id=?", (oid,)).fetchone()
                if cur and cur["version"] != versions.get(f"project:{oid}", 1):
                    raise ApiError(409, "VERSION_CONFLICT", "项目已被他人修改，无法撤销")
                conn.execute("UPDATE project SET archived_at=?, version=version+1 WHERE id=?",
                             (core.utc(g.now), oid))
            elif kind == "milestone":
                conn.execute("DELETE FROM milestone WHERE id=?", (oid,))
            elif kind == "followup":
                conn.execute("UPDATE followup SET state='cancelled', version=version+1 WHERE id=?", (oid,))
            elif kind == "plan_cancel":
                conn.execute("UPDATE followup SET state='open', version=version+1 WHERE id=?", (oid,))
        if snap.get("activity"):
            conn.execute("UPDATE activity SET void_at=? WHERE id=?", (core.utc(g.now), snap["activity"]))
        conn.execute("UPDATE outbox SET state='cancelled' WHERE ref_id IN (?,?,?)",
                     (cid, snap.get("followup") or "", snap.get("project") or ""))
        conn.execute("UPDATE capture SET state='undone', version=version+1, undo_cipher=NULL WHERE id=?",
                     (cid,))
        core.write_audit(conn, st, actor=g.member["id"], dept=row["dept_id"], action="undoCapture",
                         object_id=cid, request_id=g.request_id, result="ok")
        core.write_event(conn, st, dept=row["dept_id"], actor=g.member["id"], entity="capture",
                         entity_id=cid, kind="undone", version=row["version"] + 1,
                         request_id=g.request_id, payload={})
    return jsonify({"ok": True, "id": cid, "version": row["version"] + 1})


@bp.post("/captures/<cid>/discard")
@require_auth
def discard_capture(cid: str):
    version = if_match()
    idem_key()
    with g.db.write() as conn:
        row = _load_capture(conn, cid)
        if row["state"] in ("saved", "undone"):
            raise ApiError(410, "EXPIRED", "该草稿已提交，不能丢弃")
        if row["version"] != version:
            raise ApiError(409, "VERSION_CONFLICT", "草稿已变化，请刷新", current_version=row["version"])
        conn.execute("UPDATE capture SET state='expired', version=version+1, fields='{}' WHERE id=?", (cid,))
        core.write_audit(conn, g.settings, actor=g.member["id"], dept=row["dept_id"], action="discardCapture",
                         object_id=cid, request_id=g.request_id, result="ok")
    return jsonify({"ok": True, "id": cid, "version": row["version"] + 1})


@bp.post("/transcriptions")
@require_auth
def transcribe():
    idem_key()
    if not g.settings.voice_enabled:
        raise ApiError(503, "DEPENDENCY_DOWN", "语音转写未开通，可改用键盘听写或粘贴")
    audio = request.files.get("audio")
    if audio is None:
        raise ApiError(422, "FIELD_INVALID", "缺少音频文件", field="audio")
    blob = audio.read()
    if len(blob) > 8 * 1024 * 1024:
        raise ApiError(413, "TOO_LARGE", "音频超过 8 MiB")
    voice_format = (request.form.get("format") or "").strip().lower() or \
        _guess_format(audio.filename or "", blob)
    text, err = asr.transcribe(blob, voice_format)
    if err:
        # 转写失败不回滚任何东西：前端直接让用户改用键盘输入，不影响录入
        raise ApiError(503, "DEPENDENCY_DOWN", _ASR_HINT.get(err, "语音识别暂时不可用，可改用键盘输入"),
                       field=f"asr:{err}")
    tid = core.new_id()
    now = g.now
    with g.db.write() as conn:
        conn.execute(
            "INSERT INTO transcription(id,member_id,provider,consent_at,expires_at,used_at)"
            " VALUES (?,?,?,?,?,NULL)",
            (tid, g.member["id"], "tencent-asr", core.utc(now), core.utc(now + timedelta(hours=2))),
        )
    return jsonify({
        "id": tid,
        "text": text,
        "provider": "tencent-asr",
        "consentAt": core.utc(now),
        "expiresAt": core.utc(now + timedelta(hours=2)),
    })


_ASR_HINT = {
    "NO_CREDENTIAL": "语音识别的凭证没配好，可先用键盘输入",
    "UNAUTHORIZED": "语音识别服务尚未授权，可先用键盘输入",
    "SERVICE_NOT_OPEN": "语音识别服务尚未开通，可先用键盘输入",
    "TOO_LARGE": "这段录音太长了，请分成 1 分钟以内再说",
    "BAD_FORMAT": "录音格式不支持，请重录",
    "EMPTY_AUDIO": "没有收到录音",
    "EMPTY_RESULT": "没听清，请在安静处再说一遍",
    "TIMEOUT": "语音识别超时了，请再说一遍或改用键盘",
}


def _guess_format(filename: str, blob: bytes) -> str:
    """从文件名或文件头判断音频格式，默认 mp3。"""
    low = filename.lower()
    for ext in ("mp3", "wav", "m4a", "aac", "speex", "silk", "ogg"):
        if low.endswith("." + ext):
            return "ogg-opus" if ext == "ogg" else ext
    if blob[:4] == b"RIFF":
        return "wav"
    if blob[:4] == b"fLaC":
        return "mp3"
    return "mp3"
