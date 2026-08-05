import pytest

from yundian.deliver.notifier import build_notifier, ConsoleNotifier
from yundian.deliver.wecom_webhook import WeComWebhookNotifier, WeComError


class FakeResponse:
    def __init__(self, payload: dict):
        self._payload = payload

    def raise_for_status(self):
        pass

    def json(self):
        return self._payload


class FakeSession:
    def __init__(self, payload: dict):
        self.payload = payload
        self.calls = []

    def post(self, url, json=None, timeout=None):
        self.calls.append((url, json))
        return FakeResponse(self.payload)


def test_send_text_posts_webhook():
    session = FakeSession({"errcode": 0})
    n = WeComWebhookNotifier("https://qyapi.weixin.qq.com/wh", session=session)
    n.send_text("hello")
    url, payload = session.calls[0]
    assert payload["msgtype"] == "text"
    assert payload["text"]["content"] == "hello"


def test_send_markdown_posts_markdown_type():
    session = FakeSession({"errcode": 0})
    n = WeComWebhookNotifier("https://qyapi.weixin.qq.com/wh", session=session)
    n.send_markdown("## 标题")
    url, payload = session.calls[0]
    assert payload["msgtype"] == "markdown"


def test_send_text_raises_on_errcode():
    session = FakeSession({"errcode": 93000, "errmsg": "invalid webhook"})
    n = WeComWebhookNotifier("https://qyapi.weixin.qq.com/wh", session=session)
    with pytest.raises(WeComError):
        n.send_text("hello")


def test_build_notifier_console():
    n = build_notifier({"delivery": {"type": "console"}})
    assert isinstance(n, ConsoleNotifier)
