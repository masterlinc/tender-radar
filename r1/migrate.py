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
    rebuilt = _milestone_kind(conn)
    return {"columnAdded": added_column, "grantTables": not has_grants,
            "grantsIssued": made, "milestoneRebuilt": rebuilt}


def _milestone_kind(conn) -> bool:
    """milestone.kind 增加了 'need'（需求时间）。SQLite 改不了 CHECK，只能重建表。

    旧库若还带着老的 CHECK，用户说「月底前要采购」保存就会 500。
    """
    row = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='milestone'").fetchone()
    if not row or "'need'" in (row[0] or ""):
        return False
    cols = [r[1] for r in conn.execute("PRAGMA table_info(milestone)").fetchall()]
    text = (Path(__file__).parent / "schema.sql").read_text(encoding="utf-8")
    start = text.index("CREATE TABLE milestone(")
    end = text.index("CREATE INDEX milestone_next", start)
    seg = text[start:end].replace("CREATE TABLE milestone(", "CREATE TABLE milestone__new(", 1)
    names = ", ".join(cols)
    # 有触发器引用 milestone，DROP TABLE 时会重新解析而报错，先摘掉、后恢复
    trigs = [(r[0], r[1]) for r in conn.execute("SELECT name, sql FROM sqlite_master WHERE type='trigger'")
             if "milestone" in (r[1] or "")]
    conn.execute("PRAGMA foreign_keys=OFF")
    try:
        for name, _sql in trigs:
            conn.execute(f"DROP TRIGGER IF EXISTS {name}")
        conn.executescript(seg)
        conn.execute(f"INSERT INTO milestone__new({names}) SELECT {names} FROM milestone")
        conn.execute("DROP TABLE milestone")
        conn.execute("ALTER TABLE milestone__new RENAME TO milestone")
        conn.execute("CREATE INDEX IF NOT EXISTS milestone_next ON milestone(project_id,state,due_at)")
        for _name, sql in trigs:
            conn.executescript(sql)
        conn.commit()
    finally:
        conn.execute("PRAGMA foreign_keys=ON")
    return True
