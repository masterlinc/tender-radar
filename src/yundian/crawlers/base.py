from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

from yundian.models import TenderItem


class BaseCrawler(ABC):
    """采集器抽象基类。子类实现 fetch() 返回一批招标公告。"""

    source_name: str = ""

    def __init__(self, config: dict[str, Any]):
        self.config = config
        self.session = self._make_session()

    def _make_session(self):
        import requests

        s = requests.Session()
        s.headers.update(
            {
                "User-Agent": (
                    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
                ),
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
                "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
                "Referer": "http://www.ccgp.gov.cn/",
            }
        )
        return s

    def _sleep(self, seconds: float = 2.0):
        """请求间隔，避免对目标站造成压力。"""
        import time

        time.sleep(seconds)

    @abstractmethod
    def fetch(self) -> list[TenderItem]:
        """抓取本源今日招标公告。"""
        ...
