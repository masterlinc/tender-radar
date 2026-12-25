"""F08 采集器与 worker 的行为测试：适配器不吞错、入库去重、更正、计数、租约、提醒。"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

from r1 import core
from r1.api_projects import compute_health
from r1.collect import deliver as deliver_mod
from r1.collect import worker
from r1.collect.http import Fetcher
from r1.collect.protocol import (BLOCKED, NOTICE_CORRECTION, NOTICE_RESULT, FetchResult, Page, PARSE_CHANGED,
                                 TenderItem)
from r1.collect.sources.ccgp import CcgpAdapter, parse_listing
from r1.collect.sources.cebpub import CebpubAdapter
from r1.collect.sources.yngp import YngpAdapter

NOW = datetime(2026, 12, 25, 10, 0, tzinfo=timezone.utc)


# ---------------- 测试环境 ----------------


def make_env(tmp_path, *, sources=("ccgp",), keywords=("信息化", "智慧"), excluded=()):
    settings = core.Settings(tmp_path, dev=True, clock=lambda: NOW)
    db = core.Db(settings)
    db.bootstrap()
    with db.write() as conn:
        conn.execute("INSERT INTO dept(id,name) VALUES ('dp1','默认部门')")
        conn.execute(
            "INSERT INTO member(id,login,display,dept_id,role,active,created_at)"
            " VALUES ('m1','admin','管理员','dp1','admin',1,?)", (core.utc(NOW),))
        conn.execute(
            "INSERT INTO member(id,login,display,dept_id,role,active,created_at)"
            " VALUES ('m2','manager','主管','dp1','manager',1,?)", (core.utc(NOW),))
        conn.execute(
            "INSERT INTO preference(dept_id,keywords,excluded,sources,match_mode,run_time)"
            " VALUES ('dp1',?,?,?,'any','08:00')",
            (json.dumps(list(keywords), ensure_ascii=False), json.dumps(list(excluded), ensure_ascii=False),
             json.dumps(list(sources))))
    return settings, db


def item(**kw) -> TenderItem:
    base = dict(source="ccgp", title="某某学院智慧校园平台建设项目公开招标公告",
                url="http://www.ccgp.gov.cn/cggg/dfgg/gkzb/202612/t20261225_27949739.htm",
                external_id="t20261225_27949739", buyer="某某学院", project_code="HBJD-2026-003",
                lot="第1包", summary="项目编号：HBJD-2026-003 预算金额：6,250,000元",
                body="本项目预算金额：6250000元。报名时间：2026年12月26日 09:00，"
                     "递交投标文件截止时间：2026年12月30日 09:30，保证金：50000元。")
    base.update(kw)
    return TenderItem(**base)


class FakeAdapter:
    parser_version = "fake-1"

    def __init__(self, pages: list[Page]):
        self.pages = pages

    def run(self, *, keywords, mode="any", window_start=None, window_end=None, pages=1,
            sink=None, max_details=0):
        res = FetchResult(source=self.pages[0].items[0].source if self.pages and self.pages[0].items else "ccgp",
                          parser_version=self.parser_version)
        for page in self.pages:
            res.pages.append(page)
            if sink is not None and not page.error:
                sink(page)
        return res


def run(settings, db, pages, *, batch="b1", sources=("ccgp",)):
    adapters = {s: (lambda p=pages: FakeAdapter(p)) for s in sources}
    return worker.run_batch(settings, db, dept="dp1", batch=batch, sources=list(sources),
                            now=NOW, adapters=adapters, pages=1)


# ---------------- 适配器 ----------------


LIST_HTML = """
<html><body>
<ul class="vT-srch-result-list-bid">
  <li>
    <a href="http://www.ccgp.gov.cn/cggg/dfgg/gkzb/202612/t20261225_27949739.htm">某某学院<font color=red>信息化</font>平台建设项目公开招标公告</a>
    <p>项目编号：HBJD-2026-003 预算金额：6,250,000元</p>
    <span>2026.12.25 09:30:00 | 采购人：某某学院 | 代理机构：某招标公司<br/>
      <strong>公开招标公告</strong> | 云南 |</span>
  </li>
  <li>
    <a href="http://www.ccgp.gov.cn/cggg/dfgg/cjgg/202612/t20261225_27949925.htm">某某局信息化设备采购项目中标（成交）结果公告</a>
    <p>项目编号：NX2026GZ04 中标金额：432,000.00元</p>
    <span>2026.12.25 08:10:00 | 采购人：某某局 | 代理机构：某中心<br/>
      <strong>成交公告</strong> | 广东 |</span>
  </li>
