"""R1 规则层：文本规范化、字段抽取（金额/日期/单位/联系人）、四因子评分、相似经验检索。

依据 02-语音录入与AI研判.md 与 01-产品与交互.md 的规则段落。
所有金额以整数「分」表示；证据偏移以 Unicode 码点、左闭右开，指向规范化文本。
"""
from __future__ import annotations

import calendar
import math
import re
import unicodedata
from datetime import datetime, timedelta, timezone
from typing import Any

TZ = timezone(timedelta(hours=8))

CN_DIGITS = {"零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
             "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
CN_UNITS = {"十": 10, "百": 100, "千": 1000, "万": 10_000, "亿": 100_000_000}

CORE_WORDS = ("智慧", "信息化", "平台", "系统", "实验室", "实训", "机器人", "人工智能", "数字", "网络", "教室")
EXTENDED_WORDS = ("运维", "集成", "软件", "改造", "供货")

STOP_BIGRAMS = {"项目", "采购", "公告", "关于", "中标", "结果", "招标", "建设", "服务", "工程", "的"}


# ---------------- 规范化与证据 ----------------


def normalize(text: str) -> tuple[str, list[int]]:
    """全半角统一 + 空白折叠，返回规范文本与到原文的码点映射。"""
    out: list[str] = []
    mapping: list[int] = []
    prev_space = False
    for i, ch in enumerate(text or ""):
        n = unicodedata.normalize("NFKC", ch)
        if n.isspace():
            if prev_space:
                continue
            out.append(" ")
            mapping.append(i)
            prev_space = True
            continue
        prev_space = False
        for k, sub in enumerate(n):
            out.append(sub)
            mapping.append(i)
    # 去掉首尾空白
    s = "".join(out)
    lead = len(s) - len(s.lstrip())
    s = s.strip()
    return s, mapping[lead: lead + len(s)]


def evidence(field: str, text: str, norm_text: str, start: int, end: int,
             source: str = "text", source_id: str | None = None) -> dict:
    quote = norm_text[start:end]
    item = {"field": field, "quote": quote, "start": start, "end": end, "source": source}
    if source_id:
        item["sourceId"] = source_id
    return item


def find_span(norm_text: str, needle: str) -> tuple[int, int] | None:
    idx = norm_text.find(needle)
    return (idx, idx + len(needle)) if idx >= 0 else None


# ---------------- 金额 ----------------


def _cn_number(token: str) -> float | None:
    """解析中文数字或阿拉伯数字（含小数），返回以「元」为单位的数值。"""
    token = token.strip().replace(",", "").replace("，", "")
    if not token:
        return None
    if re.fullmatch(r"\d+(\.\d+)?", token):
        return float(token)
    total, section, number = 0.0, 0.0, 0.0
    for ch in token:
        if ch in CN_DIGITS:
            number = CN_DIGITS[ch]
        elif ch in CN_UNITS:
            unit = CN_UNITS[ch]
            if unit >= 10_000:
                section = (section + number) * unit
                total += section
                section = 0.0
                number = 0.0
            else:
                if number == 0:
                    number = 1
                section += number * unit
                number = 0.0
        else:
            return None
    return total + section + number


NUM = r"(?:[0-9][0-9,，]*(?:\.[0-9]+)?|[零〇一二两三四五六七八九十百千万亿\.]+)"
MONEY_RE = re.compile(rf"({NUM})\s*(?:(亿|万)\s*元?|(元))")
RANGE_HINT = re.compile(r"[至到~\-—]|左右|上下|约")


def parse_money(norm_text: str) -> dict[str, Any]:
    """抽取金额。返回 budgetFen（仅唯一且单位明确时）、depositFen、amountRaw 与疑点。"""
    budget: list[int] = []
    deposit: list[int] = []
    raw_parts: list[str] = []
    issues: list[str] = []
    spans: list[tuple[int, int]] = []
    for m in MONEY_RE.finditer(norm_text):
        unit = m.group(2) or ""
        value = _cn_number(m.group(1))
        if value is None:
            continue
        yuan = value * (100_000_000 if unit == "亿" else 10_000 if unit == "万" else 1)
        fen = int(round(yuan * 100))
        context = norm_text[max(0, m.start() - 12): m.start()]
        spans.append((m.start(), m.end()))
        raw_parts.append(m.group(0))
        if RANGE_HINT.search(context) or RANGE_HINT.search(norm_text[m.end(): m.end() + 6]):
            issues.append("MISSING_UNIT")
            continue
        if re.search(r"保证金|押金", context):
            deposit.append(fen)
        elif re.search(r"中标|成交", context):
            continue
        else:
            budget.append(fen)
    amount_raw = "；".join(raw_parts)[:160]
    unique_budget = sorted(set(budget))
    res: dict[str, Any] = {"amountRaw": amount_raw or None, "issues": issues, "spans": spans}
    if len(unique_budget) == 1:
        res["budgetFen"] = unique_budget[0]
        pos = next(i for i, m in enumerate(MONEY_RE.finditer(norm_text))
                   if i < len(spans) and spans[i] == (m.start(), m.end()))
        res["budgetSpan"] = spans[pos]
    elif len(unique_budget) > 1:
        issues.append("MULTIPLE_AMOUNTS")
    if len(set(deposit)) == 1:
        res["depositFen"] = deposit[0]
    return res


# ---------------- 日期与节点 ----------------


CN_WEEK = {"一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5, "日": 6, "天": 6}
KIND_WORDS = (
    ("deposit", ("保证金", "到账", "缴纳", "缴款")),
    ("submit", ("递交", "投标截止", "提交投标", "开标")),
    ("signup", ("报名", "申领")),
    ("visit", ("踏勘", "现场考察", "答疑", "拜访", "上门", "去聊", "面谈", "聊", "谈", "沟通", "见面", "走访", "对接")),
    ("document", ("获取", "下载", "领取", "购买招标文件")),
    # 口述里最常见的「这个月底前要采购」这类需求时间，原来一律落「其他」
    ("need", ("采购", "需求", "使用", "启用", "开工", "上线", "购买", "买", "购置", "更换", "换", "维保", "检修", "改造")),
)


BOUND = "，,。;；\n、：:"


def _clause(text: str, start: int, end: int, left: int = 48, right: int = 16) -> tuple[str, int]:
    """取日期所在的短句（到最近的标点为止），避免把上一句的保证金说成交付。

    日期常写成“报名时间：12月26日”，冒号会把标签和值切开；紧邻左侧是冒号时把标签一并收回，
    否则节点类型永远判成 other。
    """
    a = start
    while a > 0 and start - a < left and text[a - 1] not in BOUND:
        a -= 1
    if a > 0 and text[a - 1] in ":：":
        a -= 1
        while a > 0 and start - a < left and text[a - 1] not in BOUND:
            a -= 1
    b = end
    while b < len(text) and b - end < right and text[b] not in BOUND:
        b += 1
    return text[a:b], start - a


def _kind_of(clause: str, pos: int) -> str:
    """同一短句里取离日期最近的关键词；前后都看，距离相同取前面。"""
    best: tuple[int, int, str] | None = None
    for kind, words in KIND_WORDS:
        for w in words:
            idx = clause.find(w)
            while idx >= 0:
                if idx + len(w) <= pos:
                    dist, side = pos - (idx + len(w)), 1
                else:
                    dist, side = idx - pos, 0
                key = (dist, -side)
                if best is None or key < (best[0], best[1]):
                    best = (dist, -side, kind)
                idx = clause.find(w, idx + 1)
    return best[2] if best else "other"


DATE_RE = re.compile(r"(?:(\d{4})\s*年\s*)?(\d{1,2})\s*月\s*(\d{1,2})\s*[日号]?\s*(?:(上午|下午|中午|晚上)?\s*(\d{1,2})\s*[:：]\s*(\d{2}))?")
REL_RE = re.compile(r"(今天|明天|后天|大后天|下周([一二三四五六日天]))\s*(上午|下午|中午|晚上)?")

# 「月底前」「年底前」「下月初」这类相对时间：原来的规则完全不认，
# 只有模型层能补。模型不可用（没网、额度用尽）时时间节点就整条丢了，
# 所以下沉到规则层，保证离线也能落日历。
REL_MONTH_RULES = (
    (re.compile(r"(?:下|下个)\s*月\s*(?:底|末)"), "next_month_end"),
    (re.compile(r"(?:下|下个)\s*月\s*初"), "next_month_start"),
    (re.compile(r"(?:\d{1,2})\s*月\s*(?:底|末)"), "that_month_end"),
    (re.compile(r"(?:这个|本|当)?\s*月\s*(?:底|末)"), "month_end"),
    (re.compile(r"本月"), "month_end"),
    (re.compile(r"明年初"), "next_year_start"),
    (re.compile(r"(?:今年)?年底|年末"), "year_end"),
)


def _month_last(year: int, month: int) -> str:
    return f"{year:04d}-{month:02d}-{calendar.monthrange(year, month)[1]:02d}"


def _relative_month_dates(norm_text: str, today) -> list[dict]:
    """把「月底/下月初/年底/明年初」换算成具体日期，并带上原文位置。"""
    out: list[dict] = []
    taken: list[tuple[int, int]] = []
    for pattern, how in REL_MONTH_RULES:
        for m in pattern.finditer(norm_text):
            if any(a <= m.start() < b for a, b in taken):
                continue
            taken.append((m.start(), m.end()))
            if how == "month_end":
                day = _month_last(today.year, today.month)
            elif how == "next_month_end":
                y, mo = (today.year + 1, 1) if today.month == 12 else (today.year, today.month + 1)
                day = _month_last(y, mo)
            elif how == "next_month_start":
                y, mo = (today.year + 1, 1) if today.month == 12 else (today.year, today.month + 1)
                day = f"{y:04d}-{mo:02d}-01"
            elif how == "that_month_end":
                num = int(re.match(r"(\d{1,2})", m.group(0)).group(1))
                if not 1 <= num <= 12:
                    continue
                year = today.year + 1 if num < today.month else today.year
                day = _month_last(year, num)
            elif how == "year_end":
                day = f"{today.year:04d}-12-31"
            else:  # next_year_start
                day = f"{today.year + 1:04d}-02-01"
            clause, pos = _clause(norm_text, m.start(), m.end())
            kind = _kind_of(clause, pos)
            if kind == "other":
                # 口述常把时间放句首：「这个月底前，X 要采购 Y」，
                # 日期自成一小句，关键词全在逗号后面，要往后看一段。
                kind = _kind_of(norm_text[m.end():m.end() + 40], 0)
            if kind == "other" and re.search(r"回访|随访|拜访|联系", clause):
                kind = "visit_followup"
            out.append({
                "kind": kind,
                "rawPhrase": m.group(0).strip(),
                "localDay": day,
                "period": "day",
                "dueAt": None,
                "span": (m.start(), m.end()),
            })
    return out


def parse_dates(norm_text: str, now: datetime) -> list[dict]:
    """返回候选节点：{kind, rawPhrase, localDay, period, dueAt, span}。不生成 confirmed。"""
    out: list[dict] = []
    today = now.astimezone(TZ).date()
    for m in DATE_RE.finditer(norm_text):
        year = int(m.group(1)) if m.group(1) else today.year
        month, day = int(m.group(2)), int(m.group(3))
        period = "exact" if m.group(5) else "day"
        due = None
        if m.group(5):
            hh, mm = int(m.group(5)), int(m.group(6))
            if m.group(4) in ("下午", "晚上") and hh < 12:
                hh += 12
            try:
                due = datetime(year, month, day, hh, mm, tzinfo=TZ)
            except ValueError:
                continue
        else:
            try:
                datetime(year, month, day)
            except ValueError:
                continue
        if not m.group(1) and (month, day) < (today.month, today.day):
            year += 1
        clause, pos = _clause(norm_text, m.start(), m.end())
        kind = _kind_of(clause, pos)
        if kind == "other":
            # 日期写在句首（「下周三去普洱学院，聊机房空调」）：短句里只有地点，
            # 动词落在下一个分句，向后补一段再判一次，否则一律落「其他」。
            tail = norm_text[m.end():m.end() + 40]
            k2 = _kind_of(tail, 0)
            if k2 != "other":
                kind = k2
        if kind == "other" and re.search(r"回访|随访|拜访", clause):
            kind = "visit_followup"
        out.append({
            "kind": kind,
            "rawPhrase": m.group(0).strip(),
            "localDay": f"{year:04d}-{month:02d}-{day:02d}",
            "period": period,
            "dueAt": due,
            "span": (m.start(), m.end()),
        })
    for m in REL_RE.finditer(norm_text):
        word = m.group(1)
        if word.startswith("下周"):
            target = today + timedelta(days=(7 - today.weekday()) + CN_WEEK[m.group(2)])
        else:
            target = today + timedelta(days={"今天": 0, "明天": 1, "后天": 2, "大后天": 3}[word])
        period = {"上午": "am", "下午": "pm", "中午": "pm", "晚上": "pm"}.get(m.group(3) or "", "day")
        clause, pos = _clause(norm_text, m.start(), m.end())
        kind = _kind_of(clause, pos)
        if kind == "other":
            k2 = _kind_of(norm_text[m.end():m.end() + 40], 0)   # 动词常在下一个分句
            if k2 != "other":
                kind = k2
        if kind == "other" and re.search(r"回访|随访|拜访|联系", clause):
            kind = "visit_followup"
        out.append({
            "kind": kind,
            "rawPhrase": m.group(0).strip(),
            "localDay": target.isoformat(),
            "period": period,
            "dueAt": None,
            "span": (m.start(), m.end()),
        })
    out.extend(_relative_month_dates(norm_text, today))
    # 去重（同 kind + 同 phrase）
    seen = set()
    uniq = []
    for item in out:
        key = (item["kind"], item["rawPhrase"], item["localDay"], item["period"])
        if key in seen:
            continue
        seen.add(key)
        uniq.append(item)
    return uniq


# ---------------- 单位、联系人、电话 ----------------


LABEL_RE = re.compile(r"(采购人|采购单位|甲方|招标人|用户单位|需求单位)\s*[:：]\s*([^\s，,。;；]{2,40})")
ORG_RE = re.compile(r"[\u4e00-\u9fa5（）()A-Za-z]{2,30}?(?:大学|学院|学校|中学|小学|医院|教育局|教育厅|局|委员会|中心|研究院|研究所|集团|公司|银行|馆|站|所)")
CONTACT_RE = re.compile(r"(?:联系人|对接人|负责人)\s*[:：]?\s*([\u4e00-\u9fa5]{2,4})")
CONTACT_LEAD = re.compile(r"^[的为是及和与系由请我]")
JOB_RE = re.compile(r"(?:职务|岗位|职称)\s*[:：]\s*([^\s，,。;；]{2,20})")
PHONE_RE = re.compile(r"1[3-9]\d{9}")
TITLE_RE = re.compile(r"(?:项目名称|项目|标的名称)\s*[:：]\s*([^\n。;；]{4,200})")


NAME_HINT = re.compile(
    r"(项目|采购|工程|建设|平台|系统|服务|改造|设备|运维|集成|"
    r"需求|清单|方案|报价|招标|投标|维保|巡检|机房|教室|实训|培训|"
    r"网络|弱电|安防|监控|等保|扩容|迁移|家具|空调|装修)")


_CN_PUNCT = str.maketrans({",": "，", ";": "；", ":": "：", "!": "！", "?": "？"})


# 口述时开头常带的闲话，进了标题/客户名就很业余（「刚才保山学院…」）
_LEAD_FILLER = ("我这边", "我们这边", "刚才", "刚刚", "对了", "然后", "那个", "另外",
                "还有", "顺便", "就是", "今天", "昨天", "前天", "上午", "下午", "晚上",
                "这家", "那家", "我们", "嗯", "哦")


def _strip_lead(s: str, keep: int = 2) -> str:
    """剥掉开头的口语词；剥完太短就停手，别把名字剥没了。"""
    t = (s or "").strip()
    changed = True
    while changed:
        changed = False
        for w in _LEAD_FILLER:
            if t.startswith(w) and len(t) - len(w) >= keep:
                t = t[len(w):].lstrip("，,、 ：:")
                changed = True
    return t


# 「李老师打电话，说…」这类叙事壳子不该进标题，用户看的是事由。
# 只删称谓和动词本身，绝不吃掉前面的机构名（曾经把「保山学院」删成「保」）。
# 只删「打电话 / 说」这类动词，不删称谓：中文没有词边界，
# 删「X老师」会把「山学院李老师」里的「院李老师」一起削掉，把机构名啃成「保山学」。
_TITLE_VERB = re.compile(r"(?:打电话|来电|来消息|微信说|发微信|发消息|反馈|提到|说|讲)(?:说|讲|过)?[，,：:]?")


def _tidy_title(s: str) -> str:
    """归一化会把中文标点变半角，标题是给人看的，转回中文标点。"""
    t = _strip_lead(s, keep=6)
    for pat in (_TITLE_VERB,):
        cut = pat.sub("", t, count=1)
        if len(cut.strip()) >= 6:
            t = cut.strip()
    if t and t[0] in "，,、：: ":
        t = t[1:].strip()
    return t.translate(_CN_PUNCT) if re.search(r"[\u4e00-\u9fff]", t) else t


def _guess_title(text: str) -> str:
    """没有「项目名称：」时，从句子里挑最像项目名的一段，退一步取首句前 30 字。"""
    best = ""
    for seg in re.split(r"[，,。;；\n]", text):
        seg = re.sub(r"^(?:采购人|采购单位|甲方|招标人|用户单位|需求单位|项目名称)\s*[:：]\s*", "", seg.strip())
        seg = re.sub(r"\s*(?:预算|金额|控制价)\s*[^，,。;；]*$", "", seg).strip()
        # 联系人段不是项目名，别把「联系人王主任」拎进标题
        if re.search(r"(?:联系人|对接人|负责人|电话|手机)", seg):
            continue
        if not (8 <= len(seg) <= 60) or not NAME_HINT.search(seg):
            continue
        score = 0
        if seg.endswith(("项目", "采购", "工程", "服务")) or "采购项目" in seg:
            score += 2
        if "采购" in seg or "招标" in seg:
            score += 2
        if len(best) < 8 or score > 0 and len(seg) > len(best) - 4:
            best = seg
    if best:
        return best[:200]
    head = re.split(r"[。;；\n]", text.strip(), maxsplit=1)[0].strip()
    if len(head) <= 30:
        return head or "待补标题"
    # 超长就切在标点前，别在半句话里截断
    cut = head[:32]
    pos = max(cut.rfind("，"), cut.rfind(","), cut.rfind("、"))
    return (cut[:pos] if pos >= 8 else cut[:30]).strip() or "待补标题"


def extract(norm_text: str, now: datetime, *, mode: str = "lead") -> tuple[dict, list[dict], list[str]]:
    """确定性抽取。返回 fields、evidence、issues。"""
    fields: dict[str, Any] = {}
    ev: list[dict] = []
    issues: list[str] = []

    tm = TITLE_RE.search(norm_text)
    if tm:
        fields["title"] = _tidy_title(tm.group(1).strip())[:200]
        ev.append(evidence("title", norm_text, norm_text, tm.start(1), tm.end(1)))
    elif mode in ("lead", "progress"):
        head = re.split(r"[。;；\n]", norm_text.strip(), maxsplit=1)[0]
        if re.match(r"^https?://", head):
            fields["title"] = "待核实链接"
            issues.append("LINK_UNVERIFIED")
        else:
            fields["title"] = _tidy_title(_guess_title(norm_text))

    am = LABEL_RE.search(norm_text)
    org = am.group(2) if am else None
    if org is None:
        om = ORG_RE.search(norm_text)
        org = om.group(0) if om else None
        if om:
            ev.append(evidence("accountName", norm_text, norm_text, om.start(), om.end()))
    else:
        ev.append(evidence("accountName", norm_text, norm_text, am.start(2), am.end(2)))
    if org:
        fields["accountName"] = _strip_lead(org.strip(), keep=2)[:160]
    else:
        issues.append("MISSING_UNIT")

    cm = CONTACT_RE.search(norm_text)
    if cm and not CONTACT_LEAD.search(cm.group(1)):
        fields["contactName"] = cm.group(1)
        ev.append(evidence("contactName", norm_text, norm_text, cm.start(1), cm.end(1)))
    jm = JOB_RE.search(norm_text)
    if jm:
        fields["job"] = jm.group(1)[:160]
        ev.append(evidence("job", norm_text, norm_text, jm.start(1), jm.end(1)))
    pm = PHONE_RE.search(norm_text)
    if pm:
        fields["phone"] = pm.group(0)
        ev.append(evidence("phone", norm_text, norm_text, pm.start(), pm.end()))

    money = parse_money(norm_text)
    if money.get("amountRaw"):
        fields["amountRaw"] = money["amountRaw"]
        ev.append(evidence("amountRaw", norm_text, norm_text, *money["spans"][0]))
    if money.get("budgetFen") is not None:
        fields["amountFen"] = money["budgetFen"]
        s, e = money.get("budgetSpan", money["spans"][0])
        ev.append(evidence("amountFen", norm_text, norm_text, s, e))
    if money.get("depositFen") is not None:
        fields["depositFen"] = money["depositFen"]

    if req := re.search(r"(?:资格要求|资质要求|投标人资格)\s*[:：]\s*([^\n]{2,2000})", norm_text):
        fields["requirements"] = req.group(1).strip()[:2000]
        ev.append(evidence("requirements", norm_text, norm_text, req.start(1), req.end(1)))

    dates = parse_dates(norm_text, now)
    milestones = []
    followup = None
    for d in dates:
        if d["kind"] == "visit_followup":
            followup = {"localDay": d["localDay"], "period": d["period"], "summary": "回访"}
            continue
        node = {"kind": d["kind"], "rawPhrase": d["rawPhrase"][:500],
                "dateDay": d["localDay"], "period": d["period"]}
        if d.get("dueAt"):
            node["dueAt"] = d["dueAt"].astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
        milestones.append(node)
        s, e = d["span"]
        ev.append(evidence("milestones", norm_text, norm_text, s, e))
    if milestones:
        fields["milestones"] = milestones[:8]
    if followup:
        fields["followup"] = followup
    if len(milestones) > 1 and len({m["kind"] for m in milestones}) < len(milestones):
        pass
    # 只有「真的说了两三个日期、又没说是哪个截止」才需要人确认；
    # 原来只要不含提交/保证金类日期就打，单个日期也误报成「多个日期」。
    if len(milestones) > 1 and not any(m["kind"] in ("submit", "deposit") for m in milestones):
        issues.append("MULTIPLE_DATES")
    if not milestones:
        issues.append("NO_DATE")
    lm = re.search(r"(?:项目编号|采购编号|招标编号)\s*[:：]\s*([A-Za-z0-9\-]{3,64})", norm_text)
    if lm:
        fields["code"] = lm.group(1)
        ev.append(evidence("code", norm_text, norm_text, lm.start(1), lm.end(1)))
    lot = re.search(r"(?:包号|标包|第)\s*([0-9一二三四五六七八九十]{1,3})\s*(?:包|标段)", norm_text)
    if lot:
        fields["lot"] = lot.group(0)[:64]
    url = re.search(r"https?://[^\s，,。]+", norm_text)
    if url:
        fields["sourceUrl"] = url.group(0)[:2048]
        ev.append(evidence("sourceUrl", norm_text, norm_text, url.start(), url.end()))
    return fields, ev, issues


# ---------------- 评分 ----------------


def budget_factor(fen: int | None) -> float:
    if fen is None:
        return 0.5
    wan = fen / 1_000_000
    if wan >= 300:
        return 1.0
    if wan >= 100:
        return 0.8
    if wan >= 30:
        return 0.6
    return 0.4


def match_factor(title: str, requirements: str | None, keywords: list[str], excluded: list[str]) -> float:
    text = (title or "") + " " + (requirements or "")
    if any(x and x in text for x in excluded):
        return 0.0
    if any(x and x in text for x in keywords):
        return 1.0
    if any(x in text for x in CORE_WORDS):
        return 1.0
    if any(x in text for x in EXTENDED_WORDS):
        return 0.7
    if not keywords:
        return 0.5  # 部门还没配订阅词，无法判断匹配度，按未知处理
    return 0.4


def timing_factor(days: int | None) -> float:
    if days is None:
        return 0.5
    if days < 0:
        return 0.0
    if days <= 3:
        return 1.0
    if days <= 7:
        return 0.85
    if days <= 15:
        return 0.7
    if days <= 30:
        return 0.5
    return 0.35


def relation_factor(won: int, lost: int, projects: int) -> float:
    if won > 0:
        return 1.0
    if lost > 0:
        return 0.7
    if projects > 0:
        return 0.4
    return 0.5


def score_project(*, amount_fen: int | None, title: str, requirements: str | None,
                  keywords: list[str], excluded: list[str], days: int | None,
                  won: int, lost: int, account_projects: int) -> tuple[int, dict]:
    from decimal import Decimal, ROUND_HALF_UP

    b = budget_factor(amount_fen) * 40
    m = match_factor(title, requirements, keywords, excluded) * 25
    t = timing_factor(days) * 20
    r = relation_factor(won, lost, account_projects) * 15
    factors = {"budget": round(b, 2), "match": round(m, 2), "timing": round(t, 2), "relationship": round(r, 2)}
    total = Decimal(str(b)) + Decimal(str(m)) + Decimal(str(t)) + Decimal(str(r))
    return int(total.quantize(Decimal("1"), rounding=ROUND_HALF_UP)), factors


# ---------------- 相似经验 ----------------


def bigrams(text: str) -> list[str]:
    t = re.sub(r"[\s\W_]+", "", unicodedata.normalize("NFKC", text or ""))
    grams = [t[i:i + 2] for i in range(len(t) - 1)]
    return [g for g in grams if g not in STOP_BIGRAMS]


def similarities(target: str, pool: list[tuple[str, str]], limit: int = 3,
                 threshold: float = 0.35) -> list[tuple[str, float]]:
    """中文连续二元切词 + tf-idf + 余弦。pool 为 (id, 文本)。"""
    docs = [(pid, bigrams(text)) for pid, text in pool]
    if not docs:
        return []
    df: dict[str, int] = {}
    for _, grams in docs:
        for g in set(grams):
            df[g] = df.get(g, 0) + 1
    n = len(docs)

    def vec(grams: list[str]) -> dict[str, float]:
        tf: dict[str, float] = {}
        for g in grams:
            tf[g] = tf.get(g, 0) + 1
        out = {g: (1 + math.log(c)) * (math.log((1 + n) / (1 + df.get(g, 0))) + 1) for g, c in tf.items()}
        norm = math.sqrt(sum(v * v for v in out.values())) or 1.0
        return {g: v / norm for g, v in out.items()}

    tv = vec(bigrams(target))
    scored = []
    for pid, grams in docs:
        dv = vec(grams)
        cos = sum(v * dv.get(g, 0.0) for g, v in tv.items())
        if cos >= threshold:
            scored.append((pid, round(min(1.0, cos), 3)))
    scored.sort(key=lambda x: (-x[1], x[0]))
    return scored[:limit]
