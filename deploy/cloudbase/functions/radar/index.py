"""CloudBase 事件型云函数入口：把 Flask(WSGI) 接到 HTTP 访问服务的请求上。

- 入口：index.main_handler(event, context)
- 事件格式：{"path","httpMethod","headers","queryStringParameters","body","isBase64Encoded"}
- 数据：/tmp 里跑 sqlite，云存储 COS 持久化（见 store.py）
- 前端由 Flask 直接吐 static/index.html，同源，不需要额外静态托管与 CORS
"""
from __future__ import annotations

import base64
import io
import logging
import os
import sys
from urllib.parse import urlencode

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
VENDOR = os.path.join(HERE, "vendor")
if os.path.isdir(VENDOR) and VENDOR not in sys.path:
    sys.path.insert(0, VENDOR)

# 云函数自带的 sqlite 版本过老（CentOS 7 的 3.7.x），不认部分索引；
# 用 pysqlite3-binary 顶掉标准库 sqlite3。
try:
    import pysqlite3 as _pysqlite3

    sys.modules["sqlite3"] = _pysqlite3
except Exception:  # 本地开发没有这个包时退回标准库
    pass

import store  # noqa: E402
from r1.app import create_app  # noqa: E402
from r1.core import Settings  # noqa: E402
from r1.seed import bootstrap  # noqa: E402

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("radar.index")

DATA_DIR = os.environ.get("RADAR_DATA") or "/tmp/radar"
SECRET = os.environ.get("RADAR_SECRET") or "cloudbase-demo-secret-please-override-0123456789"
PREFIX = (os.environ.get("RADAR_PREFIX") or "").rstrip("/")
WRITE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


def _init():
    store.ensure(DATA_DIR)
    settings = Settings(
        DATA_DIR,
        dev=False,
        secret=SECRET,
        admin_password=os.environ.get("RADAR_ADMIN_PASSWORD") or None,
        team=os.environ.get("RADAR_TEAM") or "云南瀚树机器人科技",
        voice_enabled=os.environ.get("RADAR_VOICE") == "1",
    )
    app = create_app(settings)
    try:
        info = bootstrap(settings, app.config["DB"])
        if info.get("adminPassword"):
            log.info("管理员 %s 初始密码 %s", info.get("admin"), info.get("adminPassword"))
    except Exception as exc:
        log.warning("bootstrap 跳过：%s", exc)
    return app


app = _init()


def _build_environ(event: dict) -> dict:
    headers = {str(k).lower(): str(v) for k, v in (event.get("headers") or {}).items()}
    method = (event.get("httpMethod") or "GET").upper()
    path = event.get("path") or "/"
    if PREFIX and (path == PREFIX or path.startswith(PREFIX + "/")):
        path = path[len(PREFIX):] or "/"
    query = event.get("queryString")
    if not query:
        query = urlencode(event.get("queryStringParameters") or {}, doseq=True)
    raw = event.get("body") or ""
    if event.get("isBase64Encoded") and raw:
        body = base64.b64decode(raw)
    else:
        body = raw.encode("utf-8") if isinstance(raw, str) else (raw or b"")
    host = headers.get("host", "cloudbase")
    ctx = event.get("requestContext") or {}
    environ = {
        "REQUEST_METHOD": method,
        "SCRIPT_NAME": PREFIX,
        "PATH_INFO": path,
        "QUERY_STRING": query,
        "SERVER_NAME": host.split(":")[0],
        "SERVER_PORT": "443",
        "SERVER_PROTOCOL": "HTTP/1.1",
        "REMOTE_ADDR": ctx.get("sourceIp") or "127.0.0.1",
        "wsgi.version": (1, 0),
        "wsgi.url_scheme": "https",
        "wsgi.input": io.BytesIO(body),
        "wsgi.errors": sys.stderr,
        "wsgi.multithread": False,
        "wsgi.multiprocess": False,
        "wsgi.run_once": False,
    }
    if body:
        environ["CONTENT_LENGTH"] = str(len(body))
    for key, value in headers.items():
        name = key.upper().replace("-", "_")
        if name in ("CONTENT_TYPE", "CONTENT_LENGTH"):
            environ[name] = value
        else:
            environ["HTTP_" + name] = value
    return environ


def _respond(status_code: int, raw_headers: list, body: bytes) -> dict:
    headers: dict = {}
    cookies: list = []
    for key, value in raw_headers:
        if key.lower() == "set-cookie":
            cookies.append(value)
            headers["Set-Cookie"] = value
            continue
        headers[key] = value
    payload: dict = {"statusCode": status_code, "headers": headers}
    if len(cookies) > 1:
        payload["multiValueHeaders"] = {"Set-Cookie": cookies}
    try:
        payload["body"] = body.decode("utf-8")
        payload["isBase64Encoded"] = False
    except UnicodeDecodeError:
        payload["body"] = base64.b64encode(body).decode("ascii")
        payload["isBase64Encoded"] = True
    return payload


def _diag() -> dict:
    import sqlite3

    root = os.path.join(DATA_DIR, "radar.db")
    out = {
        "ok": True,
        "db": os.path.exists(root),
        "dbSize": os.path.getsize(root) if os.path.exists(root) else 0,
        "cos": store._credentials() is not None,
        "prefix": PREFIX,
    }
    try:
        conn = sqlite3.connect(root)
        out["tables"] = len(conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall())
        # 数据量口径：让人一眼看到"数据库里到底有多少东西"
        for table in ("project", "account", "contact", "followup", "member", "session_token", "capture"):
            try:
                out[table] = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            except Exception:
                pass
        try:
            out["schemaVersion"] = conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0]
        except Exception:
            pass
        conn.close()
    except Exception as exc:
        out["dbError"] = str(exc)
    out["snapshotPrefix"] = store.SNAP_PREFIX
    out["lastSnapshot"] = store.last_snapshot
    out["todaySnapshot"] = store.today_snapshot_key() if store.head_exists(store.today_snapshot_key()) else None
    out["lastConflictBackup"] = store.last_conflict
    out["keepDays"] = store.SNAP_KEEP_DAYS
    return out


def main_handler(event, context):
    if not isinstance(event, dict):
        event = {}
    if (event.get("path") or "").rstrip("/").endswith("_health"):
        import json as _json

        body = _json.dumps(_diag(), ensure_ascii=False)
        return {"statusCode": 200, "headers": {"Content-Type": "application/json"}, "body": body}
    method = (event.get("httpMethod") or "GET").upper()
    # 读也要先同步：云函数多实例并发，会话/数据可能由别的实例写入并推到 COS；
    # 只拉不推时按 ETag 判断，未变化不会重复下载。
    try:
        store.pull_if_changed()
    except Exception as exc:
        log.warning("请求前同步失败：%s", exc)
    environ = _build_environ(event)
    captured: dict = {}

    def start_response(status, response_headers, exc_info=None):
        captured["status"] = status
        captured["headers"] = response_headers

    result = app(environ, start_response)
    try:
        body = b"".join(result)
    finally:
        close = getattr(result, "close", None)
        if close:
            close()
    status_code = int(str(captured.get("status", "500")).split(" ")[0])
    if method in WRITE_METHODS and status_code < 400:
        try:
            store.push()
        except Exception as exc:
            log.warning("写后同步失败：%s", exc)
    return _respond(status_code, captured.get("headers") or [], body)
