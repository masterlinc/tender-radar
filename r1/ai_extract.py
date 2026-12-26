"""DeepSeek 语义补全层。

背景：rules.extract 是纯正则 + 词典的确定性抽取，抓得住「12月20日报名」「预算88万」
这类规范表述，但听不懂「他们那个职院」「月底前把标书交了」。这一层用大模型补语义。

设计口径（保守，宁可少补也不能错补）：
1. 只补规则没拿到的语义字段：标题、采购单位、联系人、职务、金额、节点短语；
2. 日期/金额/电话一律以规则解析为准；模型只把原文里的**短语原样**返回，
   落库前再用 rules.parse_dates 重新解析，绝不让模型自己算日期；
3. 任何异常（没配 Key、超时、限流、返回不是 JSON）都静默降级为纯规则结果，
   录入流程绝不因为模型出问题而失败；
4. 只用标准库 urllib，不引入新依赖（云函数 vendor 里没有 requests）。
"""
from __future__ import annotations

import calendar
import json
import os
import re
import urllib.error
import urllib.request
from datetime import date, datetime, time
from typing import Any

from . import rules

API_URL = os.environ.get("DEEPSEEK_BASE", "https://api.deepseek.com").rstrip("/") + "/chat/completions"
MODEL = os.environ.get("DEEPSEEK_MODEL", "deepseek-chat")
TIMEOUT = float(os.environ.get("DEEPSEEK_TIMEOUT", "12"))
MAX_TEXT = 4000

PHONE_RE = re.compile(r"^1[3-9]\d{9}$")
KINDS = {"signup", "document", "submit", "deposit", "visit", "other"}

SYSTEM = """你是招投标商机录入助手，把销售口述整理成结构化字段。只输出一个 JSON 对象，不要任何解释。

硬规则：
1. 只能抽取原文里出现过的信息，不许推测、不许补全、不许换算。
2. 日期、金额、电话原样摘抄成短语，不要自己算成具体日期；
   「月底前」「年底前」「下月初」「下周」这类相对时间同样要摘出来，rawPhrase 保持原话。
3. 不确定或原文没有的字段，给 null。
4. 输出字段（全部必填，没有就给 null）：
   title：项目名或「单位+采购内容」，不超过 30 字
   accountName：采购单位全称（原文怎么写就怎么留）
   contactName：联系人姓名
   job：职务
   phone：手机号
   amountYuan：预算金额，纯数字，单位元（如 "88万" → 880000）
   dates：数组，每项 {"kind": "...", "rawPhrase": "原文片段"}，
          kind 只能取 signup(报名) document(获取文件) submit(递交) deposit(保证金) visit(踏勘/回访) other
   一句话总结不超过 40 字的 summary。"""


def api_key() -> str:
    return (os.environ.get("DEEPSEEK_API_KEY") or "").strip()


def enabled() -> bool:
    return bool(api_key())


