from datetime import datetime

from yundian.models import DailyReport, TenderItem
from yundian.pipeline.report import ReportBuilder


def _report() -> DailyReport:
    a = TenderItem(
        title="云南省某县水利工程招标公告",
        source="ccgp",
        url="https://x/1",
        publish_date=datetime(2026, 8, 3),
    )
    b = TenderItem(
        title="昆明某道路工程招标公告",
        source="cebpub",
        url="https://x/2",
        publish_date=datetime(2026, 8, 2),
    )
    return DailyReport(date="2026-08-04", keywords=["云南", "水利"], items=[a, b])


def test_build_text_contains_core_fields():
    text = ReportBuilder().build_text(_report())
    assert "2026-08-04" in text
    assert "云南、水利" in text
    assert "2 条" in text
    assert "云南省某县水利工程招标公告" in text
    assert "https://x/1" in text


def test_build_text_empty_report():
    text = ReportBuilder().build_text(DailyReport(date="2026-08-04", keywords=["云南"]))
    assert "0 条" in text
