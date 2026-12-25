"""事件流：状态迁移、节点动作、人工操作都写一条事件。

客户时间线、停滞检测、周报数字都从 events 聚合，不再各自写一套查询。
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from typing import Any


def record_event(
    conn: sqlite3.Connection,
    entity: str,
    entity_id: str,
    type: str,
    payload: dict[str, Any] | str | None = None,
    actor: str = "",
    at: str | None = None,
) -> int:
    """写一条事件，返回自增 id。payload 为 dict 时存 JSON 文本。"""
    if payload is None or isinstance(payload, str):
        body = payload or ""
    else:
        body = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    ts = at or datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    cur = conn.execute(
        "INSERT INTO events (entity, entity_id, type, payload, actor, at, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (entity, entity_id, type, body, actor, ts, ts, ts),
    )
    conn.commit()
    return int(cur.lastrowid)


def timeline(conn: sqlite3.Connection, entity: str, entity_id: str, limit: int = 50) -> list[dict]:
    """按时间倒序取某一对象的事件，供客户时间线与详情页使用。"""
    rows = conn.execute(
        "SELECT id, entity, entity_id, type, payload, actor, at FROM events "
        "WHERE entity = ? AND entity_id = ? ORDER BY at DESC, id DESC LIMIT ?",
        (entity, entity_id, limit),
    ).fetchall()
    out = []
    for r in rows:
        item = {k: r[k] for k in r.keys()}
        raw = item.get("payload") or ""
        if raw.startswith("{"):
            try:
                item["payload"] = json.loads(raw)
            except ValueError:
                pass
        out.append(item)
    return out
