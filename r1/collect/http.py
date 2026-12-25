"""抓取层：连接 5s、读 15s；暂时性错误最多再试 2 次（间隔 5s、30s）；限速与封锁识别。

约定（03 章 F08）：抓取受限页、超时、未知结构分别记 BLOCKED、TIMEOUT、PARSE_CHANGED，
禁止把防护页当成"没有新公告"。
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Callable
from urllib.parse import urlsplit

from .protocol import BLOCKED, HTTP_ERROR, NETWORK, TIMEOUT

DEFAULT_TIMEOUT = (5, 15)
DEFAULT_BACKOFF = (5, 30)

UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36")

# 网页防护/验证码/频率限制的可见特征。命中即 BLOCKED，绝不返回空结果。
BLOCK_MARKERS = (
    "频繁访问", "访问过于频繁", "访问验证", "安全验证", "滑动验证", "验证码校验不通过",
    "请开启JavaScript", "请输入验证码", "人机验证", "请求过于频繁", "访问受限",
)
RETRY_STATUS = (408, 425, 429, 500, 502, 503, 504)


def decode_body(resp) -> str:
    """按响应声明的字符集解码；未声明时依次试 UTF-8、GB18030（部分公告页是 GBK 系）。

    requests 在没有 charset 时默认 ISO-8859-1，直接用 .text 会把中文全部写成乱码。
    """
    raw = getattr(resp, "content", None)
    if not raw:
        return getattr(resp, "text", "") or ""
    headers = getattr(resp, "headers", None) or {}
    declared = ""
    try:
        ctype = str(headers.get("content-type", "")).lower()
        if "charset=" in ctype:
            declared = ctype.split("charset=", 1)[1].split(";")[0].strip()
    except Exception:
        declared = ""
    candidates = [declared] if declared else []
    candidates += ["utf-8", "gb18030"]
    for enc in candidates:
        if not enc:
            continue
        try:
            return raw.decode(enc, errors="strict")
        except (UnicodeDecodeError, LookupError):
            continue
    return raw.decode("utf-8", errors="replace")


@dataclass(slots=True)
class Response:
    status: int
    text: str
    code: str = ""          # 空串表示成功
    detail: str = ""
    url: str = ""

    @property
    def ok(self) -> bool:
        return not self.code


class Fetcher:
    """一个源一个实例：共享会话（保留站点 cookie）、共享节流。"""

    def __init__(self, *, session: Any = None, timeout: tuple[int, int] = DEFAULT_TIMEOUT,
                 backoff: tuple[int, int] = DEFAULT_BACKOFF, sleep: Callable[[float], None] = time.sleep,
                 min_interval: float = 2.0, referer: str = "", max_bytes: int = 4_000_000) -> None:
        self.session = session or self._session()
        self.timeout = timeout
        self.backoff = backoff
        self.sleep = sleep
        self.min_interval = min_interval
        self.referer = referer
        self.max_bytes = max_bytes
        self._last_at = 0.0
        self.requests = 0

    @staticmethod
    def _session():
        import requests

        s = requests.Session()
        s.headers.update({
            "User-Agent": UA,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        })
        return s

    def _throttle(self, host: str) -> None:
        if self.min_interval <= 0:
            return
        gap = time.monotonic() - self._last_at
        if gap < self.min_interval:
            self.sleep(self.min_interval - gap)
        self._last_at = time.monotonic()

    @staticmethod
    def _blocked(text: str) -> bool:
        head = text[:4000]
        return any(m in head for m in BLOCK_MARKERS)

    def get(self, url: str, *, params: dict[str, Any] | None = None,
            headers: dict[str, str] | None = None) -> Response:
        host = (urlsplit(url).hostname or "").lower()
        attempts = 0
        while True:
            self._throttle(host)
            hdrs = dict(headers or {})
            if self.referer and "Referer" not in hdrs:
                hdrs["Referer"] = self.referer
            try:
                resp = self.session.get(url, params=params, timeout=self.timeout,
                                        headers=hdrs or None, allow_redirects=True)
            except Exception as exc:  # 连接/读超时与网络错误分开记
                name = type(exc).__name__
                code = TIMEOUT if "Timeout" in name else NETWORK
                if attempts < len(self.backoff):
                    self.sleep(self.backoff[attempts])
                    attempts += 1
                    continue
                return Response(0, "", code, f"{name}: {str(exc)[:160]}", url)
            self.requests += 1
            status = int(getattr(resp, "status_code", 0) or 0)
            text = decode_body(resp)
            if len(text) > self.max_bytes:
                text = text[: self.max_bytes]
            if status in (403, 406, 429) or (status == 200 and self._blocked(text)):
                return Response(status, text, BLOCKED, f"HTTP {status} 防护页", url)
            if status in RETRY_STATUS and attempts < len(self.backoff):
                self.sleep(self.backoff[attempts])
                attempts += 1
                continue
            if status >= 400:
                return Response(status, text, HTTP_ERROR, f"HTTP {status}", url)
            return Response(status, text, "", "", url)
