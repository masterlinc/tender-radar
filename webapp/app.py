"""TenderRadar（标讯雷达）业务机会跟进看板 —— Flask 后端（登录权限 + 多人协作入口）。

启动：
    cd webapp && ../.venv/bin/python app.py
    # 默认 http://127.0.0.1:8000 ；局域网访问 http://<本机IP>:8000
    # 默认管理员账号 admin / admin123 （首次登录后请在管理页修改密码）
"""
from __future__ import annotations

import json
import re
import sqlite3
import sys
from datetime import datetime
from functools import wraps
from pathlib import Path

from flask import Flask, jsonify, redirect, request, send_from_directory, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash

BASE = Path(__file__).parent
# 引入系统模块（config / models / obsidian writer）
sys.path.insert(0, str(BASE.parent / "src"))


def _resolve_db_path(base: Path = BASE, cfg_loader=None) -> Path:
    """业务库位置：走 config.yaml 的存储根；解析不出来时退回 webapp/data/tasks.db。"""
    try:
        from yundian.config import load_config
        from yundian.storage.paths import resolve_storage

        loader = cfg_loader or load_config
        cfg = loader(base.parent / "config.yaml")
        return resolve_storage(cfg, base_dir=base.parent).db_main
    except Exception:
        return base / "data" / "tasks.db"


DB_PATH = _resolve_db_path()
SEED_PATH = BASE / "data" / "tasks_seed.json"
STATIC = BASE / "static"

app = Flask(__name__, static_folder=str(STATIC))
import os as _os, secrets as _secrets
app.secret_key = _os.environ.get("YUNDIAN_SECRET_KEY") or _secrets.token_hex(32)


def _load_obsidian_config():
    try:
        from yundian.config import load_config

        cfg = load_config(BASE.parent / "config.yaml")
        return cfg["obsidian"]["vault_path"], cfg["obsidian"].get("section", "03-业务与项目/运营管理专区")
    except Exception:
        return "", ""


OBSIDIAN_VAULT, OBSIDIAN_SECTION = _load_obsidian_config()

# 表结构统一由 yundian.storage.schema 提供，避免 webapp 与迁移命令各写一套
from yundian.storage.schema import SCHEMA_ALL as SCHEMA, TASKS_V3_COLUMNS


STATUSES = ["pending", "evaluating", "registered", "bid", "won", "abandoned"]
STATUS_LABELS = {
    "pending": "待跟进", "evaluating": "评估中", "registered": "已报名",
    "bid": "已投标", "won": "已中标", "abandoned": "已放弃",
}

# v0.3.0：6 级角色体系（admin 权限最大，向下排序；兼容旧库 admin/member）
ROLES = {
    # role: {label: 职位名, alias: 团队名, job: 工种}
    "admin": {"label": "系统管理员", "alias": "总管家", "job": "系统运维"},
    "chairman": {"label": "董事长", "alias": "掌舵人", "job": "战略决策"},
    "general_manager": {"label": "总经理", "alias": "总指挥", "job": "经营管理"},
    "vice_general_manager": {"label": "副总经理", "alias": "副指挥", "job": "经营协管"},
    "dept_head": {"label": "事业部负责人", "alias": "营长", "job": "业务运营"},
    "member": {"label": "员工", "alias": "队员", "job": "业务执行"},
}
ROLE_LABELS = {k: v["label"] for k, v in ROLES.items()}
ROLE_ALIASES = {k: v["alias"] for k, v in ROLES.items()}
ROLE_JOBS = {k: v["job"] for k, v in ROLES.items()}


def _role_info(role: str) -> dict:
    info = ROLES.get(role, {})
    return {"role": role, "role_label": info.get("label", role), "role_alias": info.get("alias", ""), "role_job": info.get("job", "")}


def dept_scope_for(user: dict | None) -> tuple[list[str], list]:
    """部门数据隔离：员工(member)只能看本事业部项目；事业部负责人及以上可看全部。
    返回 (conditions, args)。member 未设置部门时强制返回 1=0（看不到任何项目）。
    """
    if user and user.get("role") == "member":
        dept = (user.get("dept") or "").strip()
        if dept:
            return ["dept = ?"], [dept]
        return ["1=0"], []
    return [], []


