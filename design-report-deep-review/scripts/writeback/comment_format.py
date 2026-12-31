# -*- coding: utf-8 -*-
"""Word 批注的面向用户排版：一行要点 + 一段问题描述 + 一行建议，全文见校审报告。

批注框是作者逐条处理的工作提示，不是审稿意见的容器：
  【严重】整段疑为他项目文字误植
  该段出现152.0m、宜春市等他项目内容，与本报告工程规模和所在地不符，疑整段误植。
  建议：删除本段并全文排查152.0m/宜春市等残留。

- 首选 S7 批注提要（writeback/comment_briefs.json，模型按任务书写，标题≤22字、
  问题描述≤150字、建议≤50字）；没有提要时用下面的确定性压缩兜底（两行），
  保证批注始终短、能扫读。
- 不暴露内部字段（问题编号/证据等级/检查包/P 段落号），不复述原文引文，也不
  再写“详情见校审报告。”——完整依据留在校审报告与 issues.json。
供 attach_comments 与 build_rewrites 共用。"""
from __future__ import annotations

import re

SEV_LABEL = {"A": "严重", "B": "重要", "C": "一般", "D": "提示"}
SRC_LABEL = {
    "legacy42": "校审清单检查",
    "facts": "跨章数据一致性核对",
    "calc": "计算复核",
    "semantic": "语义复核",
    "open": "开放审查",
    "table_arith": "表内算术复算",
    "unit_consistency": "单位一致性检查",
}
FIX_LABEL = {
    "comment": "保留原文，请作者核实修改",
    "revise": "已按修订模式修改（请核对后接受或拒绝）",
}

# 批注排版预算（含标点）：一行要点 + 问题描述 + 一行建议，作者不打开报告也能看懂。
TITLE_MAX = 22
ADVICE_MAX = 50
BRIEF_DETAIL_MAX = 150
# 兼容旧调用（build_rewrites 的修订依据、旧测试）
DETAIL_MAX = 96
SUGGEST_MAX = 72

# 栏目标题（“深度语义审查”之类）不告诉作者出了什么事；这类问题要从正文提取要点。
GENERIC_REQ = {
    "深度语义审查", "正文数据一致性", "逻辑关系检查", "内容逻辑错误检查",
    "前后说法一致性", "标点符号错误检查", "设计暴雨洪水成果合理性检查",
    "开放审查·原文错误", "开放审查·缺失", "校审意见",
}

_PAREN_OLD_AUTO = re.compile(r"（原 42 条检查「[^」]+」；旧自动检查汇总型问题[^）]*）")
_PAREN_OLD_REQ = re.compile(r"（原 42 条检查「[^」]+」）")
_LOC_TOKEN = re.compile(r"(?<![A-Za-z0-9])([PT]\d{3,4})(?![A-Za-z0-9])")
_PROBLEM_RE = re.compile(
    r"不一致|不符|矛盾|相差|少[0-9]|多出|仅见?于|仅[0-9]|唯一|未给出|未定义|未注明|未说明|"
    r"未列出|缺少|缺[0-9]|漏|误|应为|应改|错误|冲突|不闭合|对不上|不统一|重复|未闭合|"
    r"无对应|无任何|不能|无法|未列|混用|不规范|偏大|偏小|不足|未写|未标|未分|差约|高出|"
    r"低于|高于|大于|小于|不合|多一处|缺空格")
_ANCHOR_RE = re.compile(r"本处|本段|本句|本条|此处|该处|该段|表\d|同段|本表|本次|同句|本规程")
_INTERNAL_RE = re.compile(r"(?<![A-Za-z0-9])[PT]\d{3,4}(?![A-Za-z0-9])|(?<![A-Za-z0-9])I\d{4}(?![A-Za-z0-9])")


def _clean(s):
    return re.sub(r"[ \t\u3000]+", " ", str(s or "")).strip()


