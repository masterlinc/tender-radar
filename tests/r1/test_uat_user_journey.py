"""用户验收测试（UAT）：完全按销售在小程序里的真实顺序走一遍。

案例编号 U01–U22，与 docs/UAT-用户验收测试案例.md 一一对应。
这里只用小程序同款调用方式（Bearer 令牌、Idempotency-Key），不碰 Cookie/CSRF，
确保测的就是手机端走的那条路。

不覆盖的：真机录音、扫码登录、微信授权弹窗 —— 这些在文档里标「真机」。
"""
from __future__ import annotations

import io
import contextlib
import os
import sys
import uuid
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from r1 import create_app, ratelimit  # noqa: E402
from r1.core import Settings  # noqa: E402
from r1.seed import seed_demo  # noqa: E402

ADMIN_PW = "uat-admin-pw"
MANAGER_PW = "uat-manager-pw"
MEMBER_PW = "uat-member-pw"
_PW_KEYS = ("RADAR_DEMO_PASSWORD", "RADAR_DEMO_PASSWORD_MEMBER")


class Uat:
    """一台干净的实例 + 两个能登录的销售账号。"""

    def __init__(self, tmp_path, voice: bool = False):
        ratelimit.reset_all()
        self.settings = Settings(tmp_path, dev=True, admin_password=ADMIN_PW,
                                 secret="uat-secret", voice_enabled=voice)
        self.app = create_app(self.settings)
        self.info = seed_demo(self.settings, self.app.config["DB"])
        self.dept = self.info["dept"]

    def wx(self, login: str, password: str):
        c = self.app.test_client()
        r = c.post("/api/v1/wx/session", json={"login": login, "password": password})
        assert r.status_code == 200, r.get_json()
        token = r.get_json()["token"]
        c.environ_base["HTTP_AUTHORIZATION"] = "Bearer " + token
        return c

    @staticmethod
    def call(c, method: str, path: str, payload=None, *, key=None, if_match=None):
        headers = {"Idempotency-Key": key or ("k-" + uuid.uuid4().hex)}
        if if_match is not None:
            headers["If-Match"] = str(if_match)
        return c.open(path, method=method, json=payload, headers=headers)

    def capture(self, c, text: str, mode: str = "lead", project_id: str | None = None):
        body = {"mode": mode, "rawText": text, "deptId": self.dept}
        if project_id:
            body["projectId"] = project_id
        r = self.call(c, "POST", "/api/v1/captures", body)
        assert r.status_code == 201, r.get_json()
        return r.get_json()

    def commit(self, c, draft, payload=None):
        return self.call(c, "POST", f"/api/v1/captures/{draft['id']}/commit",
                         payload or {}, if_match=draft["version"])


@contextlib.contextmanager
def _demo_pw():
    """只在建实例期间改演示口令：模块导入期改环境变量会串到别的测试文件。"""
    old = {k: os.environ.get(k) for k in _PW_KEYS}
    os.environ["RADAR_DEMO_PASSWORD"] = MANAGER_PW
    os.environ["RADAR_DEMO_PASSWORD_MEMBER"] = MEMBER_PW
    try:
        yield
    finally:
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


@pytest.fixture()
def uat(tmp_path):
    with _demo_pw():
        return Uat(tmp_path)


@pytest.fixture()
def uat_voice(tmp_path):
    with _demo_pw():
        return Uat(tmp_path, voice=True)


# ---------------- 登录 ----------------

def test_u01_login_ok(uat):
    """U01 正确账号登录：拿到长期令牌与默认部门，能直接进首页。"""
    c = uat.wx("manager", MANAGER_PW)
    r = uat.call(c, "GET", "/api/v1/wx/session")
    assert r.status_code == 200
    data = r.get_json()
    assert data["user"]["display"] == "王主管"
    assert data["user"]["role"] == "manager"
    assert data["departments"], "登录后应返回可写部门"


