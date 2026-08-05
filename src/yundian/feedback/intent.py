from __future__ import annotations

from yundian.models import DailyReport, TenderItem

DEFAULT_PATTERNS = ["跟进", "关注", "值得", "联系", "报名", "去看看"]

TITLE_SUFFIXES = ["公开招标公告", "招标公告", "竞争性磋商公告", "询价公告", "采购公告", "招标项目公告", "公告"]


def _title_core(title: str) -> str:
    """去掉标题通用后缀，取项目核心名。"""
    for suffix in TITLE_SUFFIXES:
        if title.endswith(suffix):
            return title[: -len(suffix)]
    return title


def _title_hint_hit(message_text: str, title: str) -> bool:
    """消息是否提到该标题的核心片段（4-6 字连续片段即可命中）。"""
    core = _title_core(title)
    if core and core in message_text:
        return True
    if len(core) < 4:
        return False
    for n in (6, 5, 4):
        for i in range(0, len(core) - n + 1):
            if core[i : i + n] in message_text:
                return True
    return False


def is_followup(message_text: str, patterns: list[str] | None = None) -> bool:
    """消息是否表达「值得跟进」意图（关键词匹配，可后续扩展 LLM 语义判断）。"""
    patterns = patterns if patterns is not None else DEFAULT_PATTERNS
    return any(p in message_text for p in patterns)


def match_item(message_text: str, report: DailyReport) -> TenderItem | None:
    """把反馈消息关联到日报中的具体项目。优先级：URL > 标题关键词。"""
    # 1) URL 精确匹配
    for item in report.items:
        if item.url in message_text:
            return item
    # 2) 标题关键词匹配（去后缀核心名 + 4-6 字片段命中，取最长标题）
    best: TenderItem | None = None
    best_len = 0
    for item in report.items:
        title = item.title
        if _title_hint_hit(message_text, title) and len(title) > best_len:
            best = item
            best_len = len(title)
    return best
