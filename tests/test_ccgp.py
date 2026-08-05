from pathlib import Path

from yundian.crawlers.ccgp import parse_ccgp_listing, CcgpCrawler

FIXTURE = Path(__file__).parent / "fixtures" / "ccgp_listing.html"


def test_parse_ccgp_listing_parses_items():
    items = parse_ccgp_listing(FIXTURE.read_text(encoding="utf-8"))
    assert len(items) == 3  # 第 4 条无 href 被忽略
    assert items[0].title.startswith("云南省某县水利工程")
    assert items[0].source == "ccgp"
    assert items[0].publish_date is not None
    assert items[0].publish_date.strftime("%Y-%m-%d") == "2026-08-01"


def test_parse_ccgp_listing_fingerprints_unique():
    items = parse_ccgp_listing(FIXTURE.read_text(encoding="utf-8"))
    fps = {i.fingerprint for i in items}
    assert len(fps) == 3


def test_crawler_search_url_contains_keyword():
    crawler = CcgpCrawler({"keywords": ["云南 水利"], "crawlers": {"ccgp": {"pages": 1}}})
    url = crawler.build_search_url("云南 水利", page=1)
    assert "kw=" in url and "page_index=1" in url