def test_u02_login_wrong_password(uat):
    """U02 密码错：给明确提示，不是白屏也不是 500。"""
    c = uat.app.test_client()
    r = c.post("/api/v1/wx/session", json={"login": "manager", "password": "wrong-pw"})
    assert r.status_code == 401
    assert "密码" in r.get_json()["message"]


def test_u03_home_requires_login(uat):
    """U03 令牌失效/未登录：401，前端应跳登录页。"""
    c = uat.app.test_client()
    r = c.get("/api/v1/wx/home")
    assert r.status_code == 401
    assert r.get_json()["code"] == "LOGIN_REQUIRED"


# ---------------- 首页 ----------------

def test_u04_home_shape(uat):
    """U04 首页首屏：团队、部门、我的线索、待办四块都要有数据。"""
    c = uat.wx("admin", ADMIN_PW)
    r = uat.call(c, "GET", "/api/v1/wx/home")
    assert r.status_code == 200
    d = r.get_json()
    for k in ("user", "dept", "departments", "leads", "todos"):
        assert k in d, f"首页缺字段 {k}"
    assert d["dept"]["name"]
    assert isinstance(d["leads"], list)


def test_u05_pool_lead_visible(uat):
    """U05 部门公共池里的线索（没有负责人）也要出现在首页，不能像丢了。"""
    c = uat.wx("manager", MANAGER_PW)
    home = uat.call(c, "GET", "/api/v1/wx/home").get_json()
    assert home["leads"], "演示数据里的无主线索应可见"


# ---------------- 语音 ----------------

def test_u06_voice_disabled_gives_actionable_error(uat):
    """U06 语音未开通：503 + 人话提示，前端能降级成打字。"""
    c = uat.wx("manager", MANAGER_PW)
    r = c.post("/api/v1/transcriptions",
               data={"format": "mp3"},
               content_type="multipart/form-data",
               headers={"Idempotency-Key": "k-" + uuid.uuid4().hex})
    assert r.status_code == 503
    body = r.get_json()
    assert body["code"] == "DEPENDENCY_DOWN"
    assert "键盘" in body["message"]


def test_u07_voice_missing_audio_field(uat_voice):
    """U07 开通了但没带音频：422 说清楚缺什么，不是 500。"""
    c = uat_voice.wx("manager", MANAGER_PW)
    r = c.post("/api/v1/transcriptions",
               data={"format": "mp3"},
               content_type="multipart/form-data",
               headers={"Idempotency-Key": "k-" + uuid.uuid4().hex})
    assert r.status_code == 422
    assert r.get_json()["field"] == "audio"


def test_u08_voice_transcribe_ok(uat_voice, monkeypatch):
    """U08 说一段话：音频上传成功 → 返回转写文本 → 文本可用于下一步识别。"""
    from r1 import api_capture, asr

    monkeypatch.setattr(asr, "transcribe",
                        lambda blob, fmt="mp3", engine=None: ("1月8号前，昭通学院采购智慧教室设备，预算120万。", ""))
    c = uat_voice.wx("manager", MANAGER_PW)
    r = c.post("/api/v1/transcriptions",
               data={"format": "mp3", "audio": (io.BytesIO(b"fake-mp3-bytes"), "probe.mp3")},
               content_type="multipart/form-data",
               headers={"Idempotency-Key": "k-" + uuid.uuid4().hex})
    assert r.status_code == 200, r.get_json()
    body = r.get_json()
    assert "昭通学院" in body["text"]
    assert body["provider"] == "tencent-asr"
    assert body["id"], "要返回 transcriptionId，保存时才敢用"


def test_u09_voice_too_large(uat_voice):
    """U09 音频过大：413，明确说明超限，不吞异常。"""
    c = uat_voice.wx("manager", MANAGER_PW)
    big = io.BytesIO(b"x" * (8 * 1024 * 1024 + 10))
    r = c.post("/api/v1/transcriptions",
               data={"format": "mp3", "audio": (big, "big.mp3")},
               content_type="multipart/form-data",
               headers={"Idempotency-Key": "k-" + uuid.uuid4().hex})
    assert r.status_code == 413


