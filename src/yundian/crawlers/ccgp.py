from __future__ import annotations

import re
from datetime import datetime
from typing import Any
from urllib.parse import urlencode

from bs4 import BeautifulSoup

from yundian.crawlers.base import BaseCrawler
from yundian.models import TenderItem

SEARCH_URL = "http://search.ccgp.gov.cn/bxsearch"
LIST_SELECTOR = "ul.vT-srch-result-list-bid li"

_DATE_RE = re.compile(
    r"(\d{4})[.\-年/](\d{1,2})[.\-月/](\d{1,2})日?(?:\s+(\d{1,2}):(\d{1,2})(?::(\d{1,2}))?)?"
)
_BUYER_RE = re.compile(r"采购人[:：]\s*([^|]+?)\s*(?:\||$)")


def _parse_date(text: str) -> datetime | None:
    """兼容 2026-08-04、2026.08.04 20:33:10、2026年08月04日 等格式。"""
    m = _DATE_RE.search(text or "")
    if not m:
        return None
    y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
    hh = int(m.group(4) or 0)
    mm = int(m.group(5) or 0)
    ss = int(m.group(6) or 0)
    try:
        return datetime(y, mo, d, hh, mm, ss)
    except ValueError:
        return None


def _extract_buyer(span_text: str) -> str:
    m = _BUYER_RE.search(span_text or "")
    return m.group(1).strip() if m else ""


def parse_ccgp_listing(html: str, source: str = "ccgp") -> list[TenderItem]:
    """解析中国政府采购网搜索结果页 HTML。纯函数，便于离线测试。"""
    soup = BeautifulSoup(html, "html.parser")
    items: list[TenderItem] = []
    for li in soup.select(LIST_SELECTOR):
        a = li.find("a", href=True)
        if not a or not a.get_text(strip=True):
            continue
        title = a.get_text("", strip=True)
        url = a["href"].strip()
        # 日期：真实页面在 <span> 中（2026.08.04 20:33:10）；fixture 用 .col-srch-item-time
        date_el = li.select_one(".col-srch-item-time") or li.find("span")
        span_text = date_el.get_text(" ", strip=True) if date_el else ""
        publish_date = _parse_date(span_text)
        buyer = _extract_buyer(span_text)
        items.append(
            TenderItem(
                title=title,
                source=source,
                url=url,
                publish_date=publish_date,
                buyer=buyer,
            )
        )
    return items


class CcgpCrawler(BaseCrawler):
    source_name = "ccgp"

    def build_search_url(self, keyword: str, page: int) -> str:
        params = {
            "searchtype": "1",
            "page_index": str(page),
            "bidSort": "0",
            "pinMu": "0",
            "kw": keyword,
        }
        return f"{SEARCH_URL}?{urlencode(params)}"

    def fetch(self) -> list[TenderItem]:
        cfg = self.config["crawlers"].get("ccgp", {})
        pages = int(cfg.get("pages", 2))
        mode = self.config.get("keyword_mode", "any")
        queries = [" ".join(self.config["keywords"])] if mode == "all" else self.config["keywords"]
        seen: set[str] = set()
        out: list[TenderItem] = []
        for query in queries:
            for page in range(1, pages + 1):
                resp = self.session.get(self.build_search_url(query, page), timeout=20)
                resp.raise_for_status()
                resp.encoding = "utf-8"
                for item in parse_ccgp_listing(resp.text):
                    if item.fingerprint not in seen:
                        seen.add(item.fingerprint)
                        out.append(item)
                self._sleep()
        return out
