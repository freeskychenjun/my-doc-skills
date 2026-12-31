# -*- coding: utf-8 -*-
"""单位/数量级确定性检查（语义优先、机器补漏）。

只做两类可由原文直接证实的判断，不猜正确值：
1. 同值异单位：同一量纲、同一数值写法在正文多次出现，却带换算系数不同的单位；
   以多数写法折算，标出少数写法的位置并给出倍数差（不把多数写法当真值）。
2. 分量超总量：同一句“总量 X，其中分项 Y”折算到同一基准单位后 Y > X；
   分项不可能大于整体，先由机器拦下再交由语义复核。

结果写 <run>/unit_consistency.json，未被既有问题覆盖的异常按条补入 issues.json。
遇到已有语义条目覆盖时只记 covered，不重复占号、不抢语义条目的等级。
"""
from __future__ import annotations

import json
import re
from collections import OrderedDict
from decimal import Decimal, InvalidOperation
from pathlib import Path

from .numeric_units import UNITS, UNIT_ALT, collect

SOURCE = "unit_consistency"
REQ_ID = "unit_001"
REQ_NAME = "单位一致性检查"
REPORT_NAME = "unit_consistency.json"
SCALE_CLASSES = {"volume", "area", "flow", "power", "money", "population", "length"}
NUM_RE = r"(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)"
WHOLE_RE = re.compile(
    r"(?:取水总量|用水总量|供水总量|总取水量|总用水量|总供水量|总量)"
    r"(?:为|是|达到|控制在|约)?\s*" + NUM_RE + r"\s*(" + UNIT_ALT + r")")
PART_RE = re.compile(
    r"其中[^，,、；。！？\n]{0,24}?" r"(?:为|是|达)?\s*" + NUM_RE + r"\s*(" + UNIT_ALT + r")")


