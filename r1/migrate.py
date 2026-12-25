"""数据结构升级：R1（v1）→ R1.1（v2）。

只做加法，不动既有业务列。可在线上库直接执行（幂等）。
- member 增加 policy_version（授权版本，用于强制旧会话失效）
- 新增 role_grant / access_request 两张授权表
- 旧三角色（admin/manager/member）映射为授权行，并确保存在唯一企业所有者
"""
from __future__ import annotations

from pathlib import Path


def _grants_sql() -> str:
    text = (Path(__file__).parent / "schema.sql").read_text(encoding="utf-8")
    marker = "-- ============ R1.1 多用户与角色：授权表 ============"
    if marker not in text:
        raise RuntimeError("schema.sql 缺少 R1.1 段，无法升级")
    seg = text.split(marker, 1)[1].split("PRAGMA user_version", 1)[0]
    return marker + seg


def upgrade(conn, settings) -> dict:
    from . import policy

    cols = {row[1] for row in conn.execute("PRAGMA table_info(member)").fetchall()}
    added_column = False
    if "policy_version" not in cols:
        conn.execute("ALTER TABLE member ADD COLUMN policy_version INTEGER NOT NULL DEFAULT 1")
        added_column = True

    has_grants = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='role_grant'").fetchone()
    if not has_grants:
        conn.executescript(_grants_sql())

    made = policy.migrate_legacy(conn, settings)
    return {"columnAdded": added_column, "grantTables": not has_grants, "grantsIssued": made}
