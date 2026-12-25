"""中国政府采购网（ccgp）：搜索列表 + 公告详情。

真实页面结构（2026-12 实测）：
- 列表：`ul.vT-srch-result-list-bid li`，`li>a[href]` 标题、`li>p` 摘要、`li>span` = 时间 | 采购人 | 代理机构 | 公告类型 | 地区
- 总数：`Pager({size:104,current:0})`，每页 20 条
- 详情：`div.vF_detail_content`
- 站点对无 cookie 的直连返回“频繁访问”防护页 → 必须先访问首页预热，再按 ≥2.5s 间隔逐页抓；
  防护页记 BLOCKED，不能当空结果。
"""
from __future__ import annotations

import re
from datetime import datetime

from bs4 import BeautifulSoup

from ..protocol import (NOTICE_CORRECTION, NOTICE_OTHER, NOTICE_RESULT, NOTICE_TERMINATE,
                        NOTICE_TENDER, Page, PARSE_CHANGED, TenderItem, BLOCKED)
from .base import Adapter, absolute, notice_type_of, total_pages_from_pager

HOME = "http://www.ccgp.gov.cn/"
SEARCH = "http://search.ccgp.gov.cn/bxsearch"
LIST_SELECTOR = "ul.vT-srch-result-list-bid li"
ID_RE = re.compile(r"/(t\d{8}_\d+)\.htm")
TIME_RE = re.compile(r"(\d{4})[.\-/](\d{1,2})[.\-/](\d{1,2})(?:\s+(\d{1,2}):(\d{1,2})(?::(\d{1,2}))?)?")
BUYER_RE = re.compile(r"采购人\s*[:：]\s*([^|]+?)\s*(?:\||$)")
CODE_RE = re.compile(r"(?:采购项目编号|项目编号|采购编号|招标编号)\s*[:：]\s*([A-Za-z0-9\-_()（）]{3,64})")
LOT_RE = re.compile(r"(第?[0-9一二三四五六七八九十]{1,3}\s*(?:标段|包))|((?:采购包|标包|标段)\s*[0-9一二三四五六七八九十]{1,3})")


def parse_time(text: str) -> datetime | None:
    m = TIME_RE.search(text or "")
    if not m:
        return None
    try:
        return datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)),
                        int(m.group(4) or 0), int(m.group(5) or 0), int(m.group(6) or 0))
    except ValueError:
        return None


def parse_listing(html: str) -> tuple[list[TenderItem], bool]:
    """返回 (items, template_ok)。template_ok=False 说明列表模板不存在，按 PARSE_CHANGED。"""
    soup = BeautifulSoup(html or "", "html.parser")
    container = soup.select_one("ul.vT-srch-result-list-bid") or soup.select_one("div.vT-srch-result")
    if container is None:
        return [], False
    items: list[TenderItem] = []
    for li in soup.select(LIST_SELECTOR):
        a = li.find("a", href=True)
        if a is None:
            continue
        title = a.get_text("", strip=True)
        if not title:
            continue
        href = absolute(a["href"], SEARCH)
        span = li.find("span")
        span_text = span.get_text(" ", strip=True) if span else ""
        summary_el = li.find("p")
        summary = summary_el.get_text(" ", strip=True) if summary_el else ""
        buyer_m = BUYER_RE.search(span_text)
        buyer = buyer_m.group(1).strip() if buyer_m else ""
        label = ""
        strong = span.find("strong") if span else None
        if strong:
            label = strong.get_text(" ", strip=True)
        region = ""
        parts = [p.strip() for p in span_text.split("|") if p.strip()]
        for part in parts:
            if part in ("北京", "天津", "河北", "山西", "内蒙古", "辽宁", "吉林", "黑龙江", "上海", "江苏",
                        "浙江", "安徽", "福建", "江西", "山东", "河南", "湖北", "湖南", "广东", "广西",
                        "海南", "重庆", "四川", "贵州", "云南", "西藏", "陕西", "甘肃", "青海", "宁夏",
                        "新疆", "香港", "澳门", "台湾", "中央"):
                region = part
                break
        code_m = CODE_RE.search(summary)
        lot_m = LOT_RE.search(title) or LOT_RE.search(summary)
        id_m = ID_RE.search(href)
        items.append(TenderItem(
            source="ccgp",
            title=title[:200],
            url=href,
            external_id=id_m.group(1) if id_m else "",
            project_code=code_m.group(1) if code_m else "",
            lot=lot_m.group(0).replace(" ", "") if lot_m else "",
            notice_type=notice_type_of(title, label),
            buyer=buyer[:120],
            region=region,
            summary=summary[:2000],
            published_at=parse_time(span_text),
            body="",
        ))
    return items, True


class CcgpAdapter(Adapter):
    source = "ccgp"
    parser_version = "ccgp-html-1"
    home = HOME
    min_interval = 2.5

    def __init__(self, fetcher=None) -> None:
        super().__init__(fetcher)
        self._warm = False

    def _warmup(self) -> None:
        if self._warm:
            return
        # 预热只为拿站点 cookie；失败不影响后续按真实错误码记录
        self.fetcher.get(HOME)
        self._warm = True

    def fetch_page(self, query: str, page_no: int, window) -> Page:
        self._warmup()
        params = {"searchtype": "1", "page_index": str(page_no), "bidSort": "0", "pinMu": "0",
                  "kw": query, "dbselect": "bidx", "timeType": "6"}
        if window:
            params["start_time"], params["end_time"] = window
        resp = self.fetcher.get(SEARCH, params=params)
        if not resp.ok:
            code = resp.code or BLOCKED
            return Page(page_no, error=code, error_detail=resp.detail, template_ok=False)
        items, template_ok = parse_listing(resp.text)
        if not template_ok:
            return Page(page_no, error=PARSE_CHANGED, error_detail="列表模板不存在", template_ok=False)
        return Page(page_no, items=items, template_ok=True, total_pages=total_pages_from_pager(resp.text))
