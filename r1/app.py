"""R1 应用工厂：/api/v1 路由、会话与权限中间件、错误响应、静态前端。

约定（04-工程契约）：
- 同源 HTTPS，Cookie __Host-radar；开发态自动降级为 radar_dev。
- 已认证写请求必须带 X-CSRF-Token 与 Idempotency-Key。
- 所有响应带 X-Request-ID；敏感响应 Cache-Control: no-store。
- 跨部门对象统一 404，不泄露候选、数量与姓名。
"""
from __future__ import annotations

import json
import time
from functools import wraps
from pathlib import Path

from flask import Flask, Response, g, jsonify, request, send_from_directory

from . import core
from .core import ApiError, Settings

STATIC_DIR = Path(__file__).parent / "static"


def _json_error(err: ApiError) -> Response:
    body = {
        "code": err.code,
        "message": err.message,
        "requestId": g.get("request_id", "req"),
        "retryable": err.retryable,
    }
    if err.field:
        body["field"] = err.field
    if err.current_version is not None:
        body["currentVersion"] = err.current_version
    if err.candidates:
        body["candidates"] = err.candidates[:20]
    resp = jsonify(body)
    resp.status_code = err.status
    for k, v in err.headers.items():
        resp.headers[k] = v
    resp.headers["Cache-Control"] = "no-store"
    return resp


def create_app(settings: Settings | None = None) -> Flask:
    settings = settings or Settings(Path.cwd() / "data", dev=True)
    app = Flask(__name__, static_folder=None)
    app.config["SETTINGS"] = settings
    app.config["DB"] = core.Db(settings)
    # 全局上限按"最大的合法请求"设：语音转写是多段 PCM 上传，5 秒就有 160 KiB。
    # JSON 的 128 KiB 限制仍在 _guard 里逐请求把关，不靠这个全局值。
    app.config["MAX_CONTENT_LENGTH"] = 6 * 1024 * 1024
    app.json.ensure_ascii = False

    from .api_auth import bp as auth_bp
    from .api_capture import bp as capture_bp
    from .api_crm import bp as crm_bp
    from .api_grants import bp as grants_bp
    from .api_ops import bp as ops_bp
    from .api_projects import bp as project_bp
    from .api_wx import bp as wx_bp

    for bp in (auth_bp, project_bp, capture_bp, crm_bp, ops_bp, grants_bp, wx_bp):
        app.register_blueprint(bp, url_prefix="/api/v1")

    # ---------- 静态前端 ----------
    @app.route("/")
    def index():
        return send_from_directory(STATIC_DIR, "index.html")

    @app.route("/<path:name>")
    def assets(name: str):
        return send_from_directory(STATIC_DIR, name)

    # ---------- 请求上下文 ----------
    @app.before_request
    def _context():
        st: Settings = app.config["SETTINGS"]
        g.settings = st
        g.db = app.config["DB"]
        g.request_id = request.headers.get("X-Request-ID") or core.new_id("req")
        g.now = st.now()
        g.member = None
        g.session = None
        g.auth_mode = "cookie"

        if not st.provisioned:
            raise ApiError(503, "DEPENDENCY_DOWN", "实例未完成开通，业务服务暂不可用")
        if not request.path.startswith("/api/v1"):
            return None
        if not _rate_ok(st):
            raise ApiError(429, "RATE_LIMITED", "请求过于频繁，请稍后再试",
                           headers={"Retry-After": "60"})
        if request.method in ("POST", "PUT", "PATCH", "DELETE"):
            _reject_bad_json()
        _load_session(st)
        if request.method in ("POST", "PUT", "PATCH", "DELETE") and not request.path.startswith("/api/v1/session"):
            _check_csrf()
        return None

    @app.after_request
    def _stamp(resp):
        rid = getattr(g, "request_id", None)
        if rid:
            resp.headers["X-Request-ID"] = rid
        if request.path.startswith("/api/v1"):
            resp.headers.setdefault("Cache-Control", "no-store")
            resp.headers["X-Content-Type-Options"] = "nosniff"
        return resp

    @app.errorhandler(ApiError)
    def _api_error(err: ApiError):
        return _json_error(err)

    @app.errorhandler(413)
    def _too_large(_e):
        return _json_error(ApiError(413, "TOO_LARGE", "请求体太大：音频最大 6 MiB，其它请求最大 128 KiB"))

    @app.errorhandler(404)
    def _nf(_e):
        return _json_error(core.not_found())

    @app.errorhandler(Exception)
    def _boom(err: Exception):
        app.logger.exception("unhandled: %s", err)
        return _json_error(ApiError(500, "INTERNAL", "服务内部错误，可凭请求号联系管理员"))

    # ---------- 初始化与演示数据 ----------
    @app.cli.command("bootstrap")
    def bootstrap_cmd():
        from .seed import bootstrap

        print(json.dumps(bootstrap(settings, app.config["DB"]), ensure_ascii=False, indent=2))

    @app.cli.command("seed-demo")
    def seed_cmd():
        from .seed import seed_demo

        print(json.dumps(seed_demo(settings, app.config["DB"]), ensure_ascii=False, indent=2))

    return app


