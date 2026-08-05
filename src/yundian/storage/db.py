from __future__ import annotations

import sqlite3
from datetime import datetime
from pathlib import Path

from yundian.models import TenderItem

SCHEMA = """
CREATE TABLE IF NOT EXISTS seen_items (
    fingerprint TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    url TEXT NOT NULL,
    source TEXT NOT NULL,
    seen_at TEXT NOT NULL
);
"""


class Store:
    """SQLite 存储：保存已见招标指纹，供跨天去重。"""

    def __init__(self, db_path: str | Path):
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(db_path))
        self.conn.execute(SCHEMA)
        self.conn.commit()

    def filter_new(self, items: list[TenderItem]) -> list[TenderItem]:
        """返回批次内与历史均未见过的条目。"""
        fps = [i.fingerprint for i in items]
        seen_fps = set()
        if fps:
            placeholders = ",".join("?" * len(fps))
            rows = self.conn.execute(
                f"SELECT fingerprint FROM seen_items WHERE fingerprint IN ({placeholders})", fps
            ).fetchall()
            seen_fps = {r[0] for r in rows}
        out: list[TenderItem] = []
        batch_seen: set[str] = set()
        for item in items:
            if item.fingerprint in seen_fps or item.fingerprint in batch_seen:
                continue
            batch_seen.add(item.fingerprint)
            out.append(item)
        return out

    def mark_seen(self, items: list[TenderItem]) -> int:
        now = datetime.now().isoformat()
        rows = [
            (i.fingerprint, i.title, i.url, i.source, now)
            for i in items
        ]
        self.conn.executemany(
            "INSERT OR IGNORE INTO seen_items (fingerprint, title, url, source, seen_at) VALUES (?, ?, ?, ?, ?)",
            rows,
        )
        self.conn.commit()
        return len(rows)
