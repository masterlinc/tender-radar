"""v3.0 存储归一：路径解析、迁移建表补列、遗留库合并、备份与幂等。"""

import json
import sqlite3
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "webapp"))

from yundian.storage import migrate as migrate_mod
from yundian.storage.migrate import backup_file, merge_business_db, merge_seen_db, migrate
from yundian.storage.paths import StorageError, legacy_candidates, resolve_storage, seen_db_for
from yundian.storage.schema import TASKS_V3_COLUMNS, V3_TABLES

V3_COLS = [name for name, _ in TASKS_V3_COLUMNS]


def _cfg(root, **storage):
    cfg = {"storage": {"root": str(root)}}
    cfg["storage"].update(storage)
    return cfg


def _tables(db_path: Path) -> set:
    conn = sqlite3.connect(db_path)
    try:
        return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    finally:
        conn.close()


def _cols(db_path: Path, table: str = "tasks") -> set:
    conn = sqlite3.connect(db_path)
    try:
        return {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
    finally:
        conn.close()


# ---------- 路径解析 ----------

def test_default_root_is_user_home(tmp_path):
    paths = resolve_storage({})
    assert paths.root == (Path.home() / "tenderradar").resolve()
    assert paths.db_main == paths.root / "tender.db"
    assert paths.seen_db == paths.root / "seen.db"


def test_relative_root_follows_config_dir_not_cwd(tmp_path, monkeypatch):
    cfg_dir = tmp_path / "proj"
    cfg_dir.mkdir()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)

    paths = resolve_storage({"storage": {"root": "store"}}, base_dir=cfg_dir)
    assert paths.root == (cfg_dir / "store").resolve()
    assert paths.db_main.parent == paths.root


def test_legacy_config_path_is_used_as_base(tmp_path, monkeypatch):
    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text("storage:\n  root: data-root\n", encoding="utf-8")
    from yundian.config import load_config

    cfg = load_config(cfg_file)
    paths = resolve_storage(cfg)
    assert paths.root == (tmp_path / "data-root").resolve()


def test_sub_paths_can_be_absolute(tmp_path):
    custom = tmp_path / "custom.db"
    paths = resolve_storage({"storage": {"root": str(tmp_path / "r"), "db_main": str(custom)}})
    assert paths.db_main == custom


def test_ensure_creates_dirs_and_detects_unwritable(tmp_path):
    root = tmp_path / "root"
    paths = resolve_storage({"storage": {"root": str(root)}}).ensure()
    assert paths.files.is_dir() and paths.backup.is_dir()

    blocked = tmp_path / "blocked"
    blocked.mkdir()
    blocked.chmod(0o500)
    try:
        with pytest.raises(StorageError):
            resolve_storage({"storage": {"root": str(blocked / "sub")}}).ensure()
    finally:
        blocked.chmod(0o700)


def test_legacy_candidates_default_and_config(tmp_path):
    assert legacy_candidates({}, base_dir=tmp_path) == [
        tmp_path / "webapp" / "data" / "tasks.db",
        tmp_path / "data" / "seen.db",
    ]
    cfg = {"storage": {"legacy": ["old/tasks.db"]}}
    assert legacy_candidates(cfg, base_dir=tmp_path) == [tmp_path / "old" / "tasks.db"]


def test_seen_db_for_keeps_legacy_db_path(tmp_path):
    legacy = tmp_path / "seen.db"
    assert seen_db_for({"db_path": str(legacy)}) == legacy
    assert seen_db_for(_cfg(tmp_path / "r")).name == "seen.db"


# ---------- 迁移 ----------

def test_migrate_creates_all_tables_and_columns(tmp_path):
    root = tmp_path / "root"
    report = migrate(_cfg(root), base_dir=tmp_path, legacy=[])

    assert report["ok"] is True
    assert report["missing_tables"] == []
    tables = _tables(Path(report["storage"]["db_main"]))
    assert set(V3_TABLES) <= tables
    assert {"tasks", "progress", "users"} <= tables
    assert set(V3_COLS) <= _cols(Path(report["storage"]["db_main"]))
    # 新库没有遗留文件，不应产生备份
    assert report["backups"] == []


def test_migrate_is_idempotent(tmp_path):
    root = tmp_path / "root"
    first = migrate(_cfg(root), base_dir=tmp_path, legacy=[])
    second = migrate(_cfg(root), base_dir=tmp_path, legacy=[])

    assert first["tables_created"] and not second["tables_created"]
    assert first["columns_added"] and not second["columns_added"]
    assert second["ok"] is True
    # 第二次跑之前业务库与去重库都已存在，各备份一次
    assert len(second["backups"]) == 2


