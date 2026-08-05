from pathlib import Path

from yundian.crawlers.cebpub import parse_cebpub_listing

FIXTURE = Path(__file__).parent / "fixtures" / "cebpub_listing.html"


def test_parse_cebpub_listing():
    items = parse_cebpub_listing(FIXTURE.read_text(encoding="utf-8"))
    assert len(items) == 2
    assert items[0].source == "cebpub"
    assert items[0].publish_date.strftime("%Y-%m-%d") == "2026-08-02"


def test_parse_cebpub_skips_items_without_link():
    html = '<div class="el-result"><h2><a>无链接</a></h2></div>'
    assert parse_cebpub_listing(html) == []