def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init_db():
    Path(DB_PATH).parent.mkdir(parents=True, exist_ok=True)
    conn = get_db()
    conn.executescript(SCHEMA)
    # 旧库迁移：补充 nature / remark / manual 列
    cols = [r["name"] for r in conn.execute("PRAGMA table_info(tasks)").fetchall()]
    if "nature" not in cols:
        conn.execute("ALTER TABLE tasks ADD COLUMN nature TEXT DEFAULT '投标机会'")
        # ALTER 默认值为“投标机会”，需立即按 biddable 修正存量数据
        conn.execute("UPDATE tasks SET nature = CASE WHEN biddable=1 THEN '投标机会' ELSE '结果参考' END")
    if "remark" not in cols:
        conn.execute("ALTER TABLE tasks ADD COLUMN remark TEXT DEFAULT ''")
    if "manual" not in cols:
        conn.execute("ALTER TABLE tasks ADD COLUMN manual INTEGER DEFAULT 0")
    # v0.3.0：任务指派列（主负责人 owner / 分管领导 leader，owner_id/leader_id 存用户 id 字符串）
    if "owner_id" not in cols:
        conn.execute("ALTER TABLE tasks ADD COLUMN owner_id TEXT DEFAULT ''")
    if "owner_name" not in cols:
        conn.execute("ALTER TABLE tasks ADD COLUMN owner_name TEXT DEFAULT ''")
    if "leader_id" not in cols:
        conn.execute("ALTER TABLE tasks ADD COLUMN leader_id TEXT DEFAULT ''")
    if "leader_name" not in cols:
        conn.execute("ALTER TABLE tasks ADD COLUMN leader_name TEXT DEFAULT ''")
    # v3.0：机会关联客户、阶段、报价与结果（与 --db-migrate 用同一份列定义）
    for _name, _decl in TASKS_V3_COLUMNS:
        if _name not in cols:
            conn.execute(f"ALTER TABLE tasks ADD COLUMN {_name} {_decl}")
    conn.commit()
    count = conn.execute("SELECT COUNT(*) AS c FROM tasks").fetchone()["c"]
    if count == 0 and SEED_PATH.exists():
        tasks = json.loads(SEED_PATH.read_text(encoding="utf-8"))
        conn.executemany(
            "INSERT OR IGNORE INTO tasks (id,title,dept,sub,url,budget_raw,budget_val,deadline,buyer,qual,biddable,supplier,pub_date,status,nature) "
            "VALUES (:id,:title,:dept,:sub,:url,:budget_raw,:budget_val,:deadline,:buyer,:qual,:biddable,:supplier,:pub_date,:status, CASE WHEN :biddable=1 THEN '投标机会' ELSE '结果参考' END)",
            tasks,
        )
        conn.commit()
        print(f"[init] 已从种子导入 {len(tasks)} 条任务")
    ucount = conn.execute("SELECT COUNT(*) AS c FROM users").fetchone()["c"]
    if ucount == 0:
        conn.execute(
            "INSERT INTO users (username, password_hash, display_name, dept, role, active, created_at) VALUES (?,?,?,?,?,1,?)",
            ("admin", generate_password_hash("admin123"), "系统管理员", "综合", "admin", datetime.now().strftime("%Y-%m-%d %H:%M")),
        )
        conn.commit()
        print("[init] 已创建默认管理员 admin/admin123（请登录后修改密码）")
    conn.close()


def _log_event(conn, entity: str, entity_id: str, type_: str, payload=None, actor: str = "") -> None:
    """写事件流；事件写入失败不影响主流程（老库未迁移时也不报错）。"""
    try:
        from yundian.storage.events import record_event

        record_event(conn, entity, entity_id, type_, payload, actor=actor or "")
    except Exception:
        pass


def _link_customer(conn, task_id: str, buyer: str, dept: str, owner: str, actor: str = "") -> None:
    """机会的采购单位沉淀成客户，并回填 tasks.customer_id。"""
    try:
        from yundian.storage.customers import ensure_customer

        cid = ensure_customer(conn, buyer or "", dept=dept or "", owner=owner or "")
        if cid:
            conn.execute("UPDATE tasks SET customer_id = ? WHERE id = ?", (cid, task_id))
            conn.commit()
            _log_event(conn, "customer", cid, "opportunity_linked", {"task_id": task_id}, actor=actor)
    except Exception:
        pass


def row_task(r: sqlite3.Row) -> dict:
    d = dict(r)
    d["biddable"] = bool(d["biddable"])
    return d


def _parse_deadline_days(s: str) -> int | None:
    """F13：解析 deadline 文本为距截止天数（整数）；无截止/已过期返回 None。

    兼容 2026年08月19日 / 2026-08-19 / 2026.8.19 等格式（复用 /api/report 的解析思路）。
    """
    if not s:
        return None
    m = re.search(r"(\d{4})[年\-./](\d{1,2})[月\-./](\d{1,2})日?", s)
    if not m:
        return None
    try:
        d = datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None
    # 日历天差：明天截止=1；截止当日=0；已过期返回 None
    days = (d.date() - datetime.now().date()).days
    return days if days >= 0 else None


def _enrich_task(task: dict) -> dict:
    """为任务对象补充派生字段 days_left（F13），owner/leader 字段保持原样。"""
    task["days_left"] = _parse_deadline_days(task.get("deadline") or "")
    return task


def current_user() -> dict | None:
    uid = session.get("uid")
    if not uid:
        return None
    conn = get_db()
    row = conn.execute("SELECT * FROM users WHERE id=? AND active=1", (uid,)).fetchone()
    conn.close()
    return dict(row) if row else None


