# -*- coding: utf-8 -*-
"""build_issues.py — 把「旧 42 条 findings」「事实卡冲突」「计算复核失败」统一成一份问题单 issues.json。

输入（默认相对 _run/<name>/）：
  extract/doc.json, extract/meta.json, findings.json,
  facts/facts.json, facts/fact_conflicts.json, calc/calc_checks.json
输出：
  <out>/issues.json            统一问题单（报告与写回都只认它）
  <out>/issues_excluded.json   旧 42 条里无法在原文中定位的条目（隔离，不混入）
  <out>/issues_stats.json      计数

口径（开发方案 §5）：
  {id, pkg, req, req_name, sev, evi, loc, quote, detail, suggest, fix, source, ...}
  sev  A 强条/数据或结论错误  B 一致性冲突/计算偏差/引用错误  C 表述与体例  D 建议
  evi  E1 机器复算  E2 条文或对照表  E3 全文交叉  E4 模型判断
  fix  revise（自动修订）| comment（只批注）

用法：
  python scripts/issues/build_issues.py --run _run/anhui
  （或分别给 --extract --findings --facts --conflicts --calc --out）
"""
from __future__ import annotations

import argparse
import datetime as _dt
import difflib
import json
import re
import sys
from collections import Counter, OrderedDict
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

from fact_review import audit_coverage, load_fact_notes, review_conflicts

SUPSUB = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹₀₁₂₃₄₅₆₇₈₉", "01234567890123456789")

CAT_TO_PKG = {
    "强制性条文检查": "hydro",
    "常见设计问题检查": "hydro",
    "一致性检查": "core",
    "表格逻辑关系专项检查": "core",
    "语法表述检查": "core",
    "文字规范性检查": "core",
    "设计标准检查": "core",
    "法律法规检查": "core",
}
SEV_BY_PREFIX = {"mp": "A", "cons": "B", "tbl": "B", "ds": "B", "lr": "B", "ci": "B", "gram": "C", "std": "C"}
RULE_PKG = {"drainage_modulus": "hydro", "installed_capacity_groups": "hydro",
            "installed_capacity_uniform": "hydro", "component_sum_areas": "hydro"}
RULE_REQ = {"drainage_modulus": "calc_drainage_modulus",
            "installed_capacity_groups": "calc_installed_capacity",
            "installed_capacity_uniform": "calc_installed_capacity",
            "component_sum_areas": "calc_component_sum"}


# ----------------------------------------------------------------------------
# 文本归一与引文定位
# ----------------------------------------------------------------------------
def norm_map(s: str):
    """去空白 + 上下标数字归一，返回 (归一化串, 每个归一化字符在原串的下标)。"""
    out, idx = [], []
    for i, ch in enumerate(s or ""):
        c = ch.translate(SUPSUB)
        if c.isspace():
            continue
        out.append(c)
        idx.append(i)
    return "".join(out), idx


def norm(s: str) -> str:
    return norm_map(s)[0]


def find_span(text: str, quote: str):
    """在 text 中找 quote：精确优先，其次空白/上下标不敏感。返回 (start, end, how) 或 None。"""
    if not text or not quote:
        return None
    p = text.find(quote)
    if p >= 0:
        return p, p + len(quote), "exact"
    nt, nm = norm_map(text)
    nq = norm(quote)
    if not nq:
        return None
    p = nt.find(nq)
    if p >= 0:
        return nm[p], nm[p + len(nq) - 1] + 1, "norm"
    return None


def _clean_annot(s: str) -> str:
    """去掉引文里夹带的注释：'（P0112）'、'（4位有效数字>3）'、'（对照P0012）' 等。"""
    pat = r"[（(][^（）()]*?(?:P\d{3,4}|对照|位有效数字|有效数字|应为|→|相差|差\s*\d)[^（）()]*?[）)]"
    prev = None
    while prev != s:
        prev = s
        s = re.sub(pat, "", s)
    return s


def _candidates(quote: str):
    q = quote.strip()
    seen, out = set(), []

    def add(x):
        x = (x or "").strip().strip("“”\"'‘’")
        x = x.strip(" \t\r\n，,；;。、:：")
        if len(x) >= 4 and x not in seen:
            seen.add(x)
            out.append(x)

    add(q)
    add(_clean_annot(q))
    add(q.rstrip("。；，、;,"))
    chunks = re.split(r"[…⋯]+|\.{3,}", q)
    if len(chunks) > 1:
        for c in chunks:
            add(c)
            add(_clean_annot(c))
    for sep in ("；", ";", "。", "\n"):
        if sep in q:
            for c in q.split(sep):
                add(c)
                add(_clean_annot(c))
    if "：" in q:
        for c in q.split("："):
            add(c)
    # 括号注释去掉后常能匹配上，同时保留原文全串优先
    out.sort(key=len, reverse=True)
    return out