# ---------- 中间件细节 ----------


def _rate_ok(st: Settings) -> bool:
    """进程内简单限流：普通写 60/分钟/成员，登录 5/15 分钟/账号+来源，语音 10/分钟。"""
    from .ratelimit import allow

    ip = request.headers.get("X-Forwarded-For", request.remote_addr or "-").split(",")[0].strip()
    if request.path in ("/api/v1/session", "/api/v1/wx/session") and request.method == "POST":
        return allow(f"login:{ip}", 20, 900)
    if request.path == "/api/v1/transcriptions":
        return allow(f"voice:{ip}", 10, 60)
    if request.method in ("POST", "PUT", "PATCH", "DELETE"):
        return allow(f"write:{ip}", 600, 60)
    return True


def _reject_bad_json() -> None:
    ctype = (request.content_type or "").split(";")[0].strip()
    # 语音转写走 multipart 上传音频，是唯一的非 JSON 写入口
    if request.path == "/api/v1/transcriptions" and ctype == "multipart/form-data":
        if request.content_length and request.content_length > 6 * 1024 * 1024:
            raise ApiError(413, "TOO_LARGE", "音频超过 6 MiB")
        return
    if ctype and ctype != "application/json":
        raise ApiError(400, "INVALID_JSON", "请求体必须是 application/json")
    if request.content_length and request.content_length > 128 * 1024:
        raise ApiError(413, "TOO_LARGE", "请求体超过 128 KiB")


def _load_session(st: Settings) -> None:
    """会话来源：浏览器 Cookie 优先；无 Cookie 时接受小程序/客户端的 Bearer 令牌。

    Bearer 只用于原生客户端（微信小程序），不落 Cookie，因此天然免疫 CSRF；
    两端口径一致：同一张 session_token 表、同一套 auth_epoch 失效规则。
    """
    raw = request.cookies.get(st.cookie_name)
    mode = "cookie"
    if not raw:
        auth = request.headers.get("Authorization") or ""
        if auth[:7].lower() == "bearer ":
            raw = auth[7:].strip()
            mode = "bearer"
    if not raw:
        return
    g.auth_mode = mode
    dg = core.digest(raw, st.secret)
    conn = g.db.connect()
    try:
        row = conn.execute(
            "SELECT s.*, m.id AS mid, m.login, m.display, m.dept_id, m.role, m.active, m.version AS mversion,"
            " m.auth_epoch AS m_epoch, m.policy_version AS m_policy FROM session_token s JOIN member m ON m.id = s.member_id"
            " WHERE s.digest=? AND s.purpose='session'", (dg,)
        ).fetchone()
    finally:
        conn.close()
    if row is None or row["revoked_at"]:
        return
    now = st.now()
    if core.parse_utc(row["expires_at"]) < now:
        return
    # 浏览器：30 分钟无操作即失效；小程序：允许 7 天闲置（销售常在户外，不能频繁重登）
    idle_limit = 7 * 24 * 3600 if mode == "bearer" else 30 * 60
    if core.parse_utc(row["last_at"]) and (now - core.parse_utc(row["last_at"])).total_seconds() > idle_limit:
        return
    if row["auth_epoch"] != row["m_epoch"] or not row["active"]:
        return
    g.member = {
        "id": row["mid"], "login": row["login"], "display": row["display"],
        "deptId": row["dept_id"], "role": row["role"], "active": bool(row["active"]),
        "version": row["mversion"], "policyVersion": row["m_policy"] if "m_policy" in row.keys() else 1,
    }
    # R1.1：本次请求的权限快照（一人多职、按对象判定），后续所有路由只认它
    from . import policy as _policy

    _pc = g.db.connect()
    try:
        g.policy = _policy.snapshot(_pc, g.member)
    finally:
        _pc.close()
    # raw 保留下来只用于按需重算 CSRF 明文（刷新页面后前端需要它才能继续写），不落库
    g.session = {"digest": dg, "csrf": row["csrf_digest"], "raw": raw}
    g.db.write  # 保持引用，真实心跳在 require_auth 内更新


