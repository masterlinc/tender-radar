"""DeepSeek 语义补全层的单元测试。

只测这一层自己的合并口径，不依赖网络：_post 一律用 monkeypatch 替掉。
重点验证四条底线：
1. 没配 Key 就完全不打扰流程；
2. 规则已经抽到的字段，模型不得覆盖；
3. 模型返回的日期短语必须在原文里出现，且仍由 rules.parse_dates 解析；
4. 模型返回乱七八糟的东西时，退回纯规则结果。
"""
from __future__ import annotations

import os
import sys
from datetime import datetime
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from r1 import ai_extract, core, rules  # noqa: E402

NOW = datetime(2026, 12, 26, 10, 0, tzinfo=core.TZ)

TEXT = ("曲靖职院要采购实训设备，预算八十来万，12月28日递交标书，"
        "联系人找他们张主任，电话13812345678")

AI_OK = {
    "title": "曲靖职院实训设备采购",
    "accountName": "曲靖职业技术学院",
    "contactName": "张主任",
    "job": "实训中心主任",
    "phone": "138-1234-5678",
    "amountYuan": 800000,
    "dates": [{"kind": "submit", "rawPhrase": "12月28日递交标书"}],
    "summary": "曲靖职院实训设备采购，12月28日递交标书",
}


@pytest.fixture(autouse=True)
def _clear_key(monkeypatch):
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)


def _rule_fields():
    norm, _ = rules.normalize(TEXT)
    return rules.extract(norm, NOW, mode="lead")


def test_disabled_without_key():
    fields, issues = _rule_fields()[:2]
    out, out_issues, used = ai_extract.enrich(TEXT, "lead", fields, issues, NOW)
    assert used is False
    assert out is fields


def test_enrich_fills_missing_fields(monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-test")
    monkeypatch.setattr(ai_extract, "_post", lambda payload: dict(AI_OK))
    fields, issues = _rule_fields()[:2]
    out, out_issues, used = ai_extract.enrich(TEXT, "lead", fields, issues, NOW)

    assert used is True
    assert out["accountName"] == "曲靖职业技术学院"
    assert "MISSING_UNIT" not in out_issues
    # 电话统一成纯数字
    assert out["phone"] == "13812345678"
    # 金额：规则抓不到「八十来万」时用模型给的数
    assert out["amountFen"] == 80_000_000
    # 日期仍由规则解析，且 kind 来自规则
    assert any(m["kind"] == "submit" and m["dateDay"] == "2026-12-28"
               for m in out["milestones"])


def test_rule_fields_win(monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-test")
    monkeypatch.setattr(ai_extract, "_post", lambda payload: dict(AI_OK, title="模型瞎起的标题",
                                                                accountName="错的单位"))
    fields, issues = _rule_fields()[:2]
    fields["title"] = "规则给的标题"
    fields["accountName"] = "规则给的单位"
    out, _, used = ai_extract.enrich(TEXT, "lead", fields, issues, NOW)
    assert used is True
    assert out["title"] == "规则给的标题"
    assert out["accountName"] == "规则给的单位"


def test_drops_fabricated_phrase(monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-test")
    fake = dict(AI_OK, dates=[{"kind": "signup", "rawPhrase": "1月5日开始报名"}])
    monkeypatch.setattr(ai_extract, "_post", lambda payload: fake)
    fields, issues = _rule_fields()[:2]
    out, _, _ = ai_extract.enrich(TEXT, "lead", fields, issues, NOW)
    days = [m.get("dateDay") for m in out.get("milestones") or []]
    assert "2027-01-05" not in days


def test_bad_json_returns_none():
    assert ai_extract._loads("这不是 JSON") is None
    assert ai_extract._loads("```json\n{\"a\":1}\n```") == {"a": 1}
    assert ai_extract._loads("[1,2]") is None


def test_post_without_key_returns_none():
    assert ai_extract._post({"model": "x"}) is None


def test_bad_phone_rejected(monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-test")
    monkeypatch.setattr(ai_extract, "_post", lambda payload: dict(AI_OK, phone="1234"))
    fields, issues = _rule_fields()[:2]
    fields.pop("phone", None)
    out, _, _ = ai_extract.enrich(TEXT, "lead", fields, issues, NOW)
    assert out.get("phone") != "1234"


def test_mode_account_skipped(monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-test")
    monkeypatch.setattr(ai_extract, "_post", lambda payload: dict(AI_OK))
    fields, issues = _rule_fields()[:2]
    out, _, used = ai_extract.enrich(TEXT, "account", fields, issues, NOW)
    assert used is False
    assert out is fields


def test_relative_dates_offline():
    """相对时间只做日历换算，换算不出不瞎猜。"""
    now = datetime(2026, 12, 26, 23, 0, tzinfo=NOW.tzinfo)
    assert ai_extract._relative_date("月底前交标书", now, "submit")["localDay"] == "2026-12-31"
    assert ai_extract._relative_date("年底前给个方案", now, None)["localDay"] == "2026-12-31"
    assert ai_extract._relative_date("下月初", now, None)["localDay"] == "2027-01-01"
    assert ai_extract._relative_date("下月底", now, None)["localDay"] == "2027-01-31"
    assert ai_extract._relative_date("明年初", now, None)["localDay"] == "2027-02-01"
    assert ai_extract._relative_date("看情况吧", now, None) is None


def test_relative_phrase_from_model_fills_node(monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-test")
    text = "他们下学期想上机器人实训课，说年底前给个方案"
    monkeypatch.setattr(ai_extract, "_post", lambda payload: {
        "title": "机器人实训课方案", "accountName": "云南医药健康职业学院",
        "summary": "拜访并提出方案",
        "dates": [{"kind": "submit", "rawPhrase": "年底前"}],
    })
    out, issues, used = ai_extract.enrich(text, "lead", {}, [], NOW)
    assert used is True
    node = (out.get("milestones") or [{}])[0]
    assert node.get("kind") == "submit"
    assert node.get("dateDay") == f"{NOW.year}-12-31"
    assert "NO_DATE" not in issues