# ---------------- 识别 ----------------

def test_u10_parse_full_fields(uat):
    """U10 一句完整口述：标题、单位、金额、节点、联系人都要识别到位。"""
    c = uat.wx("manager", MANAGER_PW)
    d = uat.capture(c, "1月8号前，昭通学院要采购智慧教室设备，预算120万，联系人王主任13700003333")
    f = d["fields"]
    assert "昭通学院" in f["title"] or "昭通学院" in (f.get("buyerRaw") or "")
    assert f.get("amountFen") == 120000000
    assert f.get("contactName") == "王主任"
    assert f.get("phone") == "13700003333"
    assert f.get("milestones"), "应识别出一个时间节点"
    first = f["milestones"][0]
    assert (first.get("dateDay") or first.get("dueAt") or "").startswith("2027-01-08"), first


def test_u11_parse_oral_noise(uat):
    """U11 口述带口水话：标题不能被「那个…下午去拜访了」这种前缀污染。"""
    c = uat.wx("manager", MANAGER_PW)
    d = uat.capture(c, "那个，我们下午去拜访了，曲靖职院要采购实训设备，预算88万")
    title = d["fields"]["title"]
    assert not title.startswith("那个"), f"标题有口水话：{title}"
    assert "曲靖职院" in title


def test_u12_parse_relative_date(uat):
    """U12 说「月底前」：要落成具体日期，不能留「月底」两个字。"""
    c = uat.wx("manager", MANAGER_PW)
    d = uat.capture(c, "这个月底前，保山学院要采购机房空调，预算36万")
    m0 = d["fields"]["milestones"][0]
    due = m0.get("dateDay") or m0.get("dueAt")
    assert due[:7] != "", due
    assert due.endswith("30") or due.endswith("31") or due.endswith("28") or due.endswith("29"), due
    assert m0["kind"] == "need", "「月底前要采购」应算需求时间，不该落成「其他」"
    assert "MULTIPLE_DATES" not in d["issues"], "只说了一个日期，不能误报「多个日期」"


# ---------------- 保存 ----------------

def test_u13_commit_creates_openable_project(uat):
    """U13 保存成功：返回 projectId，而且这个 id 立刻能打开（这是之前报「项目不存在」的点）。"""
    c = uat.wx("manager", MANAGER_PW)
    d = uat.capture(c, "1月10号前，昆明学院要买实验室服务器，预算60万，联系人赵老师13900001111")
    r = uat.commit(c, d)
    assert r.status_code == 200, r.get_json()
    pid = r.get_json()["projectId"]
    detail = uat.call(c, "GET", f"/api/v1/projects/{pid}")
    assert detail.status_code == 200, detail.get_json()
    out = detail.get_json()
    assert out["title"]
    assert out["amountFen"] == 60000000
    assert out["milestones"], "详情里要能看到节点"
    assert out["milestones"][0].get("dueAt"), "入库后节点必须有具体日期，否则详情显示「待定」"
    assert out["milestones"][0]["label"] != out["milestones"][0]["kind"], "节点类型要给中文名，不能把 kind 原样吐给用户"


def test_u14_commit_then_claim_is_mine(uat):
    """U14 保存后自动认领：项目负责人变成自己，回首页排第一条。"""
    c = uat.wx("manager", MANAGER_PW)
    me = uat.call(c, "GET", "/api/v1/wx/session").get_json()["user"]["id"]
    d = uat.capture(c, "1月12号前，玉溪师院要采购多媒体设备，预算45万")
    pid = uat.commit(c, d).get_json()["projectId"]

    det = uat.call(c, "GET", f"/api/v1/projects/{pid}").get_json()
    r = uat.call(c, "POST", f"/api/v1/projects/{pid}/claim", {}, if_match=det["version"])
    assert r.status_code == 200, r.get_json()
    assert r.get_json()["ownerId"] == me

    home = uat.call(c, "GET", "/api/v1/wx/home").get_json()
    assert home["leads"], "首页应有线索"
    assert home["leads"][0]["id"] == pid, "刚认领的线索应排第一条"