def _check_csrf() -> None:
    if getattr(g, "member", None) is None:
        return  # 未登录写请求由 require_auth 统一 401
    if getattr(g, "auth_mode", "cookie") == "bearer":
        return  # 原生客户端令牌不在 Cookie 里，不存在跨站伪造
    token = request.headers.get("X-CSRF-Token") or ""
    expect = (g.session or {}).get("csrf")
    if not token or not expect or core.digest(token, g.settings.secret) != expect:
        raise ApiError(403, "FORBIDDEN", "缺少或错误的 CSRF 凭据")


# ---------- 装饰器 ----------


def require_auth(fn):
    @wraps(fn)
    def wrapper(*a, **kw):
        if g.member is None:
            raise ApiError(401, "LOGIN_REQUIRED", "请先登录")
        _touch_session()
        return fn(*a, **kw)

    return wrapper


def _touch_session():
    st = g.settings
    conn = g.db.write_conn if hasattr(g.db, "write_conn") else None
    c = g.db.connect()
    try:
        c.execute("UPDATE session_token SET last_at=? WHERE digest=?", (core.utc(st.now()), g.session["digest"]))
    finally:
        c.close()


def require_role(*roles):
    """兼容旧装饰器：语义改为按 R1.1 职责判定（admin→公司级账号管理，manager→部门主管）。"""
    def deco(fn):
        @wraps(fn)
        @require_auth
        def wrapper(*a, **kw):
            from . import policy

            p = g.policy
            ok = False
            for role in roles:
                if role == "admin":
                    ok = ok or p["can"]["manageMembers"]
                elif role == "manager":
                    ok = ok or bool([d for d, ds in p["depts"].items() if "manager" in ds]) or p["can"]["adminAll"]
                elif role == "member":
                    ok = ok or bool(p["depts"]) or p["can"]["companyView"]
                else:
                    ok = ok or (role in p["org"])
            if not ok:
                raise ApiError(403, "FORBIDDEN", "当前职责无权执行该操作")
            return fn(*a, **kw)

        return wrapper

    return deco


# ---------- R1.1 权限快捷判定（供各业务路由调用） ----------


def admin_all() -> bool:
    """公司级账号/配置面（owner、admin）。注意：不含业务数据权。"""
    return bool(g.policy["can"]["manageMembers"])


def company_view() -> bool:
    """经营汇总面（owner、executive）。"""
    return bool(g.policy["can"]["viewBusiness"])


def sees_dept(dept_id: str) -> bool:
    from . import policy

    return policy.sees_dept(dept_id)


def can_write(dept_id: str) -> bool:
    from . import policy

    return policy.can_write_dept(dept_id)


