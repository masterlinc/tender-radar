from __future__ import annotations

from typing import Any

from yundian.crawlers.base import BaseCrawler
from yundian.crawlers.ccgp import CcgpCrawler
from yundian.crawlers.cebpub import CebpubCrawler
from yundian.crawlers.yngp import YngpCrawler

BUILTIN: dict[str, type[BaseCrawler]] = {
    "ccgp": CcgpCrawler,
    "cebpub": CebpubCrawler,
    "yngp": YngpCrawler,
}


def build_crawlers(config: dict[str, Any]) -> list[BaseCrawler]:
    crawlers: list[BaseCrawler] = []
    for name, cls in BUILTIN.items():
        if config["crawlers"].get(name, {}).get("enabled", False):
            crawlers.append(cls(config))
    return crawlers
