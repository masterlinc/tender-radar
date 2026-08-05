from datetime import datetime

from yundian.models import DailyReport, TenderItem
from yundian.scheduler import run_daily


def test_run_daily_full_flow(monkeypatch, tmp_path):
    # 用假采集器 / 假通知器串起整条主流程，验证最终报告发送
    sent = []

    class FakeCrawler:
        source_name = "fake"

        def fetch(self):
            return [
                TenderItem(title="云南某县水利工程招标公告", source="fake", url="https://x/1"),
                TenderItem(title="北京某道路工程招标公告", source="fake", url="https://x/2"),  # 关键词过滤掉
            ]

    class FakeNotifier:
        def send_text(self, text: str):
            sent.append(text)

        def send_markdown(self, md: str):
            sent.append(md)

    import yundian.scheduler as sched_mod

    # scheduler 内部用 from-import 直接绑定，需 patch scheduler 模块属性而非源模块
    monkeypatch.setattr(sched_mod, "build_crawlers", lambda config: [FakeCrawler()])
    monkeypatch.setattr(sched_mod, "build_notifier", lambda config: FakeNotifier())

    config = {
        "keywords": ["云南"],
        "keyword_mode": "any",
        "crawlers": {"fake": {"enabled": True}},
        "delivery": {"type": "console"},
        "schedule": {"time": "08:30"},
        "db_path": str(tmp_path / "seen.db"),
    }

    report = run_daily(config)
    assert report.total == 1  # 北京那条被过滤
    assert len(sent) == 1
    assert "云南某县水利工程招标公告" in sent[0]


def test_run_daily_second_run_dedupes(monkeypatch, tmp_path):
    sent_texts = []

    class FakeCrawler:
        source_name = "fake"

        def fetch(self):
            return [TenderItem(title="云南某县水利工程招标公告", source="fake", url="https://x/1")]

    class FakeNotifier:
        def send_text(self, text: str):
            sent_texts.append(text)

        def send_markdown(self, md: str):
            pass

    import yundian.scheduler as sched_mod

    monkeypatch.setattr(sched_mod, "build_crawlers", lambda config: [FakeCrawler()])
    monkeypatch.setattr(sched_mod, "build_notifier", lambda config: FakeNotifier())
    config = {
        "keywords": ["云南"],
        "keyword_mode": "any",
        "crawlers": {"fake": {"enabled": True}},
        "delivery": {"type": "console"},
        "schedule": {"time": "08:30"},
        "db_path": str(tmp_path / "seen.db"),
    }
    run_daily(config)
    run_daily(config)
    # 每天照常发送日报（含"今日 0 条"），但第二次已去重、无重复条目
    assert len(sent_texts) == 2
    assert "0 条" in sent_texts[1]


def test_run_daily_writes_obsidian_when_enabled(monkeypatch, tmp_path):
    from pathlib import Path

    from yundian.models import DailyReport, TenderItem
    from yundian.scheduler import run_daily

    vault = tmp_path / "vault"

    class FakeCrawler:
        source_name = "fake"

        def fetch(self):
            return [TenderItem(title="目标地区税务局培训项目", source="fake", url="https://x/1")]

    class FakeNotifier:
        def send_text(self, text: str):
            pass

        def send_markdown(self, md: str):
            pass

    import yundian.scheduler as sched_mod

    monkeypatch.setattr(sched_mod, "build_crawlers", lambda config: [FakeCrawler()])
    monkeypatch.setattr(sched_mod, "build_notifier", lambda config: FakeNotifier())
    config = {
        "keywords": ["税务局"],
        "keyword_mode": "any",
        "crawlers": {"fake": {"enabled": True}},
        "delivery": {"type": "console"},
        "schedule": {"time": "08:30"},
        "db_path": str(tmp_path / "seen.db"),
        "obsidian": {"vault_path": str(vault), "section": "03-业务与项目/运营管理专区", "auto_write": True},
    }
    run_daily(config)

    section = vault / "03-业务与项目/运营管理专区"
    cards = list(section.glob("*.md"))
    names = [p.name for p in cards]
    assert any("目标地区税务局培训项目" in n for n in names)  # 明细卡
    assert any("TenderRadar 业务机会日报" in n for n in names)                    # 汇总日报卡
    assert "目标地区税务局培训项目" in (section / [n for n in names if "TenderRadar 业务机会日报" in n][0]).read_text(encoding="utf-8")