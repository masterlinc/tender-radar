"""v3.0 业务路由：客户主数据与客户时间线、成单里程碑与材料清单、报价版本。

与 admin_routes 相同的接线方式：由 app.py 在模块末尾 setup_v3(sys.modules[__name__])，
路由内部通过 _app_mod() 访问 app 模块的 get_db / current_user，避免循环导入。
"""

from __future__ import annotations

import base64
import hashlib
import os
import sys
from datetime import datetime

from flask import Blueprint, jsonify, request

from yundian.storage import deals as deal_store
from yundian.storage.customers import customer_rollup, ensure_customer, find_customer, new_id
from yundian.storage.events import record_event

v3_bp = Blueprint("v3", __name__)

_APP_MOD = None

FULL_SCOPE_ROLES = {"admin", "chairman", "general_manager", "vice_general_manager"}


def setup_v3(app_module) -> None:
    global _APP_MOD
    _APP_MOD = app_module


def _app_mod():
    if _APP_MOD is not None:
        return _APP_MOD
    try:
        import app  # noqa: PLC0415

        return app
    except Exception:
        return None


def _db():
    mod = _app_mod()
    return mod.get_db()


def _user():
    mod = _app_mod()
    return mod.current_user() if mod else None


def _guard():
    if _user() is None:
        return jsonify({"error": "未登录或登录已过期"}), 401
    return None


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


# ---------- 客户级可见范围 ----------

def _customer_scope(user: dict) -> tuple[str, list]:
    role = user.get("role") or "member"
    if role in FULL_SCOPE_ROLES:
        return "1=1", []
    if role == "dept_head":
        return "(dept = ? OR dept = '')", [user.get("dept") or ""]
    name = user.get("display_name") or user.get("username") or ""
    uid = str(user.get("id") or "")
    return (
        "(owner = ? OR id IN (SELECT customer_id FROM tasks WHERE owner_id = ?))",
        [name, uid],
    )


def _can_see_customer(user: dict, row) -> bool:
    role = user.get("role") or "member"
    if role in FULL_SCOPE_ROLES:
        return True
    if role == "dept_head":
        return (row["dept"] or "") in ("", user.get("dept") or "")
    name = user.get("display_name") or user.get("username") or ""
    if row["owner"] == name:
        return True
    return False


# ---------- 联系人电话：默认脱敏，整号不外露 ----------

def _phone_key() -> bytes:
    raw = os.environ.get("YUNDIAN_CONTACT_KEY") or "tenderradar-local-placeholder"
    return hashlib.sha256(raw.encode("utf-8")).digest()


def encrypt_phone(phone: str) -> str:
    """占位加密：XOR + base64，够挡住随手翻库；生产应换成 KMS 或字段级加密。"""
    if not phone:
        return ""
    data = phone.encode("utf-8")
    key = _phone_key()
    out = bytes(b ^ key[i % len(key)] for i, b in enumerate(data))
    return base64.urlsafe_b64encode(out).decode("ascii")


def decrypt_phone(token: str) -> str:
    if not token:
        return ""
    try:
        data = base64.urlsafe_b64decode(token.encode("ascii"))
    except Exception:
        return ""
    key = _phone_key()
    return bytes(b ^ key[i % len(key)] for i, b in enumerate(data)).decode("utf-8", "ignore")


def mask_phone(phone: str) -> str:
    if not phone:
        return ""
    digits = phone.strip()
    if len(digits) <= 4:
        return "*" * len(digits)
    return f"{digits[:3]}****{digits[-4:]}"


# ---------- 客户 ----------

@v3_bp.route("/api/customers")
def api_customers():
    err = _guard()
    if err:
        return err
    user = _user()
    keyword = (request.args.get("keyword") or "").strip()
    cond, args = _customer_scope(user)
    sql = f"SELECT * FROM customers WHERE {cond}"
    if keyword:
        sql += " AND (name LIKE ? OR alias LIKE ?)"
        args = args + [f"%{keyword}%", f"%{keyword}%"]
    sql += " ORDER BY updated_at DESC, name"
    conn = _db()
    rows = conn.execute(sql, args).fetchall()
    out = []
    for r in rows:
        item = dict(r)
        item.update(customer_rollup(conn, r["id"]))
        out.append(item)
    conn.close()
    return jsonify({"ok": True, "total": len(out), "customers": out})


