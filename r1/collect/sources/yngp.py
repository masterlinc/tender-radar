"""云南省政府采购网（yngp）。

2026-12 实测：`www.yngp.com` 已并到 `www.ccgp-yunnan.gov.cn`。栏目列表与检索都由
`/api/procurement/Procurement.gghtMoreList.svc` 提供，服务端强制验证码（406
“验证码校验不通过，当前请求禁止访问”）。因此本源默认定点停用，适配器只如实回 BLOCKED，
不绕过验证码、不把 406 当“没有新公告”。
"""
from __future__ import annotations

from ..protocol import BLOCKED, Page, PARSE_CHANGED, TenderItem
from .base import Adapter, absolute, notice_type_of

HOME = "http://www.ccgp-yunnan.gov.cn/"
API = "http://www.ccgp-yunnan.gov.cn/api/procurement/Procurement.gghtMoreList.svc"


def parse_json(payload) -> tuple[list[TenderItem], bool]:
    """站点在授权后可返回 JSON 列表；字段名随版本变化，这里只做保守映射。"""
    if not isinstance(payload, dict):
        return [], False
    rows = payload.get("data") or payload.get("rows") or payload.get("list")
    if not isinstance(rows, list):
        return [], False
    items: list[TenderItem] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        title = str(row.get("title") or row.get("bulletinName") or row.get("projectName") or "").strip()
        if not title:
            continue
        url = absolute(str(row.get("url") or row.get("link") or ""), HOME)
        items.append(TenderItem(
            source="yngp", title=title[:200], url=url,
            external_id=str(row.get("id") or row.get("bulletinId") or ""),
            project_code=str(row.get("projectCode") or "")[:64],
            lot=str(row.get("lot") or row.get("packageName") or "")[:64],
            notice_type=notice_type_of(title, str(row.get("type") or "")),
            buyer=str(row.get("buyer") or row.get("purchaser") or "")[:120],
            summary=str(row.get("summary") or "")[:1000],
        ))
    return items, True


class YngpAdapter(Adapter):
    source = "yngp"
    parser_version = "yngp-api-1"
    home = HOME
    min_interval = 3.0

    def fetch_page(self, query: str, page_no: int, window) -> Page:
        try:
            resp = self.fetcher.session.post(
                API, json={"title": query, "page": str(page_no), "rows": "20"},
                headers={"Referer": HOME, "X-Requested-With": "XMLHttpRequest"},
                timeout=self.fetcher.timeout,
            )
        except Exception as exc:
            return Page(page_no, error="NETWORK", error_detail=f"{type(exc).__name__}: {exc}"[:160],
                        template_ok=False)
        status = int(getattr(resp, "status_code", 0) or 0)
        text = getattr(resp, "text", "") or ""
        if status == 406 or "验证码" in text[:400]:
            return Page(page_no, error=BLOCKED, error_detail=f"HTTP {status} 验证码网关", template_ok=False)
        if status >= 400:
            return Page(page_no, error=BLOCKED, error_detail=f"HTTP {status}", template_ok=False)
        try:
            payload = resp.json()
        except Exception:
            return Page(page_no, error=PARSE_CHANGED, error_detail="返回不是 JSON", template_ok=False)
        items, ok = parse_json(payload)
        if not ok:
            return Page(page_no, error=PARSE_CHANGED, error_detail="JSON 结构未知", template_ok=False)
        return Page(page_no, items=items, template_ok=True, total_pages=None)
