from __future__ import annotations

import requests

from yundian.deliver.notifier import Notifier


class WeComError(Exception):
    pass


class WeComWebhookNotifier(Notifier):
    """企业微信群机器人（官方 API）。只能发送，不能接收群消息。"""

    def __init__(self, webhook_url: str, session: requests.Session | None = None):
        if not webhook_url:
            raise ValueError("缺少企业微信 webhook_url（config.wecom.webhook_url）")
        self.webhook_url = webhook_url
        self.session = session or requests.Session()

    def _post(self, payload: dict) -> None:
        resp = self.session.post(self.webhook_url, json=payload, timeout=10)
        resp.raise_for_status()
        data = resp.json()
        if data.get("errcode") != 0:
            raise WeComError(f"errcode={data.get('errcode')} errmsg={data.get('errmsg')}")

    def send_text(self, text: str) -> None:
        self._post({"msgtype": "text", "text": {"content": text}})

    def send_markdown(self, md: str) -> None:
        self._post({"msgtype": "markdown", "markdown": {"content": md}})