@v3_bp.route("/api/customers", methods=["POST"])
def api_create_customer():
    err = _guard()
    if err:
        return err
    data = request.get_json(force=True) or {}
    name = (data.get("name") or "").strip()
    if len(name) < 2:
        return jsonify({"error": "采购单位名称至少 2 个字"}), 400
    conn = _db()
    try:
        if find_customer(conn, name) is not None:
            return jsonify({"error": "同名客户已存在，可直接在列表里改名或合并"}), 409
        user = _user()
        cid = ensure_customer(
            conn,
            name,
            dept=(data.get("dept") or "").strip(),
            owner=(data.get("owner") or user.get("display_name") or "").strip(),
            region=(data.get("region") or "").strip(),
        )
        if data.get("temperature"):
            conn.execute("UPDATE customers SET temperature = ? WHERE id = ?", (data["temperature"], cid))
        record_event(conn, "customer", cid, "customer_created", {"name": name}, actor=user.get("username", ""))
        row = conn.execute("SELECT * FROM customers WHERE id = ?", (cid,)).fetchone()
        return jsonify({"ok": True, "customer": dict(row)}), 201
    finally:
        conn.close()


@v3_bp.route("/api/customers/<cid>")
def api_customer_detail(cid: str):
    err = _guard()
    if err:
        return err
    user = _user()
    conn = _db()
    row = conn.execute("SELECT * FROM customers WHERE id = ?", (cid,)).fetchone()
    if row is None:
        conn.close()
        return jsonify({"error": "客户不存在"}), 404
    if not _can_see_customer(user, row):
        conn.close()
        return jsonify({"error": "无权查看该客户"}), 403
    contacts = [
        {
            "id": c["id"],
            "name": c["name"],
            "title": c["title"],
            "phone": mask_phone(decrypt_phone(c["phone_enc"])),
            "last_touch": c["last_touch"],
        }
        for c in conn.execute("SELECT * FROM contacts WHERE customer_id = ? ORDER BY last_touch DESC", (cid,)).fetchall()
    ]
    detail = dict(row)
    detail.update(customer_rollup(conn, cid))
    conn.close()
    return jsonify({"ok": True, "customer": detail, "contacts": contacts})


@v3_bp.route("/api/customers/<cid>", methods=["PUT"])
def api_update_customer(cid: str):
    err = _guard()
    if err:
        return err
    user = _user()
    conn = _db()
    row = conn.execute("SELECT * FROM customers WHERE id = ?", (cid,)).fetchone()
    if row is None:
        conn.close()
        return jsonify({"error": "客户不存在"}), 404
    if not _can_see_customer(user, row):
        conn.close()
        return jsonify({"error": "无权修改该客户"}), 403
    data = request.get_json(force=True) or {}
    fields = {}
    for key in ("name", "alias", "region", "dept", "owner", "temperature"):
        if key in data:
            fields[key] = (data.get(key) or "").strip()
    if "cycle_days" in data:
        try:
            fields["cycle_days"] = int(data["cycle_days"])
        except (TypeError, ValueError):
            conn.close()
            return jsonify({"error": "cycle_days 必须是整数"}), 400
    if not fields:
        conn.close()
        return jsonify({"error": "没有可更新的字段"}), 400
    sets = ", ".join(f"{k} = ?" for k in fields)
    conn.execute(f"UPDATE customers SET {sets}, updated_at = ? WHERE id = ?", (*fields.values(), _now(), cid))
    conn.commit()
    record_event(conn, "customer", cid, "customer_updated", fields, actor=user.get("username", ""))
    updated = conn.execute("SELECT * FROM customers WHERE id = ?", (cid,)).fetchone()
    conn.close()
    return jsonify({"ok": True, "customer": dict(updated)})