def repair_quote(quote: str, text: str):
    """在指定段落文本中为模型给出的引文找一段「文档里原样存在」的片段。
    返回 (actual_quote, how, start, end) 或 None。how ∈ exact|norm|segment|lcs。
    """
    if not quote or not text:
        return None
    got = find_span(text, quote)
    if got:
        a, b, how = got
        return text[a:b], how, a, b
    for c in _candidates(quote):
        got = find_span(text, c)
        if got:
            a, b, how = got
            return text[a:b], ("segment" if how == "exact" else "segment_norm"), a, b
    # 兜底：最长公共子串（只认足够长的片段，避免把常用短语误当引文）
    nq = norm(quote)
    nt, nm = norm_map(text)
    sm = difflib.SequenceMatcher(None, nq, nt, autojunk=False)
    m = sm.find_longest_match(0, len(nq), 0, len(nt))
    if m.size >= 10:
        a, b = nm[m.b], nm[m.b + m.size - 1] + 1
        return text[a:b], "lcs", a, b
    return None


def _docx_para_texts(docx_path: str):
    """按 apply_track_changes 的同一口径取每个顶层段落的 w:t 文本（含文本框）。"""
    try:
        from docx import Document
    except Exception as e:  # pragma: no cover
        print(f"[build_issues] 无法导入 python-docx，跳过文本框文本：{e}")
        return []
    W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    doc = Document(docx_path)
    out = []
    for p in [c for c in doc.element.body if c.tag == W + "p"]:
        out.append("".join(t.text or "" for t in p.findall(".//" + W + "t")))
    return out


def _caption_fmt(t: str, ch: str):
    """题注编号的抽象格式，如 '图2.3-10 …' → '#.#-##'，'表3.3.1.1 …' → '#.#.#.#'。"""
    m = re.match(rf"^\s*{ch}\s*([0-9][0-9.\-–—．]*[0-9])", t or "")
    if not m:
        return None
    return re.sub(r"\d", "#", m.group(1)).replace("．", ".").replace("–", "-").replace("—", "-")


def _summary_caption_issue(doc, loc_raw: str, original: str):
    """旧 gram_007 的两条问题是「全文档图表编号格式」汇总，本无单一原文。
    取文档中一个少数格式题注作引文样例（可在文档中逐字查到），其余汇总信息进 detail。"""
    if not ("编号" in loc_raw and ("图" in loc_raw or "表" in loc_raw)):
        return None
    ch = "图" if "图" in loc_raw else "表"
    caps = []
    for p in doc.get("paragraphs", []):
        t = (p.get("text") or "").strip()
        f = _caption_fmt(t, ch)
        if f:
            caps.append((p["pid"], t, f))
    if not caps:
        return None
    cnt = Counter(c[2] for c in caps)
    maj = cnt.most_common(1)[0][0]
    ex = [c for c in caps if c[2] != maj] or caps
    pid, txt, fmt = ex[0]
    return {"pid": pid, "text": txt, "fmt": fmt, "majority": maj, "n": len(caps),
            "fmts": dict(cnt), "ch": ch}


def _table_caption_hit(doc, original: str):
    """「【表047】寿西湖排涝站…安全鉴定结论表（位于…小节）」 → (T047, 题注文字) 或 None。"""
    mt = re.match(r"^\s*【表\s*(\d{2,3})】\s*(.+)$", original or "")
    if not mt:
        return None
    tid = f"T{int(mt.group(1)):03d}"
    title = re.split(r"[（(]\s*位于", mt.group(2))[0].strip()
    tb = {t.get("tid"): t for t in doc.get("tables", [])}.get(tid)
    if tb and title and title in (tb.get("caption") or ""):
        return tid, title
    return None


