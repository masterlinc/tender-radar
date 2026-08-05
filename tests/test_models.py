from datetime import datetime
from yundian.models import TenderItem, DailyReport, FollowUp, make_fingerprint


def test_tender_item_fingerprint_stable():
    a = TenderItem(title="云南水利工程招标", source="ccgp", url="https://x/1", publish_date=datetime(2026, 8, 1))
    b = TenderItem(title="云南水利工程招标", source="ccgp", url="https://x/1", publish_date=datetime(2026, 8, 1))
    assert a.fingerprint == b.fingerprint


def test_tender_item_different_url_different_fingerprint():
    a = TenderItem(title="云南水利工程招标", source="ccgp", url="https://x/1")
    b = TenderItem(title="云南水利工程招标", source="ccgp", url="https://x/2")
    assert a.fingerprint != b.fingerprint


def test_make_fingerprint():
    fp1 = make_fingerprint("云南水利", "https://x/1", "2026-08-01")
    fp2 = make_fingerprint("云南水利", "https://x/1", "2026-08-01")
    assert fp1 == fp2 and len(fp1) == 40  # sha1 hex


def test_followup_defaults():
    fu = FollowUp(project_title="云南水利工程", source="ccgp", url="https://x/1")
    assert fu.reason == ""
    assert fu.messages == []
