from __future__ import annotations

from datetime import datetime
from urllib.parse import urlencode

from bs4 import BeautifulSoup

from yundian.crawlers.base import BaseCrawler
from yundian.crawlers.ccgp import _parse_date
from yundian.models import TenderItem

SEARCH_URL = "http://www.cebpubservice.com/ctpsp_iiss/searchbusinesstypebeforedooraction/getSearchResult.do"
LIST_SELECTOR = ".vT-srch-result-list-bid .el-result"


def parse_cebpub_listing(html: str, source: str = "cebpub") -> list[TenderItem]:
    soup = BeautifulSoup(html, "html.parser")
    items: list[TenderItem] = []
    for el in soup.select(LIST_SELECTOR):
        a = el.find("a", href=True)
        if not a or not a.get_text(strip=True):
            continue
        title = a.get_text(strip=True)
        url = a["href"].strip()
        date_el = el.select_one(".el-result-date")
        publish_date = _parse_date(date_el.get_text(strip=True)) if date_el else None
        items.append(TenderItem(title=title, source=source, url=url, publish_date=publish_date))
    return items


class CebpubCrawler(BaseCrawler):
    source_name = "cebpub"

    def fetch(self) -> list[TenderItem]:
        cfg = self.config["crawlers"].get("cebpub", {})
        pages = int(cfg.get("pages", 2))
        mode = self.config.get("keyword_mode", "any")
        queries = [" ".join(self.config["keywords"])] if mode == "all" else self.config["keywords"]
        seen: set[str] = set()
        out: list[TenderItem] = []
        for query in queries:
            for page in range(1, pages + 1):
                params = {"keyword": query, "currentPage": page, "pageSize": 20}
                resp = self.session.get(SEARCH_URL, params=params, timeout=20)
                resp.raise_for_status()
                resp.encoding = "utf-8"
                for item in parse_cebpub_listing(resp.text):
                    if item.fingerprint not in seen:
                        seen.add(item.fingerprint)
                        out.append(item)
                self._sleep()
        return out
