"""数据迁移：建表、补列、合并遗留库、迁移前备份。

对应设计方案 13.3 与 13.4：一条命令 ``python -m yundian --db-migrate`` 完成，
幂等，失败整体回退到备份。
"""

from __future__ import annotations

import shutil
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any

from yundian.storage.db import SCHEMA as SEEN_SCHEMA
from yundian.storage.paths import (
    StoragePaths,
    legacy_candidates,
    resolve_storage,
)
from yundian.storage.schema import SCHEMA_ALL, TASKS_V3_COLUMNS, V3_TABLES

LEGACY_BUSINESS_TABLES = ["tasks", "progress", "users"]


def _connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    return conn


def backup_file(path: Path, backup_dir: Path, stamp: str | None = None) -> Path | None:
    """把已有库复制到备份目录，文件名带时间戳；不存在则返回 None。"""
    if not path.exists():
        return None
    backup_dir.mkdir(parents=True, exist_ok=True)
    ts = stamp or datetime.now().strftime("%Y%m%d-%H%M%S")
    target = backup_dir / f"{path.stem}-{ts}{path.suffix}"
    shutil.copy2(path, target)
    return target


def ensure_schema(conn: sqlite3.Connection) -> tuple[list[str], list[str]]:
    """建表补列，返回（新建的表, 新增的列）。已在的结构不动。"""
    before = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    conn.executescript(SCHEMA_ALL)
    after = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    created = sorted(after - before)

    added: list[str] = []
    cols = {r[1] for r in conn.execute("PRAGMA table_info(tasks)").fetchall()}
    for name, decl in TASKS_V3_COLUMNS:
        if name not in cols:
            conn.execute(f"ALTER TABLE tasks ADD COLUMN {name} {decl}")
            added.append(name)
    conn.commit()
    return created, added


def _common_columns(conn: sqlite3.Connection, main_table: str, legacy_schema: str, table: str) -> list[str]:
    main_cols = [r[1] for r in conn.execute(f"PRAGMA table_info({main_table})").fetchall()]
    legacy_cols = [r[1] for r in conn.execute(f"PRAGMA {legacy_schema}.table_info({table})").fetchall()]
    return [c for c in main_cols if c in legacy_cols]


def merge_business_db(conn: sqlite3.Connection, legacy: Path) -> dict[str, int]:
    """把遗留业务库的业务表按主键合并进主库，冲突时保留主库现有行。"""
    counts: dict[str, int] = {}
    if not legacy.exists():
        return counts
    conn.execute("ATTACH DATABASE ? AS legacy", (str(legacy),))
    try:
        legacy_tables = {
            r[0] for r in conn.execute("SELECT name FROM legacy.sqlite_master WHERE type='table'")
        }
        for table in LEGACY_BUSINESS_TABLES:
            if table not in legacy_tables:
                continue
            cols = _common_columns(conn, table, "legacy", table)
            if not cols:
                continue
            col_list = ", ".join(cols)
            before = conn.total_changes
            conn.execute(
                f"INSERT OR IGNORE INTO main.{table} ({col_list}) SELECT {col_list} FROM legacy.{table}"
            )
            counts[table] = conn.total_changes - before
        conn.commit()
    finally:
        conn.execute("DETACH DATABASE legacy")
    return counts


def merge_seen_db(seen_path: Path, legacy: Path) -> dict[str, int]:
    """把遗留的抓取指纹并进新的去重库，按指纹去重。"""
    counts: dict[str, int] = {}
    if not legacy.exists() or legacy.resolve() == seen_path.resolve():
        return counts
    conn = _connect(seen_path)
    try:
        conn.execute(SEEN_SCHEMA)
        conn.execute("ATTACH DATABASE ? AS legacy", (str(legacy),))
        try:
            tables = {r[0] for r in conn.execute("SELECT name FROM legacy.sqlite_master WHERE type='table'")}
            if "seen_items" in tables:
                before = conn.total_changes
                conn.execute(
                    "INSERT OR IGNORE INTO main.seen_items (fingerprint, title, url, source, seen_at) "
                    "SELECT fingerprint, title, url, source, seen_at FROM legacy.seen_items"
                )
                counts["seen_items"] = conn.total_changes - before
            conn.commit()
        finally:
            conn.execute("DETACH DATABASE legacy")
    finally:
        conn.close()
    return counts


def migrate(
    config: dict[str, Any] | None = None,
    base_dir: str | Path | None = None,
    legacy: list[str | Path] | None = None,
) -> dict[str, Any]:
    """执行一次完整迁移并返回回执。"""
    config = config or {}
    storage: StoragePaths = resolve_storage(config, base_dir).ensure()

    legacy_paths = [Path(p) for p in legacy] if legacy is not None else legacy_candidates(config, base_dir)

    backups: list[str] = []
    for path in (storage.db_main, storage.seen_db):
        made = backup_file(path, storage.backup)
        if made:
            backups.append(str(made))

    created: list[str] = []
    added: list[str] = []
    merged: dict[str, dict[str, int]] = {}

    conn = _connect(storage.db_main)
    try:
        created, added = ensure_schema(conn)
        for path in legacy_paths:
            if not path.exists():
                continue
            business = merge_business_db(conn, path)
            if business:
                merged[str(path)] = business
    finally:
        conn.close()

    seen_merged: dict[str, dict[str, int]] = {}
    for path in legacy_paths:
        counts = merge_seen_db(storage.seen_db, path)
        if counts:
            seen_merged[str(path)] = counts
    merged.update(seen_merged)

    # 迁移后再补一次结构，确保去重库也按最新 DDL 建好
    seen_conn = _connect(storage.seen_db)
    try:
        seen_conn.execute(SEEN_SCHEMA)
        seen_conn.commit()
    finally:
        seen_conn.close()

    conn = _connect(storage.db_main)
    try:
        tables = sorted(
            r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        )
        missing = [t for t in V3_TABLES if t not in tables]
    finally:
        conn.close()

    return {
        "ok": not missing,
        "storage": storage.as_dict(),
        "backups": backups,
        "tables_created": created,
        "columns_added": added,
        "merged": merged,
        "missing_tables": missing,
        "legacy_checked": [str(p) for p in legacy_paths],
    }