def _load(path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except Exception:
        return default


def _canon(raw):
    try:
        d = Decimal(str(raw).replace(",", "")).normalize()
        if d == d.to_integral_value():
            return format(d.quantize(Decimal(1)), "f")
        return format(d, "f").rstrip("0").rstrip(".")
    except (InvalidOperation, ValueError):
        return str(raw).replace(",", "").strip()


def _sig_digits(raw):
    # 末尾 0 是否为有效数字取决于原始测量精度，不能从文本判断；保守忽略两端 0。
    return len(re.sub(r"\D", "", _canon(raw)).lstrip("0").rstrip("0"))


def _num_re(raw):
    """匹配正文/问题描述里对同一数的写法（23.78430 可写作 23.7843，86489 可写作 86,489）。"""
    t = str(raw or "").strip().replace(",", "")
    if "." in t:
        pat = re.escape(t.rstrip("0").rstrip(".")) + r"0*"
    else:
        pat = re.escape(t)
    return re.compile(r"(?<![\d.])" + pat + r"(?!\d)(?!\.\d)")


def _fmt(x):
    try:
        return ("%g" % float(x))
    except Exception:
        return str(x)


def _loc_id(loc):
    """统一问题定位为段落/表编号字符串（表格单元格的 [表号, 行, 列] 取表号）。"""
    if isinstance(loc, (list, tuple)):
        return str(loc[0]) if loc else ""
    return str(loc) if loc else ""


_LENGTH_SUBDOMAINS = (
    ("rain", re.compile(r"降雨量?|降水量?|面雨量|点雨量|雨量|暴雨|蒸发量?|径流深|产流深|降雪")),
    ("elev", re.compile(r"洪峰水位|设计洪水位|校核洪水位|正常蓄水位|防洪高水位|汛限水位|死水位|警戒水位|保证水位|"
                        r"起调水位|尾水位|水位|高程|标高|海拔|坝高|坝顶|堰顶|堤顶|闸底|底板|渠底|路基|水深|水头|扬程|落差|埋深|净空|超高")),
    ("linear", re.compile(r"乡村道路|城市道路|农村公路|高速公路|省道|县道|国道|乡道|村道|公路|道路|铁路|交通|"
                          r"河长|河道长|河段|流域长|干流|支流|堤长|堤防|堤线|渠长|渠道|管线|输水|隧洞|全长|总长|长度|里程|距离|岸线|线路")),
    ("section", re.compile(r"管径|直径|半径|孔径|孔宽|净宽|底宽|顶宽|宽度|厚度|壁厚|粒径|桩径|间距|网格|分辨率")),
)
_SENT_SPLIT_RE = re.compile(r"[。；;！？!?\n]")


def _match_length_subdomain(text: str) -> str:
    """在给定短文本里找最靠近末尾（离数值最近）的长度子域标签。"""
    s = str(text or "")
    if not s:
        return ""
    best_pos = -1
    best_sub = ""
    for sub, pat in _LENGTH_SUBDOMAINS:
        for m in pat.finditer(s):
            if m.end() > best_pos:
                best_pos = m.end()
                best_sub = sub
    return best_sub


def _length_subdomain(it: dict) -> str:
    """区分 length 量纲下互不兼容的物理子域（水位/高程 vs 道路/河道长度 vs 降雨量 vs 截面尺寸）。

    避免“香屯站洪峰水位 41.79m”与“省道长度 41.79km”、“设计洪水位 70.13m”与“乡村道路总长 70.13km”
    这类纯数值巧合被误报为同值异单位。识别不出时返回空串，仍按保守兼容处理。
    """
    if str(it.get("source") or "") == "table" or it.get("col_header") or it.get("row_label"):
        for field in (it.get("col_header"), it.get("row_label"), it.get("context"), it.get("quote")):
            sub = _match_length_subdomain(field)
            if sub:
                return sub
        return ""
    raw = str(it.get("raw_num") or "").strip()
    unit = str(it.get("unit") or "").strip()
    text = str(it.get("context") or it.get("quote") or "")
    if not text:
        return ""
    # 定位当前数值出现处，优先在数值前的同一句（最多 36 字）里找最靠近数值的指标词，
    # 防止前文顺带提到的“暴雨/雨量/省道”盖过紧邻数值的“设计洪水位”。
    m = None
    if raw and unit:
        m = re.search(re.escape(raw) + r"\s*" + re.escape(unit) + r"(?![A-Za-z])", text)
    if not m and raw:
        m = re.search(re.escape(raw) + r"(?!\d)", text)
    if m:
        pre = text[:m.start()]
        parts = _SENT_SPLIT_RE.split(pre)
        local_pre = parts[-1][-36:] if parts else pre[-36:]
        sub = _match_length_subdomain(local_pre)
        if sub:
            return sub
        post = text[m.end():m.end() + 12]
        sub = _match_length_subdomain(post)
        if sub:
            return sub
        return ""
    return _match_length_subdomain(text)


def _same_scale_conflicts(items):
    """同值异单位：只检查有量级折算的物理量，至少 4 位有效数字，避免把“100m/100mm”当矛盾。"""
    groups = OrderedDict()
    for idx, it in enumerate(items):
        if not isinstance(it, dict) or it.get("unit") not in UNITS:
            continue
        cls, _base, factor = UNITS[it["unit"]]
        if cls not in SCALE_CLASSES or _sig_digits(it.get("raw_num")) < 4:
            continue
        key = (cls, _canon(it.get("raw_num")))
        groups.setdefault(key, []).append((idx, it, float(factor)))
    anomalies = []
    emitted = set()
    for (cls, value), grp in groups.items():
        facs = {f for _, _, f in grp}
        if len(facs) < 2:
            continue
        # length 量纲下隔离互不兼容的物理子域（高程/水位 vs 道路/河长 vs 降雨 vs 截面尺寸）。
        # 仅当组内存在 >=2 个已明确识别且互异的子域时按子域拆分；未识别子域仍与各自子域兼容。
        subgroups = [grp]
        if cls == "length":
            subs = [(_length_subdomain(it), entry) for entry in grp for it in (entry[1],)]
            known = sorted({s for s, _ in subs if s})
            if len(known) >= 2:
                subgroups = [
                    [entry for s, entry in subs if s in (k, "")]
                    for k in known
                ]
        for subgrp in subgroups:
            if len({f for _, _, f in subgrp}) < 2:
                continue
            buckets = OrderedDict()
            for item in subgrp:
                buckets.setdefault(item[2], []).append(item)
            ranked = sorted(buckets.items(), key=lambda kv: (-len(kv[1]), kv[1][0][0]))
            top_factor, top = ranked[0]
            top_unit = top[0][1].get("unit")
            top_locs = [_loc_id(x[1].get("loc")) for x in top]
            tied = len(ranked) > 1 and len(top) == len(ranked[1][1])
            minority = list(subgrp) if tied else [x for _, lst in ranked[1:] for x in lst]
            for idx, it, factor in minority:
                if (idx, it.get("unit")) in emitted:
                    continue
                emitted.add((idx, it.get("unit")))
                # 并列时 top 桶的条目应与对立桶对比，不能自己跟自己比出 ratio=1
                if tied and factor == top_factor:
                    ref_factor, ref_grp = ranked[1]
                    ref_unit = ref_grp[0][1].get("unit")
                    ref_locs = [_loc_id(x[1].get("loc")) for x in ref_grp]
                else:
                    ref_factor, ref_unit, ref_locs = top_factor, top_unit, top_locs
                ratio = max(float(factor), ref_factor) / min(float(factor), ref_factor)
                expected_norm = float(Decimal(str(value)) * Decimal(str(ref_factor)))
                actual_norm = float(Decimal(str(value)) * Decimal(str(factor)))
                text = (f"同值“{it.get('raw_num')}”在{cls}量纲下出现不同单位："
                        f"{'、'.join(ref_locs)} 用“{ref_unit}”，{_loc_id(it.get('loc'))} 用“{it.get('unit')}”，"
                        f"折算相差 {_fmt(ratio)} 倍（按前者折算 {_fmt(expected_norm)} {UNITS[ref_unit][1]}，"
                        f"按后者为 {_fmt(actual_norm)} {UNITS[ref_unit][1]}）")
                anomalies.append({
                    "kind": "同值异单位（并列表述，无法判定哪处为真）" if tied else "同值异单位",
                    "loc": _loc_id(it.get("loc")), "raw_num": it.get("raw_num"),
                    "source_unit": it.get("unit"), "majority_unit": ref_unit,
                    "majority_locs": ref_locs, "ratio": ratio,
                    "expected_normalized": expected_norm, "actual_normalized": actual_norm,
                    "quote": str(it.get("quote") or ""), "text": text + "。",
                })
    return anomalies


def _part_whole_conflicts(paragraphs):
    """同一句内“总量…其中…”，换算同基准后分项大于整体 → 至少一处数量级/单位有误。"""
    anomalies = []
    seen = set()
    for p in paragraphs or []:
        pid = str(p.get("pid") or "")
        text = str(p.get("text") or "")
        for sent in re.split(r"[。；;!?！？\n]", text):
            if "其中" not in sent:
                continue
            wm = WHOLE_RE.search(sent)
            if not wm:
                continue
            pm = PART_RE.search(sent[wm.end():])
            if not pm:
                continue
            try:
                wv = float(wm.group(1).replace(",", ""))
                pv = float(pm.group(1).replace(",", ""))
            except (ValueError, IndexError):
                continue
            wu, pu = wm.group(2), pm.group(2)
            if wu not in UNITS or pu not in UNITS:
                continue
            wc, wb, wf = UNITS[wu]
            pc, pb, pf = UNITS[pu]
            if wb != pb or wb is None:
                continue
            wn, pn = wv * wf, pv * pf
            if pn <= wn * (1 + 1e-6):
                continue
            key = (pid, pm.group(1), pu)
            if key in seen:
                continue
            seen.add(key)
            ratio = pn / wn if wn else float("inf")
            anomalies.append({
                "kind": "分量超总量", "loc": pid, "raw_num": pm.group(1),
                "source_unit": pu, "whole_value": wv, "whole_unit": wu,
                "whole_normalized": wn, "part_normalized": pn, "ratio": ratio,
                "quote": sent[:240],
                "text": (f"同句总量 {wm.group(1)}{wu}（{_fmt(wn)} {wb}），其中分项 "
                         f"{pm.group(1)}{pu}（{_fmt(pn)} {pb}），分项是总量的 {_fmt(ratio)} 倍；"
                         "分项不可能大于整体，至少一处单位或数值有误"),
            })
    return anomalies


def audit(doc, items=None):
    """返回 {"schema","summary","anomalies"}；纯函数，不改输入。"""
    if items is None:
        items = collect(doc or {})
    items = [x for x in (items or []) if isinstance(x, dict)]
    anomalies = _same_scale_conflicts(items)
    anomalies += _part_whole_conflicts((doc or {}).get("paragraphs") or [])
    return {
        "schema": "dr-dr/unit-consistency-audit@1",
        "summary": {"items_scanned": len(items), "anomalies": len(anomalies)},
        "anomalies": anomalies,
    }


def _issue_text(it):
    parts = []
    for key in ("detail", "suggest", "quote", "req_name"):
        v = it.get(key)
        if v:
            parts.append(str(v))
    for sp in it.get("open_supplements") or []:
        if isinstance(sp, dict) and sp.get("statement"):
            parts.append(str(sp["statement"]))
    return "\n".join(parts)


def _locs_of(it):
    loc = it.get("loc")
    if isinstance(loc, (list, tuple)):
        return {str(x) for x in loc}
    return {str(loc)} if loc else set()


def _covered_by(an, existing):
    raw = an.get("raw_num")
    loc = _loc_id(an.get("loc"))
    if not raw or not loc:
        return []
    pat = _num_re(raw)
    hit = []
    for it in existing:
        if not isinstance(it, dict) or it.get("source") == SOURCE:
            continue
        text = _issue_text(it)
        if loc not in _locs_of(it) and loc not in text:
            continue
        if pat.search(text):
            hit.append(str(it.get("id") or ""))
    return hit


def _build_issue(an, iid):
    kind = str(an.get("kind") or "单位异常")
    if kind.startswith("分量超总量"):
        sug = "按同一量纲复核该句总量与“其中”分项：分项不可能大于总量，应按原文改正单位或数量级并同步复算占比。"
    elif "并列" in kind:
        sug = "同一数值在相近语境采用了换算系数不同的单位，请回到原始成果核对每个数值的单位并统一表述。"
    else:
        sug = "按同量纲的多数写法复核此处单位，统一换算基准并改正少数写法；若属不同口径请在原文说明。"
    return {
        "id": iid, "pkg": "core", "req": REQ_ID, "req_name": REQ_NAME,
        "sev": "B", "evi": "E1", "loc": [_loc_id(an.get("loc"))] if an.get("loc") else [],
        "quote": str(an.get("quote") or an.get("raw_num") or "")[:240],
        "detail": f"确定性单位/数量级检查发现：{an.get('text', '')}",
        "suggest": sug, "fix": "comment", "source": SOURCE,
        "unit_consistency": {"anomalies": [an]},
    }


def merge_into(run_dir, issues):
    """从 extract/number_units.json + extract/doc.json 复算并补漏；幂等。

    返回 {"schema","summary","anomalies","added_issue_ids"}，并写 unit_consistency.json。
    """
    run_dir = Path(run_dir)
    out = run_dir / REPORT_NAME
    issues[:] = [it for it in issues if not (isinstance(it, dict) and it.get("source") == SOURCE)]
    items = _load(run_dir / "extract" / "number_units.json", []) or []
    if not isinstance(items, list) or not items:
        try:
            out.unlink()
        except FileNotFoundError:
            pass
        return {"schema": "dr-dr/unit-consistency@1",
                "summary": {"items_scanned": 0, "anomalies": 0, "covered": 0, "added": 0,
                            "added_issue_ids": []},
                "anomalies": [], "added_issue_ids": []}
    doc = _load(run_dir / "extract" / "doc.json", {}) or {}
    res = audit(doc, items)
    existing = list(issues)
    rows, pending, covered_n = [], [], 0
    for an in res["anomalies"]:
        by = _covered_by(an, existing)
        row = dict(an)
        if by:
            covered_n += 1
            row.update({"status": "covered", "covered_by": by})
        else:
            row.update({"status": "to_add", "covered_by": []})
            pending.append((row, an))
        rows.append(row)
    max_id = 0
    for it in issues:
        m = re.match(r"^I(\d+)$", str(it.get("id") or ""))
        if m:
            max_id = max(max_id, int(m.group(1)))
    added_ids = []
    for row, an in pending:
        max_id += 1
        iid = f"I{max_id:04d}"
        issues.append(_build_issue(an, iid))
        added_ids.append(iid)
        row.update({"status": "added", "covered_by": [iid]})
    report = {
        "schema": "dr-dr/unit-consistency@1",
        "summary": {"items_scanned": len(items), "anomalies": len(rows),
                    "covered": covered_n, "added": len(added_ids), "added_issue_ids": added_ids},
        "anomalies": rows, "added_issue_ids": added_ids,
    }
    out.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    return report
