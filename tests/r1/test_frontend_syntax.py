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


MP = ROOT / "miniprogram"


def _mp_check(rel: str):
    node = shutil.which("node")
    if not node:
        pytest.skip("本机没有 node，跳过语法检查")
    f = MP / rel
    assert f.exists(), f"小程序文件不存在：{rel}"
    r = subprocess.run([node, "--check", str(f)], capture_output=True, text=True)
    assert r.returncode == 0, f"{rel} 语法错误：\n{r.stderr[:800]}"


def test_miniprogram_scripts_parse():
    """F04 小程序 4 个页面 + 2 个工具脚本必须能过语法检查（真机上语法错误 = 白屏）。"""
    for rel in ("pages/index/index.js", "pages/capture/capture.js",
                "pages/login/login.js", "pages/lead/lead.js",
                "utils/api.js", "utils/voice.js"):
        _mp_check(rel)


def test_voice_realtime_wiring():
    """F05 实时语音的关键接线不能掉：PCM 分片、断句、逐句上屏、整段兜底。"""
    voice = (MP / "utils/voice.js").read_text(encoding="utf-8")
    assert "startRealtime" in voice, "voice.js 少了实时模式"
    assert "onFrameRecorded" in voice, "没接 PCM 分片回调"
    assert "format: 'PCM'" in voice or 'format: "PCM"' in voice, "录音必须用 PCM 才能分片"

    cap = (MP / "pages/capture/capture.js").read_text(encoding="utf-8")
    for token in ("onFrame(buf)", "cutSegment()", "enqueue(buf)", "appendLive(text)",
                  "finishRealtime()", "MAX_SEG_MS", "SILENCE_MS"):
        assert token in cap, f"capture.js 缺少 {token}"

    api = (MP / "utils/api.js").read_text(encoding="utf-8")
    assert "transcribePcm" in api and "pcmToWav" in api, "api.js 少了分段识别/整段兜底"


def test_home_cache_first_paint():
    """F06 首页必须先把缓存画出来（用户报过「进去很慢才出数据」）。"""
    idx = (MP / "pages/index/index.js").read_text(encoding="utf-8")
    for token in ("readCache(", "writeCache(", "render(", "stale:"):
        assert token in idx, f"index.js 缺少 {token}"
    wxml = (MP / "pages/index/index.wxml").read_text(encoding="utf-8")
    assert "skel" in wxml, "首页要有骨架屏，不能空白等"
    assert "stale-tip" in wxml, "缓存态要有「正在刷新」提示"


def test_web_voice_uses_own_backend():
    """F07 电脑端语音不能再走浏览器自带识别（它连境外服务，国内网络点了没反应）。"""
    js = "\n".join(_scripts())
    for bad in ("SpeechRecognition", "webkitSpeechRecognition"):
        assert bad not in js, f"电脑端语音又回到 {bad}，国内基本连不上"
    for token in ("getUserMedia", "/api/v1/transcriptions", "pcmToWav",
                  "createScriptProcessor", "ASR_VOICE_RMS", "voiceCut("):
        assert token in js, f"电脑端语音少了 {token}"
    html = HTML.read_text(encoding="utf-8")
    for token in ('id="c-wave"', 'id="c-live"', 'id="c-voice-sec"'):
        assert token in html, f"缺少声纹/实时文字元素 {token}"


def test_web_voice_pcm_units():
    """F08 电脑端语音的降采样/断句/WAV 封装按真机块粒度跑一遍。"""
    node = shutil.which("node")
    if not node:
        pytest.skip("本机没有 node，跳过")
    f = ROOT / "tests" / "web" / "test_voice_pcm.js"
    assert f.exists(), "缺少 tests/web/test_voice_pcm.js"
    r = subprocess.run([node, str(f)], capture_output=True, text=True, cwd=str(ROOT))
    assert r.returncode == 0, "电脑端语音单元测试未通过：\n" + (r.stdout[-1500:] + r.stderr[-800:])