def _section_path(p):
    if not p:
        return ""
    sec = _clean(p.get("section"))
    if not sec:
        return ""
    return " / ".join(x for x in (_clean(part) for part in sec.split("/")) if x)


def _section_leaf(p):
    path = _section_path(p)
    if not path:
        return ""
    return [x.strip() for x in path.split("/") if x.strip()][-1]


def _table_label(t):
    if not t:
        return ""
    num = _clean(t.get("caption_num"))
    cap = _clean(t.get("caption"))
    cap = re.split(r"\s{2,}|单位[:：]", cap)[0].strip()
    if num and cap and not cap.startswith(num):
        return f"表{num} {cap}"
    if num:
        return f"表{num}"
    return cap


def loc_brief(loc, pm, tm):
    """把单个 P####/T### 定位转成简短的人类可读名（章节末级 / 表名）。"""
    loc = str(loc or "")
    if loc.startswith("T"):
        t = (tm or {}).get(loc) or {}
        return _table_label(t) or "表格"
    p = (pm or {}).get(loc)
    return _section_leaf(p) or "正文"


def location_text(locs, pm, tm, max_items=3):
    """定位列表 → 章节名（表格附“表X 表名”），不出现段落号。"""
    items, seen = [], set()
    for loc in locs or []:
        loc = str(loc)
        if loc.startswith("T"):
            t = (tm or {}).get(loc) or {}
            anchor = (pm or {}).get(t.get("para_idx_before") or "")
            sec = _section_path(anchor)
            tab = _table_label(t)
            txt = (sec + (f"（{tab}）" if tab else "")) if sec else tab
        else:
            txt = _section_path((pm or {}).get(loc)) or "正文"
        if txt and txt not in seen:
            seen.add(txt)
            items.append(txt)
    if not items:
        return "正文"
    if len(items) > max_items:
        return "；".join(items[:max_items]) + f" 等 {len(items)} 处"
    return "；".join(items)


def humanize_text(text, pm, tm):
    """清理批注正文里的内部说法：旧自动检查自述括号、段落号、箭头写法。"""
    s = str(text or "")
    s = _PAREN_OLD_AUTO.sub("", s)
    s = _PAREN_OLD_REQ.sub("", s)
    s = s.replace("；原汇总说明：", "；具体说明：").replace("->", "→")
    # Python 列表写法 ['#.#.#', '#.#.#-#'] → #.#.#、#.#.#-#
    s = re.sub(r"\[\s*(['\"][^]]*['\"])\s*\]",
               lambda m: "、".join(re.findall(r"['\"]([^'\"]+)['\"]", m.group(1))), s)
    s = re.sub(r"^缺(?=检查|对比|论证|复核|考证|一致性|分析|说明|依据|计算)", "缺少", s)
    if pm is not None:
        s = _LOC_TOKEN.sub(lambda m: loc_brief(m.group(1), pm, tm), s)
    return s


def friendly_title(name):
    title = _clean(name or "校审意见")
    title = title.replace("跨章事实卡一致性·", "跨章数据一致性：")
    title = title.replace("跨章事实卡一致性", "跨章数据一致性")
    title = title.replace("开放审查·", "开放审查：")
    return title