# ----------------------------------------------------------------------------
# 三类问题的归一
# ----------------------------------------------------------------------------
def legacy_issues(findings, doc, raw_texts):
    """旧 42 条 findings → 统一条目。返回 (issues, excluded)。"""
    paras = {p["pid"]: p for p in doc["paragraphs"]}
    out, excluded = [], []
    seq = 0
    for group in findings:
        # 语义回收组（semantic_collect.py 追加）不回灌旧 42 条口径：否则重跑 build_issues
        # 会把语义条目错当 legacy42 二次编号。收集器在本脚本之后重新并入。
        if isinstance(group, dict) and (group.get("_source") == "semantic" or group.get("source") == "semantic"):
            continue
        for r in group.get("results", []):
            rid = r.get("id", "")
            rname = r.get("name", "")
            cat = group.get("category", "")
            pkg = CAT_TO_PKG.get(cat, "core")
            sev = SEV_BY_PREFIX.get(rid.split("_")[0], "C")
            src = r.get("_source", "subagent")
            evi = "E1" if src == "deterministic" else "E4"
            for it in r.get("issues", []) or []:
                seq += 1
                loc_raw = str(it.get("loc", "") or "").strip()
                original = str(it.get("original", "") or "").strip()
                itype = str(it.get("type", "") or "").strip()
                suggestion = str(it.get("suggestion", "") or "").strip()
                # loc 形如 "P0112（对照P0012、P0117）" → 取第一个 P 号
                m = re.search(r"P\d{3,4}", loc_raw)
                loc = m.group(0) if m else loc_raw
                if loc not in paras:
                    summ = _summary_caption_issue(doc, loc_raw, original)
                    if summ:
                        out.append({
                            "pkg": pkg, "req": rid, "req_name": rname, "sev": sev, "evi": evi,
                            "loc": [summ["pid"]], "quote": summ["text"],
                            "detail": (itype or "校审发现问题") +
                                      f"（原 42 条检查「{rname}」；旧自动检查汇总型问题，"
                                      f"引文取文档中 {summ['fmt']} 格式的一例{summ['ch']}题注；"
                                      f"共 {summ['n']} 个{summ['ch']}题注、{len(summ['fmts'])} 种编号格式，"
                                      f"主流为 {summ['majority']}）"
                                      + (f"；原汇总说明：{original[:300]}" if original else ""),
                            "suggest": suggestion or "统一图表编号格式。",
                            "fix": "comment", "source": "legacy42",
                            "legacy_type": itype, "legacy_conclusion": r.get("conclusion", ""),
                            "legacy_source": src, "quote_repair": "summary_example",
                            "scope": "document_summary", "legacy_original": original,
                        })
                        continue
                    excluded.append({
                        "source": "legacy42", "req": rid, "req_name": rname, "loc_raw": loc_raw,
                        "quote_original": original, "type": itype, "suggestion": suggestion,
                        "reason": "非段落定位（图/表编号或缺段落号），无法在 doc.json 段落中核验原文",
                    })
                    continue
                text = paras[loc].get("text", "") or ""
                tc = _table_caption_hit(doc, original) if not text else None
                if tc:
                    tid, title = tc
                    out.append({
                        "pkg": pkg, "req": rid, "req_name": rname, "sev": sev, "evi": evi,
                        "loc": [tid], "loc_kind": "table", "quote": title,
                        "detail": (itype or "校审发现问题") +
                                  f"（原 42 条检查「{rname}」；原定位 {loc_raw} 为表前空段，"
                                  f"锚定表 {tid} 的题注）",
                        "suggest": suggestion or "核对表题与表格内容后重新命名。",
                        "fix": "comment", "source": "legacy42",
                        "legacy_type": itype, "legacy_conclusion": r.get("conclusion", ""),
                        "legacy_source": src, "quote_repair": "table_caption",
                        "legacy_loc": loc_raw, "legacy_original": original,
                    })
                    continue
                hit = repair_quote(original, text)
                used_loc = loc
                how = None
                if not hit:
                    # 文本框等：用 docx 的 raw w:t 文本
                    if not text and loc in paras:
                        ix = int(paras[loc].get("ix", loc[1:]))
                        if ix < len(raw_texts) and raw_texts[ix]:
                            hit = repair_quote(original, raw_texts[ix])
                            if hit:
                                how = "textbox"
                if not hit:
                    # 末路：到全文（其他段落）里找最匹配的一段，命中则改挂 loc
                    best = None
                    for c in _candidates(original)[:6]:
                        for pid, p in paras.items():
                            if pid == loc:
                                continue
                            t = p.get("text", "") or ""
                            if not t:
                                continue
                            g = find_span(t, c)
                            if g:
                                cand = (g[1] - g[0], pid, g, c)
                                if best is None or cand[0] > best[0]:
                                    best = cand
                        if best and best[0] >= 8:
                            break
                    if best and best[0] >= 8:
                        _, used_loc, (a, b, h), c = best
                        hit = (paras[used_loc]["text"][a:b], "relocated", a, b)
                        how = "relocated"
                if not hit:
                    excluded.append({
                        "source": "legacy42", "req": rid, "req_name": rname, "loc_raw": loc_raw,
                        "quote_original": original, "type": itype, "suggestion": suggestion,
                        "reason": "原文片段在指定位及全文段落中均无法定位（模型转述/摘要，非原文）",
                    })
                    continue
                actual, hm, a, b = hit[:4]
                if how is None:
                    how = "textbox" if hm == "textbox" else ("exact" if actual == original else "repaired")
                # 对于 relocated，loc 已改挂，不保留原 loc
                out.append({
                    "pkg": pkg, "req": rid, "req_name": rname, "sev": sev, "evi": evi,
                    "loc": [used_loc], "quote": actual, "legacy_loc": loc_raw,
                    "detail": (itype or "校审发现问题") + f"（原 42 条检查「{rname}」）",
                    "suggest": suggestion or "请结合上下文核实修改。",
                    "fix": "comment", "source": "legacy42",
                    "legacy_type": itype,
                    "legacy_conclusion": r.get("conclusion", ""),
                    "legacy_source": src,
                    "quote_repair": how,
                    **({"loc_kind": "textbox", "quote_scope": "textbox"} if how == "textbox" else {}),
                    **({"legacy_original": original} if original != actual else {}),
                })
    return out, excluded


def _fmt(v):
    try:
        d = Decimal(str(v))
        if d == d.to_integral():
            return str(int(d))
        return format(d.normalize(), "f")
    except Exception:
        return str(v)


