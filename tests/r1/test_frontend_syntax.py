"""前端脚本语法守门。

网页端是单文件 `static/index.html`，脚本里只要有一个语法错误，整页所有按钮都会
静默失效（表现为「点了没反应、一直停在登录页」，而且浏览器控制台也可能只报一行）。
本轮就踩过一次：把 `await` 写进 `forEach` 回调，整站挂掉。
"""
from __future__ import annotations

import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

HTML = ROOT / "r1" / "static" / "index.html"


def _scripts() -> list[str]:
    return re.findall(r"<script[^>]*>(.*?)</script>", HTML.read_text(encoding="utf-8"), re.S)


def test_frontend_script_parses():
    """F01 主脚本必须通过语法检查，否则整页交互全部失效。"""
    node = shutil.which("node")
    if not node:
        pytest.skip("本机没有 node，跳过语法检查")
    scripts = [s for s in _scripts() if s.strip()]
    assert scripts, "首页里没有找到脚本"
    for i, js in enumerate(scripts):
        tmp = Path(f"/tmp/radar_front_{i}.js")
        tmp.write_text(js, encoding="utf-8")
        r = subprocess.run([node, "--check", str(tmp)], capture_output=True, text=True)
        assert r.returncode == 0, f"第 {i + 1} 段脚本语法错误：\n{r.stderr[:800]}"


def test_no_native_prompt():
    """F02 不用浏览器原生 prompt：内置浏览器/策略拦截时它直接返回 null，用户看到「点了没反应」。"""
    js = "\n".join(_scripts())
    assert "prompt(" not in js, "请改用页面内 askText() 输入框"
    assert "function askText(" in js


def test_key_bindings_present():
    """F03 关键入口都还在：菜单切换、登录、看板与帮助视图。"""
    html = HTML.read_text(encoding="utf-8")
    for token in ('id="login-btn"', 'id="nav"', 'id="view-board"', 'id="view-help"',
                  'data-view="board"', 'data-view="help"'):
        assert token in html, f"缺少 {token}"
