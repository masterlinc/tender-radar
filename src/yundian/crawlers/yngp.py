"""省级政府采购网采集器（yngp）。站点结构易变，默认 disabled；选择器上线时校准。"""
from __future__ import annotations

from bs4 import BeautifulSoup

from yundian.crawlers.base import BaseCrawler
from yundian.crawlers.ccgp import _parse_date
from yundian.models import TenderItem

LIST_SELECTOR = ".vT-srch-result-list-bid li"


def parse_yngp_listing(html: str, source: str = "yngp") -> list[TenderItem]:
    soup = BeautifulSoup(html, "html.parser")
    items: list[TenderItem] = []
    for li in soup.select(LIST_SELECTOR):
        a = li.find("a", href=True)
        if not a or not a.get_text(strip=True):
            continue
        date_el = li.select_one(".col-srch-item-time")
        publish_date = _parse_date(date_el.get_text(strip=True)) if date_el else None
        items.append(
            TenderItem(
                title=a.get_text(strip=True),
                source=source,
                url=a["href"].strip(),
                publish_date=publish_date,
            )
        )
    return items


class YngpCrawler(BaseCrawler):
    source_name = "yngp"

    def fetch(self) -> list[TenderItem]:
        # TODO(上线日): 校准省级政府采购网真实搜索接口后实现
        return []
