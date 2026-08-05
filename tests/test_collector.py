from datetime import datetime

from yundian.feedback.collector import FeedbackCollector
from yundian.models import DailyReport, TenderItem

ITEM = TenderItem(title="云南某县水利工程招标公告", source="ccgp", url="https://x/1", publish_date=datetime(2026, 8, 3))
REPORT = DailyReport(date="2026-08-04", keywords=["云南", "水利"], items=[ITEM])


def test_collector_groups_messages_by_project():
    c = FeedbackCollector(REPORT)
    c.on_message("张三", "这个值得跟进 https://x/1", datetime(2026, 8, 4, 9, 0))
    c.on_message("李四", "同意，重点关注", datetime(2026, 8, 4, 9, 5))
    results = c.results()
    assert len(results) == 1
    assert results[0].project_title == ITEM.title
    assert len(results[0].messages) == 2


def test_collector_ignores_irrelevant_messages():
    c = FeedbackCollector(REPORT)
    c.on_message("张三", "今天天气不错", datetime(2026, 8, 4, 9, 0))
    assert c.results() == []


def test_collector_unmatched_followup_kept():
    c = FeedbackCollector(REPORT)
    c.on_message("张三", "新来的项目建议跟进", datetime(2026, 8, 4, 9, 0))
    results = c.results()
    assert len(results) == 1
    assert results[0].url == ""  # 未匹配到日报项目
