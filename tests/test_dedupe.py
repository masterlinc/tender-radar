from datetime import datetime
from pathlib import Path

from yundian.models import TenderItem
from yundian.storage.db import Store


def _item(url: str) -> TenderItem:
    return TenderItem(title="云南某工程", source="ccgp", url=url, publish_date=datetime(2026, 8, 1))


def test_filter_new_then_mark_seen(tmp_path: Path):
    store = Store(tmp_path / "t.db")
    items = [_item("https://x/1"), _item("https://x/2")]
    fresh = store.filter_new(items)
    assert len(fresh) == 2
    store.mark_seen(fresh)
    # 再次过滤同一批，全部去重
    assert store.filter_new(items) == []


def test_duplicates_within_batch_removed(tmp_path: Path):
    store = Store(tmp_path / "t.db")
    dup = [_item("https://x/1"), _item("https://x/1")]
    assert len(store.filter_new(dup)) == 1