def test_backup_file_timestamped(tmp_path):
    db = tmp_path / "tender.db"
    db.write_bytes(b"x")
    made = backup_file(db, tmp_path / "backup", stamp="20261225-101010")
    assert made == tmp_path / "backup" / "tender-20261225-101010.db"
    assert made.read_bytes() == b"x"
    assert backup_file(tmp_path / "none.db", tmp_path / "backup") is None


def test_migrate_merges_legacy_business_and_seen(tmp_path):
    root = tmp_path / "root"
    legacy_tasks = tmp_path / "webapp" / "data" / "tasks.db"
    legacy_seen = tmp_path / "data" / "seen.db"
    legacy_tasks.parent.mkdir(parents=True)
    legacy_seen.parent.mkdir(parents=True)

    conn = sqlite3.connect(legacy_tasks)
    conn.executescript(
        "CREATE TABLE tasks (id TEXT PRIMARY KEY, title TEXT NOT NULL, dept TEXT NOT NULL, status TEXT DEFAULT 'pending');"
        "CREATE TABLE users (id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT UNIQUE NOT NULL, password_hash TEXT NOT NULL, created_at TEXT NOT NULL);"
    )
    conn.execute("INSERT INTO tasks (id, title, dept) VALUES ('t1', '省教育厅平台二期', '信息化')")
    conn.execute("INSERT INTO users (username, password_hash, created_at) VALUES ('admin', 'x', '2026-12-01')")
    conn.commit()
    conn.close()

    conn = sqlite3.connect(legacy_seen)
    conn.executescript(
        "CREATE TABLE seen_items (fingerprint TEXT PRIMARY KEY, title TEXT NOT NULL, url TEXT NOT NULL, source TEXT NOT NULL, seen_at TEXT NOT NULL);"
    )
    conn.execute("INSERT INTO seen_items VALUES ('fp1', '标题', 'https://x/1', 'ccgp', '2026-12-01')")
    conn.commit()
    conn.close()

    report = migrate(_cfg(root), base_dir=tmp_path, legacy=[legacy_tasks, legacy_seen])
    assert report["ok"] is True

    main = Path(report["storage"]["db_main"])
    conn = sqlite3.connect(main)
    assert conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 1
    # 合并后新列已补上，旧数据用默认值
    assert conn.execute("SELECT customer_id FROM tasks WHERE id='t1'").fetchone()[0] == ""
    conn.close()

    seen = Path(report["storage"]["seen_db"])
    conn = sqlite3.connect(seen)
    assert conn.execute("SELECT COUNT(*) FROM seen_items").fetchone()[0] == 1
    conn.close()

    # 再跑一次不重复导入
    again = migrate(_cfg(root), base_dir=tmp_path, legacy=[legacy_tasks, legacy_seen])
    assert sum(sum(v.values()) for v in again["merged"].values()) == 0
    conn = sqlite3.connect(main)
    assert conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0] == 1
    conn.close()


def test_merge_business_db_keeps_existing_rows(tmp_path):
    main = tmp_path / "tender.db"
    legacy = tmp_path / "tasks.db"
    conn = sqlite3.connect(main)
    conn.executescript(
        "CREATE TABLE tasks (id TEXT PRIMARY KEY, title TEXT NOT NULL, dept TEXT NOT NULL);"
        "INSERT INTO tasks VALUES ('t1', '主库版本', '信息化');"
    )
    conn.commit()
    conn.close()

    conn = sqlite3.connect(legacy)
    conn.executescript(
        "CREATE TABLE tasks (id TEXT PRIMARY KEY, title TEXT NOT NULL, dept TEXT NOT NULL);"
        "INSERT INTO tasks VALUES ('t1', '遗留版本', '信息化');"
        "INSERT INTO tasks VALUES ('t2', '遗留新增', '培训');"
    )
    conn.commit()
    conn.close()

    conn = sqlite3.connect(main)
    counts = merge_business_db(conn, legacy)
    rows = dict(conn.execute("SELECT id, title FROM tasks").fetchall())
    conn.close()

    assert counts["tasks"] == 1
    assert rows == {"t1": "主库版本", "t2": "遗留新增"}


def test_merge_seen_db_skips_same_file(tmp_path):
    seen = tmp_path / "seen.db"
    conn = sqlite3.connect(seen)
    conn.executescript(
        "CREATE TABLE seen_items (fingerprint TEXT PRIMARY KEY, title TEXT NOT NULL, url TEXT NOT NULL, source TEXT NOT NULL, seen_at TEXT NOT NULL);"
    )
    conn.execute("INSERT INTO seen_items VALUES ('fp1', 't', 'u', 's', 'now')")
    conn.commit()
    conn.close()

    assert merge_seen_db(seen, seen) == {}


