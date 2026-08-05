from __future__ import annotations

from datetime import datetime

from yundian.feedback.intent import DEFAULT_PATTERNS, is_followup, match_item
from yundian.models import DailyReport, FeedbackMessage, FollowUp


class FeedbackCollector:
    """聚合群内反馈到 FollowUp 列表。"""

    def __init__(self, report: DailyReport, patterns: list[str] | None = None):
        self.report = report
        self.patterns = patterns if patterns is not None else DEFAULT_PATTERNS
        self._followups: dict[str, FollowUp] = {}
        self._last_item = None  # 最近匹配到的项目，用于群聊上下文归属

    def on_message(self, sender: str, text: str, ts: datetime) -> FollowUp | None:
        if not is_followup(text, self.patterns):
            return None
        item = match_item(text, self.report) or self._last_item
        if item is not None:
            self._last_item = item
            key = item.fingerprint
            title = item.title
            url = item.url
            source = item.source
        else:
            key = f"unmatched::{sender}::{ts.isoformat()}"
            title = f"（待确认）{text[:40]}"
            url = ""
            source = "feedback"
        fu = self._followups.setdefault(
            key,
            FollowUp(project_title=title, source=source, url=url, report_date=self.report.date),
        )
        fu.messages.append(FeedbackMessage(sender=sender, text=text, ts=ts, group=""))
        return fu

    def results(self) -> list[FollowUp]:
        return list(self._followups.values())
