"""测试隔离：限流计数器是进程内全局状态，跨文件会累积。

单个文件跑时都绿，全量跑时前面文件把「登录/写操作」次数用光，
后面的用例就撞 429，报出与改动无关的 'csrf' KeyError。每个用例前后清空。
"""

import pytest

from r1 import ratelimit


@pytest.fixture(autouse=True)
def _isolate_rate_limit():
    ratelimit.reset_all()
    yield
    ratelimit.reset_all()