@v3_bp.route("/api/customers/<cid>/contacts", methods=["POST"])
def api_add_contact(cid: str):
    err = _guard()
    if err:
        return err
    user = _user()
    conn = _db()
    row = conn.execute("SELECT * FROM customers WHERE id = ?", (cid,)).fetchone()
    if row is None:
        conn.close()
        return jsonify({"error": "客户不存在"}), 404
    if not _can_see_customer(user, row):
        conn.close()
        return jsonify({"error": "无权修改该客户"}), 403
    data = request.get_json(force=True) or {}
    name = (data.get("name") or "").strip()
    if not name:
        conn.close()
        return jsonify({"error": "联系人姓名不能为空"}), 400
    cid_row = new_id()
    ts = _now()
    phone = (data.get("phone") or "").strip()
    conn.execute(
        "INSERT INTO contacts (id, customer_id, name, title, phone_enc, last_touch, created_at, updated_at) "
        "VALUES (?,?,?,?,?,?,?,?)",
        (cid_row, cid, name, (data.get("title") or "").strip(), encrypt_phone(phone), ts, ts, ts),
    )
    conn.commit()
    record_event(conn, "customer", cid, "contact_added", {"name": name}, actor=user.get("username", ""))
    conn.close()
    return jsonify({"ok": True, "contact": {"id": cid_row, "name": name, "phone": mask_phone(phone)}}), 201


@v3_bp.route("/api/customers/<cid>/timeline")
def api_customer_timeline(cid: str):
    err = _guard()
    if err:
        return err
    user = _user()
    conn = _db()
    row = conn.execute("SELECT * FROM customers WHERE id = ?", (cid,)).fetchone()
    if row is None:
        conn.close()
        return jsonify({"error": "客户不存在"}), 404
    if not _can_see_customer(user, row):
        conn.close()
        return jsonify({"error": "无权查看该客户"}), 403

    task_ids = [r["id"] for r in conn.execute("SELECT id FROM tasks WHERE customer_id = ?", (cid,)).fetchall()]
    events = []
    ev_rows = conn.execute(
        "SELECT id, entity, entity_id, type, payload, actor, at FROM events "
        "WHERE (entity = 'customer' AND entity_id = ?)"
        + (f" OR (entity = 'task' AND entity_id IN ({','.join('?' * len(task_ids))}))" if task_ids else "")
        + " ORDER BY at DESC, id DESC LIMIT 80",
        [cid, *task_ids],
    ).fetchall()
    events = [dict(r) for r in ev_rows]

    # 机会本身也算一条时间线条目，避免事件流为空时页面空白
    for t in conn.execute(
        "SELECT id, title, status, pub_date, deadline, budget_val FROM tasks WHERE customer_id = ?", (cid,)
    ).fetchall():
        events.append(
            {
                "id": f"task-{t['id']}",
                "entity": "task",
                "entity_id": t["id"],
                "type": "opportunity",
                "payload": {"title": t["title"], "status": t["status"], "budget": t["budget_val"]},
                "actor": "",
                "at": t["pub_date"] or t["deadline"] or "",
            }
        )
    events.sort(key=lambda e: (e.get("at") or "", str(e.get("id"))), reverse=True)
    conn.close()
    return jsonify({"ok": True, "timeline": events[:60]})


# ---------- 成单：里程碑 / 材料 / 报价 ----------

def _task_or_404(conn, tid: str):
    return conn.execute("SELECT * FROM tasks WHERE id = ?", (tid,)).fetchone()


@v3_bp.route("/api/tasks/<tid>/milestones")
def api_milestones(tid: str):
    err = _guard()
    if err:
        return err
    conn = _db()
    if _task_or_404(conn, tid) is None:
        conn.close()
        return jsonify({"error": "任务不存在"}), 404
    items = deal_store.list_milestones(conn, tid)
    conn.close()
    return jsonify({"ok": True, "milestones": items})


