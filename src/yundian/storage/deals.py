"""成单环节：七个里程碑、材料清单、报价版本。

节点勾选必须带证据；逾期不改变机会状态，只让节点在成单页变红。
"""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime, timedelta

# 节点顺序与相对投标截止日的天数
MILESTONES: list[tuple[str, str, int]] = [
    ("signup", "报名", -10),
    ("prequal", "资格预审", -8),
    ("clarify", "答疑澄清", -6),
    ("deposit", "保证金", -3),
    ("submit", "投标递交", -1),
    ("open", "开标", 0),
    ("result", "结果公示", 3),
]
MILESTONE_LABELS = {key: label for key, label, _ in MILESTONES}

# 通用材料十二项
COMMON_MATERIALS = [
    "营业执照与资质证书",
    "财务与纳税证明",
    "类似项目业绩证明",
    "法定代表人授权委托书",
    "投标函与报价表",
    "技术响应与偏离表",
    "服务承诺函",
    "廉洁承诺书",
    "中小企业声明函",
    "保证金缴款凭证",
    "投标文件电子版",
    "开标一览表",
]

_DATE_PATTERNS = [
    re.compile(r"(\d{4})\s*[年\-/.]\s*(\d{1,2})\s*[月\-/.]\s*(\d{1,2})"),
]


def parse_deadline(text: str) -> datetime | None:
    """解析截止日文本：支持 2026年12月26日、2026-12-26、2026/12/26 等写法。"""
    if not text:
        return None
    for pat in _DATE_PATTERNS:
        m = pat.search(text)
        if m:
            y, mo, d = (int(x) for x in m.groups())
            hour = minute = 0
            tail = text[m.end():]
            tm = re.search(r"(\d{1,2})\s*[:：]\s*(\d{1,2})", tail)
            if tm:
                hour, minute = int(tm.group(1)), int(tm.group(2))
            try:
                return datetime(y, mo, d, hour, minute)
            except ValueError:
                return None
    return None


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _milestone_id(task_id: str, key: str) -> str:
    return f"{task_id}-{key}"


def generate_milestones(conn: sqlite3.Connection, task_id: str) -> list[dict]:
    """按投标截止日生成七个节点；重复调用不重建已完成节点。"""
    task = conn.execute("SELECT id, deadline FROM tasks WHERE id = ?", (task_id,)).fetchone()
    if task is None:
        return []
    base = parse_deadline(task["deadline"] or "")
    if base is None:
        base = datetime.now().replace(hour=17, minute=0, second=0, microsecond=0)
    for key, label, offset in MILESTONES:
        due = (base + timedelta(days=offset)).strftime("%Y-%m-%d %H:%M")
        conn.execute(
            "INSERT OR IGNORE INTO milestones (id, task_id, type, due_at, done_at, evidence_id, owner, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            (_milestone_id(task_id, key), task_id, key, due, "", "", "", _now(), _now()),
        )
    conn.commit()
    return list_milestones(conn, task_id)


def list_milestones(conn: sqlite3.Connection, task_id: str) -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM milestones WHERE task_id = ? ORDER BY due_at", (task_id,)
    ).fetchall()
    now = datetime.now()
    out = []
    for r in rows:
        due = parse_deadline(r["due_at"] or "")
        done = bool(r["done_at"])
        overdue_days = 0
        if due and not done and due < now:
            overdue_days = max(0, (now.date() - due.date()).days)
        out.append(
            {
                "id": r["id"],
                "type": r["type"],
                "label": MILESTONE_LABELS.get(r["type"], r["type"]),
                "due_at": (r["due_at"] or "").replace(" 00:00:00", "").replace(" 00:00", ""),
                "done_at": r["done_at"],
                "evidence_id": r["evidence_id"],
                "owner": r["owner"],
                "done": done,
                "overdue": overdue_days > 0,
                "overdue_days": overdue_days,
                "days_left": max(0, (due.date() - now.date()).days) if due and not done else None,
            }
        )
    return out


def complete_milestone(
    conn: sqlite3.Connection,
    milestone_id: str,
    evidence: str,
    actor: str = "",
) -> tuple[dict | None, str]:
    """勾选节点。证据为空直接拒绝——这是成单页唯一的硬规则。"""
    evidence = (evidence or "").strip()
    if not evidence:
        return None, "节点勾选必须关联证据（回执、截图或文件路径）"
    row = conn.execute("SELECT * FROM milestones WHERE id = ?", (milestone_id,)).fetchone()
    if row is None:
        return None, "节点不存在"
    if row["done_at"]:
        return None, "节点已完成"
    ts = _now()
    conn.execute(
        "UPDATE milestones SET done_at = ?, evidence_id = ?, owner = ?, updated_at = ? WHERE id = ?",
        (ts, evidence, actor or row["owner"], ts, milestone_id),
    )
    conn.commit()
    from yundian.storage.events import record_event

    record_event(
        conn,
        "task",
        row["task_id"],
        "milestone_done",
        {"milestone": row["type"], "evidence": evidence},
        actor=actor,
        at=ts,
    )
    updated = conn.execute("SELECT * FROM milestones WHERE id = ?", (milestone_id,)).fetchone()
    return dict(updated), ""


