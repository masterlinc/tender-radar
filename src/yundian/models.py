from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import datetime


@dataclass
class TenderItem:
    """一条招标公告。"""
    title: str
    source: str          # ccgp / cebpub / yngp ...
    url: str
    publish_date: datetime | None = None
    deadline: datetime | None = None
    region: str = ""
    buyer: str = ""
    budget: str = ""
    summary: str = ""
    fetched_at: datetime = field(default_factory=datetime.now)

    @property
    def fingerprint(self) -> str:
        pd = self.publish_date.strftime("%Y-%m-%d") if self.publish_date else ""
        return make_fingerprint(self.title, self.url, pd)


def make_fingerprint(title: str, url: str, publish_date: str) -> str:
    raw = f"{title.strip()}||{url.strip()}||{publish_date.strip()}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()


@dataclass
class DailyReport:
    """一天的日报。"""
    date: str                    # YYYY-MM-DD
    keywords: list[str]
    items: list[TenderItem] = field(default_factory=list)
    generated_at: datetime = field(default_factory=datetime.now)

    @property
    def total(self) -> int:
        return len(self.items)


@dataclass
class FeedbackMessage:
    sender: str
    text: str
    ts: datetime = field(default_factory=datetime.now)
    group: str = ""


@dataclass
class FollowUp:
    """一条值得跟进的业务机会（最终写入 Obsidian）。"""
    project_title: str
    source: str
    url: str
    report_date: str = ""
    reason: str = ""
    messages: list[FeedbackMessage] = field(default_factory=list)
    created_at: datetime = field(default_factory=datetime.now)