@v3_bp.route("/api/tasks/<tid>/milestones/generate", methods=["POST"])
def api_generate_milestones(tid: str):
    err = _guard()
    if err:
        return err
    user = _user()
    conn = _db()
    if _task_or_404(conn, tid) is None:
        conn.close()
        return jsonify({"error": "任务不存在"}), 404
    items = deal_store.generate_milestones(conn, tid)
    record_event(conn, "task", tid, "milestones_generated", {"count": len(items)}, actor=user.get("username", ""))
    conn.close()
    return jsonify({"ok": True, "milestones": items})


@v3_bp.route("/api/milestones/<mid>/done", methods=["POST"])
def api_milestone_done(mid: str):
    err = _guard()
    if err:
        return err
    user = _user()
    data = request.get_json(force=True) or {}
    conn = _db()
    item, msg = deal_store.complete_milestone(
        conn, mid, data.get("evidence") or "", actor=user.get("username", "")
    )
    conn.close()
    if item is None:
        code = 400 if "证据" in msg else 404
        return jsonify({"error": msg}), code
    return jsonify({"ok": True, "milestone": item})


@v3_bp.route("/api/milestones/<mid>/undo", methods=["POST"])
def api_milestone_undo(mid: str):
    err = _guard()
    if err:
        return err
    user = _user()
    conn = _db()
    done = deal_store.undo_milestone(conn, mid, actor=user.get("username", ""))
    conn.close()
    if not done:
        return jsonify({"error": "节点不存在"}), 404
    return jsonify({"ok": True})


@v3_bp.route("/api/tasks/<tid>/materials")
def api_materials(tid: str):
    err = _guard()
    if err:
        return err
    conn = _db()
    if _task_or_404(conn, tid) is None:
        conn.close()
        return jsonify({"error": "任务不存在"}), 404
    items = deal_store.materials(conn, tid)
    stats = deal_store.material_stats(conn, tid)
    conn.close()
    done = sum(1 for i in items if i["done"])
    return jsonify({"ok": True, "materials": items, "done": done, "total": len(items), "stats": stats})


@v3_bp.route("/api/tasks/<tid>/materials", methods=["POST"])
def api_submit_material(tid: str):
    err = _guard()
    if err:
        return err
    user = _user()
    data = request.get_json(force=True) or {}
    conn = _db()
    if _task_or_404(conn, tid) is None:
        conn.close()
        return jsonify({"error": "任务不存在"}), 404
    item = deal_store.submit_material(
        conn, tid, data.get("name") or "", data.get("evidence") or "", actor=user.get("username", "")
    )
    conn.close()
    if item is None:
        return jsonify({"error": "材料名称与证据都不能为空"}), 400
    return jsonify({"ok": True, "material": item}), 201


@v3_bp.route("/api/tasks/<tid>/quotes")
def api_quotes(tid: str):
    err = _guard()
    if err:
        return err
    conn = _db()
    if _task_or_404(conn, tid) is None:
        conn.close()
        return jsonify({"error": "任务不存在"}), 404
    items = deal_store.quotes(conn, tid)
    conn.close()
    return jsonify({"ok": True, "quotes": items})


@v3_bp.route("/api/tasks/<tid>/quotes", methods=["POST"])
def api_add_quote(tid: str):
    err = _guard()
    if err:
        return err
    data = request.get_json(force=True) or {}
    try:
        total = float(data.get("total"))
    except (TypeError, ValueError):
        return jsonify({"error": "报价总价必须是数字（万元）"}), 400
    cost = data.get("cost")
    try:
        cost = float(cost) if cost not in (None, "") else None
    except (TypeError, ValueError):
        return jsonify({"error": "成本必须是数字（万元）"}), 400
    conn = _db()
    if _task_or_404(conn, tid) is None:
        conn.close()
        return jsonify({"error": "任务不存在"}), 404
    item = deal_store.add_quote(conn, tid, data.get("version") or "", total, cost, data.get("items") or "")
    conn.close()
    return jsonify({"ok": True, "quote": item}), 201
