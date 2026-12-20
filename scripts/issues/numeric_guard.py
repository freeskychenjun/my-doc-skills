# -*- coding: utf-8 -*-
"""numeric_guard.py — 数字自动修订的三条语义检验（P0 返工）。

任何 fix=revise 的数字修订都必须同时满足：

  ① 错数可唯一判定：复算值在文档别处有同值佐证；或文中值仅此一处，且公式的
     两个输入值各自在别处有佐证；
  ② 复算值落在合理性区间：只有 ci_drainage_001 给出了明确区间（排涝模数），
     其他指标没有明确区间来源时视为不满足；
  ③ 修订后无新矛盾：把修订应用到文档副本后重跑事实卡与同值扫描，同一量的
     原值若仍在别的段落出现即算新矛盾。

任一条不满足 → 降级为 comment，批注里列出三种修法（改文中值 / 改输入A /
改输入B）及各自依据。本模块同时供 build_issues 与 quality_gate 复用，门禁
不信任 issue 里的 guard 自述，会按 doc.json 重新计算。

用法（库）：
  from numeric_guard import apply_guard, verify_guard
"""
from __future__ import annotations

import copy
import json
import math
import re
import sys
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
EVIDENCE_DIR = ROOT / "scripts" / "evidence"
FACTS_DIR = ROOT / "scripts" / "facts"
for _p in (str(EVIDENCE_DIR), str(FACTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import numeric_units as numu  # noqa: E402

SCHEMA = "dr-dr/numeric-guard@1"

# ci_drainage_001 原文：5年一遇农田 0.50~0.65；10年一遇农田 0.70~0.90；
# 10年一遇城镇 0.80~1.00；20年一遇城镇 1.00~1.40（m3/s/km2）。
PLAUSIBILITY = [
    {"requirement": "ci_drainage_001", "years": 5, "land": "农田", "min": 0.50, "max": 0.65},
    {"requirement": "ci_drainage_001", "years": 10, "land": "农田", "min": 0.70, "max": 0.90},
    {"requirement": "ci_drainage_001", "years": 10, "land": "城镇", "min": 0.80, "max": 1.00},
    {"requirement": "ci_drainage_001", "years": 20, "land": "城镇", "min": 1.00, "max": 1.40},
]

_UNIT_CACHE: dict = {}


def _units(doc):
    key = id(doc)
    hit = _UNIT_CACHE.get(key)
    if hit is None or hit[0] is not doc:
        hit = (doc, numu.collect(doc))
        _UNIT_CACHE.clear()
        _UNIT_CACHE[key] = hit
    return hit[1]


def _flush_cache():
    _UNIT_CACHE.clear()


def _fmt(v):
    return str(v)


def _dec_of(v):
    s = str(v).strip()
    if re.fullmatch(r"-?\d+", s):
        return 0
    m = re.search(r"\.(\d+)", s)
    return len(m.group(1)) if m else 0


def _round_like(stated, value):
    """把 value 修约到 stated 的小数位（不保留尾随 0 的字符串形式）。"""
    try:
        dec = _dec_of(stated)
        q = Decimal(1).scaleb(-dec)
        d = Decimal(str(value)).quantize(q, rounding=ROUND_HALF_UP)
        return d
    except (InvalidOperation, ValueError):
        return None


def _round_val(v, dec):
    try:
        return Decimal(str(v)).quantize(Decimal(1).scaleb(-dec), rounding=ROUND_HALF_UP)
    except Exception:
        return None


def _values_equal_rounded(v, target_raw):
    """数值 v 按 target_raw 的小数位修约后是否等于 target_raw 的值。"""
    dec = _dec_of(target_raw)
    a = _round_val(v, dec)
    b = _round_val(target_raw, dec)
    return a is not None and b is not None and a == b


def _loc_key(loc):
    if isinstance(loc, (list, tuple)):
        return "/".join(str(x) for x in loc)
    return str(loc)


RULE_KEYWORDS = {
    "drainage_modulus": ["模数"],
    "installed_capacity_uniform": ["装机"],
    "installed_capacity_groups": ["装机"],
    "component_sum_areas": ["治理面积", "面积"],
    "formula_drainage_discharge": ["排涝流量", "流量"],
    "formula_volume_flow_time": ["洪量", "水量"],
    "formula_runoff_depth": ["径流深"],
    "formula_runoff_coefficient": ["径流系数"],
    "formula_peak_modulus": ["洪峰模数", "模数"],
    "formula_frequency_period": ["重现期", "频率"],
    "formula_share": ["占比", "比例"],
}


def _kw_for_basis(basis):
    """规则 → 指标关键词；没有对应关键词时返回 None（不加过滤）。"""
    return RULE_KEYWORDS.get((basis or {}).get("rule"))


def _find_units(units, target_raw, unit_class, exclude_locs=(), kw=None):
    """同值同量纲扫描。

    kw 给定时只认上下文（引文/表头/行头）里带指标关键词的命中：同量纲的同值可能属于
    别的指标，不能当佐证或当残留（2026-12-19 代码审查 P0-2）。
    """
    ex = {_loc_key(x) for x in exclude_locs}
    out = []
    for u in units:
        if unit_class and u.get("unit_class") != unit_class:
            continue
        if not unit_class and u.get("unit_class") not in (None,):
            continue
        if _loc_key(u.get("loc")) in ex:
            continue
        if _values_equal_rounded(u.get("value"), target_raw):
            if kw:
                hay = " ".join(str(u.get(k) or "") for k in ("quote", "context", "col_header", "row_label"))
                if not any(k in hay for k in kw):
                    continue
            out.append({"loc": _loc_key(u.get("loc")), "raw_num": u.get("raw_num"),
                        "unit": u.get("unit"), "quote": (u.get("quote") or "")[:80]})
    return out


def _class_of_basis(basis, doc):
    """从修订依据取量纲类；无则返回 None。"""
    unit = (basis or {}).get("unit") or ""
    cls = numu.unit_class(str(unit)) if unit else None
    if cls:
        return cls, unit
    # 复合写法可能不在单元表里：从表达式/输入单位推断
    for x in (basis or {}).get("inputs") or []:
        u = x.get("unit") or ""
        if u in numu.UNITS:
            return numu.unit_class(u), u
    return None, unit


def _issue_unit_text(basis):
    return (basis or {}).get("unit") or ""


# --------------------------------------------------------------------------
# ① 错数可唯一判定
# --------------------------------------------------------------------------
def _corroborate_inputs(basis, units, issue_loc, unit_classes, kw=None):
    out = []
    for i, x in enumerate((basis or {}).get("inputs") or []):
        name = x.get("name") or f"输入{i + 1}"
        if "value" in x and x.get("value") is not None:
            u = x.get("unit") or ""
            cls = numu.unit_class(u) if u in numu.UNITS else None
            raw = str(x.get("value"))
            hits = _find_units(units, raw, cls, exclude_locs=[issue_loc] + list(x.get("loc") or []), kw=kw)
            out.append({"name": name, "value": x.get("value"), "unit": u,
                        "supported": bool(hits), "support": hits[:6]})
        else:
            # 台数/单机功率分组：没有单独的可比数值字段（台数有单位"台"，功率有 kW）
            cand = None
            if x.get("unit_power_kW") is not None:
                cand = (str(x.get("unit_power_kW")), numu.unit_class("kW"))
            elif x.get("count") is not None:
                cand = (str(x.get("count")), numu.unit_class("台"))
            if cand:
                hits = _find_units(units, cand[0], cand[1], exclude_locs=[issue_loc], kw=kw)
                out.append({"name": name, "value": x.get("unit_power_kW", x.get("count")),
                            "unit": "kW" if x.get("unit_power_kW") is not None else "台",
                            "supported": bool(hits), "support": hits[:6]})
            else:
                out.append({"name": name, "value": None, "unit": "", "supported": False, "support": [],
                            "note": "分组输入没有可比对的值字段"})
    return out


def _check_unique(issue, doc, units, after_raw):
    basis = (issue.get("revision") or {}).get("basis") or {}
    loc = (issue.get("loc") or [""])[0]
    typ = basis.get("type")
    if typ == "fact_majority":
        return _check_unique_fact(issue, doc, basis)
    cls, unit = _class_of_basis(basis, doc)
    stated_raw = str((issue.get("revision") or {}).get("before") or "")
    if not stated_raw:
        stated_raw = str(basis.get("stated")) if basis.get("stated") is not None else ""
    expected = basis.get("expected")
    dec = _dec_of(stated_raw)
    exp_disp = str(_round_like(stated_raw, expected)) if expected is not None else after_raw
    kw = _kw_for_basis(basis)
    support_exp = _find_units(units, exp_disp, cls, exclude_locs=[loc], kw=kw) if exp_disp is not None else []
    stated_hits = _find_units(units, stated_raw, cls, kw=kw) if stated_raw else []
    stated_elsewhere = [h for h in stated_hits if h["loc"] != loc]
    inputs_corrob = _corroborate_inputs(basis, units, loc, cls, kw=kw) if cls else []
    inputs_ok = bool(inputs_corrob) and all(x.get("supported") for x in inputs_corrob)
    unique_by_expected = bool(support_exp)
    unique_by_inputs = len(stated_hits) <= 1 and not stated_elsewhere and inputs_ok
    passed = unique_by_expected or unique_by_inputs
    if unique_by_expected:
        why = f"复算值 {exp_disp}{(' ' + unit) if unit else ''} 在文档别处有同值佐证（{len(support_exp)} 处）"
    elif unique_by_inputs:
        why = "文中值仅此一处，且公式输入各自在别处有同值佐证"
    else:
        parts = []
        if not stated_hits:
            parts.append(f"文中值 {stated_raw} 在原段未能扫描到")
        elif stated_elsewhere:
            parts.append(f"文中值 {stated_raw} 在别处仍出现（{len(stated_hits)} 处，另见 " +
                         "、".join(sorted({h['loc'] for h in stated_elsewhere})[:5]) + "）")
        if not support_exp:
            parts.append(f"复算值 {exp_disp} 在文档别处无同值佐证")
        if stated_hits and not stated_elsewhere and not inputs_ok:
            bad = [x.get("name") for x in inputs_corrob if not x.get("supported")]
            parts.append("公式输入未全部在别处获同值佐证" + (f"（{bad}）" if bad else ""))
        why = "；".join(parts) or "无同值佐证"
    return {"passed": passed, "method": "calc_same_value", "stated": stated_raw, "expected_display": exp_disp,
            "expected_support": support_exp[:8], "stated_occurrences": len(stated_hits),
            "stated_elsewhere_locs": sorted({h["loc"] for h in stated_elsewhere})[:12],
            "inputs": inputs_corrob[:8], "reason": why}


def _check_unique_fact(issue, doc, basis):
    """事实卡多数派修订：以事实卡 clusters 的票数与位置为佐证。"""
    clusters = basis.get("clusters") or []
    majority = basis.get("majority")
    maj_count = basis.get("majority_count") or 0
    total = basis.get("total") or 0
    support_locs = basis.get("support_locs") or []
    approx_only = bool(basis.get("majority_approx_only"))
    minority = []
    for c in clusters:
        if c.get("value") != majority:
            minority.extend(c.get("locs") or [])
    # 佐证：多数派簇覆盖 >=2 处且过半；期望值（多数派）在文档别处有同值佐证，即其余多数派 loc。
    passed = (maj_count >= 2 and total and maj_count * 2 > total and len(support_locs) >= 2
              and not approx_only)
    if approx_only:
        why = (f"多数派 {majority} 的 {maj_count} 处全是约数（近/约），约数只说明量级，"
               f"不能作为把别处数字改成它的依据")
    else:
        why = (f"多数派 {majority} 有 {maj_count}/{total} 处同值佐证（{'、'.join(support_locs[:6])}）"
               if passed else f"多数派佐证不足（{maj_count}/{total}）")
    return {"passed": passed, "method": "fact_majority_support", "stated": basis.get("stated"),
            "expected_display": majority, "expected_support": [{"loc": x} for x in support_locs[:12]],
            "stated_occurrences": len(minority), "stated_elsewhere_locs": minority,
            "inputs": [], "reason": why}


# --------------------------------------------------------------------------
# ② 合理性区间（只有 ci_drainage_001 有明确来源）
# --------------------------------------------------------------------------
def _infer_drainage_context(doc, loc):
    pm = {p.get("pid"): p for p in doc.get("paragraphs", [])}
    p = pm.get(loc)
    if not p:
        return None, None, ""
    text = p.get("text") or ""
    years = None
    m = re.search(r"排涝(?:标准|能力)[^。；]{0,16}?(\d+)\s*年一遇", text)
    if not m:
        m = re.search(r"(\d+)\s*年一遇[^。；]{0,10}?排涝标准", text)
    if m:
        years = int(m.group(1))
    else:
        # 同节前 4 段里找“排涝标准”明确表述
        paras = doc.get("paragraphs", [])
        try:
            idx = next(i for i, x in enumerate(paras) if x.get("pid") == loc)
        except StopIteration:
            idx = -1
        section = p.get("section") or ""
        for q in reversed(paras[max(0, idx - 4):idx] if idx >= 0 else []):
            if section and (q.get("section") or "") != section:
                continue
            mm = re.search(r"排涝(?:标准|能力)[^。；]{0,16}?(\d+)\s*年一遇", q.get("text") or "")
            if mm:
                years = int(mm.group(1))
                break
    land = None
    if "城镇" in text:
        land = "城镇"
    elif "农田" in text:
        land = "农田"
    return years, land, text


def _check_plausibility(issue, doc):
    basis = (issue.get("revision") or {}).get("basis") or {}
    if basis.get("type") != "calc":
        return {"passed": False,
                "reason": "事实卡多数派修订不是复算值，且该指标没有明确合理性区间来源；按规则视为不满足②"}
    rule = basis.get("rule")
    if rule != "drainage_modulus":
        return {"passed": False, "rule": rule,
                "reason": f"指标规则 {rule} 没有明确合理性区间来源；按规则视为不满足②"}
    loc = (issue.get("loc") or [""])[0]
    years, land, _ = _infer_drainage_context(doc, loc)
    if not years or not land:
        missing = []
        if not years:
            missing.append("排涝标准（几年一遇）")
        if not land:
            missing.append("农田/城镇类别")
        return {"passed": False, "rule": rule, "years": years, "land": land,
                "reason": "无法确定" + "、".join(missing) + "，不能套用 ci_drainage_001 的明确区间；按规则视为不满足②"}
    rng = next((r for r in PLAUSIBILITY if r["years"] == years and r["land"] == land), None)
    if not rng:
        return {"passed": False, "rule": rule, "years": years, "land": land,
                "reason": f"ci_drainage_001 没有 {years} 年一遇{land} 的区间；视为不满足②"}
    val = basis.get("expected")
    ok = val is not None and rng["min"] <= float(val) <= rng["max"]
    return {"passed": ok, "rule": rule, "years": years, "land": land,
            "range": [rng["min"], rng["max"]], "value": val,
            "source": "ci_drainage_001 原文（references/requirements.json）",
            "reason": (f"复算值 {val} 落在 ci_drainage_001 的 {years} 年一遇{land} 区间 {rng['min']}~{rng['max']}"
                       if ok else
                       f"复算值 {val} 不在 ci_drainage_001 的 {years} 年一遇{land} 区间 {rng['min']}~{rng['max']} 内")}


# --------------------------------------------------------------------------
# ③ 修订后无新矛盾（模拟应用 + 同值扫描 + 重跑事实卡）
# --------------------------------------------------------------------------
def _apply_revisions_to_doc(doc, revisions):
    d = copy.deepcopy(doc)
    pm = {p.get("pid"): p for p in d.get("paragraphs", [])}
    applied = []
    for r in revisions:
        pid = r.get("para")
        p = pm.get(pid)
        if not p or not r.get("new_para_text"):
            continue
        p["text"] = r["new_para_text"]
        applied.append(pid)
    return d, applied


def _facts_spec(pkg="hydro", area="两湖"):
    try:
        import importlib
        fm = importlib.import_module("facts")
        spec = fm.load_spec(pkg)     # 多包逗号合并，与 facts.py 用同一份规格
        if spec is not None:
            spec["_area"] = area     # 与 facts.py 用同一个对象名，否则“修订后重扫”会和出修订时口径不一
        return spec
    except Exception:
        return None


def _fact_snapshot(doc, spec):
    if not spec:
        return None, None
    import importlib
    fm = importlib.import_module("facts")
    mentions = fm.extract_mentions(doc, spec)
    facts, conflicts = fm.build_facts(mentions, spec)
    return facts, conflicts


def _check_after(issue, doc, all_revisions, spec):
    """在应用修订后的文档副本上检查同值残留与是否出现新事实冲突。"""
    basis = (issue.get("revision") or {}).get("basis") or {}
    rev = issue.get("revision") or {}
    doc2, applied = _apply_revisions_to_doc(doc, all_revisions)
    old_before = str(rev.get("before") or basis.get("stated") or "")
    typ = basis.get("type")
    out = {"applied_paras": applied}
    if typ == "calc":
        cls, unit = _class_of_basis(basis, doc)
        loc = (issue.get("loc") or [""])[0]
        try:
            units2 = numu.collect(doc2)
        except Exception as e:  # pragma: no cover
            units2 = []
            out["scan_error"] = str(e)
        remain = _find_units(units2, old_before, cls, exclude_locs=[], kw=_kw_for_basis(basis))
        # 原段已被改写，理论上不应再命中 before；仍命中的其他段 = 新矛盾
        remain = [h for h in remain if h["loc"] != loc]
        out["same_value_remaining"] = remain[:12]
        out["same_value_scan"] = "numeric_units:" + str(cls or "")
        conflict_new = []
    else:
        remain = []
        # 事实卡按 field 重扫：若该字段仍存在原值簇 → 矛盾
        key = basis.get("fact")
        try:
            facts2, conflicts2 = _fact_snapshot(doc2, spec)
        except Exception as e:  # pragma: no cover
            facts2, conflicts2 = [], []
            out["rescan_error"] = str(e)
        for f in facts2 or []:
            if f.get("key") != key:
                continue
            for c in f.get("clusters") or []:
                for m in c.get("alls") or []:
                    if str(m.get("raw", "")).strip() == old_before and m.get("loc") != (issue.get("loc") or [""])[0]:
                        remain.append({"loc": m.get("loc"), "raw_num": m.get("raw")})
                for lc in c.get("locs") or []:
                    if str(c.get("raw", "")).strip() == old_before and lc != (issue.get("loc") or [""])[0]:
                        remain.append({"loc": lc, "raw_num": c.get("raw")})
            out["fact_status_after"] = f.get("status")
            out["fact_clusters_after"] = [{"value": c.get("value"), "count": c.get("count"),
                                           "locs": c.get("locs")} for c in (f.get("clusters") or [])]
        out["same_value_remaining"] = remain[:12]
        out["same_value_scan"] = f"facts:{key}"
        conflict_new = []
    # 事实卡整体重跑：是否产生原文档没有的新冲突
    try:
        facts0, conflicts0 = _fact_snapshot(doc, spec)
        facts1, conflicts1 = _fact_snapshot(doc2, spec)
        k0 = {c.get("key") for c in conflicts0 or []}
        k1 = {c.get("key") for c in conflicts1 or []}
        conflict_new = sorted(k1 - k0)
        out["new_fact_conflicts"] = conflict_new
        out["conflict_keys_before"] = sorted(k0)
        out["conflict_keys_after"] = sorted(k1)
    except Exception as e:  # pragma: no cover
        out["fact_rescan_error"] = str(e)
    passed = not remain and not conflict_new
    if passed:
        why = "模拟修订后同值扫描未发现原值残留，事实卡未新增冲突"
    else:
        bits = []
        if remain:
            bits.append("修订后原值仍在别处出现：" + "、".join(sorted({str(x.get('loc')) for x in remain})[:8]))
        if conflict_new:
            bits.append("重跑事实卡新增冲突：" + "、".join(conflict_new[:6]))
        why = "；".join(bits)
    out.update({"passed": passed, "reason": why})
    return out


# --------------------------------------------------------------------------
# 三修法（降级批注）
# --------------------------------------------------------------------------
def _num(x):
    try:
        return float(x)
    except Exception:
        return None


def _fmtn(x, nd=2):
    if x is None:
        return "?"
    if abs(x - round(x)) < 1e-9:
        return str(int(round(x)))
    return (f"{x:.{nd}f}").rstrip("0").rstrip(".")


def three_options(issue):
    """返回三种修法文本（含各自依据）。对 fact_majority 用同口径说明代替输入A/B。"""
    rev = issue.get("revision") or {}
    basis = rev.get("basis") or {}
    before = rev.get("before") or basis.get("stated")
    after = rev.get("after")
    typ = basis.get("type")
    if typ == "fact_majority":
        key = basis.get("fact")
        unit = basis.get("unit") or ""
        sup = "、".join(basis.get("support_locs") or [])
        clusters = basis.get("clusters") or []
        min_locs = []
        for c in clusters:
            if c.get("value") != basis.get("majority"):
                min_locs.extend(c.get("locs") or [])
        return [
            f"① 改文中值：按多数表述把 {('、'.join(min_locs) or '少数派')} 的「{before}{unit}」改为「{after}{unit}」；"
            f"依据：事实卡「{key}」多数派 {basis.get('majority')}{unit} 有 {basis.get('majority_count')}/{basis.get('total')} 处同值佐证（{sup}）。",
            f"② 改输入A（统计口径）：若少数派「{before}{unit}」另有统计口径（年份/范围/地类），请在正文补充口径与出处，并复核 {len(basis.get('support_locs') or [])} 处多数派的统计范围是否一致；"
            f"依据：该指标没有明确的数值合理性区间，不能机械按多数改数。",
            f"③ 改输入B（佐证值）：若确认 {before}{unit} 正确，应逐一复核多数派 {after}{unit} 的 {len(basis.get('support_locs') or [])} 处（{sup}）并同步修改；"
            f"依据：事实卡冲突簇 {[(str(c.get('value')) + '×' + str(c.get('count'))) for c in clusters]}。",
        ]
    rule = basis.get("rule")
    unit = basis.get("unit") or ""
    formula = basis.get("formula") or ""
    inputs = basis.get("inputs") or []
    st = _num(basis.get("stated"))
    ex = _num(basis.get("expected"))
    out = []
    # ① 改文中值
    out.append(f"① 改文中值：将 {before}{(' ' + unit) if unit else ''} 改为复算值 {after}{(' ' + unit) if unit else ''}"
               f"（{basis.get('expression') or formula}）。依据：{formula}，容差 ±{basis.get('tolerance')}。")
    if rule == "drainage_modulus" and len(inputs) >= 2:
        a = next((x for x in inputs if str(x.get("name", "")).startswith("排涝面积") or x.get("name") == "A"), inputs[0])
        q = next((x for x in inputs if str(x.get("name", "")).startswith("排涝流量") or x.get("name") == "Q"), inputs[1])
        av, qv = _num(a.get("value")), _num(q.get("value"))
        if st and av and qv is not None and av:
            newA = qv / st
            newQ = st * av
            out.append(f"② 改输入A（{a.get('name')} {a.get('value')}{a.get('unit', '')}）：若保留文中模数 {before}，"
                       f"按 q=Q/A 反算 A=Q/q={q.get('value')}÷{before}={_fmtn(newA, 2)} {a.get('unit', '')}；"
                       f"依据：保留 {before} 与流量 {q.get('value')}{q.get('unit', '')} 不变。")
            out.append(f"③ 改输入B（{q.get('name')} {q.get('value')}{q.get('unit', '')}）：若保留文中模数 {before} 与面积 {a.get('value')}{a.get('unit', '')}，"
                       f"反算 Q=q×A={before}×{a.get('value')}={_fmtn(newQ, 2)} {q.get('unit', '')}；"
                       f"依据：保留 {before} 与面积 {a.get('value')}{a.get('unit', '')} 不变。")
        else:
            out.append(f"② 改输入A：核对 {a.get('name')} 的取值与出处；依据：公式 {formula}。")
            out.append(f"③ 改输入B：核对 {q.get('name')} 的取值与出处；依据：公式 {formula}。")
    elif rule == "installed_capacity_groups" and len(inputs) >= 2:
        g1, g2 = inputs[0], inputs[1]
        n1, p1 = _num(g1.get("count")), _num(g1.get("unit_power_kW"))
        n2, p2 = _num(g2.get("count")), _num(g2.get("unit_power_kW"))
        if st and n1 and p1 is not None and n2 and p2 is not None:
            newp1 = (st - n2 * p2) / n1
            newp2 = (st - n1 * p1) / n2
            out.append(f"② 改输入A（{g1.get('name')} 单机功率 {g1.get('unit_power_kW')}kW × {g1.get('count')}台）："
                       f"若保留总装机 {before}kW 与第2组 {g2.get('count')}×{g2.get('unit_power_kW')}kW，"
                       f"第1组单机功率应为 ({before}−{g2.get('count')}×{g2.get('unit_power_kW')})÷{g1.get('count')}={_fmtn(newp1, 2)}kW；"
                       f"依据：P_total=Σ n_i×P_i。")
            out.append(f"③ 改输入B（{g2.get('name')} 单机功率 {g2.get('unit_power_kW')}kW × {g2.get('count')}台）："
                       f"若保留总装机 {before}kW 与第1组 {g1.get('count')}×{g1.get('unit_power_kW')}kW，"
                       f"第2组单机功率应为 ({before}−{g1.get('count')}×{g1.get('unit_power_kW')})÷{g2.get('count')}={_fmtn(newp2, 2)}kW；"
                       f"依据：P_total=Σ n_i×P_i。")
        else:
            out.append(f"② 改输入A：核对 {g1.get('name')} 的台数与单机功率。")
            out.append(f"③ 改输入B：核对 {g2.get('name')} 的台数与单机功率。")
    elif rule == "installed_capacity_uniform" and len(inputs) >= 2:
        n = next((x for x in inputs if "台数" in str(x.get("name", ""))), inputs[0])
        pu = next((x for x in inputs if "单机" in str(x.get("name", ""))), inputs[1])
        nv, pv = _num(n.get("value")), _num(pu.get("value"))
        if st and pv:
            out.append(f"② 改输入A（{n.get('name')} {n.get('value')}台）：若保留总装机 {before}kW 与单机功率 {pu.get('value')}kW，"
                       f"按 P_total=N×P_unit 反算 N={before}÷{pu.get('value')}={_fmtn(st / pv, 2)} 台；依据：{formula}。")
        if st and nv:
            out.append(f"③ 改输入B（{pu.get('name')} {pu.get('value')}kW）：若保留总装机 {before}kW 与台数 {n.get('value')}台，"
                       f"反算 P_unit={before}÷{n.get('value')}={_fmtn(st / nv, 2)}kW；依据：{formula}。")
    elif rule == "component_sum_areas" and inputs:
        parts = [x for x in inputs if _num(x.get("value")) is not None]
        if len(parts) >= 2 and st is not None:
            a, b = parts[0], parts[1]
            av, bv = _num(a.get("value")), _num(b.get("value"))
            others = sum(_num(x.get("value")) or 0 for x in parts[2:])
            out.append(f"② 改输入A（{a.get('name')} {a.get('value')}{a.get('unit', '')}）：若保留总数 {before}{unit} 与其他分项，"
                       f"该分项应为 {_fmtn(st - sum(_num(x.get('value')) or 0 for x in parts if x is not a), 2)}{a.get('unit', '')}；依据：A_total=Σ A_i。")
            out.append(f"③ 改输入B（{b.get('name')} {b.get('value')}{b.get('unit', '')}）：若保留总数 {before}{unit} 与其他分项，"
                       f"该分项应为 {_fmtn(st - sum(_num(x.get('value')) or 0 for x in parts if x is not b), 2)}{b.get('unit', '')}；依据：A_total=Σ A_i。")
    if len(out) < 3:
        for i in range(len(out), 3):
            out.append(f"{'①②③'[i]} 改输入（待核）{i}: 请核对本式各输入的取值与出处；依据：{formula or '原始计算式'}。")
    return out[:3]


def _downgrade_text(issue, reasons):
    return ("未自动修订，降级为批注（三检验未全部通过：" + "；".join(reasons) + "）。三种修法供作者选择——" +
            " ".join(three_options(issue)))


# --------------------------------------------------------------------------
# 入口：在 issues 上应用 guard（build_issues 调用）
# --------------------------------------------------------------------------
def apply_guard(issues, doc, pkg="hydro", area="两湖"):
    """就地评估所有 fix=revise 的条目；不通过者降级 comment。

    返回摘要 dict（可写入 numeric_guard_report.json）。
    """
    spec = _facts_spec(pkg, area)
    rev_issues = [it for it in issues if it.get("fix") == "revise" and it.get("revision")]
    _flush_cache()
    units = _units(doc)
    # 先按“同时应用所有候选”的方式算 ③；若无候选则对每个候选单独模拟
    prelim = {}
    for it in rev_issues:
        rv = it["revision"]
        after_raw = str(rv.get("after") or "")
        u = _check_unique(it, doc, units, after_raw)
        p = _check_plausibility(it, doc)
        prelim[it["id"]] = {"unique": u, "plausibility": p}
    # 修订计划：passing ①② 的才进入 ③ 的联合模拟；其余按单独模拟
    joint = [it["revision"] for it in rev_issues
             if prelim[it["id"]]["unique"]["passed"] and prelim[it["id"]]["plausibility"]["passed"]]
    summary_items = []
    for it in rev_issues:
        g = prelim[it["id"]]
        after_rev = joint if (it["revision"] in joint) else [it["revision"]]
        c = _check_after(it, doc, after_rev, spec)
        checks = {"unique": g["unique"], "plausibility": g["plausibility"], "no_new_conflict": c}
        passed = all(x.get("passed") for x in checks.values())
        reasons = []
        for nm, x in (("① 唯一性", g["unique"]), ("② 合理性区间", g["plausibility"]), ("③ 修订后矛盾", c)):
            if not x.get("passed"):
                reasons.append(f"{nm}未通过：{x.get('reason', '')}")
        guard = {"schema": SCHEMA, "passed": passed, "checks": checks,
                 "reasons": reasons, "downgraded_from": "revise" if not passed else None}
        rv = it["revision"]
        rv["guard"] = guard
        it["numeric_guard"] = guard
        if not passed:
            it["fix"] = "comment"
            it["revision_candidate"] = rv
            # 保留 revision 以供审计（报告只对 fix=revise 的条目展示自动修订）
            it["suggest"] = _downgrade_text(it, reasons)
        item = {"issue": it.get("source"), "loc": it.get("loc"), "rule": (rv.get("basis") or {}).get("rule")
                or (rv.get("basis") or {}).get("fact"), "before": rv.get("before"), "after": rv.get("after"),
                "passed": passed, "reasons": reasons,
                "checks": {"unique_passed": g["unique"].get("passed"),
                           "plausibility_passed": g["plausibility"].get("passed"),
                           "no_new_conflict_passed": c.get("passed")}}
        summary_items.append(item)
    report = {"schema": SCHEMA, "evaluated": len(rev_issues),
              "passed": sum(1 for x in summary_items if x["passed"]),
              "downgraded": sum(1 for x in summary_items if not x["passed"]),
              "items": summary_items,
              "note": "三条同时满足才保留 fix=revise；否则改为 comment，并在 suggest 中列出三种修法。"}
    return report


def verify_guard(issues, doc, pkg="hydro", area="两湖"):
    """门禁独立复算：返回 (errors, evidence)。只信任 doc.json 的原文。"""
    spec = _facts_spec(pkg, area)
    _flush_cache()
    units = _units(doc)
    errors = []
    revise = [it for it in issues if it.get("fix") == "revise"]
    evidence = []
    for it in revise:
        rv = it.get("revision") or {}
        basis = rv.get("basis") or {}
        if not rv:
            errors.append(f"{it.get('id')}: fix=revise 但缺 revision 依据")
            continue
        u = _check_unique(it, doc, units, str(rv.get("after") or ""))
        p = _check_plausibility(it, doc)
        c = _check_after(it, doc, [rv], spec)
        ok = all(x.get("passed") for x in (u, p, c))
        evidence.append({"issue": it.get("id"), "passed": ok, "unique": bool(u.get("passed")),
                         "plausibility": bool(p.get("passed")), "after": bool(c.get("passed"))})
        if not u.get("passed"):
            errors.append(f"{it.get('id')}: 数字修订无法唯一判定错数却为 fix=revise —— {u.get('reason')}")
        if not p.get("passed"):
            errors.append(f"{it.get('id')}: 复算值不在明确合理性区间却为 fix=revise —— {p.get('reason')}")
        if not c.get("passed"):
            errors.append(f"{it.get('id')}: 修订后同值扫描/事实卡出现新矛盾却为 fix=revise —— {c.get('reason')}")
        # issue 记录的 guard 应为 passed；不一致也说明
        rec = (rv.get("guard") or {}).get("passed")
        if rec is not True:
            errors.append(f"{it.get('id')}: revision.guard.passed 不是 true（缺失或为 false）")
    # 降级条目必须带三种修法
    for it in issues:
        g = it.get("numeric_guard") or {}
        if it.get("fix") == "comment" and g and g.get("downgraded_from") == "revise":
            s = it.get("suggest") or ""
            if not all(k in s for k in ("改文中值", "改输入A", "改输入B")):
                errors.append(f"{it.get('id')}: 降级批注未列出三种修法（改文中值/改输入A/改输入B）")
    # 任何 fix=revise 的 numeric_guard 若记录为失败也 FAIL
    for it in revise:
        g = it.get("numeric_guard") or {}
        if g and g.get("passed") is False:
            errors.append(f"{it.get('id')}: numeric_guard.passed=false 但 fix=revise")
    return errors, {"revise_checked": len(revise), "items": evidence,
                    "downgraded_comments": sum(1 for it in issues
                                               if it.get("fix") == "comment" and (it.get("numeric_guard") or {}).get("downgraded_from") == "revise")}