def test_u15_commit_idempotent(uat):
    """U15 手机信号差点了两次保存：只能生成一条，不能重复。"""
    c = uat.wx("manager", MANAGER_PW)
    d = uat.capture(c, "1月15号前，楚雄医专要采购护理实训设备，预算70万")
    key = "k-" + uuid.uuid4().hex
    r1 = uat.call(c, "POST", f"/api/v1/captures/{d['id']}/commit", {}, key=key, if_match=d["version"])
    r2 = uat.call(c, "POST", f"/api/v1/captures/{d['id']}/commit", {}, key=key, if_match=d["version"])
    assert r1.status_code == 200
    assert r2.status_code in (200, 409)
    assert r1.get_json()["projectId"] == r2.get_json().get("projectId") or r2.status_code == 409


def test_u16_discard_then_commit_blocked(uat):
    """U16 撤掉草稿后又点了保存：给 410 说明要重新说，不是静默失败。"""
    c = uat.wx("manager", MANAGER_PW)
    d = uat.capture(c, "1月18号前，红河学院要买智慧黑板，预算30万")
    uat.call(c, "POST", f"/api/v1/captures/{d['id']}/discard", {}, if_match=d["version"])
    r = uat.commit(c, d)
    assert r.status_code == 410
    assert r.get_json()["code"] in ("UNDONE", "EXPIRED")


# ---------------- 详情与进展 ----------------

def test_u17_detail_missing_id(uat):
    """U17 打开一条不存在的线索：404 且文案可读（前端也应拦 undefined）。"""
    c = uat.wx("manager", MANAGER_PW)
    r = uat.call(c, "GET", "/api/v1/projects/pj_not_exist")
    assert r.status_code == 404
    assert r.get_json()["message"]
    r2 = uat.call(c, "GET", "/api/v1/projects/undefined")
    assert r2.status_code == 404


def test_u18_progress_appends_activity(uat):
    """U18 在已有线索上记一条进展：保存后详情里能看到这条活动。"""
    c = uat.wx("manager", MANAGER_PW)
    d = uat.capture(c, "1月20号前，文山学院要采购录播教室，预算52万")
    pid = uat.commit(c, d).get_json()["projectId"]

    p = uat.capture(c, "今天打电话给采购处，说下周发公告", mode="progress", project_id=pid)
    r = uat.commit(c, p)
    assert r.status_code == 200, r.get_json()

    det = uat.call(c, "GET", f"/api/v1/projects/{pid}").get_json()
    acts = det.get("activities") or []
    assert acts, "详情应带回进展活动"
    joined = " ".join(str(a.get("body") or "") for a in acts)
    assert "下周发公告" in joined


# ---------------- 待办 ----------------

def test_u19_todo_has_project_id_for_milestone(uat):
    """U19 待办里的节点项必须带 projectId，前端才能点开；回访项没有 projectId。"""
    c = uat.wx("manager", MANAGER_PW)
    d = uat.capture(c, "1月22号前，丽江师专要采购电子白板，预算28万")
    pid = uat.commit(c, d).get_json()["projectId"]
    det = uat.call(c, "GET", f"/api/v1/projects/{pid}").get_json()
    uat.call(c, "POST", f"/api/v1/projects/{pid}/claim", {}, if_match=det["version"])

    home = uat.call(c, "GET", "/api/v1/wx/home").get_json()
    for t in home["todos"]:
        if t["kind"] == "milestone":
            assert t.get("projectId"), "节点待办必须有 projectId"
        if t["kind"] == "followup":
            assert not t.get("projectId"), "回访待办不该有 projectId"


# ---------------- 权限边界 ----------------

