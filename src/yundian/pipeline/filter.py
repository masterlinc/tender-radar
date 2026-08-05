from __future__ import annotations


def matches_keywords(title: str, keywords: list[str], mode: str = "any") -> bool:
    """按关键词过滤标题。

    - 支持组合关键词：关键词内部以空格分隔表示 AND（如 "税务局 培训" 要求标题同时含税务局、培训）。
    - mode=any：任一关键词组合命中即保留；mode=all：所有关键词组合都命中。
    """
    if not keywords:
        return True
    groups = [kw.split() for kw in keywords if kw.strip()]
    if not groups:
        return True
    hits = [all(term in title for term in group) for group in groups]
    return all(hits) if mode == "all" else any(hits)
