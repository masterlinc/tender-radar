import pytest
from yundian.crawlers.base import BaseCrawler


class FakeCrawler(BaseCrawler):
    source_name = "fake"

    def fetch(self):
        return []


def test_base_crawler_creates_session():
    c = FakeCrawler({"keywords": ["云南"], "crawlers": {}})
    assert c.session is not None


def test_base_crawler_sets_user_agent():
    c = FakeCrawler({"keywords": ["云南"], "crawlers": {}})
    ua = c.session.headers.get("User-Agent", "")
    assert "Mozilla" in ua


def test_abstract_fetch_cannot_instantiate():
    with pytest.raises(TypeError):
        BaseCrawler({"keywords": []})  # type: ignore[abstract]