</ul>
<script>Pager({ size: 21, current: 0, prefix: 'data2', suffix: '.jsp&' });</script>
</body></html>
"""


class _Resp:
    def __init__(self, status, text):
        self.status_code = status
        self.text = text


class _Session:
    def __init__(self, pages: dict[int, str]):
        self.pages = pages
        self.calls = []

    def get(self, url, params=None, timeout=None, headers=None, allow_redirects=True):
        self.calls.append((url, params))
        if url.rstrip("/") == "http://www.ccgp.gov.cn":
            return _Resp(200, "<html>home</html>")
        page = int((params or {}).get("page_index", 1))
        return _Resp(200, self.pages.get(page, "<html></html>"))


def fake_fetcher(pages: dict[int, str]) -> Fetcher:
    return Fetcher(session=_Session(pages), sleep=lambda s: None, min_interval=0)


def test_parse_ccgp_listing_fields():
    items, ok = parse_listing(LIST_HTML)
    assert ok and len(items) == 2
    first = items[0]
    assert first.external_id == "t20261225_27949739"
    assert first.notice_type == "tender"
    assert first.buyer == "某某学院"
    assert first.region == "云南"
    assert first.project_code == "HBJD-2026-003"
    assert items[1].notice_type == "result"


def test_ccgp_blocked_page_is_not_empty_result():
    adapter = CcgpAdapter(fetcher=fake_fetcher({1: "<html>频繁访问！中国政府采购网</html>"}))
    result = adapter.run(keywords=["信息化"], pages=1)
    assert result.status == "failed"
    assert result.error_code == BLOCKED
    assert result.items == []


def test_ccgp_unknown_template_is_parse_changed():
    adapter = CcgpAdapter(fetcher=fake_fetcher({1: "<html><body>改版页面</body></html>"}))
    result = adapter.run(keywords=["信息化"], pages=1)
    assert result.status == "failed"
    assert result.error_code == PARSE_CHANGED


def test_ccgp_partial_when_second_page_blocked():
    adapter = CcgpAdapter(fetcher=fake_fetcher({
        1: LIST_HTML, 2: "<html>访问验证</html>"}))
    result = adapter.run(keywords=["信息化"], pages=2)
    assert result.status == "partial"
    assert result.error_code == BLOCKED
    assert len(result.items) == 2
    assert [p.page_no for p in result.failed_pages] == [2]


class _CaptchaSession:
    def post(self, url, json=None, headers=None, timeout=None):
        return _Resp(406, "验证码校验不通过，当前请求禁止访问")


def test_yngp_captcha_is_blocked():
    fetcher = Fetcher(session=_CaptchaSession(), sleep=lambda s: None, min_interval=0)
    adapter = YngpAdapter(fetcher=fetcher)
    page = adapter.fetch_page("信息化", 1, None)
    assert page.error == BLOCKED


def test_cebpub_403_is_blocked():
    fetcher = fake_fetcher({})
    fetcher.session.get = lambda *a, **k: _Resp(403, "<html>403 Forbidden</html>")
    adapter = CebpubAdapter(fetcher=fetcher)
    page = adapter.fetch_page("信息化", 1, None)
    assert page.error == BLOCKED


# ---------------- 入库 ----------------


def test_new_items_written_with_counts(tmp_path):
    settings, db = make_env(tmp_path)
    pages = [Page(1, items=[item(), item(title="某某局信息化设备采购项目中标结果公告",
                                        url="http://www.ccgp.gov.cn/cggg/dfgg/cjgg/202612/t20261225_27949925.htm",
                                        external_id="t20261225_27949925",
                                        notice_type=NOTICE_RESULT)])]
    out = run(settings, db, pages)
    assert out["status"] == "ok"
    assert out["runs"][0]["fetched"] == 2 and out["runs"][0]["added"] == 2
    with db.read() as conn:
        rows = conn.execute("SELECT * FROM project ORDER BY kind").fetchall()
        assert {r["kind"] for r in rows} == {"result", "tender"}
        for r in rows:
            assert r["origin"] == "feed" and r["state"] == "open" and r["owner_id"] is None
            assert r["verification"] == "pending"
        result_row = next(r for r in rows if r["kind"] == "result")
        assert result_row["won_fen"] is None
        ms = conn.execute("SELECT * FROM milestone WHERE project_id=?", (rows[0]["id"],)).fetchall()
        assert all(m["state"] == "candidate" for m in ms)


def test_same_content_twice_only_dedupes(tmp_path):
    settings, db = make_env(tmp_path)
    pages = [Page(1, items=[item()])]
    run(settings, db, pages, batch="b1")
    out = run(settings, db, pages, batch="b2")
    assert out["runs"][0]["fetched"] == 1
    assert out["runs"][0]["added"] == 0 and out["runs"][0]["changed"] == 0
    with db.read() as conn:
        assert conn.execute("SELECT COUNT(*) c FROM notice").fetchone()["c"] == 1
        assert conn.execute("SELECT COUNT(*) c FROM project").fetchone()["c"] == 1


def test_changed_content_creates_revision_and_supersedes(tmp_path):
    settings, db = make_env(tmp_path)
    run(settings, db, [Page(1, items=[item()])], batch="b1")
    changed = item(body="本项目预算金额：6250000元。递交投标文件截止时间：2027年01月05日 09:30。")
    out = run(settings, db, [Page(1, items=[changed])], batch="b2")
    assert out["runs"][0]["changed"] == 1 and out["runs"][0]["added"] == 0
    with db.read() as conn:
        notices = conn.execute("SELECT * FROM notice ORDER BY rev").fetchall()
        assert [n["rev"] for n in notices] == [1, 2]
        project = conn.execute("SELECT * FROM project").fetchone()
        assert project["verification"] == "changed"
        old = conn.execute("SELECT * FROM milestone WHERE kind='submit' ORDER BY rowid").fetchall()
        assert old[0]["state"] == "superseded"
        assert any(m["state"] == "candidate" and "2027" in (m["due_at"] or "") for m in old)
        job = conn.execute("SELECT * FROM outbox WHERE kind='notice'").fetchone()
        assert job["recipient"] == "m2"
        assert json.loads(job["payload"])["text"].startswith("文件已更正")


def test_revision_cancels_pending_reminders(tmp_path):
    settings, db = make_env(tmp_path)
    run(settings, db, [Page(1, items=[item()])], batch="b1")
    with db.write() as conn:
        ms = conn.execute("SELECT * FROM milestone WHERE kind='submit'").fetchone()
        core.enqueue(conn, settings, dept="dp1", recipient="m2", kind="milestone", ref_id=ms["id"],
                     ref_version=1, slot="T-3", due_at=core.utc(NOW + timedelta(days=2)),
                     payload={"label": "递交"})
    changed = item(body="递交投标文件截止时间：2027年01月05日 09:30。")
    run(settings, db, [Page(1, items=[changed])], batch="b2")
    with db.read() as conn:
        job = conn.execute("SELECT * FROM outbox WHERE kind='milestone'").fetchone()
        assert job["state"] == "cancelled"
        assert conn.execute("SELECT * FROM milestone WHERE id=?",
                            (job["ref_id"],)).fetchone()["state"] == "superseded"


def test_correction_notice_binds_by_code(tmp_path):
    settings, db = make_env(tmp_path)
    run(settings, db, [Page(1, items=[item()])], batch="b1")
    corr = item(
        title="某某学院智慧校园平台建设项目更正公告",
        notice_type=NOTICE_CORRECTION,
        url="http://www.ccgp.gov.cn/cggg/dfgg/gzgg/202612/t20261226_27951000.htm",
        external_id="t20261226_27951000",
        body="原公告递交投标文件截止时间2026年12月30日 09:30，现更正为2027年01月08日 09:30。")
    out = run(settings, db, [Page(1, items=[corr])], batch="b2")
    assert out["runs"][0]["changed"] == 1 and out["runs"][0]["added"] == 0
    with db.read() as conn:
        assert conn.execute("SELECT COUNT(*) c FROM project").fetchone()["c"] == 1
        project = conn.execute("SELECT * FROM project").fetchone()
        assert project["verification"] == "changed"
        notices = conn.execute("SELECT * FROM notice ORDER BY received_at").fetchall()
        assert len(notices) == 2
        assert notices[-1]["external_key"] == "t20261226_27951000"


def test_correction_without_binding_does_not_overwrite(tmp_path):
    settings, db = make_env(tmp_path)
    run(settings, db, [Page(1, items=[item()])], batch="b1")
    stranger = item(title="另一单位信息化项目更正公告",
                    url="http://www.ccgp.gov.cn/cggg/dfgg/gzgg/202612/t20261226_27951999.htm",
                    external_id="t20261226_27951999", buyer="另一单位", project_code="OTHER-1",
                    body="更正公告正文，无对应原公告。")
    out = run(settings, db, [Page(1, items=[stranger])], batch="b2")
    with db.read() as conn:
        projects = conn.execute("SELECT * FROM project").fetchall()
        assert len(projects) == 2  # 新建待核实项目，不覆写原项目
        origin = next(p for p in projects if p["code"] == "HBJD-2026-003")
        assert origin["verification"] == "pending" and origin["version"] == 1
        assert out["runs"][0]["changed"] == 0


def test_result_never_auto_won(tmp_path):
    settings, db = make_env(tmp_path)
    pages = [Page(1, items=[item(title="某信息化项目中标结果公告", notice_type=NOTICE_RESULT,
                                 external_id="rid1", url="http://x/rid1.htm")])]
    run(settings, db, pages)
    with db.read() as conn:
        row = conn.execute("SELECT * FROM project").fetchone()
        assert row["kind"] == "result" and row["state"] == "open" and row["won_fen"] is None


def test_cross_source_merge_requires_buyer_code_lot(tmp_path):
    settings, db = make_env(tmp_path, sources=("ccgp", "cebpub"))
    a = item()
    b = item(source="cebpub", url="http://cebpub/abc.htm", external_id="cb-1")
    pages = [Page(1, items=[a]), Page(1, items=[b])]
    out = worker.run_batch(settings, db, dept="dp1", batch="b1", now=NOW,
                           adapters={"ccgp": lambda: FakeAdapter([pages[0]]),
                                     "cebpub": lambda: FakeAdapter([pages[1]])})
    assert out["status"] == "ok"
    with db.read() as conn:
        assert conn.execute("SELECT COUNT(*) c FROM project").fetchone()["c"] == 1
        assert conn.execute("SELECT COUNT(*) c FROM notice").fetchone()["c"] == 2


def test_keyword_filter_and_exclusion(tmp_path):
    settings, db = make_env(tmp_path, excluded=("废标",))
    pages = [Page(1, items=[item(title="绿化养护服务采购项目"), item(title="信息化项目废标公告")])]
    out = run(settings, db, pages)
    assert out["runs"][0]["fetched"] == 2
    assert out["runs"][0]["matched"] == 0 and out["runs"][0]["added"] == 0
    with db.read() as conn:
        assert conn.execute("SELECT COUNT(*) c FROM project").fetchone()["c"] == 0


def test_partial_batch_keeps_good_page(tmp_path):
    settings, db = make_env(tmp_path)
    pages = [Page(1, items=[item()]), Page(2, error=BLOCKED)]
    out = run(settings, db, pages)
    assert out["status"] == "partial"
    assert out["runs"][0]["added"] == 1
    with db.read() as conn:
        run_row = conn.execute("SELECT * FROM source_run").fetchone()
        assert run_row["status"] == "partial" and run_row["err_code"] == BLOCKED
        assert run_row["fetched"] == 1


def test_all_pages_failed_marks_failed(tmp_path):
    settings, db = make_env(tmp_path)
    out = run(settings, db, [Page(1, error=BLOCKED)])
    assert out["status"] == "failed"
    with db.read() as conn:
        assert conn.execute("SELECT status FROM source_run").fetchone()["status"] == "failed"


def test_lease_blocks_second_worker(tmp_path):
    settings, db = make_env(tmp_path)
    with db.write() as conn:
        conn.execute("INSERT INTO lease(name,owner,expires_at) VALUES ('source:dp1:ccgp','other',?)",
                     (core.utc(NOW + timedelta(minutes=5)),))
    out = run(settings, db, [Page(1, items=[item()])])
    assert out["runs"][0]["status"] == "skipped"
    assert out["runs"][0]["errorCode"] == "LEASE_BUSY"


def test_batch_config_frozen_per_batch(tmp_path):
    settings, db = make_env(tmp_path)
    run(settings, db, [Page(1, items=[item()])], batch="b1")
    with db.write() as conn:
        conn.execute("UPDATE preference SET keywords=?, version=2 WHERE dept_id='dp1'",
                     (json.dumps(["机器人"], ensure_ascii=False),))
    run(settings, db, [Page(1, items=[item()])], batch="b1")
    with db.read() as conn:
        cfg = conn.execute("SELECT * FROM batch_config WHERE batch='b1'").fetchone()
        assert json.loads(cfg["config_json"])["keywords"] == ["信息化", "智慧"]
        assert cfg["config_version"] == 1


# ---------------- 僵尸、发送、健康度 ----------------


def test_sweep_marks_orphan_and_queues_catchup(tmp_path):
    settings, db = make_env(tmp_path)
    with db.write() as conn:
        conn.execute("INSERT INTO source_run(id,dept_id,batch,source,status,started_at)"
                     " VALUES ('sr-old','dp1','b0','ccgp','running',?)",
                     (core.utc(NOW - timedelta(minutes=45)),))
    swept = worker.sweep_stale(settings, db, now=NOW)
    assert swept and swept[0]["id"] == "sr-old"
    with db.read() as conn:
        assert conn.execute("SELECT status FROM source_run WHERE id='sr-old'").fetchone()["status"] == "failed"
        queued = conn.execute("SELECT * FROM source_run WHERE status='queued'").fetchall()
        assert len(queued) == 1 and queued[0]["batch"].startswith("catchup-")


def test_deliver_writes_inbox_and_marks_sent(tmp_path):
    settings, db = make_env(tmp_path)
    with db.write() as conn:
        core.enqueue(conn, settings, dept="dp1", recipient="m2", kind="milestone", ref_id="ms1",
                     ref_version=1, slot="T-1", due_at=core.utc(NOW - timedelta(minutes=1)),
                     payload={"label": "递交"})
    out = deliver_mod.deliver_due(settings, db, now=NOW)
    assert out["sent"] == 1
    with db.read() as conn:
        job = conn.execute("SELECT * FROM outbox").fetchone()
        assert job["state"] == "sent" and job["attempts"] == 1
        inbox = conn.execute("SELECT * FROM inbox").fetchone()
        assert inbox["recipient"] == "m2" and inbox["read_at"] is None


def test_deliver_skips_future_jobs(tmp_path):
    settings, db = make_env(tmp_path)
    with db.write() as conn:
        core.enqueue(conn, settings, dept="dp1", recipient="m2", kind="milestone", ref_id="ms2",
                     ref_version=1, slot="T-7", due_at=core.utc(NOW + timedelta(days=3)),
                     payload={})
    assert deliver_mod.deliver_due(settings, db, now=NOW)["sent"] == 0


def test_health_ok_then_partial_then_stale(tmp_path):
    settings, db = make_env(tmp_path)
    run(settings, db, [Page(1, items=[item()])], batch="b1")
    with db.read() as conn:
        assert compute_health(conn, "dp1", NOW)["health"] == "ok"
    run(settings, db, [Page(1, error=BLOCKED)], batch="b2")
    with db.read() as conn:
        health = compute_health(conn, "dp1", NOW)
        assert health["health"] == "failed"
        assert health["lastSuccessAt"]  # 仍是上一整批成功时间
    # 第二天到点后没有新批次 → stale
    next_day = NOW + timedelta(days=1)
    with db.read() as conn:
        assert compute_health(conn, "dp1", next_day)["health"] == "stale"


def test_run_scheduled_respects_run_time_and_runs_once(tmp_path):
    settings, db = make_env(tmp_path)
    early = datetime(2026, 12, 25, 23, 0, tzinfo=timezone.utc)  # 本地 07:00
    out = worker.run_scheduled(settings, db, now=early,
                               adapters={"ccgp": lambda: FakeAdapter([Page(1, items=[item()])])},
                               deliver=False)
    assert out["ran"] == [] and out["skipped"][0]["why"] == "before_run_time"
    due = datetime(2026, 12, 26, 0, 30, tzinfo=timezone.utc)  # 本地 08:30
    out = worker.run_scheduled(settings, db, now=due,
                               adapters={"ccgp": lambda: FakeAdapter([Page(1, items=[item()])])},
                               deliver=False)
    assert len(out["ran"]) == 1
    again = worker.run_scheduled(settings, db, now=due + timedelta(minutes=5),
                                 adapters={"ccgp": lambda: FakeAdapter([Page(1, items=[item()])])},
                                 deliver=False)
    assert again["ran"] == [] and again["skipped"][0]["why"] == "already_ran"


def test_pending_consumes_retry_rows(tmp_path):
    settings, db = make_env(tmp_path)
    with db.write() as conn:
        conn.execute("INSERT INTO source_run(id,dept_id,batch,source,status,started_at)"
                     " VALUES ('sr-q','dp1','retry-x','ccgp','queued',?)", (core.utc(NOW),))
    out = worker.run_pending(settings, db, now=NOW,
                             adapters={"ccgp": lambda: FakeAdapter([Page(1, items=[item()])])})
    assert out[0]["status"] == "ok"
    with db.read() as conn:
        assert conn.execute("SELECT status FROM source_run WHERE id='sr-q'").fetchone()["status"] == "ok"


# ---------------- 复核补的案例 ----------------


def test_unbound_correction_goes_to_intel_not_pool(tmp_path):
    settings, db = make_env(tmp_path)
    corr = item(title="某单位信息化项目更正公告", notice_type=NOTICE_CORRECTION,
                url="http://x/c1.htm", external_id="c1", buyer="某单位", project_code="X-1",
                body="更正公告正文，无对应原公告。")
    run(settings, db, [Page(1, items=[corr])])
    with db.read() as conn:
        row = conn.execute("SELECT * FROM project").fetchone()
        assert row["kind"] == "intel" and row["state"] == "open" and row["owner_id"] is None


def test_terminate_binding_cancels_unowned_tender(tmp_path):
    settings, db = make_env(tmp_path)
    run(settings, db, [Page(1, items=[item()])], batch="b1")
    stop = item(title="某某学院智慧校园平台建设项目终止公告", notice_type="terminate",
                url="http://x/stop1.htm", external_id="stop1",
                body="因采购需求调整，本项目终止。")
    out = run(settings, db, [Page(1, items=[stop])], batch="b2")
    assert out["runs"][0]["changed"] == 1
    with db.read() as conn:
        row = conn.execute("SELECT * FROM project WHERE kind='tender'").fetchone()
        assert row["state"] == "cancelled" and row["verification"] == "withdrawn"


def test_money_with_thousands_separator():
    from r1 import rules

    money = rules.parse_money("预算金额：6,250,000.00元")
    assert money["budgetFen"] == 625000000


def test_listing_code_does_not_swallow_chinese():
    from r1.collect.sources.ccgp import parse_listing

    html = ('<ul class="vT-srch-result-list-bid"><li>'
            '<a href="http://www.ccgp.gov.cn/x/t20261225_1.htm">某信息化项目招标公告</a>'
            '<p>采购项目编号：NX2026GZ04采购项目名称：某项目</p>'
            '<span>2026.12.25 09:00:00 | 采购人：某单位 | 某代理<br/><strong>招标公告</strong> | 云南 |</span>'
            '</li></ul>')
    items, ok = parse_listing(html)
    assert ok and items[0].project_code == "NX2026GZ04"


def test_amount_raw_and_document_range_deduped(tmp_path):
    settings, db = make_env(tmp_path)
    body = ("采购项目预算金额：1,805,000元。获取招标文件时间：2026年12月25日至2027年1月4日。"
            "递交投标文件截止时间：2027年1月15日09:00。预算金额：1805000元。")
    run(settings, db, [Page(1, items=[item(title="文山学院智慧实训平台采购项目招标公告", summary="", body=body)])])
    with db.read() as conn:
        pj = conn.execute("SELECT * FROM project").fetchone()
        assert pj["amount_raw"] == "1,805,000元"  # 同一金额的两种写法只留一份
        rows = conn.execute("SELECT kind,raw_phrase FROM milestone ORDER BY kind").fetchall()
        docs = [r for r in rows if r["kind"] == "document"]
        assert len(docs) == 1 and "2027年1月4日" in docs[0]["raw_phrase"]
        subs = [r for r in rows if r["kind"] == "submit"]
        assert len(subs) == 1
