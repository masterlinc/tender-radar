"""已注册来源：ccgp、yngp、cebpub。注册不等于开启，开启需人工对账。"""
from __future__ import annotations

from ..http import Fetcher
from .base import Adapter
from .ccgp import CcgpAdapter
from .cebpub import CebpubAdapter
from .yngp import YngpAdapter

REGISTRY: dict[str, type[Adapter]] = {
    "ccgp": CcgpAdapter,
    "yngp": YngpAdapter,
    "cebpub": CebpubAdapter,
}

PARSER_VERSIONS = {name: cls.parser_version for name, cls in REGISTRY.items()}


def build(source: str, fetcher: Fetcher | None = None) -> Adapter:
    cls = REGISTRY[source]
    return cls(fetcher or Fetcher(min_interval=cls.min_interval, referer=cls.home))
