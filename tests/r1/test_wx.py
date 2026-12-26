"""M1 小程序接入：Bearer 会话与移动端首屏。

本文件只断言「小程序通道」自身的契约，业务能力（录入/线索）仍由 test_r1_api 与
test_r11_roles 覆盖；这里重点验证：无 Cookie 也能鉴权、写请求不受 CSRF 阻拦、
越权仍被 policy 拦住、登出即失效。
"""
from __future__ import annotations

import os
import sys
import uuid
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from r1 import core, create_app, policy, ratelimit  # noqa: E402
from r1.core import Settings  # noqa: E402
from r1.seed import bootstrap  # noqa: E402

PW = "unit-wx-pw"
SECRET = "unit-wx-secret"
os.environ.setdefault("RADAR_DEMO_PASSWORD", PW)
os.environ.setdefault("RADAR_DEMO_PASSWORD_MEMBER", PW)


class Env:
    def __init__(self, tmp_path):
        ratelimit.reset_all()
        self.settings = Settings(tmp_path, dev=True, admin_password=PW, secret=SECRET, voice_enabled=False)
        self.app = create_app(self.settings)
        self.db = self.app.config["DB"]
        info = bootstrap(self.settings, self.db)
        self.edu = info["dept"]
        self.sales = self.member("sales9")

    def member(self, login: str) -> str:
        with self.db.write() as conn:
            mid = core.new_id("mb")
            conn.execute(
                "INSERT INTO member(id,login,display,dept_id,role,active,pass_hash,auth_epoch,version,created_at)"
                " VALUES (?,?,?,?,?,1,?,1,1,?)",
                (mid, login, login, self.edu, "member", core.hash_password(PW),
                 core.utc(self.settings.now())))
            issuer = conn.execute("SELECT id FROM member WHERE login='admin'").fetchone()["id"]
            policy.issue(conn, self.settings, member_id=mid, duty="member", issued_by=issuer,
                         reason="测试", dept_id=self.edu)
            return mid

    def token(self, login: str, password: str = PW) -> str:
        c = self.app.test_client()
        r = c.post("/api/v1/wx/session", json={"login": login, "password": password})
        assert r.status_code == 200, r.get_json()
        return r.get_json()["token"]

    def client(self, token: str):
        c = self.app.test_client()
        c.environ_base["HTTP_AUTHORIZATION"] = f"Bearer {token}"
        c.environ_base["HTTP_IDEMPOTENCY_KEY"] = "k" + uuid.uuid4().hex[:12]
        return c


@pytest.fixture()
def env(tmp_path):
    return Env(tmp_path)


def test_wx_login_returns_token_and_capabilities(env):
    c = env.app.test_client()
    r = c.post("/api/v1/wx/session", json={"login": "sales9", "password": PW})
    assert r.status_code == 200
    data = r.get_json()
    assert data["token"] and len(data["token"]) > 30
    assert data["tokenExpiresAt"]
    assert "csrf" not in data  # 原生客户端不需要 CSRF
    assert data["user"]["display"] == "sales9"
    assert data["capabilities"]["writeDepts"] == [env.edu]
    assert data["departments"][0]["write"] is True
    # 令牌不能靠 Cookie 名泄漏给浏览器
    assert "Set-Cookie" not in r.headers or "session" not in r.headers.get("Set-Cookie", "")


def test_wx_login_wrong_password(env):
    c = env.app.test_client()
    r = c.post("/api/v1/wx/session", json={"login": "sales9", "password": "bad"})
    assert r.status_code == 401
    assert r.get_json()["code"] == "FORBIDDEN"


def test_bearer_can_read_without_cookie(env):
    c = env.client(env.token("sales9"))
    r = c.get("/api/v1/wx/session")
    assert r.status_code == 200
    assert r.get_json()["user"]["display"] == "sales9"


def test_bearer_write_needs_no_csrf(env):
    """小程序写请求只带 Bearer + Idempotency-Key，不带 X-CSRF-Token 也应成功。"""
    c = env.client(env.token("sales9"))
    r = c.post("/api/v1/captures", json={"mode": "lead", "rawText": "昆明某医院要采购彩超 预算120万 12月20日报名"})
    assert r.status_code == 201, r.get_json()
    draft = r.get_json()
    assert draft["version"] == 1

    r2 = c.post(f"/api/v1/captures/{draft['id']}/commit", json={"fields": {"title": "昆明某医院彩超采购"}},
                headers={"If-Match": '"1"'})
    assert r2.status_code in (200, 201), r2.get_json()