def _clip(s, limit):
    """压到字数预算内：优先在句号/分号/逗号边界收尾，保证末句可读。"""
    s = _clean(s)
    if len(s) <= limit:
        return s
    cut = s[:limit]
    floor = max(limit // 2, 1)
    for marks in ("。！？", "；", "，、："):
        for i in range(len(cut) - 1, floor - 1, -1):
            if cut[i] in marks:
                return cut[:i + 1].rstrip() + "…"
    return cut.rstrip(" ，、；：") + "…"


def _soften_loc_tokens(s, anchors=None):
    """短批注不出现内部段落号，也不堆一串“相应处”。

    主锚点段落叫“本处”，紧邻段叫“上一段/下一段”，其他被引段落叫“文中”；
    纯括注的段落号直接去掉，连续列举收成“文中相关处”。精确位置仍由批注锚点
    与报告里的全量定位承担。
    """
    anchors = [str(x) for x in (anchors or []) if str(x).startswith(("P", "T"))]
    anchor = anchors[0] if anchors else ""
    anchor_no = int(anchor[1:]) if anchor.startswith("P") and anchor[1:].isdigit() else None

    def ref(m):
        tok = m.group(1)
        if tok == anchor:
            return "本处"
        if anchor_no is not None and tok.startswith("P") and tok[1:].isdigit():
            no = int(tok[1:])
            if no == anchor_no + 1:
                return "下一段"
            if no == anchor_no - 1:
                return "上一段"
        return "文中"

    s = re.sub(r"[（(]\s*[PT]\d{3,4}(?:\s*[、,，;；/]\s*[PT]\d{3,4})*\s*[）)]", "", s)
    s = re.sub(r"[PT]\d{3,4}\s*[～~至-]\s*[PT]\d{3,4}", "文中相关处", s)
    s = _LOC_TOKEN.sub(ref, s)
    s = re.sub(r"文中(?:[、,，;；/和及与]\s*文中)+", "文中相关处", s)
    s = re.sub(r"本处(?:[、,，;；/和及与]\s*本处)+", "本处多处", s)
    s = re.sub(r"文中相关处[和及与、,，;；/]本处|本处[和及与、,，;；/]文中相关处", "文中相关处", s)
    s = re.sub(r"(?<=同部位)文中", "", s)
    s = s.replace("的文中", "的").replace("文中为", "为").replace("文中给出", "给出")
    s = s.replace("文中及", "同文及").replace(" 本处", "本处").replace("及 下一段", "及下一段")
    s = re.sub(r"[（(]\s*[、,，;；:：]*\s*[）)]", "", s)
    s = re.sub(r"\s+", " ", s).strip()
    s = re.sub(r"(?<=[\u4e00-\u9fff])\s+(?=[\u4e00-\u9fff])", "", s)
    return s


# ---------------------------------------------------------------------------
# 分句与要句提取（确定性兜底）
# ---------------------------------------------------------------------------
def _split_top(s, seps):
    """按顶层分隔符切分，不切引号/括号里的内容。"""
    out, cur, dq, dp = [], [], 0, 0
    for ch in str(s or ""):
        if ch == "“":
            dq += 1
        elif ch == "”":
            dq = max(0, dq - 1)
        elif ch in "（(［[":
            dp += 1
        elif ch in "）)］]":
            dp = max(0, dp - 1)
        if ch in seps and dq == 0 and dp == 0:
            if cur:
                out.append("".join(cur))
                cur = []
        else:
            cur.append(ch)
    if cur:
        out.append("".join(cur))
    return [x.strip() for x in out if x.strip()]


def _sentence_score(s):
    sc = 3 * len(_PROBLEM_RE.findall(s)) + 2 * min(len(re.findall(r"\d+(?:\.\d+)?", s)), 4)
    if _ANCHOR_RE.search(s):
        sc += 2
    if s.startswith(("若", "如", "对照", "另", "同时", "全文检索")):
        sc -= 2
    if re.search(r"疑为.*之误|误植|疑似", s):
        sc += 2
    return sc


def _compress_clause(s, budget):
    """从一句话里挑最要紧的分句拼到预算内；保留原顺序。"""
    s = _clean(s)
    s = re.sub(r"^[①②③④⑤⑥⑦⑧⑨⑩]+", "", s).strip()
    s = re.sub(r"^(?:但|而|却|且|另|又|同时|此外|因此|所以|可见|故|即|并|也|还)+", "", s).strip()
    s = s.strip("，、；： ")
    if len(s) <= budget:
        return s
    clauses = _split_top(s, "，")
    if not clauses:
        return _clip(s, budget)
    scores = []
    for c in clauses:
        sc = 3 * len(_PROBLEM_RE.findall(c)) + 2 * min(len(re.findall(r"\d+(?:\.\d+)?", c)), 4)
        if _ANCHOR_RE.search(c):
            sc += 2
        if c.startswith(("若", "如", "对照", "另", "同时")):
            sc -= 2
        scores.append(sc)
    order = sorted(range(len(clauses)), key=lambda i: (-scores[i], i))
    chosen, total = set(), 0
    for i in order:
        add = len(clauses[i]) + (1 if chosen else 0)
        if total + add <= budget:
            chosen.add(i)
            total += add
    if not chosen:
        return _clip(clauses[max(range(len(clauses)), key=lambda i: scores[i])], budget)
    lo, hi = min(chosen), max(chosen)
    span = clauses[lo:hi + 1]
    res = "，".join(span)
    if len(res) <= budget:
        return res
    res = "，".join(clauses[i] for i in sorted(chosen))
    return _clip(res, budget)


def _gist(detail, loc):
    """从 detail 找最像“问题本身”的一句，压进标题预算。"""
    d = str(detail or "")
    d = _soften_loc_tokens(humanize_text(d, None, None), loc)
    d = d.replace("本处按", "按").replace("本处", "本处")
    sents = _split_top(d, "。；\n")
    if not sents:
        return ""
    best, bs = "", -10 ** 9
    for i, s in enumerate(sents):
        sc = _sentence_score(s)
        if i == 0 and len(sents) > 1:
            sc -= 1
        if sc > bs:
            bs, best = sc, s
    return _compress_clause(best, TITLE_MAX)


def _fmt_num(v):
    if isinstance(v, float):
        if v.is_integer():
            return str(int(v))
        return ("%.6f" % v).rstrip("0").rstrip(".")
    return str(v)


def _fact_fallback(it):
    key = _clean(it.get("fact_key"))
    if not key:
        key = re.sub(r"^跨章事实卡一致性[·:：]", "", _clean(it.get("req_name")))
    fc = it.get("fact_conflict") or {}
    clusters = sorted(fc.get("clusters") or [], key=lambda c: -int(c.get("count") or 0))
    unit = _clean(fc.get("unit"))
    if clusters:
        vals = [f"{_fmt_num(c.get('value'))}{unit}" for c in clusters]
        if len(vals) == 2:
            title = f"{key}{vals[0]}与{vals[1]}不一致"
        else:
            title = f"{key}有{len(vals)}种取值（{vals[0]}等）"
        advice = f"请核实{key}并统一表述"
    else:
        m = re.search(r"出现\s*(\d+)\s*种取值", _clean(it.get("detail")))
        title = f"{key}有{m.group(1)}种取值" if m else (key or "指标取值不一致")
        advice = f"请核实{key or '取值'}并统一表述"
    return _clip(title, TITLE_MAX), _clip(advice, ADVICE_MAX)


def _short_advice(it, limit=ADVICE_MAX):
    """从 suggest 取第一条可执行动作，压进建议预算。"""
    raw = str(it.get("suggest") or "")
    raw = raw.replace("；未核实前保持原文，仅作批注。", "").replace("未核实前保持原文，仅作批注。", "")
    raw = re.sub(r"[（(]补在[：:][^）)]*[）)]", "", raw)
    s = _soften_loc_tokens(humanize_text(raw, None, None), it.get("loc"))
    # 开放审查：只取第一问 / 第一件要补的事
    m = re.search(r"需(?:进一步)?核实[：:]", s)
    if m:
        s = s[m.end():].strip()
        s = re.split(r"[；;]", s)[0].strip()
        s = re.sub(r"^(?:请)?核实[：:]?", "", s).strip()
        s = "核实" + s if s and not s.startswith("核实") else s
    m = re.search(r"需补充[：:]", s)
    if m:
        s = s[m.end():].strip()
        s = re.split(r"[；;]", s)[0].strip()
        s = re.sub(r"^请?补充[：:]?", "", s).strip()
        s = "补充" + s if s and not s.startswith("补充") else s
    s = s.strip("。；; ")
    if not s:
        return ""
    # 第一句（；/。）优先，其次按逗号/顿号拼到预算
    first = _split_top(s, "；;。")[0].strip() if _split_top(s, "；;。") else s
    if len(first) <= limit:
        return first
    parts = _split_top(first, "，、")
    out, total = [], 0
    for p in parts:
        if total + len(p) + (1 if out else 0) <= limit:
            out.append(p)
            total += len(p) + (1 if len(out) > 1 else 0)
        else:
            break
    if out:
        return "，".join(out)
    return _clip(first, limit)


def _fallback_brief(it, pm=None, tm=None):
    """没有 S7 提要时的确定性兜底：返回 (title, advice)，都压进预算。"""
    src = str(it.get("source") or "")
    if src == "facts":
        return _fact_fallback(it)
    req = _clean(it.get("req_name") or "")
    if src == "legacy42":
        title = friendly_title(req) or "校审意见"
        return _clip(title, TITLE_MAX), _short_advice(it)
    detail = str(it.get("detail") or "")
    if req and req not in GENERIC_REQ:
        title = _clip(friendly_title(req), TITLE_MAX)
    else:
        title = _gist(detail, it.get("loc"))
        if not title:
            title = _clean(req) or "请核实此处表述"
    advice = _short_advice(it)
    if not advice:
        advice = _short_advice({"suggest": detail, "loc": it.get("loc")})
    return _clip(title, TITLE_MAX), advice


def validate_brief(b):
    """校验一条批注提要；返回 (title, advice, errors[])。"""
    errs = []
    if not isinstance(b, dict):
        return "", "", ["不是对象"]
    title = _clean(b.get("title"))
    detail = _clean(b.get("detail"))
    advice = _clean(b.get("advice"))
    if not title:
        errs.append("缺 title")
    elif len(title) > TITLE_MAX:
        errs.append(f"title 超长 {len(title)}>{TITLE_MAX}")
    if not detail:
        errs.append("缺 detail（问题描述）")
    elif len(detail) > BRIEF_DETAIL_MAX:
        errs.append(f"detail 超长 {len(detail)}>{BRIEF_DETAIL_MAX}")
    if advice and len(advice) > ADVICE_MAX:
        errs.append(f"advice 超长 {len(advice)}>{ADVICE_MAX}")
    for name, val in (("title", title), ("detail", detail), ("advice", advice)):
        if "\n" in val or "\r" in val:
            errs.append(f"{name} 含换行")
        if _INTERNAL_RE.search(val):
            errs.append(f"{name} 含段落号/问题编号")
        if re.search(r"(?<![A-Za-z])E[1-4](?![0-9])", val) or re.search(r"\b(?:core|hydro|reservoir)\b", val):
            errs.append(f"{name} 含证据等级/检查包")
    return title, advice, errs


def issue_comment(it, pm=None, tm=None, brief=None):
    """普通校审意见批注（fix=comment）：一行要点、一段问题描述、一行建议。

    brief 来自 S7 批注提要（{'title','detail','advice'}）；没有时走确定性兜底（两行）。
    """
    sev = SEV_LABEL.get(str(it.get("sev") or "").upper())
    b = brief if isinstance(brief, dict) else it.get("comment_brief")
    title, detail, advice = "", "", ""
    if isinstance(b, dict):
        title = _clean(b.get("title"))
        detail = _clean(b.get("detail"))
        advice = _clean(b.get("advice"))
    if not title:
        title, fb_advice = _fallback_brief(it, pm, tm)
        advice = advice or fb_advice
    title = _clip(title, TITLE_MAX)
    if detail:
        detail = _clip(detail, BRIEF_DETAIL_MAX)
    if advice:
        advice = _clip(advice, ADVICE_MAX)
    lines = [f"【{sev}】{title}" if sev else f"【{title}】"]
    if detail:
        lines.append(detail)
    if advice:
        lines.append(f"建议：{advice}")
    return "\n".join(lines)