def _num_before_after(stated_raw: str, expected, tol: float | None):
    """由文中的数字字面量（带小数位数）和期望值，生成建议的新字面量。"""
    m = re.fullmatch(r"\d+(?:\.\d+)?", stated_raw)
    if not m:
        return None
    dec = len(stated_raw.split(".", 1)[1]) if "." in stated_raw else 0
    q = Decimal(1).scaleb(-dec)
    try:
        nv = Decimal(str(expected)).quantize(q, rounding=ROUND_HALF_UP)
    except Exception:
        return None
    s = format(nv, "f")
    # 若期望值与 revise 后差异超出容差，不自动修订
    if tol is not None and abs(float(nv) - float(expected)) > tol + 1e-12:
        return None
    return s


def _table_cell(t, m):
    """表格提及 → 单元格文本（供引文核对）。"""
    if not t or not m:
        return ""
    try:
        return str((t.get("grid") or [])[int(m.get("row"))][int(m.get("col"))] or "").strip()
    except Exception:
        return ""


def _table_ctx(m):
    m = m or {}
    return f"行 {m.get('rowlabel') or m.get('row')}，列 {m.get('colheader') or m.get('col')}"


def fact_issues(facts, conflicts, doc, review=None):
    """事实卡冲突 → 统一条目。多数派明确且 policy=revise_if_majority 的少数派进修订，其余批注。

    返回 (issues, dropped, cleared)。S4-facts 复核为「口径不同/不成立」的冲突
    撤下所有 facts 条目（转报告口径说明）；其余合法复核追加到 detail。
    定位在表格的冲突不静默丢弃：表格单元格不做段落修订，降级为批注。
    """
    paras = {p["pid"]: p for p in doc["paragraphs"]}
    tables = {t.get("tid"): t for t in (doc.get("tables") or []) if t.get("tid")}
    by_key = {f.get("key"): f for f in facts}
    out = []
    dropped = []
    for cf in conflicts:
        key = cf.get("key", "")
        unit = cf.get("unit", "") or ""
        f = by_key.get(key, {})
        mentions = f.get("mentions", []) or []
        clusters = cf.get("clusters", []) or []
        summ = cf.get("summary") or (
            f"事实卡「{key}」出现 {len(clusters)} 种取值：" +
            "；".join(f"{_fmt(c.get('value'))}{unit}（{c.get('count')} 处：" +
                     "、".join(str(x) for x in c.get("locs", [])) + "）" for c in clusters))
        majority = cf.get("majority_value")
        is_majority = (cf.get("status") == "conflict_majority" and majority is not None
                       and cf.get("policy") == "revise_if_majority"
                       and cf.get("majority_count", 0) >= 2
                       and cf.get("majority_count", 0) > cf.get("total", 0) / 2)
        maj_cluster = next((c for c in clusters if c.get("value") == majority), None) if is_majority else None
        if is_majority:
            # 每个少数派提及 → 一条修订 issue（同段多值时合并）
            for c in clusters:
                if c.get("value") == majority:
                    continue
                for loc in c.get("locs", []):
                    text = paras.get(loc, {}).get("text", "") or ""
                    m = next((x for x in mentions if x.get("loc") == loc and x.get("value") == c.get("value")), None)
                    quote_src = (m or {}).get("text") or (m or {}).get("raw") or ""
                    if str(loc).startswith("T"):
                        # 少数派在表格单元格里：表格不走段落修订，降级为批注，冲突不丢
                        out.append({
                            "pkg": "core", "req": "fact_consistency",
                            "req_name": f"跨章事实卡一致性·{key}", "sev": "B", "evi": "E3",
                            "loc": [loc], "quote": _table_cell(tables.get(loc), m) or quote_src,
                            "detail": f"{summ}。少数派在表格 {loc}（{_table_ctx(m)}），表格单元格不自动修订，请核实。",
                            "suggest": f"核实表格 {loc} 的取值口径；与正文多数表述不一致时统一。",
                            "fix": "comment", "source": "facts", "fact_key": key,
                            "fact_conflict": {"status": cf.get("status"), "unit": unit, "majority": majority,
                                              "clusters": [{"value": x.get("value"), "count": x.get("count"),
                                                            "locs": x.get("locs", [])} for x in clusters]},
                        })
                        continue
                    hit = repair_quote(quote_src, text)
                    if not hit:
                        hit = repair_quote(str(c.get("value")) + unit, text)
                    if not hit:
                        dropped.append({"key": key, "loc": loc, "reason": "少数派引文在段落中回扫不到"})
                        continue
                    actual, hm, a, b = hit[:4]
                    before_raw = str((m or {}).get("rawnum") or _fmt(c.get("value")))
                    if before_raw not in actual and str(c.get("value")) not in actual:
                        # 引文里没有该数字字面量（如引文只是半句），退回数字本身作片段
                        if before_raw in text:
                            actual, a, b = before_raw, text.find(before_raw), text.find(before_raw) + len(before_raw)
                        else:
                            dropped.append({"key": key, "loc": loc, "reason": "少数派数字字面量不在段落中"})
                            continue
                    after_raw = _fmt(majority)
                    # 用多数派簇原文的写法（保留小数位）
                    if maj_cluster and maj_cluster.get("raw"):
                        after_raw = str(maj_cluster["raw"])
                    new_text = text[:a] + actual.replace(before_raw, after_raw, 1) + text[b:]
                    out.append({
                        "pkg": "core", "req": "fact_consistency",
                        "req_name": f"跨章事实卡一致性·{key}", "sev": "B", "evi": "E3",
                        "loc": [loc], "quote": actual,
                        "detail": f"{summ}。多数派明确（{cf.get('majority_count')}/{cf.get('total')}），按多数派修订。",
                        "suggest": f"将 {loc} 的「{before_raw}{unit}」改为「{after_raw}{unit}」，与多数表述一致。",
                        "fix": "revise", "source": "facts", "fact_key": key,
                        "revision": {
                            "para": loc, "para_index": int(paras[loc]["ix"]),
                            "before": before_raw, "after": after_raw,
                            "before_context": actual,
                            "after_context": actual.replace(before_raw, after_raw, 1),
                            "new_para_text": new_text,
                            "basis": {
                                "type": "fact_majority", "fact": key, "unit": unit,
                                "majority": majority, "majority_count": cf.get("majority_count"),
                                "total": cf.get("total"),
                                "support_locs": (maj_cluster or {}).get("locs", []),
                                "majority_approx_only": bool(
                                    maj_cluster and maj_cluster.get("approx")
                                    and maj_cluster["approx"] >= maj_cluster.get("count", 0)),
                                "clusters": [{"value": c.get("value"), "count": c.get("count"), "locs": c.get("locs", [])} for c in clusters],
                            },
                        },
                    })
            continue
        # 无多数派 / 其他状态：一条冲突一条批注，展示各簇及位置
        locs = []
        for c in clusters:
            for x in c.get("locs", []):
                if x not in locs:
                    locs.append(x)
        if not locs:
            dropped.append({"key": key, "loc": None, "reason": "冲突没有定位"})
            continue
        # 引文锚点：优先取段落定位；全是表格时取单元格文本（冲突不因定位在表格而丢）
        actual = ""
        for x in locs:
            if str(x).startswith("T"):
                continue
            t = paras.get(x, {}).get("text", "") or ""
            m0 = next((mm for mm in mentions if mm.get("loc") == x), None)
            qsrc = (m0 or {}).get("text") or (m0 or {}).get("raw") or ""
            hit = repair_quote(qsrc, t)
            if hit:
                actual = hit[0]
                break
        if not actual:
            x = locs[0]
            m0 = next((mm for mm in mentions if mm.get("loc") == x), None)
            actual = _table_cell(tables.get(x), m0) or str((m0 or {}).get("raw") or "")
            if not actual:
                dropped.append({"key": key, "loc": x, "reason": "冲突引文在段落与表格中均回扫不到"})
                continue
        vals_desc = "；".join(
            f"{_fmt(c.get('value'))}{unit}：{'、'.join(c.get('locs', []))}（{c.get('count')} 处）" for c in clusters)
        clear_majority = (majority is not None and cf.get("majority_count", 0) >= 2
                          and cf.get("majority_count", 0) > cf.get("total", 0) / 2)
        if clear_majority and not is_majority:
            detail_tail = (f"{summ}。多数派明确（{cf.get('majority_count')}/{cf.get('total')}），"
                           f"但该字段策略为仅批注，不自动修订。取值分布——{vals_desc}")
        else:
            detail_tail = f"{summ}。无明确多数派，不自动修订，请核实统一。取值分布——{vals_desc}"
        out.append({
            "pkg": "core", "req": "fact_consistency",
            "req_name": f"跨章事实卡一致性·{key}", "sev": "B", "evi": "E3",
            "loc": locs, "quote": actual,
            "detail": detail_tail,
            "suggest": f"核实 {key} 的权威取值并统一各章表述；未核实前保持原文，仅作批注。",
            "fix": "comment", "source": "facts", "fact_key": key,
            "fact_conflict": {"status": cf.get("status"), "unit": unit,
                              "clusters": [{"value": c.get("value"), "count": c.get("count"), "locs": c.get("locs", [])} for c in clusters]},
        })
    decisions = (review or {}).get("decisions") or {}
    cleared = []
    if decisions:
        removed_by_key = {}
        for it in out:
            k = str(it.get("fact_key") or "")
            if k in decisions and decisions[k].get("action") == "clear":
                removed_by_key.setdefault(k, []).append(it)
        kept = []
        for it in out:
            k = str(it.get("fact_key") or "")
            d = decisions.get(k)
            if not d:
                kept.append(it)
                continue
            if d.get("action") == "clear":
                continue
            note = (f" S4 事实卡复核（{d.get('judgement')}）：{d.get('rationale')}"
                    f"（依据：{'、'.join(d.get('evidence_locs') or [])}）")
            it["detail"] = str(it.get("detail") or "").rstrip() + note
            it["fact_review"] = {
                "judgement": d.get("judgement"), "rationale": d.get("rationale"),
                "evidence_locs": d.get("evidence_locs") or [],
                "task_id": d.get("task_id"), "file": d.get("file"),
            }
            kept.append(it)
        for k, d in decisions.items():
            if d.get("action") != "clear":
                continue
            gone = removed_by_key.get(k, [])
            c = dict(d)
            c["removed_count"] = len(gone)
            c["removed_issues"] = [{
                "loc": it.get("loc"), "fix": it.get("fix"), "sev": it.get("sev"),
                "req_name": it.get("req_name"), "quote": it.get("quote"),
            } for it in gone]
            cleared.append(c)
        out = kept
    return out, dropped, cleared