def test_cookie_session_still_requires_csrf(env):
    """回归：浏览器通道不能因为新增 Bearer 而放松 CSRF。"""
    c = env.app.test_client()
    r = c.post("/api/v1/session", json={"login": "sales9", "password": PW})
    assert r.status_code == 200
    r2 = c.post("/api/v1/captures", json={"mode": "lead", "rawText": "测试文本"})
    assert r2.status_code == 403
    assert r2.get_json()["code"] == "FORBIDDEN"


def test_bearer_respects_policy(env):
    """令牌只替代身份，不提升权限：普通成员看成员列表只能看到自己。"""
    c = env.client(env.token("sales9"))
    r = c.get("/api/v1/members")
    assert r.status_code == 200
    ids = [m["id"] for m in r.get_json()["items"]]
    assert ids == [env.sales]


def test_logout_revokes_token(env):
    token = env.token("sales9")
    c = env.client(token)
    assert c.post("/api/v1/wx/session/end").status_code == 200
    r = env.app.test_client().get("/api/v1/wx/session",
                                  headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 401


def test_bearer_longer_idle_window(env):
    """小程序允许 7 天闲置；同一令牌放 1 小时后仍可用（浏览器 30 分钟即失效）。"""
    token = env.token("sales9")
    with env.db.write() as conn:
        conn.execute("UPDATE session_token SET last_at=? WHERE digest=?",
                     (core.utc(env.settings.now() - __import__("datetime").timedelta(hours=1)),
                      core.digest(token, SECRET)))
    c = env.client(token)
    assert c.get("/api/v1/wx/session").status_code == 200
    # 超过 7 天才失效
    with env.db.write() as conn:
        conn.execute("UPDATE session_token SET last_at=? WHERE digest=?",
                     (core.utc(env.settings.now() - __import__("datetime").timedelta(days=8)),
                      core.digest(token, SECRET)))
    c2 = env.client(token)
    assert c2.get("/api/v1/wx/session").status_code == 401


def test_wx_home_payload(env):
    with env.db.write() as conn:
        now = core.utc(env.settings.now())
        pid = core.new_id("pj")
        conn.execute(
            "INSERT INTO project(id,dept_id,owner_id,title,buyer_raw,amount_fen,origin,kind,state,"
            "verification,created_at,updated_at,version) VALUES (?,?,?,?,?,?, 'manual','tender','assessing',"
            "'checked',?,?,1)",
            (pid, env.edu, env.sales, "曲靖职院实训设备", "曲靖职院", 8800000, now, now))
        mid = core.new_id("ms")
        conn.execute("INSERT INTO milestone(id,project_id,kind,due_at,raw_phrase,state,confirmed_by,version)"
                     " VALUES (?,?,?,?,?,'confirmed',?,1)",
                     (mid, pid, "submit", core.utc(env.settings.now()), "递交标书", env.sales))
    c = env.client(env.token("sales9"))
    r = c.get("/api/v1/wx/home")
    assert r.status_code == 200, r.get_json()
    data = r.get_json()
    assert data["dept"]["id"] == env.edu
    assert len(data["leads"]) == 1
    assert data["leads"][0]["title"] == "曲靖职院实训设备"
    assert data["todos"] and data["todos"][0]["kind"] == "milestone"


def test_date_only_node_gets_due(env):
    """「1月8日报名」这类只有日期的节点必须落成具体时刻，否则待办与逾期都看不到它。"""
    c = env.client(env.token("sales9"))
    r = c.post("/api/v1/captures", json={
        "mode": "lead",
        "rawText": "曲靖职院采购工业机器人实训设备，2027年1月8日报名，1月20日递交标书",
    })
    assert r.status_code == 201, r.get_json()
    draft = r.get_json()
    assert draft["fields"]["milestones"][0].get("dateDay")

    r2 = c.post(f"/api/v1/captures/{draft['id']}/commit", json={"fields": {}},
                headers={"If-Match": '"1"'})
    assert r2.status_code in (200, 201), r2.get_json()
    pid = r2.get_json()["projectId"]
    with env.db.read() as conn:
        rows = conn.execute("SELECT kind, due_at, state FROM milestone WHERE project_id=?"
                            " ORDER BY due_at", (pid,)).fetchall()
    assert len(rows) == 2
    assert all(x["due_at"] for x in rows)
    assert rows[0]["due_at"].startswith("2027-01-08")
    assert rows[0]["state"] == "candidate"