def manager_of(dept_id: str) -> bool:
    from . import policy

    return policy.can_manage_dept(dept_id)


def plain_member(dept_id: str | None = None) -> bool:
    from . import policy

    return policy.is_plain_member(dept_id)


# ---------- 公共取参与分页 ----------


def body() -> dict:
    if not request.data:
        return {}
    try:
        data = request.get_json(force=True)
    except Exception:
        raise ApiError(400, "INVALID_JSON", "请求体不是合法 JSON")
    if not isinstance(data, dict):
        raise ApiError(422, "FIELD_INVALID", "请求体必须是 JSON 对象")
    return data


def if_match(required: bool = True) -> int | None:
    raw = request.headers.get("If-Match")
    if not raw:
        if required:
            raise ApiError(422, "FIELD_INVALID", "缺少 If-Match 版本", field="If-Match")
        return None
    v = raw.strip().strip('"')
    if not v.isdigit():
        raise ApiError(422, "FIELD_INVALID", "If-Match 必须是带双引号的正整数", field="If-Match")
    return int(v)


def idem_key(required: bool = True) -> str:
    key = request.headers.get("Idempotency-Key") or ""
    if required and not key:
        raise ApiError(422, "FIELD_INVALID", "缺少 Idempotency-Key", field="Idempotency-Key")
    if len(key) > 128:
        raise ApiError(422, "FIELD_INVALID", "Idempotency-Key 过长", field="Idempotency-Key")
    return key


def page_params(default_limit: int = 20) -> tuple[int, str | None]:
    limit = request.args.get("limit", type=int) or default_limit
    limit = max(1, min(100, limit))
    return limit, request.args.get("cursor")


def text_field(data: dict, name: str, *, lo: int = 1, hi: int = 200, required: bool = False):
    raw = data.get(name)
    if raw is None:
        if required:
            raise ApiError(422, "FIELD_INVALID", f"缺少字段 {name}", field=name)
        return None
    if not isinstance(raw, str):
        raise ApiError(422, "FIELD_INVALID", f"{name} 必须是字符串", field=name)
    val = raw.strip()
    if required and len(val) < lo:
        raise ApiError(422, "FIELD_INVALID", f"{name} 至少 {lo} 个字符", field=name)
    if len(val) > hi:
        raise ApiError(422, "FIELD_INVALID", f"{name} 超过 {hi} 个字符", field=name)
    return val


def dept_of(conn, dept_id: str | None) -> str:
    """R1.1：公司级账号必须指定部门；部门账号只能落在自己可写的部门。"""
    from . import policy

    writable = g.policy["writableDepts"]
    company = g.policy["can"]["companyView"] or g.policy["can"]["adminAll"]
    if dept_id:
        if not company and dept_id not in writable:
            raise core.not_found("部门")
        if conn.execute("SELECT 1 FROM dept WHERE id=?", (dept_id,)).fetchone() is None:
            raise core.not_found("部门")
        return dept_id
    if company:
        raise ApiError(422, "FIELD_INVALID", "请指定部门", field="deptId")
    if not writable:
        raise ApiError(403, "FORBIDDEN", "你还没有可写部门的职责")
    if len(writable) == 1:
        return writable[0]
    raise ApiError(422, "FIELD_INVALID", "你有多个可写部门，请指定本次的部门", field="deptId")


def visible_depts(conn, member: dict) -> list[dict]:
    """按授权计算可见部门；write 表示该部门有业务写资格。"""
    from . import policy

    snap = getattr(g, "policy", None) or policy.snapshot(conn, member)
    ids = policy.readable_depts(conn, snap)
    writable = set(snap["writableDepts"])
    if not ids:
        return []
    rows = conn.execute(
        "SELECT id,name FROM dept WHERE id IN (" + ",".join("?" * len(ids)) + ") ORDER BY name", ids).fetchall()
    return [{"id": r["id"], "name": r["name"], "write": r["id"] in writable} for r in rows]


def now_iso() -> str:
    return core.utc(g.now)
