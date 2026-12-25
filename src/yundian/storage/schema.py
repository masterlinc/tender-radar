"""数据模型定义：v1.0.0 的三张基表 + v3.0 新增的八张表。

webapp 与迁移命令共用同一份 DDL，避免两处各写一套导致结构漂移。
"""

from __future__ import annotations

SCHEMA_CORE = """
CREATE TABLE IF NOT EXISTS tasks (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    dept TEXT NOT NULL,
    sub TEXT DEFAULT '',
    url TEXT DEFAULT '',
    budget_raw TEXT DEFAULT '',
    budget_val REAL,
    deadline TEXT DEFAULT '',
    buyer TEXT DEFAULT '',
    qual TEXT DEFAULT '',
    biddable INTEGER DEFAULT 0,
    supplier TEXT DEFAULT '',
    pub_date TEXT DEFAULT '',
    status TEXT DEFAULT 'pending',
    nature TEXT DEFAULT '投标机会',
    remark TEXT DEFAULT '',
    manual INTEGER DEFAULT 0,
    owner_id TEXT DEFAULT '',
    owner_name TEXT DEFAULT '',
    leader_id TEXT DEFAULT '',
    leader_name TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS progress (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT NOT NULL,
    name TEXT DEFAULT '',
    content TEXT NOT NULL,
    ts TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT UNIQUE NOT NULL,
    password_hash TEXT NOT NULL,
    display_name TEXT DEFAULT '',
    dept TEXT DEFAULT '',
    role TEXT DEFAULT 'member',
    active INTEGER DEFAULT 1,
    created_at TEXT NOT NULL
);
"""

# v3.0 机会库新增列（不改旧列语义，只补关联与阶段）
TASKS_V3_COLUMNS: list[tuple[str, str]] = [
    ("customer_id", "TEXT DEFAULT ''"),
    ("stage", "TEXT DEFAULT ''"),
    ("quote_total", "REAL"),
    ("result", "TEXT DEFAULT ''"),
]

SCHEMA_V3 = """
CREATE TABLE IF NOT EXISTS customers (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    alias TEXT DEFAULT '',
    region TEXT DEFAULT '',
    dept TEXT DEFAULT '',
    owner TEXT DEFAULT '',
    temperature TEXT DEFAULT '',
    cycle_days INTEGER,
    created_at TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS contacts (
    id TEXT PRIMARY KEY,
    customer_id TEXT NOT NULL,
    name TEXT DEFAULT '',
    title TEXT DEFAULT '',
    phone_enc TEXT DEFAULT '',
    last_touch TEXT DEFAULT '',
    created_at TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS milestones (
    id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL,
    type TEXT NOT NULL,
    due_at TEXT DEFAULT '',
    done_at TEXT DEFAULT '',
    evidence_id TEXT DEFAULT '',
    owner TEXT DEFAULT '',
    created_at TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS documents (
    id TEXT PRIMARY KEY,
    task_id TEXT DEFAULT '',
    kind TEXT DEFAULT '',
    path TEXT DEFAULT '',
    hash TEXT DEFAULT '',
    uploaded_at TEXT DEFAULT '',
    created_at TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS quotes (
    id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL,
    version TEXT DEFAULT '',
    total REAL,
    items TEXT DEFAULT '',
    cost REAL,
    created_at TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    entity TEXT NOT NULL,
    entity_id TEXT NOT NULL,
    type TEXT NOT NULL,
    payload TEXT DEFAULT '',
    actor TEXT DEFAULT '',
    at TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS ai_runs (
    id TEXT PRIMARY KEY,
    capability TEXT NOT NULL,
    model TEXT DEFAULT '',
    prompt_ver TEXT DEFAULT '',
    input_digest TEXT DEFAULT '',
    output TEXT DEFAULT '',
    accepted INTEGER DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS app_config (
    key TEXT PRIMARY KEY,
    value TEXT DEFAULT '',
    updated_at TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_events_entity ON events (entity, entity_id, at);
CREATE INDEX IF NOT EXISTS idx_milestones_task ON milestones (task_id, due_at);
CREATE INDEX IF NOT EXISTS idx_documents_task ON documents (task_id);
CREATE INDEX IF NOT EXISTS idx_contacts_customer ON contacts (customer_id);
"""

SCHEMA_ALL = SCHEMA_CORE + SCHEMA_V3

V3_TABLES = [
    "customers",
    "contacts",
    "milestones",
    "documents",
    "quotes",
    "events",
    "ai_runs",
    "app_config",
]
