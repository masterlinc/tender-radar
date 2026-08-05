from datetime import datetime

from yundian.feedback.intent import is_followup, match_item, DEFAULT_PATTERNS
from yundian.models import DailyReport, TenderItem


def test_is_followup_hits_default_patterns():
    assert is_followup("这个项目值得跟进", DEFAULT_PATTERNS)
    assert is_followup("第 2 条大家关注一下", DEFAULT_PATTERNS)
    assert is_followup("随便聊聊", DEFAULT_PATTERNS) is False


def test_match_item_by_url():
    item = TenderItem(title="云南水利工程", source="ccgp", url="https://x/1")
    report = DailyReport(date="2026-08-04", keywords=["云南"], items=[item])
    assert match_item("看看这个 https://x/1", report) is item
    assert match_item("看看这个 https://x/999", report) is None


def test_match_item_by_title_keyword():
    item = TenderItem(title="云南某县水利工程招标公告", source="ccgp", url="https://x/1")
    report = DailyReport(date="2026-08-04", keywords=["云南"], items=[item])
    assert match_item("水利工程这条不错", report) is item
