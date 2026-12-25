"""中国招标投标公共服务平台（cebpub）。

实测（2026-12）：站内检索入口 `getSearch.do` 由 vaptcha 验证码与 IP 判定把关，
`NewIndex/disclosure/json/` 直连返回 403；因此默认停用，适配器如实返回 BLOCKED。

只要能拿到结果页（授权或站点放开），下面的解析即可用：
`div.searchlist table tbody tr`：标题链接、标段、发布时间。
"""
from __future__ import annotations

from datetime import datetime

from bs4 import BeautifulSoup

from ..protocol import BLOCKED, HTTP_ERROR, Page, PARSE_CHANGED, TenderItem
from .base import Adapter, absolute, notice_type_of

HOME = "http://www.cebpubservice.com/"
SEARCH = "http://www.cebpubservice.com/ctpsp_iiss/searchbusinesstypebeforedooraction/getSearch.do"


def parse_time(text: str) -> datetime | None:
    import re

    m = re.search(r"(\d{4})[-./年](\d{1,2})[-./月](\d{1,2})", text or "")
    if not m:
        return None
    try:
        return datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None


def parse_listing(html: str) -> tuple[list[TenderItem], bool]:
    soup = BeautifulSoup(html or "", "html.parser")
    rows = soup.select("div.searchlist table tbody tr") or soup.select("div.searchlist table tr")
    if not soup.select_one("div.searchlist"):
        return [], False
    items: list[TenderItem] = []
    for tr in rows:
        a = tr.find("a", href=True)
        if a is None:
            continue
        title = a.get_text(" ", strip=True)
        if len(title) < 4:
            continue
        cells = [td.get_text(" ", strip=True) for td in tr.find_all("td")]
        url = absolute(a["href"], HOME)
        items.append(TenderItem(
            source="cebpub", title=title[:200], url=url,
            notice_type=notice_type_of(title),
            lot=(cells[1][:64] if len(cells) > 1 else ""),
            summary=" ".join(cells)[:1000],
            published_at=parse_time(" ".join(cells)),
        ))
    return items, True


class CebpubAdapter(Adapter):
    source = "cebpub"
    parser_version = "cebpub-html-1"
    home = HOME
    min_interval = 3.0

    def fetch_page(self, query: str, page_no: int, window) -> Page:
        params = {"keyword": query, "currentPage": str(page_no), "pageSize": "20"}
        resp = self.fetcher.get(SEARCH, params=params)
        if not resp.ok:
            return Page(page_no, error=resp.code or BLOCKED, error_detail=resp.detail, template_ok=False)
        items, template_ok = parse_listing(resp.text)
        if not template_ok:
            # 有结果容器但零行是真空；没有容器说明拿到的是壳页/防护页
            return Page(page_no, error=PARSE_CHANGED, error_detail="未识别到结果列表", template_ok=False)
        return Page(page_no, items=items, template_ok=True, total_pages=None)
