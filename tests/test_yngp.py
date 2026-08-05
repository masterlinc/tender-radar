from pathlib import Path

from yundian.crawlers.yngp import parse_yngp_listing

FIXTURE = Path(__file__).parent / "fixtures" / "cebpub_listing.html"  # 结构相似，先复用


def test_parse_yngp_listing():
    items = parse_yngp_listing(FIXTURE.read_text(encoding="utf-8"))
    assert isinstance(items, list)
