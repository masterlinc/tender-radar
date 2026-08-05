"""基于 wcferry（个人微信 PC hook）的收发适配器。

发送与接收都依赖本机 wcferry 服务 + PC 微信客户端。
wcferry API 细节以已安装版本为准；若字段名不同，只需调整 resolve_group_id 与
_on_message 中的属性读取，不改接口。
"""
from __future__ import annotations

from typing import Any, Callable

from yundian.deliver.notifier import Notifier

TEXT_MSG_TYPE = 1


class GroupNotFoundError(Exception):
    pass


def resolve_group_id(contacts: list[dict], group_name: str) -> str:
    """在联系人/群列表中按名称找群 wxid（群 wxid 以 @chatroom 结尾）。"""
    for c in contacts:
        if c.get("name") == group_name or c.get("remark") == group_name:
            return str(c.get("wxid"))
    raise GroupNotFoundError(f"找不到群: {group_name}")


class WcferryNotifier(Notifier):
    """个人微信发送：延迟连接 wcferry 服务，发送前解析群 wxid。"""

    def __init__(self, config: dict[str, Any]):
        self.config = config
        self._wcf = None

    @property
    def wcf(self):
        if self._wcf is None:
            from wcferry import Wcf

            host = self.config["wcferry"].get("host", "127.0.0.1")
            port = self.config["wcferry"].get("port", 10086)
            self._wcf = Wcf(host=host, port=port)
        return self._wcf

    def _group_id(self) -> str:
        group_name = self.config["delivery"].get("group", "")
        if not group_name:
            raise GroupNotFoundError("未配置 delivery.group")
        return resolve_group_id(self.wcf.get_contacts(), group_name)

    def send_text(self, text: str) -> None:
        self.wcf.send_text(text, self._group_id())

    def send_markdown(self, md: str) -> None:
        # 个人微信不支持 markdown 消息，退化为纯文本
        self.send_text(md)


class WcferryListener:
    """个人微信群消息监听：把符合条件的文本消息回调给 handler。

    handler 签名: handler(sender: str, text: str, ts: datetime)
    """

    def __init__(self, config: dict[str, Any], handler: Callable):
        self.config = config
        self.handler = handler
        self._wcf = None

    @property
    def wcf(self):
        if self._wcf is None:
            from wcferry import Wcf

            host = self.config["wcferry"].get("host", "127.0.0.1")
            port = self.config["wcferry"].get("port", 10086)
            self._wcf = Wcf(host=host, port=port)
        return self._wcf

    def start(self) -> None:
        """阻塞式监听（真实环境调用）。"""
        self.wcf.enableRecvMsg(self._on_message)

    def _on_message(self, msg) -> None:
        if getattr(msg, "type", None) != TEXT_MSG_TYPE:
            return
        if not getattr(msg, "roomid", ""):
            return  # 只关注群消息
        from datetime import datetime

        ts = datetime.fromtimestamp(getattr(msg, "ts", 0))
        self.handler(
            sender=getattr(msg, "sender", ""),
            text=getattr(msg, "content", ""),
            ts=ts,
        )
