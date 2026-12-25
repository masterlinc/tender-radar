"""客户主数据：从机会的采购单位字段沉淀客户，并给出客户级汇总。"""

from __future__ import annotations

import sqlite3
import uuid
from datetime import datetime


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _rows(conn: sqlite3.Connection) -> sqlite3.Connection:
    """统一按列名取值；调用方传普通连接时也不会因 tuple 取值报错。"""
    if conn.row_factory is None:
        conn.row_factory = sqlite3.Row
    return conn


def new_id() -> str:
    return uuid.uuid4().hex[:12]


def find_customer(conn: sqlite3.Connection, name: str) -> sqlite3.Row | None:
    conn = _rows(conn)
    name = (name or "").strip()
    if not name:
        return None
    return conn.execute(
        "SELECT * FROM customers WHERE name = ? OR alias = ? LIMIT 1", (name, name)
    ).fetchone()


def ensure_customer(
    conn: sqlite3.Connection,
    name: str,
    dept: str = "",
    owner: str = "",
    region: str = "",
) -> str | None:
    """按名称找客户，没有就建一条。名称即天然主键，别名走 alias 字段。"""
    conn = _rows(conn)
    name = (name or "").strip()
    if not name:
        return None
    row = find_customer(conn, name)
    if row is not None:
        # 补齐空字段，不覆盖已有值
        sets, args = [], []
        if dept and not row["dept"]:
            sets.append("dept = ?"); args.append(dept)
        if owner and not row["owner"]:
            sets.append("owner = ?"); args.append(owner)
        if region and not row["region"]:
            sets.append("region = ?"); args.append(region)
        if sets:
            conn.execute(
                f"UPDATE customers SET {', '.join(sets)}, updated_at = ? WHERE id = ?",
                (*args, _now(), row["id"]),
            )
            conn.commit()
        return row["id"]
    cid = new_id()
    ts = _now()
    conn.execute(
        "INSERT INTO customers (id, name, alias, region, dept, owner, temperature, cycle_days, created_at, updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?)",
        (cid, name, "", region, dept, owner, "", None, ts, ts),
    )
    conn.commit()
    return cid


def backfill_customers(conn: sqlite3.Connection) -> dict[str, int]:
    """把历史机会的采购单位补成客户，并回填 tasks.customer_id。"""
    conn = _rows(conn)
    rows = conn.execute(
        "SELECT id, buyer, dept, owner_name FROM tasks WHERE IFNULL(buyer,'') <> '' AND IFNULL(customer_id,'') = ''"
    ).fetchall()
    created = linked = 0
    for r in rows:
        before = find_customer(conn, r["buyer"])
        cid = ensure_customer(conn, r["buyer"], dept=r["dept"] or "", owner=r["owner_name"] or "")
        if cid is None:
            continue
        if before is None:
            created += 1
        conn.execute("UPDATE tasks SET customer_id = ? WHERE id = ?", (cid, r["id"]))
        linked += 1
    conn.commit()
    return {"customers_created": created, "tasks_linked": linked}


def customer_rollup(conn: sqlite3.Connection, customer_id: str) -> dict:
    """客户级汇总：项目数、中标数、中标金额、最近成交与复购窗口。"""
    conn = _rows(conn)
    rows = conn.execute(
        "SELECT id, status, budget_val, pub_date, deadline FROM tasks WHERE customer_id = ?", (customer_id,)
    ).fetchall()
    won = [r for r in rows if r["status"] == "won"]
    amount = sum(float(r["budget_val"] or 0) for r in won)
    dates = sorted((r["deadline"] or r["pub_date"] or "") for r in won if (r["deadline"] or r["pub_date"]))
    last = dates[-1] if dates else ""
    window = "—"
    if len(dates) >= 2:
        window = "临近" if _months_between(dates[-2], dates[-1]) >= 10 else "下季度"
    return {
        "projects": len(rows),
        "wins": len(won),
        "won_amount": round(amount, 2),
        "last_deal_at": last,
        "window": window,
    }


def _months_between(a: str, b: str) -> int:
    """粗算两个日期字符串之间的月数，解析不了就返回 0。"""
    from yundian.storage.deals import parse_deadline

    da, db = parse_deadline(a), parse_deadline(b)
    if not da or not db:
        return 0
    return abs((db.year - da.year) * 12 + (db.month - da.month))