def _post(payload: dict) -> dict | None:
    key = api_key()
    if not key:
        return None
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        API_URL,
        data=body,
        headers={
            "Content-Type": "application/json",
            "Authorization": "Bearer " + key,
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            raw = resp.read().decode("utf-8", "replace")
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError):
        return None
    try:
        data = json.loads(raw)
        content = data["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError, ValueError):
        return None
    return _loads(content)


def _loads(content: str) -> dict | None:
    text = (content or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\n?", "", text)
        text = re.sub(r"\n?```$", "", text).strip()
    try:
        obj = json.loads(text)
    except ValueError:
        m = re.search(r"\{[\s\S]*\}", text)
        if not m:
            return None
        try:
            obj = json.loads(m.group(0))
        except ValueError:
            return None
    return obj if isinstance(obj, dict) else None


def _clean_text(value: Any, limit: int) -> str | None:
    if not isinstance(value, str):
        return None
    s = re.sub(r"\s+", " ", value).strip()
    if not s or s.lower() in ("null", "none", "无", "未知", "未提及"):
        return None
    return s[:limit]


BAD_TITLE_RE = re.compile(
    r"^(?:说|要|想|准备|大概|就是|那个|这个|他们|我们|下午|上午|中午|晚上|今天|昨天|前天|刚|去|拜访)")
GOOD_TITLE_RE = re.compile(r"(项目|采购|工程|招标|建设|系统|设备|平台|服务|课题|培训|实训)")


def _title_bad(title: Any) -> bool:
    """规则标题是不是明显不像标题：太短，或以口语/动词开头（「说要买一批实训设备」）。

    判定为不好才让模型接管，规则抓到的正常标题一律保留。
    """
    if not isinstance(title, str):
        return True
    t = title.strip()
    if len(t) < 5:
        return True
    return bool(BAD_TITLE_RE.match(t)) and not t.endswith("项目")


ORAL_RE = re.compile(
    r"^(?:那个|这个|他们|她们|我们|咱|人家|就是|说的是|说是|听说|"
    r"下午|上午|中午|晚上|今天|昨天|前天|刚|刚才|去了|去|拜访了|拜访)+")


def _strip_oral(name: str | None) -> str | None:
    """去掉口述里的口语前缀（那个/他们/下午去…），只做清理，不补全、不编造。"""
    if not name:
        return name
    s = ORAL_RE.sub("", name).strip(" 的，,。、")
    return s or name


def ask(text: str, mode: str, known: dict) -> dict | None:
    """问模型。返回清洗后的字典；任何异常返回 None。"""
    if not enabled():
        return None
    user = {
        "mode": mode,
        "原文": text[:MAX_TEXT],
        "规则已抽取": {k: known.get(k) for k in ("title", "accountName", "phone") if known.get(k)},
    }
    payload = {
        "model": MODEL,
        "messages": [
            {"role": "system", "content": SYSTEM},
            {"role": "user", "content": json.dumps(user, ensure_ascii=False)},
        ],
        "temperature": 0,
        "max_tokens": 700,
        "response_format": {"type": "json_object"},
        "stream": False,
    }
    return _post(payload)


def _relative_date(phrase: str, now: datetime, kind_hint):
    """把「月底前/年底前/下月初」这类相对时间按日历换算成具体日期。

    只做日历换算，不推断业务含义；换算不出就返回 None。
    """
    y, m = now.year, now.month
    target = None
    if "明年初" in phrase:
        target = (y + 1, 2, 1)
    elif "年底" in phrase or "年末" in phrase:
        target = (y, 12, 31)
    elif "下月初" in phrase:
        ny, nm = (y + 1, 1) if m == 12 else (y, m + 1)
        target = (ny, nm, 1)
    elif "下月底" in phrase or "下个月底" in phrase or "下个月末" in phrase:
        ny, nm = (y + 1, 1) if m == 12 else (y, m + 1)
        target = (ny, nm, calendar.monthrange(ny, nm)[1])
    elif "月底" in phrase or "月末" in phrase or "这个月" in phrase or "本月" in phrase:
        target = (y, m, calendar.monthrange(y, m)[1])
    if not target:
        return None
    d = date(*target)
    kind = kind_hint if kind_hint in KINDS else "other"
    return {
        "kind": kind,
        "localDay": d.isoformat(),
        "period": "day",
        "dueAt": datetime.combine(d, time(9, 0), tzinfo=now.tzinfo),
    }


def _merge_dates(fields: dict, ai: dict, text: str, now: datetime, issues: list[str]) -> None:
    """模型给的日期短语，统一回到 rules.parse_dates 解析，保证与规则同源。"""
    items = ai.get("dates")
    if not isinstance(items, list):
        return
    out = list(fields.get("milestones") or [])
    by_day = {m.get("dateDay"): i for i, m in enumerate(out) if m.get("dateDay")}
    followup = fields.get("followup")
    for it in items[:8]:
        if not isinstance(it, dict):
            continue
        phrase = _clean_text(it.get("rawPhrase"), 200)
        kind_hint = it.get("kind") if it.get("kind") in KINDS else None
        if not phrase:
            continue
        # 短语不在原文里就丢弃，防止模型编造
        if phrase not in text:
            continue
        parsed = rules.parse_dates(phrase, now)
        if not parsed:
            rel = _relative_date(phrase, now, kind_hint)
            parsed = [rel] if rel else []
        for d in parsed:
            if d["kind"] == "visit_followup":
                if not followup:
                    followup = {"localDay": d["localDay"], "period": d["period"], "summary": "回访"}
                continue
            kind = d["kind"]
            if kind == "other" and kind_hint and kind_hint != "other":
                kind = kind_hint
            day = d["localDay"]
            idx = by_day.get(day)
            if idx is not None:
                # 同一天只留一个节点：已有的 kind 太笼统时用更具体的那条覆盖
                cur = out[idx]
                if cur.get("kind") in ("other", None) and kind not in ("other", None):
                    cur["kind"] = kind
                    cur["rawPhrase"] = phrase[:500]
                continue
            by_day[day] = len(out)
            node = {"kind": kind, "rawPhrase": phrase[:500],
                    "dateDay": day, "period": d["period"]}
            if d.get("dueAt"):
                node["dueAt"] = d["dueAt"].isoformat().replace("+00:00", "Z")
            out.append(node)
    if out:
        fields["milestones"] = out[:8]
        if "NO_DATE" in issues:
            issues[:] = [i for i in issues if i != "NO_DATE"]
        # 已经补到递交/保证金节点，「日期没分清」的提示就不再成立
        if any(m.get("kind") in ("submit", "deposit") for m in out):
            issues[:] = [i for i in issues if i != "MULTIPLE_DATES"]
    if followup:
        fields["followup"] = followup


def enrich(text: str, mode: str, fields: dict, issues: list[str],
           now: datetime) -> tuple[dict, list[str], bool]:
    """补全语义字段。返回 (fields, issues, 是否用到模型)。不改动入参对象。"""
    if mode not in ("lead", "visit", "contact"):
        return fields, issues, False
    ai = ask(text, mode, fields)
    if not ai:
        return fields, issues, False

    out = dict(fields)
    issues = list(issues)
    if mode in ("lead", "visit"):
        ai_title = _clean_text(ai.get("title"), 200)
        # 规则抓到的标题常常只是半句话（「说要买一批实训设备」），这种让模型接管
        if ai_title and _title_bad(out.get("title")):
            out["title"] = ai_title
        if not out.get("accountName"):
            name = _strip_oral(_clean_text(ai.get("accountName"), 160))
            if name:
                out["accountName"] = name
                issues = [i for i in issues if i != "MISSING_UNIT"]
        elif out.get("accountName"):
            # 规则抓到的单位常带口述前缀（「下午去云南…职业学院」），只清洗不改写
            out["accountName"] = _strip_oral(out["accountName"]) or out["accountName"]
        if out.get("amountFen") is None:
            yuan = ai.get("amountYuan")
            if isinstance(yuan, (int, float)) and 0 < float(yuan) <= 100_000_000:
                out["amountFen"] = int(round(float(yuan) * 100))
                if not out.get("amountRaw"):
                    v = float(yuan)
                    out["amountRaw"] = (f"{v / 10000:g}万" if v >= 10000 else f"{v:g}元")
        _merge_dates(out, ai, text, now, issues)

    if mode in ("lead", "visit", "contact"):
        if not out.get("contactName"):
            name = _clean_text(ai.get("contactName"), 40)
            if name and len(name) <= 20:
                out["contactName"] = name
        if not out.get("job"):
            job = _clean_text(ai.get("job"), 40)
            if job:
                out["job"] = job
        if not out.get("phone"):
            phone = _clean_text(ai.get("phone"), 20)
            if phone:
                digits = re.sub(r"\D", "", phone)
                if PHONE_RE.match(digits):
                    out["phone"] = digits

    summary = _clean_text(ai.get("summary"), 120)
    if summary and mode == "visit" and not out.get("body"):
        out["body"] = summary

    return out, issues, True
