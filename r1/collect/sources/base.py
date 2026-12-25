"""适配器公共件：列表页解析、正文归一、详情抓取与页级回传。"""
from __future__ import annotations

import re
from typing import Iterable

from ..http import Fetcher
from ..protocol import (NOTICE_CORRECTION, NOTICE_OTHER, NOTICE_RESULT, NOTICE_TERMINATE,
                        NOTICE_TENDER, Page, TenderItem)
from ..protocol import PARSE_CHANGED

_TITLE_TYPE = (
    (NOTICE_RESULT, ("中标", "成交", "结果公告", "中标结果")),
    (NOTICE_CORRECTION, ("更正", "变更", "澄清", "补充公告", "修改通知")),
    (NOTICE_TERMINATE, ("终止", "废标", "流标", "异常公告")),
)

# 详情页常见的时间写法：09点00分 / 9时30分 / 09：00
_TIME_CN = re.compile(r"(\d{1,2})\s*[点时]\s*(\d{1,2})?\s*分?")
# 预算金额：6250000（无单位）→ 补“元”，否则金额解析会漏
_MONEY_BARE = re.compile(
    r"(预算金额|采购预算|最高限价|预算价|控制价)\s*(?:（元）|\(元\))?\s*[:：]\s*([0-9][0-9,，\.]*)\s*(?!万?元)")
# 2026-12-31 10:30(:00) → 2026年12月31日 10:30，规则层只读中文日期
_DATE_ISO = re.compile(r"(\d{4})-(\d{1,2})-(\d{1,2})(?:\s+(\d{1,2}):(\d{2}))?")


def notice_type_of(title: str, label: str = "") -> str:
    text = f"{title} {label}"
    for kind, words in _TITLE_TYPE:
        if any(w in text for w in words):
            return kind
    if any(w in text for w in ("招标", "采购公告", "磋商", "谈判", "询价", "单一来源", "资格预审")):
        return NOTICE_TENDER
    return NOTICE_OTHER


def normalize_detail_text(text: str) -> str:
    """把公告正文里机器不好读的写法转成规则层能读的写法，不改动语义。"""
    if not text:
        return ""
    text = _TIME_CN.sub(lambda m: f"{int(m.group(1)):02d}:{int(m.group(2) or 0):02d}", text)
    text = _DATE_ISO.sub(
        lambda m: f"{int(m.group(1))}年{int(m.group(2)):02d}月{int(m.group(3)):02d}日"
                  + (f" {int(m.group(4)):02d}:{m.group(5)}" if m.group(4) else ""), text)
    text = _MONEY_BARE.sub(lambda m: f"{m.group(1)}：{m.group(2).replace(',', '').replace('，', '')}元", text)
    text = re.sub(r"[ \t\u3000]+", " ", text)
    return text.strip()


def clean_text(html: str) -> str:
    """取可见正文：去脚本样式，保留换行，便于按句切分节点。"""
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html or "", "html.parser")
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()
    text = soup.get_text("\n", strip=True)
    text = re.sub(r"\n{2,}", "\n", text)
    return normalize_detail_text(text)


def absolute(url: str, base: str) -> str:
    from urllib.parse import urljoin

    return urljoin(base, (url or "").strip())


def total_pages_from_pager(html: str) -> int | None:
    """ccgp 列表页用 Pager({size:104,current:0}) 暴露总数，20 条一页。"""
    m = re.search(r"Pager\(\{[\s\S]{0,300}?size:\s*(\d+)", html or "")
    if not m:
        return None
    try:
        size = int(m.group(1))
    except ValueError:
        return None
    return max(1, (size + 19) // 20)


class Adapter:
    source = ""
    parser_version = ""
    home = ""
    min_interval = 2.5

    def __init__(self, fetcher: Fetcher | None = None) -> None:
        self.fetcher = fetcher or Fetcher(min_interval=self.min_interval, referer=self.home)

    # 子类实现：解析一页，返回 Page（模板不认识时 page.template_ok=False）
    def parse_page(self, html: str, page_no: int) -> Page:  # pragma: no cover - 抽象
        raise NotImplementedError

    def queries(self, keywords: list[str], mode: str) -> list[str]:
        words = [k.strip() for k in keywords if k and k.strip()]
        if not words:
            return []
        if mode == "all":
            return [" ".join(words)]
        return words[:4]

    def fetch_page(self, query: str, page_no: int, window: tuple[str, str] | None) -> Page:
        raise NotImplementedError  # pragma: no cover

    def fetch_detail(self, item: TenderItem) -> TenderItem:
        resp = self.fetcher.get(item.url)
        if resp.ok and resp.text:
            from bs4 import BeautifulSoup

            soup = BeautifulSoup(resp.text, "html.parser")
            body = soup.select_one("div.vF_detail_content") or soup.select_one("div.vF_detail")
            text = clean_text(str(body)) if body else clean_text(resp.text)
            if text:
                item.body = text[:20000]
                if body:
                    h = soup.select_one("h2") or soup.select_one("title")
                    if h:
                        head = h.get_text(" ", strip=True)
                        if 4 <= len(head) <= 200 and ("公告" in head or "公示" in head):
                            item.title = head
        return item

    def run(self, *, keywords: list[str], mode: str = "any", window_start=None, window_end=None,
            pages: int = 2, sink=None, max_details: int = 0) -> "object":
        """逐页抓取并回传。任何一页失败都记录在 pages 里，不吞错。"""
        from ..protocol import FetchResult

        result = FetchResult(source=self.source, parser_version=self.parser_version)
        queries = self.queries(keywords, mode)
        if not queries:
            result.error = "NO_KEYWORDS"
            result.note = "无关键词不采集"
            return result
        window = (_fmt_day(window_start), _fmt_day(window_end)) if window_start and window_end else None
        seen: set[str] = set()
        details = 0
        first = result.pages
        for query in queries:
            hard_pages = max(1, int(pages))
            page_no = 1
            while page_no <= hard_pages:
                page = self.fetch_page(query, page_no, window)
                page.items = [i for i in page.items if i.title]
                uniq: list[TenderItem] = []
                for item in page.items:
                    key = item.external_key
                    if key in seen:
                        continue
                    seen.add(key)
                    uniq.append(item)
                page.items = uniq
                if max_details and details < max_details:
                    for item in page.items:
                        if item.notice_type in (NOTICE_TENDER, NOTICE_CORRECTION, NOTICE_TERMINATE) and not item.body:
                            self.fetch_detail(item)
                            details += 1
                            if details >= max_details:
                                break
                result.pages.append(page)
                if sink is not None and not page.error:
                    sink(page)
                if page.error or not page.total_pages:
                    break
                hard_pages = min(hard_pages, page.total_pages)
                if page_no >= page.total_pages:
                    break
                page_no += 1
        if not result.pages:
            result.error = PARSE_CHANGED
            result.note = "没有取到任何页面"
        return result


def _fmt_day(value) -> str:
    if hasattr(value, "strftime"):
        return value.strftime("%Y:%m:%d")
    return str(value)


def dedupe_by_key(items: Iterable[TenderItem]) -> list[TenderItem]:
    seen: set[str] = set()
    out: list[TenderItem] = []
    for item in items:
        key = item.external_key
        if key in seen:
            continue
        seen.add(key)
        out.append(item)
    return out
