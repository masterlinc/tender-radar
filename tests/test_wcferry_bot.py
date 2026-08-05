import pytest

from yundian.deliver.wcferry_bot import (
    WcferryNotifier,
    WcferryListener,
    GroupNotFoundError,
    resolve_group_id,
)

CONTACTS = [
    {"wxid": "filehelper", "name": "文件传输助手"},
    {"wxid": "xxxx@chatroom", "name": "云滇业务交流群"},
    {"wxid": "user1", "name": "张三"},
]


def test_resolve_group_id_by_name():
    assert resolve_group_id(CONTACTS, "云滇业务交流群") == "xxxx@chatroom"


def test_resolve_group_id_missing_raises():
    with pytest.raises(GroupNotFoundError):
        resolve_group_id(CONTACTS, "不存在的群")


def test_notifier_delays_wcf_import():
    # 未安装 wcferry 时不应在 import 阶段报错
    n = WcferryNotifier({"delivery": {"group": "云滇业务交流群"}, "wcferry": {"host": "127.0.0.1", "port": 10086}})
    assert n._wcf is None


def test_listener_ignores_non_text_messages():
    class FakeMsg:
        type = 3  # 图片消息，应被忽略
        roomid = ""
        sender = ""
        content = ""

    calls = []
    listener = WcferryListener({}, handler=lambda sender, text, ts: calls.append((sender, text)))
    listener._on_message(FakeMsg())
    assert calls == []