def _lit_present(text, raw):
    return bool(re.search(r"(?<![\d.])" + re.escape(raw) + r"(?![\d.])", text or ""))


def _verify_proposition(c, text, paras):
    """模型计算命题回扫：stated 必须在该段出现；每个带定位的输入值必须能在其定位处找到。
    回扫不到就不入单——模型给的数字不能不经核对变成 E1 问题。"""
    problems = []
    stated = c.get("stated")
    if not isinstance(stated, (int, float)):
        problems.append("命题没有 stated")
    elif not _lit_present(text, _fmt(stated)):
        problems.append(f"stated {_fmt(stated)} 在 {((c.get('loc') or [''])[0])} 回扫不到")
    for x in (c.get("inputs") or []):
        iloc, ival = x.get("loc"), x.get("value")
        if not iloc or ival is None:
            problems.append(f"输入 {x.get('name')} 缺定位或值")
            continue
        itext = (paras.get(str(iloc), {}) or {}).get("text", "") or ""
        if not _lit_present(itext, _fmt(ival)):
            problems.append(f"输入 {x.get('name')}={_fmt(ival)} 在 {iloc} 回扫不到")
    return problems


def calc_issues(calc_checks, doc):
    """计算复核 status=fail → issues。能单点、唯一、可复算的给 revise，否则 comment。"""
    paras = {p["pid"]: p for p in doc["paragraphs"]}
    out, downgraded, unverified = [], [], []
    for c in calc_checks:
        if c.get("status") != "fail":
            continue
        rule = c.get("rule", "")
        loc = (c.get("loc") or [None])[0]
        if not loc or loc not in paras:
            continue
        text = paras[loc].get("text", "") or ""
        quote = c.get("quote", "") or ""
        if c.get("source") == "calc_proposition":
            problems = _verify_proposition(c, text, paras)
            if problems:
                unverified.append({"calc_id": c.get("id"), "loc": loc,
                                   "reason": "命题未通过回扫：" + "；".join(problems)})
                continue
        hit = repair_quote(quote, text) if quote else None
        actual = hit[0] if hit else ""
        stated = c.get("stated")
        expected = c.get("expected")
        before_raw = None
        after_raw = None
        if isinstance(stated, (int, float)) and isinstance(expected, (int, float)):
            sr = _fmt(stated)
            # 先找文中形如 0.88 / 1280 的字面量；加数字边界，避免 1280 命中 12800、0.88 命中 10.88
            pat = r"(?<![\d.])" + re.escape(sr) + r"(?![\d.])"
            ms = list(re.finditer(pat, text))
            if len(ms) == 1:
                before_raw = ms[0].group(0)
                after_raw = _num_before_after(before_raw, expected, c.get("tolerance"))
        rev = None
        if before_raw and after_raw and before_raw != after_raw and len(ms) == 1:
            rev = {
                "para": loc, "para_index": int(paras[loc]["ix"]),
                "before": before_raw, "after": after_raw,
                "before_context": actual or text[max(0, text.find(before_raw) - 15): text.find(before_raw) + len(before_raw) + 15],
                "after_context": (actual or "").replace(before_raw, after_raw, 1),
                "new_para_text": text.replace(before_raw, after_raw, 1),
                "basis": {
                    "type": "calc", "calc_id": c.get("id"), "rule": rule, "rule_name": c.get("rule_name"),
                    "formula": c.get("formula"), "expression": c.get("expression"),
                    "inputs": c.get("inputs", []), "stated": stated, "expected": expected,
                    "unit": c.get("unit"), "tolerance": c.get("tolerance"),
                    "deviation": c.get("deviation"), "deviation_rel": c.get("deviation_rel"),
                    "subject": c.get("subject", ""),
                },
            }
            fix = "revise"
        else:
            fix = "comment"
            if before_raw:
                downgraded.append({"calc_id": c.get("id"), "loc": loc,
                                   "reason": "数字不唯一/无法给出同精度修订/非数字型偏差"})
        out.append({
            "pkg": RULE_PKG.get(rule, "hydro"),
            "req": RULE_REQ.get(rule, "calc_" + rule),
            "req_name": c.get("rule_name", rule), "sev": "B", "evi": "E1",
            "loc": [loc], "quote": actual or quote,
            "detail": "计算复核不通过：" + (c.get("detail") or c.get("expression") or ""),
            "suggest": (f"按所给公式与输入复算，{c.get('subject') or '该处'}的 {before_raw} 应为 {after_raw}（{c.get('formula')}）；已按复算值修订并挂依据批注，若输入本身有误请改源数据。"
                        if rev and before_raw else
                        f"请核对公式与输入：{c.get('expression', '')}"),
            "fix": fix, "source": "calc", "calc_id": c.get("id"),
            **({"revision": rev} if rev else {}),
        })
    return out, downgraded, unverified


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", default="", help="run 目录（默认用此目录下的 extract/facts/calc/findings）")
    ap.add_argument("--extract", default="")
    ap.add_argument("--findings", default="")
    ap.add_argument("--facts", default="")
    ap.add_argument("--conflicts", default="")
    ap.add_argument("--calc", default="")
    ap.add_argument("--out", default="")
    a = ap.parse_args()
    run = Path(a.run) if a.run else None
    ext = Path(a.extract) if a.extract else (run / "extract" if run else None)
    if ext is None:
        ap.error("需要 --run 或 --extract")
    out_dir = Path(a.out) if a.out else (run or ext.parent)
    facts_dir = run / "facts" if run else ext.parent / "facts"
    calc_dir = run / "calc" if run else ext.parent / "calc"
    findings_path = Path(a.findings) if a.findings else ((run / "findings.json") if run else None)
    facts_path = Path(a.facts) if a.facts else facts_dir / "facts.json"
    conf_path = Path(a.conflicts) if a.conflicts else facts_dir / "fact_conflicts.json"
    calc_path = Path(a.calc) if a.calc else calc_dir / "calc_checks.json"

    doc = json.loads((ext / "doc.json").read_text(encoding="utf-8"))
    meta = json.loads((ext / "meta.json").read_text(encoding="utf-8"))
    docx_path = meta.get("docx_path", "")
    raw_texts = _docx_para_texts(docx_path) if docx_path and Path(docx_path).exists() else []
    findings = json.loads(findings_path.read_text(encoding="utf-8")) if findings_path and findings_path.exists() else []
    facts = json.loads(facts_path.read_text(encoding="utf-8")) if facts_path.exists() else []
    conflicts = json.loads(conf_path.read_text(encoding="utf-8")) if conf_path.exists() else []
    calc = json.loads(calc_path.read_text(encoding="utf-8")) if calc_path.exists() else []

    leg, excluded = legacy_issues(findings, doc, raw_texts)
    notes = load_fact_notes(out_dir / "tasks" / "out")
    f_review = review_conflicts(notes, conflicts, doc)
    f_iss, f_dropped, f_cleared = fact_issues(facts, conflicts, doc, review=f_review)
    c_iss, down, c_unverified = calc_issues(calc, doc)
    if f_dropped:
        print(f"[build_issues] 警告：{len(f_dropped)} 条事实冲突未能生成条目（定位或引文回扫不到），详见 issues_stats.json")
    if c_unverified:
        print(f"[build_issues] 警告：{len(c_unverified)} 条计算命题未通过回扫，未入问题单，详见 issues_stats.json")
    if f_cleared:
        _nclr = sum(int(c.get("removed_count") or 0) for c in f_cleared)
        print(f"[build_issues] S4 事实卡复核撤单 {len(f_cleared)} 个冲突 / {_nclr} 条问题（转为报告口径说明）："
              + "、".join(str(c.get("key")) for c in f_cleared))
    if f_review.get("invalid"):
        print(f"[build_issues] 警告：{len(f_review['invalid'])} 条 S4 事实卡复核字段未通过校验，未采用、冲突保留")

    all_iss = leg + f_iss + c_iss
    out_dir.mkdir(parents=True, exist_ok=True)
    for i, it in enumerate(all_iss, 1):
        it["id"] = f"I{i:04d}"
    # ---- P0：数字自动修订三条语义检验（失败 → comment + 三种修法）----
    guard_report = None
    try:
        from numeric_guard import apply_guard
        _cfg_p = (run / "run_config.json") if run else None
        _area = "两湖"
        if _cfg_p and _cfg_p.exists():
            try:
                _area = str(json.loads(_cfg_p.read_text(encoding="utf-8")).get("fact_area") or "两湖")
            except Exception:
                pass
        _pkgs = "hydro"
        if _cfg_p and _cfg_p.exists():
            try:
                _pkgs = ",".join(p for p in (json.loads(_cfg_p.read_text(encoding="utf-8")).get("packages") or ["hydro"])
                                 if (Path(__file__).resolve().parents[2] / "packages" / p / "fact_fields.json").exists()) or "hydro"
            except Exception:
                pass
        guard_report = apply_guard(all_iss, doc, pkg=_pkgs, area=_area)
        (out_dir / "numeric_guard_report.json").write_text(
            json.dumps(guard_report, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"[build_issues] 数字修订三检验：候选 {guard_report['evaluated']} → "
              f"保留 revise {guard_report['passed']}，降级 comment {guard_report['downgraded']}")
        for gi in guard_report.get("items", []):
            print(f"   - {gi.get('loc')} {gi.get('before')}→{gi.get('after')}: "
                  f"{'保留' if gi.get('passed') else '降级'} | " + "；".join(gi.get("reasons") or [])[:500])
    except Exception as e:  # 不让 guard 依赖错误吞掉问题单，但必须显式记录
        print(f"[build_issues] ERROR numeric_guard 失败: {e}")
        raise

    coverage = audit_coverage(conflicts, all_iss, f_review)
    f_counts = dict(f_review.get("counts") or {})
    f_counts["cleared_issues"] = sum(int(c.get("removed_count") or 0) for c in f_cleared)
    f_counts["missing_coverage"] = len(coverage["missing"])
    f_counts["inconsistent_coverage"] = len(coverage["inconsistent"])
    result_doc = dict(f_review)
    result_doc["clearances"] = f_cleared
    result_doc.update({"schema": "dr-dr/fact-review-result@1",
                       "generated_at": _dt.datetime.now().isoformat(timespec="seconds"),
                       "counts": f_counts, "coverage": coverage})
    (out_dir / "fact_review_result.json").write_text(
        json.dumps(result_doc, ensure_ascii=False, indent=1), encoding="utf-8")
    if coverage["missing"] or coverage["inconsistent"]:
        print(f"[build_issues] 警告：事实冲突去向核对 missing={len(coverage['missing'])} "
              f"inconsistent={len(coverage['inconsistent'])}，详见 fact_review_result.json")

    for i, it in enumerate(all_iss, 1):
        # 字段顺序固定，便于人读
        order = ["id", "pkg", "req", "req_name", "sev", "evi", "loc", "quote", "detail",
                 "suggest", "fix", "source", "revision", "revision_candidate", "numeric_guard"]
        n = OrderedDict()
        for k in order:
            if k in it:
                n[k] = it[k]
        for k in it:
            if k not in n:
                n[k] = it[k]
        all_iss[i - 1] = n

    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "issues.json").write_text(json.dumps(all_iss, ensure_ascii=False, indent=1), encoding="utf-8")
    (out_dir / "issues_excluded.json").write_text(json.dumps(excluded, ensure_ascii=False, indent=1), encoding="utf-8")
    stats = {
        "total": len(all_iss),
        "by_source": dict(Counter(x["source"] for x in all_iss)),
        "by_sev": dict(Counter(x["sev"] for x in all_iss)),
        "by_pkg": dict(Counter(x["pkg"] for x in all_iss)),
        "by_fix": dict(Counter(x["fix"] for x in all_iss)),
        "revise_by_source": dict(Counter(x["source"] for x in all_iss if x["fix"] == "revise")),
        "legacy_original": sum(1 for it in leg),
        "legacy_excluded": len(excluded),
        "legacy_repaired": sum(1 for it in leg if it.get("quote_repair") not in ("exact",)),
        "legacy_relocated": sum(1 for it in leg if it.get("quote_repair") == "relocated"),
        "fact_issues": len(f_iss), "calc_issues": len(c_iss),
        "fact_conflicts": len(conflicts), "fact_conflicts_dropped": f_dropped,
        "fact_review": {"reviewed_fields": f_counts.get("reviewed_fields", 0),
                        "cleared_conflicts": f_counts.get("clear", 0),
                        "annotated_conflicts": f_counts.get("annotate", 0),
                        "cleared_issues": f_counts.get("cleared_issues", 0),
                        "invalid_fields": f_counts.get("invalid", 0),
                        "missing_coverage": f_counts.get("missing_coverage", 0),
                        "inconsistent_coverage": f_counts.get("inconsistent_coverage", 0)},
        "calc_downgraded": down, "calc_unverified": c_unverified,
        "numeric_guard": ({"evaluated": guard_report["evaluated"], "passed": guard_report["passed"],
                           "downgraded": guard_report["downgraded"]} if guard_report else {}),
    }
    (out_dir / "issues_stats.json").write_text(json.dumps(stats, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"[build_issues] 问题单 {len(all_iss)} 条：{stats['by_source']}；严重度 {stats['by_sev']}；处置 {stats['by_fix']}")
    print(f"[build_issues] 旧42条原始 {len(leg)} 条（修复引文 {stats['legacy_repaired']}，改挂loc {stats['legacy_relocated']}），"
          f"无法定位被隔离 {len(excluded)} 条 → issues_excluded.json")
    print(f"[build_issues] 修订 {stats['by_fix'].get('revise', 0)} 条：{stats['revise_by_source']}")
    if excluded:
        for e in excluded[:10]:
            print("   [隔离]", e["req"], e["loc_raw"], "|", e["quote_original"][:60])
    print(f"[build_issues] → {out_dir / 'issues.json'}")


if __name__ == "__main__":
    main()