def require_login(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if current_user() is None:
            if request.path.startswith("/api/"):
                return jsonify({"error": "未登录或登录已过期"}), 401
            return redirect(url_for("login_page"))
        return fn(*args, **kwargs)
    return wrapper


def require_admin(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        user = current_user()
        if user is None:
            if request.path.startswith("/api/"):
                return jsonify({"error": "未登录"}), 401
            return redirect(url_for("login_page"))
        if user["role"] != "admin":
            if request.path.startswith("/api/"):
                return jsonify({"error": "无权限"}), 403
            return redirect(url_for("index"))
        return fn(*args, **kwargs)
    return wrapper


def require_roles(*roles):
    """限定角色访问：登录用户需属于 roles 之一；401/403 处理与 require_admin 一致。"""
    def decorator(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            user = current_user()
            if user is None:
                if request.path.startswith("/api/"):
                    return jsonify({"error": "未登录"}), 401
                return redirect(url_for("login_page"))
            if user["role"] not in roles:
                if request.path.startswith("/api/"):
                    return jsonify({"error": "无权限"}), 403
                return redirect(url_for("index"))
            return fn(*args, **kwargs)
        return wrapper
    return decorator


# ---------- 页面 ----------
@app.route("/login")
def login_page():
    return send_from_directory(STATIC, "login.html")


@app.route("/admin")
@require_admin
def admin_page():
    return send_from_directory(STATIC, "admin.html")


@app.route("/customers")
@require_login
def customers_page():
    return send_from_directory(STATIC, "customers.html")


@app.route("/report")
@require_login
def report_page():
    return send_from_directory(STATIC, "report.html")


@app.route("/")
@require_login
def index():
    return send_from_directory(STATIC, "index.html")


@app.route("/api/report")
@require_login
def api_report():
    """周会 review 用多维报表：支持性质(bid/ref/all)与周期(all/week/month/custom)过滤。"""
    import re as _re

    from datetime import datetime as _dt, timedelta as _td

    nature = request.args.get("nature", "bid")       # bid | ref | all
    period = request.args.get("period", "all")       # all | week | month | custom
    start = request.args.get("start", "")
    end = request.args.get("end", "")

    now = _dt.now()
    conds, args = [], []
    # 部门数据隔离：member 只看本部门
    scope_conds, scope_args = dept_scope_for(current_user())
    conds.extend(scope_conds)
    args.extend(scope_args)
    if nature == "bid":
        conds.append("biddable = 1")
    elif nature == "ref":
        conds.append("biddable = 0")
    if period == "week":
        conds.append("pub_date >= ?"); args.append((now - _td(days=7)).strftime("%Y-%m-%d"))
    elif period == "month":
        conds.append("pub_date >= ?"); args.append(now.strftime("%Y-%m-01"))
    elif period == "custom" and start:
        conds.append("pub_date >= ?"); args.append(start)
    if end:
        conds.append("pub_date <= ?"); args.append(end)
    where = (" WHERE " + " AND ".join(conds)) if conds else ""

    conn = get_db()
    rows = conn.execute(f"SELECT * FROM tasks{where}", args).fetchall()
    conn.close()
    tasks = [row_task(r) for r in rows]
    bid_tasks = [t for t in tasks if t["biddable"]]
    ref_tasks = [t for t in tasks if not t["biddable"]]

    soon_limit = now + _td(days=7)
    week_ago = now - _td(days=7)

    def parse_deadline(s: str) -> _dt | None:
        if not s:
            return None
        m = _re.search(r"(\d{4})[年\-./](\d{1,2})[月\-./](\d{1,2})日?", s)
        if not m:
            return None
        try:
            return _dt(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            return None

    kpi = {
        "total": len(tasks), "bid_count": len(bid_tasks), "ref_count": len(ref_tasks),
        "budget_total": round(sum(t["budget_val"] or 0 for t in bid_tasks), 2),
        "ref_amount": round(sum(t["budget_val"] or 0 for t in ref_tasks), 2),
        "pending": sum(1 for t in bid_tasks if t["status"] == "pending"),
        "evaluating": sum(1 for t in bid_tasks if t["status"] == "evaluating"),
        "registered": sum(1 for t in bid_tasks if t["status"] == "registered"),
        "bid": sum(1 for t in bid_tasks if t["status"] == "bid"),
        "won": sum(1 for t in bid_tasks if t["status"] == "won"),
        "abandoned": sum(1 for t in bid_tasks if t["status"] == "abandoned"),
        "new_week": sum(1 for t in tasks if (t["pub_date"] or "") >= week_ago.strftime("%Y-%m-%d")),
        "deadline_7d": 0, "manual_count": sum(1 for t in tasks if t["manual"]),
    }

    depts = ["信息化事业部", "培训事业部", "教育研究院", "国际交流", "品牌文化", "招生就业与产教融合"]
    matrix = []
    for d in depts:
        dtasks = [t for t in bid_tasks if t["dept"] == d]
        row = {"dept": d, "count": len(dtasks), "budget": round(sum(t["budget_val"] or 0 for t in dtasks), 2)}
        for s in STATUSES:
            row[s] = sum(1 for t in dtasks if t["status"] == s)
        row["deadline_7d"] = sum(1 for t in dtasks
                                 if (pd := parse_deadline(t["deadline"])) and now <= pd <= soon_limit)
        matrix.append(row)
    kpi["deadline_7d"] = sum(r["deadline_7d"] for r in matrix)

    deadline_soon = []
    for t in bid_tasks:
        dt = parse_deadline(t["deadline"])
        if dt and now <= dt <= soon_limit and t["status"] not in ("won", "abandoned"):
            deadline_soon.append({"id": t["id"], "title": t["title"], "dept": t["dept"], "url": t["url"],
                                 "deadline": t["deadline"], "budget_val": t["budget_val"],
                                 "status": t["status"], "days_left": (dt - now).days})
    deadline_soon.sort(key=lambda x: x["days_left"])

    status_dist = {s: sum(1 for t in bid_tasks if t["status"] == s) for s in STATUSES}

    # 市场情报清单（结果参考 / 市场情报）
    ref_list = [{"id": t["id"], "title": t["title"], "dept": t["dept"], "url": t["url"],
                 "budget_val": t["budget_val"], "supplier": t["supplier"], "nature": t["nature"],
                 "remark": t["remark"]} for t in ref_tasks]
    ref_list.sort(key=lambda x: (x["budget_val"] or 0), reverse=True)

    return jsonify({"kpi": kpi, "matrix": matrix, "deadline_soon": deadline_soon,
                    "status_labels": STATUS_LABELS, "status_dist": status_dist,
                    "ref_list": ref_list, "generated": now.strftime("%Y-%m-%d %H:%M"),
                    "filter": {"nature": nature, "period": period, "start": start, "end": end}})


# ---------- 认证 API ----------
@app.route("/api/login", methods=["POST"])
def api_login():
    data = request.get_json(force=True)
    username = (data.get("username") or "").strip()
    password = data.get("password") or ""
    conn = get_db()
    row = conn.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
    conn.close()
    if row is None or not check_password_hash(row["password_hash"], password):
        return jsonify({"error": "用户名或密码错误"}), 401
    if not row["active"]:
        return jsonify({"error": "账号已停用，请联系管理员"}), 403
    session["uid"] = row["id"]
    return jsonify({"ok": True, "user": {"id": row["id"], "username": row["username"],
                                          "display_name": row["display_name"], "dept": row["dept"], "role": row["role"],
                                          "role_label": ROLE_LABELS.get(row["role"], row["role"]),
                                          "role_alias": ROLE_ALIASES.get(row["role"], ""),
                                          "role_job": ROLE_JOBS.get(row["role"], "")}})


@app.route("/api/logout", methods=["POST"])
def api_logout():
    session.pop("uid", None)
    return jsonify({"ok": True})


@app.route("/api/me")
def api_me():
    user = current_user()
    if user is None:
        return jsonify({"error": "未登录"}), 401
    user["role_label"] = ROLE_LABELS.get(user["role"], user["role"])
    user["role_alias"] = ROLE_ALIASES.get(user["role"], "")
    user["role_job"] = ROLE_JOBS.get(user["role"], "")
    return jsonify({"user": {k: user[k] for k in ("id", "username", "display_name", "dept", "role", "role_label", "role_alias", "role_job")}})


@app.route("/api/users", methods=["GET"])
@require_admin
def api_users():
    conn = get_db()
    rows = conn.execute("SELECT id, username, display_name, dept, role, active, created_at FROM users ORDER BY id").fetchall()
    conn.close()
    users = []
    for r in rows:
        u = dict(r)
        u["role_label"] = ROLE_LABELS.get(u["role"], u["role"])
        u["role_alias"] = ROLE_ALIASES.get(u["role"], "")
        u["role_job"] = ROLE_JOBS.get(u["role"], "")
        users.append(u)
    return jsonify({"users": users})


@app.route("/api/users", methods=["POST"])
@require_admin
def api_create_user():
    data = request.get_json(force=True)
    username = (data.get("username") or "").strip()
    password = (data.get("password") or "").strip()
    if len(username) < 2 or len(password) < 4:
        return jsonify({"error": "用户名至少 2 位，密码至少 4 位"}), 400
    conn = get_db()
    if conn.execute("SELECT 1 FROM users WHERE username=?", (username,)).fetchone():
        conn.close()
        return jsonify({"error": "用户名已存在"}), 400
    role = (data.get("role") or "member").strip()
    if role not in ROLE_LABELS:
        conn.close()
        return jsonify({"error": f"无效角色，应为: {', '.join(ROLE_LABELS)}"}), 400
    conn.execute(
        "INSERT INTO users (username, password_hash, display_name, dept, role, active, created_at) VALUES (?,?,?,?,?,1,?)",
        (username, generate_password_hash(password),
         (data.get("display_name") or "").strip(), (data.get("dept") or "").strip(),
         role, datetime.now().strftime("%Y-%m-%d %H:%M")),
    )
    conn.commit()
    conn.close()
    return jsonify({"ok": True})


@app.route("/api/users/<int:uid>/toggle", methods=["POST"])
@require_admin
def api_toggle_user(uid: int):
    conn = get_db()
    row = conn.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
    if row is None:
        conn.close()
        return jsonify({"error": "用户不存在"}), 404
    if row["username"] == "admin":
        conn.close()
        return jsonify({"error": "不能停用默认管理员"}), 400
    new_active = 0 if row["active"] else 1
    conn.execute("UPDATE users SET active=? WHERE id=?", (new_active, uid))
    conn.commit()
    conn.close()
    return jsonify({"ok": True, "active": new_active})


@app.route("/api/users/options")
@require_login
def api_users_options():
    """可指派人员候选：所有 active 用户（供指派弹窗 / “我的项目”筛选用）。"""
    conn = get_db()
    rows = conn.execute(
        "SELECT id, username, display_name, dept, role FROM users WHERE active=1 ORDER BY id"
    ).fetchall()
    conn.close()
    return jsonify({"users": [
        {"id": r["id"], "name": r["display_name"] or r["username"],
         "dept": r["dept"], "role": r["role"], "role_label": ROLE_LABELS.get(r["role"], r["role"]), "role_alias": ROLE_ALIASES.get(r["role"], ""), "role_job": ROLE_JOBS.get(r["role"], "")}
        for r in rows
    ]})


@app.route("/api/users/<int:uid>", methods=["PUT"])
@require_admin
def api_update_user(uid: int):
    """更新用户资料：display_name / dept / role（role 需在 6 级角色内；默认 admin 不可降级为 member，可改其它）。"""
    data = request.get_json(force=True)
    conn = get_db()
    row = conn.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
    if row is None:
        conn.close()
        return jsonify({"error": "用户不存在"}), 404
    role = data.get("role")
    if role is not None:
        role = str(role).strip()
        if role not in ROLE_LABELS:
            conn.close()
            return jsonify({"error": f"无效角色，应为: {', '.join(ROLE_LABELS)}"}), 400
        if row["username"] == "admin" and row["role"] == "admin" and role == "member":
            conn.close()
            return jsonify({"error": "默认管理员不可降级为员工"}), 400
    updates, args = [], []
    display_name = data.get("display_name")
    if display_name is not None:
        updates.append("display_name = ?"); args.append(str(display_name).strip())
    dept = data.get("dept")
    if dept is not None:
        updates.append("dept = ?"); args.append(str(dept).strip())
    if role is not None and role != row["role"]:
        updates.append("role = ?"); args.append(role)
    if not updates:
        conn.close()
        return jsonify({"error": "没有可更新的字段"}), 400
    args.append(uid)
    conn.execute(f"UPDATE users SET {', '.join(updates)} WHERE id=?", args)
    conn.commit()
    conn.close()
    return jsonify({"ok": True})


# ---------- 看板 API（均需登录） ----------
@app.route("/api/tasks")
@require_login
def api_tasks():
    conn = get_db()
    dept = request.args.get("dept", "")
    only_biddable = request.args.get("biddable", "0") == "1"
    nature = request.args.get("nature", "")
    status = request.args.get("status", "")   # 逗号分隔多值，如 bid,won
    q = "SELECT * FROM tasks"
    conds, args = [], []
    # 部门数据隔离：member 强制只看本部门（忽略请求中的 dept 参数）
    scope_conds, scope_args = dept_scope_for(current_user())
    conds.extend(scope_conds)
    args.extend(scope_args)
    if dept and not scope_conds:
        conds.append("dept = ?")
        args.append(dept)
    if only_biddable:
        conds.append("biddable = 1")
    if nature:
        conds.append("nature = ?")
        args.append(nature)
    if status:
        statuses = [s.strip() for s in status.split(",") if s.strip()]
        if statuses:
            conds.append("status IN (" + ",".join("?" for _ in statuses) + ")")
            args.extend(statuses)
    if conds:
        q += " WHERE " + " AND ".join(conds)
    q += " ORDER BY CASE dept WHEN '信息化事业部' THEN 0 WHEN '培训事业部' THEN 1 WHEN '教育研究院' THEN 2 WHEN '国际交流' THEN 3 WHEN '品牌文化' THEN 4 ELSE 5 END, biddable DESC, deadline"
    rows = conn.execute(q, args).fetchall()
    tasks = []
    for r in rows:
        t = _enrich_task(row_task(r))
        pr = conn.execute(
            "SELECT name, content, ts FROM progress WHERE task_id=? ORDER BY ts DESC, id DESC", (t["id"],)
        ).fetchall()
        t["progress"] = [dict(p) for p in pr]
        tasks.append(t)
    conn.close()
    return jsonify({"tasks": tasks})


@app.route("/api/tasks", methods=["POST"])
@require_login
def api_create_task():
    """手动添加业务机会。"""
    import time as _time

    data = request.get_json(force=True)
    title = (data.get("title") or "").strip()
    if len(title) < 4:
        return jsonify({"error": "项目标题至少 4 个字"}), 400
    nature = (data.get("nature") or "投标机会").strip()
    if nature not in ("投标机会", "结果参考", "市场情报"):
        nature = "投标机会"
    biddable = 1 if nature == "投标机会" else 0
    budget_raw = (data.get("budget_raw") or "").strip()
    budget_val = None
    m = __import__("re").search(r"([\d.]+)", budget_raw)
    if m:
        try:
            budget_val = round(float(m.group(1)), 2)
        except ValueError:
            budget_val = None
    tid = f"manual_{int(_time.time() * 1000)}_{__import__('secrets').token_hex(2)}"
    now = datetime.now().strftime("%Y-%m-%d")
    conn = get_db()
    conn.execute(
        "INSERT INTO tasks (id,title,dept,sub,url,budget_raw,budget_val,deadline,buyer,qual,biddable,supplier,pub_date,status,nature,remark,manual) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,1)",
        (tid, title, (data.get("dept") or "信息化事业部").strip(), (data.get("sub") or "").strip(),
         (data.get("url") or "").strip(), budget_raw, budget_val, (data.get("deadline") or "").strip(),
         (data.get("buyer") or "").strip(), (data.get("qual") or "").strip(), biddable,
         (data.get("supplier") or "").strip(), now, "pending", nature, (data.get("remark") or "").strip()),
    )
    conn.commit()
    user = current_user() or {}
    actor = user.get("display_name") or user.get("username") or ""
    _link_customer(conn, tid, (data.get("buyer") or "").strip(), (data.get("dept") or "").strip(),
                   actor, actor=actor)
    _log_event(conn, "task", tid, "task_created", {"title": title, "source": "manual"}, actor=actor)
    row = conn.execute("SELECT * FROM tasks WHERE id=?", (tid,)).fetchone()
    task = _enrich_task(row_task(row))
    task["progress"] = []
    conn.close()
    return jsonify({"ok": True, "id": tid, "task": task})


@app.route("/api/tasks/<task_id>", methods=["GET"])
@require_login
def api_get_task(task_id: str):
    """任务详情：返回全部字段 + progress 时间线（供详情视图/页面刷新使用）。"""
    conn = get_db()
    row = conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
    if row is None:
        conn.close()
        return jsonify({"error": "任务不存在"}), 404
    task = _enrich_task(row_task(row))
    pr = conn.execute(
        "SELECT name, content, ts FROM progress WHERE task_id=? ORDER BY ts DESC, id DESC", (task_id,)
    ).fetchall()
    task["progress"] = [dict(p) for p in pr]
    conn.close()
    return jsonify({"task": task})


@app.route("/api/tasks/<task_id>", methods=["DELETE"])
@require_login
def api_delete_task(task_id: str):
    """删除业务机会（连同其进展反馈）。不可恢复。"""
    conn = get_db()
    cur = conn.execute("DELETE FROM tasks WHERE id=?", (task_id,))
    conn.execute("DELETE FROM progress WHERE task_id=?", (task_id,))
    conn.commit()
    conn.close()
    if cur.rowcount == 0:
        return jsonify({"error": "任务不存在"}), 404
    return jsonify({"ok": True})


@app.route("/api/tasks/<task_id>", methods=["PUT"])
@require_login
def api_update_task(task_id: str):
    """编辑业务机会：部分更新（只更新请求中出现的字段）。

    - budget_raw 变化时重新解析 budget_val（与手动添加保持一致）；
    - nature 变化时同步 biddable（投标机会 -> 可投标）；
    - status 变更后同步 Obsidian 跟进卡。
    """
    import re as _re

    data = request.get_json(force=True)
    conn = get_db()
    row = conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
    if row is None:
        conn.close()
        return jsonify({"error": "任务不存在"}), 404

    updates, args = [], []

    def set_field(f: str, v):
        updates.append(f"{f} = ?")
        args.append(v)

    title = data.get("title")
    if title is not None:
        title = str(title).strip()
        if len(title) < 4:
            conn.close()
            return jsonify({"error": "项目标题至少 4 个字"}), 400
        set_field("title", title)
    for f in ("dept", "sub", "deadline", "buyer", "url", "qual", "remark"):
        if f in data:
            set_field(f, str(data.get(f) or "").strip())
    if "status" in data:
        status = (data.get("status") or "").strip()
        if status not in STATUSES:
            conn.close()
            return jsonify({"error": f"无效状态: {status}"}), 400
        set_field("status", status)
    if "nature" in data:
        nature = (data.get("nature") or "").strip()
        if nature not in ("投标机会", "结果参考", "市场情报"):
            conn.close()
            return jsonify({"error": "无效性质，应为 投标机会/结果参考/市场情报"}), 400
        set_field("nature", nature)
        set_field("biddable", 1 if nature == "投标机会" else 0)
    if "budget_raw" in data:
        budget_raw = str(data.get("budget_raw") or "").strip()
        set_field("budget_raw", budget_raw)
        budget_val = None
        m = _re.search(r"([\d.]+)", budget_raw)
        if m:
            try:
                budget_val = round(float(m.group(1)), 2)
            except ValueError:
                budget_val = None
        set_field("budget_val", budget_val)
    if not updates:
        conn.close()
        return jsonify({"error": "没有可更新的字段"}), 400

    args.append(task_id)
    cur = conn.execute(f"UPDATE tasks SET {', '.join(updates)} WHERE id = ?", args)
    conn.commit()
    obsidian_path = None
    if cur.rowcount:
        obsidian_path = sync_obsidian(conn, task_id)
    row = conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
    task = _enrich_task(row_task(row))
    pr = conn.execute(
        "SELECT name, content, ts FROM progress WHERE task_id=? ORDER BY ts DESC, id DESC", (task_id,)
    ).fetchall()
    task["progress"] = [dict(p) for p in pr]
    conn.close()
    return jsonify({"ok": True, "task": task, "obsidian": obsidian_path})


@app.route("/api/stats")
@require_login
def api_stats():
    conn = get_db()
    rows = conn.execute(
        "SELECT dept, biddable, COUNT(*) AS n, COALESCE(SUM(budget_val),0) AS total FROM tasks GROUP BY dept, biddable"
    ).fetchall()
    stats = {}
    for r in rows:
        s = stats.setdefault(r["dept"], {"dept": r["dept"], "biddable": 0, "ref": 0, "budget": 0.0, "by_status": {}})
        if r["biddable"]:
            s["biddable"] = r["n"]
            s["budget"] = round(r["total"] or 0, 2)
        else:
            s["ref"] = r["n"]
    status_rows = conn.execute("SELECT dept, status, COUNT(*) AS n FROM tasks GROUP BY dept, status").fetchall()
    for r in status_rows:
        stats.setdefault(r["dept"], {"dept": r["dept"], "biddable": 0, "ref": 0, "budget": 0.0, "by_status": {}})
        stats[r["dept"]]["by_status"][r["status"]] = r["n"]
    conn.close()
    return jsonify({"stats": list(stats.values()), "status_labels": STATUS_LABELS})


def sync_obsidian(conn: sqlite3.Connection, task_id: str) -> str | None:
    """把任务的当前信息 + 全部进展同步为 Obsidian 跟进卡片。返回卡片路径。"""
    if not OBSIDIAN_VAULT:
        return None
    row = conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
    if row is None:
        return None
    try:
        from datetime import datetime as _dt

        from yundian.models import FeedbackMessage, FollowUp
        from yundian.storage.obsidian import ObsidianWriter

        pr = conn.execute(
            "SELECT name, content, ts FROM progress WHERE task_id=? ORDER BY ts", (task_id,)
        ).fetchall()
        messages = []
        for p in pr:
            try:
                ts = _dt.strptime(p["ts"], "%Y-%m-%d %H:%M")
            except ValueError:
                ts = _dt.now()
            messages.append(FeedbackMessage(sender=p["name"] or "匿名", text=p["content"], ts=ts))
        fu = FollowUp(
            project_title=row["title"][:60],
            source=row["dept"],
            url=row["url"],
            reason=f"看板跟进 ｜ {row['sub']} ｜ 状态：{STATUS_LABELS.get(row['status'], row['status'])}",
            messages=messages,
        )
        writer = ObsidianWriter(OBSIDIAN_VAULT, section=OBSIDIAN_SECTION)
        path = writer.write_followup(fu)
        return str(path)
    except Exception:
        return None


@app.route("/api/tasks/<task_id>/progress", methods=["POST"])
@require_login
def api_add_progress(task_id: str):
    data = request.get_json(force=True)
    user = current_user()
    name = (data.get("name") or "").strip() or user["display_name"] or user["username"]
    content = (data.get("content") or "").strip()
    if not content:
        return jsonify({"error": "反馈内容不能为空"}), 400
    conn = get_db()
    if conn.execute("SELECT 1 FROM tasks WHERE id=?", (task_id,)).fetchone() is None:
        conn.close()
        return jsonify({"error": "任务不存在"}), 404
    ts = datetime.now().strftime("%Y-%m-%d %H:%M")
    conn.execute(
        "INSERT INTO progress (task_id, name, content, ts) VALUES (?,?,?,?)",
        (task_id, name, content, ts),
    )
    conn.commit()
    _log_event(conn, "task", task_id, "progress_added", {"content": content}, actor=name)
    obsidian_path = sync_obsidian(conn, task_id)
    conn.close()
    return jsonify({"ok": True, "progress": {"name": name, "content": content, "ts": ts}, "obsidian": obsidian_path})


@app.route("/api/tasks/<task_id>/status", methods=["POST"])
@require_login
def api_set_status(task_id: str):
    data = request.get_json(force=True)
    status = data.get("status", "")
    if status not in STATUSES:
        return jsonify({"error": f"无效状态: {status}"}), 400
    conn = get_db()
    prev = conn.execute("SELECT status FROM tasks WHERE id=?", (task_id,)).fetchone()
    cur = conn.execute("UPDATE tasks SET status=? WHERE id=?", (status, task_id))
    conn.commit()
    obsidian_path = None
    if cur.rowcount:
        user = current_user() or {}
        _log_event(conn, "task", task_id, "status_changed",
                   {"from": prev["status"] if prev else "", "to": status},
                   actor=user.get("display_name") or user.get("username") or "")
        obsidian_path = sync_obsidian(conn, task_id)
    conn.close()
    if cur.rowcount == 0:
        return jsonify({"error": "任务不存在"}), 404
    return jsonify({"ok": True, "status": status, "label": STATUS_LABELS[status], "obsidian": obsidian_path})


@app.route("/api/tasks/<task_id>/assign", methods=["POST"])
@require_roles("admin", "general_manager", "vice_general_manager")
def api_assign_task(task_id: str):
    """指派任务：设置主负责人(owner)与分管领导(leader)，可只传其一；null/空串=取消指派。

    每个项目仅一个主负责人、一个分管领导（字段天然唯一）。
    请求体示例：{"owner_id": 3, "leader_id": 5} 或 {"owner_id": null}（取消主负责人）。
    """
    data = request.get_json(force=True)
    conn = get_db()
    if conn.execute("SELECT 1 FROM tasks WHERE id=?", (task_id,)).fetchone() is None:
        conn.close()
        return jsonify({"error": "任务不存在"}), 404

    def resolve_assignee(key: str):
        """返回 (user_id, name)；None=未提供不改动；False=用户无效；("","")=取消指派。"""
        if key not in data:
            return None
        val = data.get(key)
        if val is None or str(val).strip() in ("", "0"):
            return ("", "")
        try:
            uid = int(val)
        except (TypeError, ValueError):
            return False
        urow = conn.execute("SELECT * FROM users WHERE id=? AND active=1", (uid,)).fetchone()
        if urow is None:
            return False
        return (str(urow["id"]), urow["display_name"] or urow["username"])

    owner = resolve_assignee("owner_id")
    if owner is False:
        conn.close()
        return jsonify({"error": "主负责人不存在或已停用"}), 400
    leader = resolve_assignee("leader_id")
    if leader is False:
        conn.close()
        return jsonify({"error": "分管领导不存在或已停用"}), 400

    updates, args = [], []
    if owner is not None:
        updates.append("owner_id = ?"); args.append(owner[0])
        updates.append("owner_name = ?"); args.append(owner[1])
    if leader is not None:
        updates.append("leader_id = ?"); args.append(leader[0])
        updates.append("leader_name = ?"); args.append(leader[1])
    if not updates:
        conn.close()
        return jsonify({"error": "没有可指派的字段"}), 400
    args.append(task_id)
    cur = conn.execute(f"UPDATE tasks SET {', '.join(updates)} WHERE id=?", args)
    conn.commit()
    obsidian_path = None
    if cur.rowcount:
        obsidian_path = sync_obsidian(conn, task_id)  # 尽力同步，失败内部已捕获
    row = conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
    task = _enrich_task(row_task(row))
    _log_event(conn, "task", task_id, "assigned",
               {"owner": row["owner_name"], "leader": row["leader_name"],
                "actor": (current_user() or {}).get("username", "")})
    conn.close()
    return jsonify({"ok": True, "task": task, "obsidian": obsidian_path})


@app.route("/api/tasks/<task_id>/claim", methods=["POST"])
@require_login
def api_claim_task(task_id: str):
    """认领任务（F14）：被指派人确认认领，认领后成为主负责人。

    - 仅当前登录用户是任务的 owner_id 或 leader_id 时允许；
    - owner_id 原为空的任务允许任何登录用户认领（“我的项目”里被指派人一键认领）；
    - 认领后 owner_id/owner_name 更新为当前用户，并在进展时间线插入“✅ 已认领该项目”。
    """
    user = current_user()
    conn = get_db()
    row = conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
    if row is None:
        conn.close()
        return jsonify({"error": "任务不存在"}), 404
    task = row_task(row)
    owner_id = str(task["owner_id"] or "")
    if owner_id:
        if str(user["id"]) not in (owner_id, str(task["leader_id"] or "")):
            conn.close()
            return jsonify({"error": "仅主负责人或分管领导可认领该项目"}), 403
    if owner_id != str(user["id"]):
        name = user["display_name"] or user["username"]
        ts = datetime.now().strftime("%Y-%m-%d %H:%M")
        conn.execute(
            "UPDATE tasks SET owner_id=?, owner_name=? WHERE id=?",
            (str(user["id"]), name, task_id),
        )
        conn.execute(
            "INSERT INTO progress (task_id, name, content, ts) VALUES (?,?,?,?)",
            (task_id, name, "✅ 已认领该项目", ts),
        )
        conn.commit()
        _log_event(conn, "task", task_id, "claimed", {"owner": name}, actor=name)
        obsidian_path = sync_obsidian(conn, task_id)
    else:
        obsidian_path = None  # 已是主负责人，不重复写认领记录
    row = conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
    result = _enrich_task(row_task(row))
    conn.close()
    return jsonify({"ok": True, "task": result, "obsidian": obsidian_path})


@app.route("/api/tasks/<task_id>/transfer", methods=["POST"])
@require_login
def api_transfer_task(task_id: str):
    """转派主负责人（F14）：把 owner 转给 {owner_id}（校验用户 active；owner_id=null 取消主责）。

    权限：admin / general_manager / vice_general_manager（与 assign 一致），或当前主负责人本人。
    转派记录写入进展时间线（🔄 已转派给 X）。
    """
    data = request.get_json(force=True)
    user = current_user()
    conn = get_db()
    row = conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
    if row is None:
        conn.close()
        return jsonify({"error": "任务不存在"}), 404
    task = row_task(row)
    # 权限：管理角色，或当前主负责人本人
    if user["role"] not in ("admin", "general_manager", "vice_general_manager") \
            and str(user["id"]) != str(task["owner_id"] or ""):
        conn.close()
        return jsonify({"error": "无权限"}), 403

    val = data.get("owner_id")
    if val is None or str(val).strip() in ("", "0"):
        new_owner_id, new_owner_name = "", ""
        note = "🔄 已取消主负责人"
    else:
        try:
            uid = int(val)
        except (TypeError, ValueError):
            conn.close()
            return jsonify({"error": "主负责人不存在或已停用"}), 400
        urow = conn.execute("SELECT * FROM users WHERE id=? AND active=1", (uid,)).fetchone()
        if urow is None:
            conn.close()
            return jsonify({"error": "主负责人不存在或已停用"}), 400
        new_owner_id = str(urow["id"])
        new_owner_name = urow["display_name"] or urow["username"]
        note = f"🔄 已转派给 {new_owner_name}"

    actor = user["display_name"] or user["username"]
    ts = datetime.now().strftime("%Y-%m-%d %H:%M")
    conn.execute(
        "UPDATE tasks SET owner_id=?, owner_name=? WHERE id=?",
        (new_owner_id, new_owner_name, task_id),
    )
    conn.execute(
        "INSERT INTO progress (task_id, name, content, ts) VALUES (?,?,?,?)",
        (task_id, actor, note, ts),
    )
    conn.commit()
    obsidian_path = sync_obsidian(conn, task_id)
    row = conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
    result = _enrich_task(row_task(row))
    conn.close()
    return jsonify({"ok": True, "task": result, "obsidian": obsidian_path})


# ---------- v0.1.1：管理后台 + 报表摘要/导出（见 admin_routes.py，最小注册） ----------
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))
from admin_routes import admin_bp, setup_admin
from v3_routes import setup_v3, v3_bp

setup_admin(sys.modules[__name__])
setup_v3(sys.modules[__name__])
app.register_blueprint(admin_bp)
app.register_blueprint(v3_bp)


if __name__ == "__main__":
    init_db()
    print("=" * 60)
    print("TenderRadar 业务机会跟进看板（登录权限版）")
    print("本机访问:  http://127.0.0.1:8000")
    print("局域网访问: http://<本机IP>:8000")
    print("默认账号:  admin / admin123（请登录后在管理页修改）")
    print("Obsidian 同步: " + ("已启用 -> " + str(Path(OBSIDIAN_VAULT) / OBSIDIAN_SECTION) if OBSIDIAN_VAULT else "未启用"))
    print("按 Ctrl+C 停止")
    print("=" * 60)
    app.run(host="0.0.0.0", port=8000, debug=False)
