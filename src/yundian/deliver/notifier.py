from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any


class Notifier(ABC):
    """发送通知到微信群。"""

    @abstractmethod
    def send_text(self, text: str) -> None:
        """发送纯文本。"""

    @abstractmethod
    def send_markdown(self, md: str) -> None:
        """发送 Markdown（不支持 markdown 的渠道退化为纯文本）。"""


class ConsoleNotifier(Notifier):
    """调试用：打印到 stdout。"""

    def send_text(self, text: str) -> None:
        print(text)

    def send_markdown(self, md: str) -> None:
        print(md)


def build_notifier(config: dict[str, Any]) -> Notifier:
    dtype = config["delivery"]["type"]
    if dtype == "console":
        return ConsoleNotifier()
    if dtype == "wecom_webhook":
        from yundian.deliver.wecom_webhook import WeComWebhookNotifier

        return WeComWebhookNotifier(config["wecom"]["webhook_url"])
    if dtype == "wcferry":
        from yundian.deliver.wcferry_bot import WcferryNotifier

        return WcferryNotifier(config)
    raise ValueError(f"未知 delivery.type: {dtype}")
