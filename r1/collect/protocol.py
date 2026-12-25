"""适配器与 worker 之间唯一的数据契约。

`TenderItem` 在 R1 契约里由采集器填充：公告稳定 ID、项目编号、标包、公告类型、
更正引用、正文证据与候选节点。候选节点统一走 `rules.extract`，适配器只负责取原文。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

# 公告类型（内部枚举，前端一律用中文语义）
NOTICE_TENDER = "tender"        # 招标/采购公告
NOTICE_RESULT = "result"        # 中标/成交结果
NOTICE_CORRECTION = "correction"  # 更正/变更/澄清
NOTICE_TERMINATE = "terminate"  # 终止/废标/流标
NOTICE_OTHER = "other"

# 统一错误码（写进 source_run.err_code，前端只做中文映射）
BLOCKED = "BLOCKED"
TIMEOUT = "TIMEOUT"
PARSE_CHANGED = "PARSE_CHANGED"
HTTP_ERROR = "HTTP_ERROR"
NETWORK = "NETWORK"
LEASE_BUSY = "LEASE_BUSY"


_TRACKING = re.compile(r"^(utm_|spm|from|source|share|timestamp|_t|t)$", re.I)
_NOISE = re.compile(r"(发布时间[:：]?\s*\d{4}[-./年]\d{1,2}[-./月]\d{1,2}[^|\n]{0,12})|"
                    r"(访问量[:：]?\s*\d+)|(打印本页)|(关闭窗口)")


def canonical_url(url: str) -> str:
    """规范 URL：去 fragment、去跟踪参数、参数排序；用作稳定的回退键。"""
    if not url:
        return ""
    parts = urlsplit(url.strip())
    host = (parts.hostname or "").lower()
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=False)
             if not _TRACKING.match(k)]
    query.sort()
    path = re.sub(r"/{2,}", "/", parts.path or "/")
    return urlunsplit((parts.scheme or "http", host, path, urlencode(query), ""))


def strip_noise(text: str) -> str:
    """正文去噪：抓取时间、访问量、打印提示不参与内容摘要，避免每次抓取都判为变化。"""
    if not text:
        return ""
    text = _NOISE.sub(" ", text)
    text = re.sub(r"\s+", " ", text)
    return text.strip()


@dataclass(slots=True)
class TenderItem:
    source: str
    title: str
    url: str
    external_id: str = ""
    project_code: str = ""
    lot: str = ""
    notice_type: str = NOTICE_TENDER
    buyer: str = ""
    region: str = ""
    amount_raw: str = ""
    summary: str = ""
    published_at: datetime | None = None
    body: str = ""
    revision_of: str = ""
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def external_key(self) -> str:
        """同部门同来源优先用公告稳定 ID，否则用规范 URL 加包号。"""
        if self.external_id:
            return self.external_id
        base = canonical_url(self.url)
        return f"{base}|{self.lot}" if self.lot else base

    @property
    def text(self) -> str:
        return " ".join(x for x in (self.title, self.summary, self.body) if x)


@dataclass(slots=True)
class Page:
    """一页结果。`template_ok` 为假说明页面结构不认识，按 PARSE_CHANGED 处理。"""
    page_no: int
    items: list[TenderItem] = field(default_factory=list)
    template_ok: bool = True
    total_pages: int | None = None
    error: str = ""
    error_detail: str = ""


@dataclass(slots=True)
class FetchResult:
    source: str
    parser_version: str
    pages: list[Page] = field(default_factory=list)
    error: str = ""
    truncated: bool = False
    note: str = ""

    @property
    def items(self) -> list[TenderItem]:
        return [i for p in self.pages for i in p.items]

    @property
    def failed_pages(self) -> list[Page]:
        return [p for p in self.pages if p.error]

    @property
    def status(self) -> str:
        """ok / partial / failed 由这里统一判定：全无有效页才 failed。"""
        if self.error and not self.pages:
            return "failed"
        good = [p for p in self.pages if not p.error]
        bad = self.failed_pages
        if not good:
            return "failed"
        if bad or self.truncated:
            return "partial"
        return "ok"

    @property
    def error_code(self) -> str:
        if self.error:
            return self.error
        bad = self.failed_pages
        if bad:
            return bad[0].error or HTTP_ERROR
        return ""

    def first_page_marker(self) -> bool:
        return bool(self.pages and self.pages[0].template_ok)


Sink = Callable[[Page], dict]
