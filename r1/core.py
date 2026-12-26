"""R1 核心设施：设置、数据库、错误、会话、幂等、游标、审计。

设计基线：标讯雷达商用设计与研发验收包 R1（schema.sql / openapi.json / 04-工程契约）。
本模块只放与业务无关的公共能力，业务写在 api_*.py。
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable

TZ = timezone(timedelta(hours=8))  # Asia/Shanghai，R1 固定团队时区
SCHEMA_VERSION = 2
IDEM_TTL_HOURS = 24
CURSOR_TTL_MIN = 15
CURSOR_SALT = "r1-cursor-v1"


# ---------------- 设置 ----------------


class Settings:
    """实例级设置。生产缺密钥或未开通时拒绝提供业务服务。"""

    def __init__(self, data_dir: str | Path, *, secret: str | None = None, dev: bool = True,
                 team: str = "云南瀚树机器人科技", plan: str = "trial", seats: int = 15,
                 expires_days: int = 365, clock=None, cookie_name: str | None = None,
                 admin_login: str = "admin", admin_password: str | None = None,
                 voice_enabled: bool = False) -> None:
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.dev = dev
        if secret:
            self.secret = secret
        elif os.environ.get("R1_SECRET"):
            self.secret = os.environ["R1_SECRET"]
        elif dev:
            self.secret = self._dev_secret()
        else:
            self.secret = ""
        self.team = team
        self.plan = plan
        self.seats = seats
        self.expires_days = expires_days
        self.clock = clock  # 可注入时钟，测试用
        self.cookie_name = cookie_name or ("radar_dev" if dev else "__Host-radar")
        self.admin_login = admin_login
        self.admin_password = admin_password
        self.db_path = self.data_dir / "radar.db"
        self.phone_key = hashlib.sha256(("phone:" + self.secret).encode()).digest()
        self.voice_enabled = voice_enabled  # 联网转写默认关闭，需运营单独开通

    def _dev_secret(self) -> str:
        """开发密钥落盘复用，避免重启后电话密文与登录态全部失效。"""
        path = self.data_dir / "dev-secret"
        if path.exists():
            text = path.read_text(encoding="utf-8").strip()
            if text:
                return text
        text = secrets.token_hex(32)
        path.write_text(text, encoding="utf-8")
        try:
            path.chmod(0o600)
        except OSError:
            pass
        return text

    def now(self) -> datetime:
        if self.clock is not None:
            return self.clock()
        return datetime.now(timezone.utc)

    @property
    def provisioned(self) -> bool:
        return bool(self.secret)


# ---------------- 时间与标识 ----------------


def utc(dt: datetime | None = None) -> str:
    dt = dt or datetime.now(timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"


def parse_utc(text: str | None) -> datetime | None:
    if not text:
        return None
    t = text.strip()
    if t.endswith("Z"):
        t = t[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(t)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=TZ)
    return dt.astimezone(timezone.utc)


def local_day(dt: datetime | None = None) -> str:
    dt = dt or datetime.now(timezone.utc)
    return dt.astimezone(TZ).strftime("%Y-%m-%d")


def new_id(prefix: str = "") -> str:
    """服务端随机 ID；不用自增，遗留 ID 只走 legacy_link。"""
    raw = uuid.uuid4().hex[:22]
    return f"{prefix}{raw}" if prefix else raw


def norm_name(text: str) -> str:
    """单位名归一：全半角、空白、常见后缀标点。不删分公司/校区/地区。"""
    import unicodedata

    s = unicodedata.normalize("NFKC", text or "").strip()
    s = re.sub(r"\s+", "", s)
    s = s.replace("（", "(").replace("）", ")").replace("　", "")
    s = s.rstrip("。．.,，、;；")
    return s.lower()


# ---------------- 数据库 ----------------


class Db:
    """每个请求一条连接；写事务 BEGIN IMMEDIATE；外键开启。"""

    def __init__(self, settings: Settings, schema_path: Path | None = None) -> None:
        self.settings = settings
        self.schema_path = schema_path or (Path(__file__).parent / "schema.sql")

    def connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.settings.db_path, timeout=3.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA busy_timeout=3000")
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        return conn

    def bootstrap(self) -> None:
        conn = self.connect()
        try:
            from . import migrate

            ver = conn.execute("PRAGMA user_version").fetchone()[0]
            if ver < SCHEMA_VERSION:
                if ver == 0:
                    sql = self.schema_path.read_text(encoding="utf-8")
                    sql = re.sub(r"^\s*PRAGMA\s+foreign_keys.*?;", "", sql, flags=re.I | re.M)
                    conn.executescript(sql)
                else:
                    # v1 → v2：R1.1 授权表与旧角色映射，只做加法，可在线上库直接跑
                    migrate.upgrade(conn, self.settings)
                conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
            # 版本号不变也可能需要修补：SQLite 改不了 CHECK，只能重建表。
            # 幂等，一次 SELECT 就返回，不影响启动。
            migrate._milestone_kind(conn)
        finally:
            conn.close()

    @contextmanager
    def read(self):
        conn = self.connect()
        try:
            yield conn
        finally:
            conn.close()

    @contextmanager
    def write(self):
        conn = self.connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            yield conn
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()


# ---------------- 错误 ----------------


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str, *, field: str | None = None,
                 current_version: int | None = None, candidates: Iterable[str] | None = None,
                 retryable: bool | None = None, headers: dict | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.field = field
        self.current_version = current_version
        self.candidates = list(candidates or [])
        self.retryable = retryable if retryable is not None else status in (429, 503)
        self.headers = headers or {}


def bad(code: str, message: str, *, field: str | None = None, status: int = 422) -> ApiError:
    return ApiError(status, code, message, field=field)


def conflict(code: str, message: str, *, current_version: int | None = None,
             candidates: Iterable[str] | None = None, field: str | None = None,
             status: int = 409) -> ApiError:
    return ApiError(status, code, message, field=field, current_version=current_version,
                    candidates=candidates)


def not_found(what: str = "对象") -> ApiError:
    return ApiError(404, "NOT_FOUND", f"{what}不存在或无权访问")


# ---------------- 口令与会话 ----------------


def hash_password(password: str) -> str:
    """PBKDF2-HMAC-SHA256，带随机盐；不存明文，不写日志。"""
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 200_000)
    return "pbkdf2$200000$" + base64.b64encode(salt).decode() + "$" + base64.b64encode(dk).decode()


def verify_password(password: str, stored: str | None) -> bool:
    if not stored or not stored.startswith("pbkdf2$"):
        return False
    try:
        _, rounds, salt_b64, dk_b64 = stored.split("$")
        dk = hashlib.pbkdf2_hmac("sha256", password.encode(), base64.b64decode(salt_b64), int(rounds))
        return hmac.compare_digest(dk, base64.b64decode(dk_b64))
    except Exception:
        return False


def digest(raw: str, secret: str) -> str:
    return hmac.new(secret.encode(), raw.encode(), hashlib.sha256).hexdigest()


def mask_phone(phone: str | None) -> str:
    if not phone:
        return ""
    d = re.sub(r"\D", "", phone)
    if len(d) < 7:
        return "***"
    return f"{d[:3]}****{d[-4:]}"


def encrypt_phone(settings: Settings, phone: str) -> tuple[bytes, str]:
    """占位字段级加密：流式 XOR + HMAC 检索索引。生产应换 KMS。"""
    key = settings.phone_key
    data = phone.encode()
    stream = b"".join(hashlib.sha256(key + bytes([i])).digest() for i in range((len(data) // 32) + 1))
    blob = bytes(a ^ b for a, b in zip(data, stream))
    lookup = hmac.new(key, norm_phone(phone).encode(), hashlib.sha256).hexdigest()
    return blob, lookup


def decrypt_phone(settings: Settings, blob: bytes | None) -> str:
    if not blob:
        return ""
    key = settings.phone_key
    stream = b"".join(hashlib.sha256(key + bytes([i])).digest() for i in range((len(blob) // 32) + 1))
    return bytes(a ^ b for a, b in zip(blob, stream)).decode(errors="replace")


def norm_phone(phone: str) -> str:
    d = re.sub(r"\D", "", phone or "")
    if d.startswith("86") and len(d) == 13:
        d = d[2:]
    return d


# ---------------- 幂等与游标 ----------------


def canonical_body(body: Any, if_match: str | None) -> str:
    payload = {"body": body, "ifMatch": if_match or ""}
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def idem_check(conn: sqlite3.Connection, settings: Settings, actor: str, operation: str,
               key: str, body_digest: str) -> dict | None:
    row = conn.execute(
        "SELECT digest,status,reply,expires_at FROM idempotency WHERE actor_id=? AND operation=? AND idem_key=?",
        (actor, operation, key),
    ).fetchone()
    if row is None:
        return None
    if parse_utc(row["expires_at"]) and parse_utc(row["expires_at"]) < settings.now():
        conn.execute("DELETE FROM idempotency WHERE actor_id=? AND operation=? AND idem_key=?",
                     (actor, operation, key))
        return None
    if not hmac.compare_digest(row["digest"], body_digest):
        raise conflict("KEY_REUSED", "同一请求键被用于不同请求内容，请换新键重试")
    return {"status": row["status"], "reply": json.loads(row["reply"])}


def idem_store(conn: sqlite3.Connection, settings: Settings, actor: str, operation: str, key: str,
               body_digest: str, status: int, reply: dict) -> None:
    expires = settings.now() + timedelta(hours=IDEM_TTL_HOURS)
    conn.execute(
        "INSERT OR REPLACE INTO idempotency(actor_id,operation,idem_key,digest,status,reply,expires_at)"
        " VALUES (?,?,?,?,?,?,?)",
        (actor, operation, key, body_digest, status, json.dumps(reply, ensure_ascii=False), utc(expires)),
    )


def encode_cursor(settings: Settings, payload: dict) -> str:
    data = dict(payload, exp=int(time.time() + CURSOR_TTL_MIN * 60))
    raw = json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    sig = hmac.new((settings.secret + CURSOR_SALT).encode(), raw.encode(), hashlib.sha256).hexdigest()[:16]
    return base64.urlsafe_b64encode(f"{sig}.{raw}".encode()).decode()


def decode_cursor(settings: Settings, cursor: str | None, scope: dict) -> dict | None:
    if not cursor:
        return None
    try:
        raw = base64.urlsafe_b64decode(cursor.encode()).decode()
        sig, payload = raw.split(".", 1)
        expect = hmac.new((settings.secret + CURSOR_SALT).encode(), payload.encode(), hashlib.sha256).hexdigest()[:16]
        if not hmac.compare_digest(sig, expect):
            return None
        data = json.loads(payload)
    except Exception:
        return None
    if data.get("exp", 0) < time.time():
        return None
    for k, v in (data.get("scope") or {}).items():
        if str(scope.get(k)) != str(v):
            return None
    return data


# ---------------- 审计 / 事件 / 站内消息 ----------------


def write_audit(conn: sqlite3.Connection, settings: Settings, *, actor: str | None, dept: str | None,
                action: str, object_id: str, request_id: str, result: str,
                delta_keys: Iterable[str] = ()) -> None:
    conn.execute(
        "INSERT INTO audit(id,actor_id,dept_id,action,object_id,at,request_id,result,delta_keys)"
        " VALUES (?,?,?,?,?,?,?,?,?)",
        (new_id("au"), actor, dept, action, object_id, utc(settings.now()), request_id, result,
         ",".join(sorted(delta_keys))),
    )


def write_event(conn: sqlite3.Connection, settings: Settings, *, dept: str, actor: str | None,
                entity: str, entity_id: str, kind: str, version: int, request_id: str,
                payload: dict) -> None:
    conn.execute(
        "INSERT OR IGNORE INTO event(dept_id,actor_id,entity,entity_id,event_kind,version,at,request_id,payload)"
        " VALUES (?,?,?,?,?,?,?,?,?)",
        (dept, actor, entity, entity_id, kind, version, utc(settings.now()), request_id,
         json.dumps(payload, ensure_ascii=False, sort_keys=True)),
    )


def enqueue(conn: sqlite3.Connection, settings: Settings, *, dept: str, recipient: str | None,
            kind: str, ref_id: str, ref_version: int, slot: str, due_at: str, payload: dict) -> str:
    uniq = f"{settings.team}|{kind}|{ref_id}|{ref_version}|{slot}|{recipient or '-'}|inbox"
    jid = new_id("ob")
    conn.execute(
        "INSERT OR IGNORE INTO outbox(id,dept_id,recipient,kind,ref_id,ref_version,uniq,due_at,state,payload)"
        " VALUES (?,?,?,?,?,?,?,?,'pending',?)",
        (jid, dept, recipient, kind, ref_id, ref_version, uniq, due_at,
         json.dumps(payload, ensure_ascii=False)),
    )
    return jid


# ---------------- 工具 ----------------


def jsonb(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, sort_keys=True)


def load(data: str | None, default: Any = None) -> Any:
    if not data:
        return default if default is not None else {}
    try:
        return json.loads(data)
    except Exception:
        return default if default is not None else {}


def half_up(value: float) -> int:
    from decimal import Decimal, ROUND_HALF_UP

    return int(Decimal(str(value)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