def undo_milestone(conn: sqlite3.Connection, milestone_id: str, actor: str = "") -> bool:
    ts = _now()
    cur = conn.execute(
        "UPDATE milestones SET done_at = '', evidence_id = '', updated_at = ? WHERE id = ?", (ts, milestone_id)
    )
    conn.commit()
    if cur.rowcount:
        from yundian.storage.events import record_event

        row = conn.execute("SELECT task_id, type FROM milestones WHERE id = ?", (milestone_id,)).fetchone()
        record_event(conn, "task", row["task_id"], "milestone_undo", {"milestone": row["type"]}, actor=actor, at=ts)
    return bool(cur.rowcount)


# ---------- 材料清单 ----------

def materials(conn: sqlite3.Connection, task_id: str) -> list[dict]:
    """通用十二项 + 该项目额外勾选项，已交的带证据与时间。"""
    rows = conn.execute(
        "SELECT id, task_id, kind, path, hash, uploaded_at FROM documents WHERE task_id = ? AND kind = 'material' ORDER BY uploaded_at",
        (task_id,),
    ).fetchall()
    submitted = {r["path"]: r for r in rows}
    out = []
    for name in COMMON_MATERIALS:
        row = submitted.get(name)
        out.append(
            {
                "id": row["id"] if row else "",
                "name": name,
                "common": True,
                "done": row is not None,
                "uploaded_at": row["uploaded_at"] if row else "",
            }
        )
    for path, row in submitted.items():
        if path in COMMON_MATERIALS:
            continue
        out.append({"id": row["id"], "name": path, "common": False, "done": True, "uploaded_at": row["uploaded_at"]})
    return out


def material_stats(conn: sqlite3.Connection, task_id: str) -> dict[str, int]:
    """常用十二项的完成度 + 补充材料条数，用于详情页标题计数。"""
    rows = materials(conn, task_id)
    common_done = sum(1 for r in rows if r["common"] and r["done"])
    extra = sum(1 for r in rows if not r["common"])
    return {"common_done": common_done, "common_total": len(COMMON_MATERIALS), "extra": extra}


def _canonical_material(name: str) -> str:
    """把口语写法归到十二项常用材料上，归不上就按补充材料留存。"""
    key = name.strip()
    if key in COMMON_MATERIALS:
        return key
    for item in COMMON_MATERIALS:
        if key in item or item in key:
            return item
    return key


def submit_material(
    conn: sqlite3.Connection, task_id: str, name: str, evidence: str, actor: str = ""
) -> dict | None:
    name = (name or "").strip()
    evidence = (evidence or "").strip()
    if not name or not evidence:
        return None
    name = _canonical_material(name)
    ts = _now()
    exists = conn.execute(
        "SELECT id FROM documents WHERE task_id = ? AND kind = 'material' AND path = ?",
        (task_id, name),
    ).fetchone()
    if exists is not None:
        mid = exists["id"] if hasattr(exists, "keys") else exists[0]
        conn.execute(
            "UPDATE documents SET hash = ?, uploaded_at = ?, updated_at = ? WHERE id = ?",
            (evidence, ts, ts, mid),
        )
        conn.commit()
        from yundian.storage.events import record_event

        record_event(conn, "task", task_id, "material_submitted",
                     {"name": name, "evidence": evidence, "updated": True}, actor=actor, at=ts)
        return {"id": mid, "name": name, "done": True, "uploaded_at": ts, "updated": True}
    mid = f"{task_id}-m{uuid_hex()}"
    conn.execute(
        "INSERT INTO documents (id, task_id, kind, path, hash, uploaded_at, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?)",
        (mid, task_id, "material", name, evidence, ts, ts, ts),
    )
    conn.commit()
    from yundian.storage.events import record_event

    record_event(conn, "task", task_id, "material_submitted", {"name": name, "evidence": evidence}, actor=actor, at=ts)
    return {"id": mid, "name": name, "done": True, "uploaded_at": ts}


def uuid_hex() -> str:
    import uuid

    return uuid.uuid4().hex[:8]


# ---------- 报价 ----------

def quotes(conn: sqlite3.Connection, task_id: str) -> list[dict]:
    rows = conn.execute(
        "SELECT id, version, total, cost, items, created_at FROM quotes WHERE task_id = ? ORDER BY created_at DESC",
        (task_id,),
    ).fetchall()
    return [dict(r) for r in rows]


def add_quote(
    conn: sqlite3.Connection, task_id: str, version: str, total: float, cost: float | None = None, items: str | dict = ""
) -> dict:
    if isinstance(items, dict):
        items = json.dumps(items, ensure_ascii=False)
    ts = _now()
    qid = f"{task_id}-q{uuid_hex()}"
    conn.execute(
        "INSERT INTO quotes (id, task_id, version, total, items, cost, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?)",
        (qid, task_id, version or "", total, items or "", cost, ts, ts),
    )
    conn.execute("UPDATE tasks SET quote_total = ? WHERE id = ?", (total, task_id))
    conn.commit()
    from yundian.storage.events import record_event

    record_event(conn, "task", task_id, "quote_added", {"version": version, "total": total}, at=ts)
    return {"id": qid, "version": version, "total": total, "cost": cost, "items": items, "created_at": ts}