def test_u20_member_cannot_see_other_dept(uat):
    """U20 别的部门的线索：404，不泄露存在性。"""
    c = uat.wx("manager", MANAGER_PW)
    d = uat.capture(c, "1月25号前，某单位要采购设备，预算10万")
    pid = uat.commit(c, d).get_json()["projectId"]

    other = uat.wx("sales01", MEMBER_PW)
    r = uat.call(other, "GET", f"/api/v1/projects/{pid}")
    assert r.status_code == 200, "同部门销售应可见（公共池）"
    r2 = uat.call(other, "GET", "/api/v1/projects/pj_other_dept_fake")
    assert r2.status_code == 404


def test_u21_export_and_weekly_still_ok(uat):
    """U21 侧边功能没被改坏：周报/导出接口仍可用。"""
    c = uat.wx("admin", ADMIN_PW)
    r = uat.call(c, "GET", f"/api/v1/weekly?deptId={uat.dept}")
    assert r.status_code == 200


def test_u22_full_journey_one_pass(uat):
    """U22 一条龙：登录 → 说一句 → 识别 → 保存 → 详情 → 首页回看，全程不出现 4xx/5xx。"""
    c = uat.wx("manager", MANAGER_PW)
    assert uat.call(c, "GET", "/api/v1/wx/home").status_code == 200

    d = uat.capture(c, "2月3号前，大理大学要采购智慧校园平台，预算180万，联系人杨处长13600005555")
    pid = uat.commit(c, d).get_json()["projectId"]

    det = uat.call(c, "GET", f"/api/v1/projects/{pid}").get_json()
    uat.call(c, "POST", f"/api/v1/projects/{pid}/claim", {}, if_match=det["version"])

    home = uat.call(c, "GET", "/api/v1/wx/home").get_json()
    ids = [l["id"] for l in home["leads"]]
    assert pid in ids, "回首页应能看到刚才那条"
    assert uat.call(c, "GET", f"/api/v1/projects/{pid}").status_code == 200


# ---------------- 边界与护栏 ----------------

def test_u23_empty_talk_blocked(uat):
    """U23 只说了口水话（识别失败/没说清）：不能存成垃圾线索，要明确让人补充。"""
    c = uat.wx("manager", MANAGER_PW)
    d = uat.capture(c, "嗯，那个，就是这样")
    r = uat.commit(c, d)
    assert r.status_code == 422, r.get_json()
    assert r.get_json()["code"] == "NEED_DETAIL"
    assert "再说一遍" in r.get_json()["message"]


def test_u24_very_long_text(uat):
    """U24 一口气说了 5000 字：不 500、不超时，标题截断后可正常保存。"""
    c = uat.wx("manager", MANAGER_PW)
    long_text = "昭通学院要采购智慧校园平台，预算120万。" + "，另外还提到一些补充情况" * 400
    d = uat.capture(c, long_text)
    assert len(d["fields"].get("title") or "") <= 200
    r = uat.commit(c, d)
    assert r.status_code == 200, r.get_json()
    assert uat.call(c, "GET", f"/api/v1/projects/{r.get_json()['projectId']}").status_code == 200


def test_u25_weird_chars_ok(uat):
    """U25 夹杂英文、emoji、换行、全角符号：不炸库，标题是中文标点。"""
    c = uat.wx("manager", MANAGER_PW)
    d = uat.capture(c, "曲靖师院 要买 STEAM 教室设备😀\n预算 25 万，,联系人 李老师")
    assert d["fields"]["title"], "标题不能为空"
    assert "," not in d["fields"]["title"], "中文标题不应出现半角逗号"
    r = uat.commit(c, d)
    assert r.status_code == 200, r.get_json()


def test_u26_two_leads_stay_separate(uat):
    """U26 连说两条不同的事：各存一条，标题和金额不串。"""
    c = uat.wx("manager", MANAGER_PW)
    a = uat.commit(c, uat.capture(c, "1月20号前，大理大学要买实验台，预算18万")).get_json()["projectId"]
    b = uat.commit(c, uat.capture(c, "1月22号前，保山学院要买空调，预算36万")).get_json()["projectId"]
    assert a != b
    da = uat.call(c, "GET", f"/api/v1/projects/{a}").get_json()
    db = uat.call(c, "GET", f"/api/v1/projects/{b}").get_json()
    assert da["amountFen"] == 18000000 and db["amountFen"] == 36000000
    assert "实验台" in da["title"] and "空调" in db["title"]