# ---------- 调度器接线 ----------

def test_run_daily_writes_seen_db_under_storage_root(tmp_path, monkeypatch):
    """没有旧的 db_path 配置时，去重库应落在 storage.root 下，而不是当前目录。"""
    import yundian.scheduler as sched_mod
    from yundian.models import TenderItem

    class FakeCrawler:
        source_name = "fake"

        def fetch(self):
            return [TenderItem(title="云南某单位智慧校园建设招标公告", source="fake", url="https://x/1")]

    class FakeNotifier:
        def send_text(self, text):
            pass

        def send_markdown(self, md):
            pass

    monkeypatch.setattr(sched_mod, "build_crawlers", lambda config: [FakeCrawler()])
    monkeypatch.setattr(sched_mod, "build_notifier", lambda config: FakeNotifier())

    root = tmp_path / "root"
    config = {"keywords": ["智慧校园"], "keyword_mode": "any", "storage": {"root": str(root)},
              "delivery": {"type": "console"}, "obsidian": {"auto_write": False}}
    report = sched_mod.run_daily(config)

    assert report.total == 1
    seen = root / "seen.db"
    assert seen.exists()
    conn = sqlite3.connect(seen)
    assert conn.execute("SELECT COUNT(*) FROM seen_items").fetchone()[0] == 1
    conn.close()


# ---------- 命令行 ----------

def test_cli_db_migrate_prints_report(tmp_path, monkeypatch, capsys):
    import yundian.scheduler as sched_mod

    root = tmp_path / "root"
    monkeypatch.setattr(sched_mod, "load_config", lambda path: _cfg(root))
    code = sched_mod.main(["--db-migrate"])
    out = capsys.readouterr().out
    payload = json.loads(out)

    assert code == 0
    assert payload["ok"] is True
    assert Path(payload["storage"]["db_main"]).exists()


def test_cli_db_migrate_reports_storage_error(tmp_path, monkeypatch, capsys):
    import yundian.scheduler as sched_mod

    blocked = tmp_path / "blocked"
    blocked.mkdir()
    blocked.chmod(0o500)
    monkeypatch.setattr(sched_mod, "load_config", lambda path: _cfg(blocked / "sub"))
    try:
        code = sched_mod.main(["--db-migrate"])
    finally:
        blocked.chmod(0o700)

    payload = json.loads(capsys.readouterr().out)
    assert code == 1
    assert payload["ok"] is False
    assert "不可写" in payload["error"] or "无法创建" in payload["error"]


# ---------- webapp 接线 ----------

def _webapp_module():
    """按唯一模块名加载 webapp/app.py，加载后把 admin_routes 的 app 引用还原。

    app.py 末尾会调用 setup_admin(自身模块)，重复加载会顶掉别的实例，
    这里加载完立即还原，避免影响 test_webapp_api 等已有用例。
    """
    import importlib.util

    import admin_routes

    key = "yundian_v3_webapp"
    if key in sys.modules:
        return sys.modules[key]

    spec = importlib.util.spec_from_file_location(key, REPO / "webapp" / "app.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[key] = mod
    prev = getattr(admin_routes, "_APP_MOD", None)
    try:
        spec.loader.exec_module(mod)
    finally:
        if prev is not None:
            admin_routes.setup_admin(prev)
    return mod


def test_webapp_db_path_uses_storage_root(tmp_path):
    app_mod = _webapp_module()
    target = tmp_path / "root" / "tender.db"
    got = app_mod._resolve_db_path(base=tmp_path, cfg_loader=lambda path: _cfg(tmp_path / "root"))
    assert got == target


def test_webapp_db_path_falls_back_to_legacy(tmp_path):
    app_mod = _webapp_module()

    def boom(path):
        raise RuntimeError("no config")

    assert app_mod._resolve_db_path(base=tmp_path, cfg_loader=boom) == tmp_path / "data" / "tasks.db"


def test_webapp_init_db_creates_v3_columns(tmp_path, monkeypatch):
    app_mod = _webapp_module()
    db = tmp_path / "nested" / "t.db"
    monkeypatch.setattr(app_mod, "DB_PATH", db)
    monkeypatch.setattr(app_mod, "SEED_PATH", tmp_path / "missing_seed.json")
    app_mod.init_db()

    assert db.exists()
    assert set(V3_COLS) <= _cols(db)
    assert set(V3_TABLES) <= _tables(db)