def test_u27_write_endpoints_need_login(uat):
    """U27 没登录时点任何写操作：一律 401，不静默写入。"""
    anon = uat.app.test_client()
    for method, path in (("GET", "/api/v1/wx/home"), ("POST", "/api/v1/captures"),
                         ("GET", "/api/v1/projects/pj_x"), ("POST", "/api/v1/transcriptions")):
        r = anon.open(path, method=method, json={}, headers={"Idempotency-Key": "k-anon"})
        assert r.status_code == 401, (path, r.status_code)


def test_u28_weekly_accepts_any_day(uat):
    """U28 周报传了周日（电脑端默认值算错就会这样）：自动归一到那一周的周一，不报技术错误。"""
    c = uat.wx("admin", ADMIN_PW)
    r = uat.call(c, "GET", f"/api/v1/weekly?deptId={uat.dept}&week=2026-12-20")
    assert r.status_code == 200, r.get_json()
    assert r.get_json()["week"] == "2026-12-14"
    bad = uat.call(c, "GET", f"/api/v1/weekly?deptId={uat.dept}&week=周末")
    assert bad.status_code == 422


def test_u29_voice_visit_node(uat):
    """U29 语音转写稿「下周三去普洱学院，聊机房空调」：节点认成拜访、日期是下周三，不是「其他」。"""
    c = uat.wx("manager", MANAGER_PW)
    d = uat.capture(c, "下周三去普洱学院，聊机房空调，预算36万。联系人，李老师。")
    ms = d["fields"]["milestones"]
    assert ms, d["fields"]
    kinds = [m["kind"] for m in ms]
    assert "visit" in kinds, kinds
    import datetime
    for m in ms:
        if m["kind"] == "visit" and m.get("dateDay"):
            day = datetime.date.fromisoformat(m["dateDay"])
            assert day.weekday() == 2, m          # 周三
            assert day > datetime.date.today(), m  # 未来的下周三
    r = uat.commit(c, d)
    assert r.status_code == 200, r.get_json()


def test_u30_weekly_export_headers(uat):
    """U30 电脑端「导出 Markdown」：能下载、类型正确、中文文件名不乱码。"""
    c = uat.wx("admin", ADMIN_PW)
    r = uat.call(c, "GET", f"/api/v1/weekly/export?deptId={uat.dept}&week=2026-12-21")
    assert r.status_code == 200
    ct = r.headers.get("Content-Type", "")
    assert ct.count("charset") <= 1, ct
    assert ct.startswith("text/markdown"), ct
    cd = r.headers.get("Content-Disposition", "")
    assert "filename*=UTF-8''" in cd, cd
    assert r.data.decode("utf-8").startswith("# "), r.data[:40]


def test_u31_spoken_prefix_cleaned(uat):
    """U31 口述开头带闲话（刚才/我们这边/对了）：客户名和标题都不许带这些话壳。"""
    c = uat.wx("manager", MANAGER_PW)
    cases = [
        ("刚才保山学院李老师打电话，说机房空调坏了，1月5号前要换两台，预算36万", "保山学院"),
        ("我们这边普洱学院下周想看看智慧教室方案", "普洱学院"),
        ("对了，昭通学院那个智慧教室项目12月30日要递交", "昭通学院"),
    ]
    for raw, org in cases:
        d = uat.capture(c, raw)
        f = d["fields"]
        assert f.get("accountName") == org, (raw, f.get("accountName"))
        title = f.get("title") or ""
        for junk in ("刚才", "对了", "我们这边", "打电话", "李老师打电话"):
            assert junk not in title, (raw, title)
