# -*- coding: utf-8 -*-
"""pending_props.py — 待复核计算命题（把计算复核“句内缺输入而跳过”的条目做成半成品命题）。

两份真实报告实测：确定性计算复核只认同一句里的输入，跨段的计算关系全部漏掉
（“总装机25200kW”在一段，“单机××kW”“N台”在另一段；排涝模数在一句，排涝面积在另一段）。
本脚本不改判定、不出问题，只把缺口列清楚，交给 S4 计算复核去补全：

  have        本句已抽到的输入（值 / 单位 / 定位）
  missing     公式还缺的输入
  candidates  全文里可能补上缺口的同对象数值（对象名命中 > 同章 > 段落距离），逐条带原文

模型核实“同对象、同口径”后把命题写进 tasks/out/S4-calc*.json 的 propositions；
run.py 重跑时先用 --collect 把它们并入 <run>/calc_propositions.json，calc_review 交
formula_lib 复算（命题必须回扫）。补不上的写进 unresolved 并说明原因，不丢。

用法:
  python scripts/calc/pending_props.py --extract <run>/extract --out <run>/calc             # 生成待复核命题
  python scripts/calc/pending_props.py --extract <run>/extract --out <run>/calc --collect   # 回收 S4-calc*.json
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
for _p in (str(ROOT / "scripts" / "evidence"),):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import numeric_units as numu  # noqa: E402

SCHEMA = "dr-dr/pending-props@1"
NUM = r"(\d+(?:\.\d+)?)"
GAP = r"[^0-9．，。；、]{0,10}?"
U_AREA = r"(?:km2|km²|km\^2|平方公里|万亩)"
U_FLOW = r"(?:m3/s|m³/s|万m3/s|万m³/s)"
U_MOD = r"(?:m3/s/km2|m³/s/km²|m3/s/km²|m³/s/km2|m3/\(s·km2\))"
U_KW = r"(?:万kW|万kw|MW|kW|kw)"

# 变量名用 formula_lib 的写法（drainage_discharge 的面积变量叫 F）。
# 第五项 ctx：候选段落必须出现的语境词，避免把“程控电话10台”当成机组台数。
RULES = {
    "drainage_modulus": {
        "name": "排涝模数", "expr": "Q = q × F", "formula": "drainage_discharge",
        "vars": {
            "q": ("排涝模数", r"(?:排涝模数|模数)", U_MOD, "m3/s/km2", ()),
            "Q": ("排涝流量", r"(?:抽排流量共|抽排流量|排涝总流量|排涝流量共|排涝流量|设计排涝流量|设计流量)", U_FLOW, "m3/s", ()),
            "F": ("排涝面积", r"(?:抽排面积|排区面积|排涝面积|片区面积|控制面积|集雨面积|汇水面积|承泄面积|易涝区面积|面积)", U_AREA, "km2", ()),
        },
    },
    "installed_capacity_uniform": {
        "name": "装机容量", "expr": "P总 = N × P单", "formula": "N*P",
        "vars": {
            "N": ("台数", None, r"(?:台|套|组)", "台", ("泵", "机组", "装机")),
            "P": ("单机功率", r"(?:单机(?:容量|功率|装机)?|电机功率|单站)", U_KW, "kW", ("泵", "机组", "装机")),
            "T": ("总装机", r"(?:总装机|装机容量)", U_KW, "kW", ()),
        },
    },
}
RULES["installed_capacity_groups"] = RULES["installed_capacity_uniform"]

_SUBJECT_RE = re.compile(r"(?:^|[^一-龥])([一-龥]{2,10}?(?:保庄圩|生产圩|排片|排区|洼地|涝区|排涝站|泵站))")


def _norm_unit(value, unit, target):
    try:
        return round(numu.convert(value, unit, target), 8)
    except Exception:
        for cand in (unit.replace("³", "3").replace("²", "2"), unit.replace("²", "2"), unit.replace("³", "3")):
            try:
                return round(numu.convert(value, cand, target), 8)
            except Exception:
                continue
    return None


NUM_NC = r"\d+(?:\.\d+)?"     # 并列部分不带捕获组，免得把 unit 的组号挤掉
LIST_SEP = r"(?:\s*[、，,]\s*" + NUM_NC + r")*(?:\s*(?:和|及|与|～|~|—|–)\s*" + NUM_NC + r")?"
AND_ANOTHER = r"(?:\s*(?:和|及|与|～|~|—|–)\s*(" + NUM_NC + r")\s*"           # “…和4.4m3/s/km2”：第二个值自带单位


def _find_all(text, kw, unit):
    """关键词后的“数值(+并列的数值)+单位”，按出现顺序返回；kw 为 None 时只认“数值+单位”（如“5台”）。

    “分别为3.2m3/s/km2和4.4m3/s/km2”“分别为0.45、0.83和0.33m3/s/km2”都算并列值：values 全给，
    value 取第一个，调用方据 len(values) 判断是否并列，不能拿第一个值当唯一输入。
    """
    core = "(" + NUM_NC + LIST_SEP + r")\s*(" + unit + ")" + AND_ANOTHER + unit + ")?"
    rx = re.compile((kw + GAP if kw else "") + core)
    out = []
    for m in rx.finditer(text):
        vals = [float(x) for x in re.findall(NUM_NC, m.group(1))]
        if m.group(3):
            vals.append(float(m.group(3)))
        out.append({"value": vals[0], "values": vals, "raw": m.group(0).strip(), "unit": m.group(2),
                    "start": m.start(), "end": m.end()})
    return out


_GENERIC_SUBJECTS = {"泵站", "排涝站", "排涝泵站", "站", "排区", "涝区", "洼地", "排片"}
_CO = {}      # (rule, paragraphs) → {pid: 该段出现的同关系变量}，每次 build 只算一遍


def _subject_of(quote):
    """句子里被评价的那个对象（片名/圩名/站名）。太泛的（“泵站”）不如不给：给了反而把候选排序带偏。

    “洛河洼片现状仅有幸福排涝站”要的是“幸福排涝站”：片名后面隔着“现状/仅有”这类叙述词，按最后一个叙述词切断。
    """
    m = _SUBJECT_RE.search(quote or "")
    if not m:
        return ""
    s = re.sub(r".*(?:其中|现有|现状|本次|共有|仅有|新建|已建)", "", m.group(1))
    s = re.sub(r"^(?:由|经|在|共|该|本|的|有|处)+", "", s)
    return "" if s in _GENERIC_SUBJECTS else s


def _snippet(text, hit, pad=40):
    return text[max(0, hit["start"] - pad):min(len(text), hit["end"] + pad)]


def build_pending(doc, calc):
    paras = doc.get("paragraphs", []) or []
    by_loc = {p["pid"]: p for p in paras}
    order = {p["pid"]: i for i, p in enumerate(paras)}
    skips = [c for c in calc if isinstance(c, dict) and c.get("status") == "skip"
             and c.get("rule") in RULES and c.get("loc")]
    groups = []          # 同一句被同一规则记了多条 skip（如并列两个模数）时并成一条
    seen = {}
    for c in skips:
        key = (c.get("rule"), str(c.get("quote") or ""))
        if key in seen:
            seen[key]["from_calc"].append(c.get("id"))
            continue
        g = {"rule": c.get("rule"), "loc": list(c["loc"]), "quote": str(c.get("quote") or ""),
             "from_calc": [c.get("id")], "reasons": [str(c.get("reason") or "")]}
        seen[key] = g
        groups.append(g)

    items = []
    for g in groups:
        rule = RULES[g["rule"]]
        loc = g["loc"][0]
        p = by_loc.get(loc, {})
        text = p.get("text") or ""
        subject = _subject_of(g["quote"])
        # 只在引文里找已有的量：一段里常有几句并列的模数，拿整段去找会把别句的值算到这句头上
        src = g["quote"] if (g["quote"] and g["quote"] in text) else text
        have, spans = {}, []
        ranged = False
        for var, (label, kw, unit, target, ctx) in rule["vars"].items():
            hits = _find_all(src, kw, unit)
            if not hits:
                continue
            h = hits[0]
            have[var] = {"label": label, "value": _norm_unit(h["value"], h["unit"], target) or h["value"],
                         "raw": h["raw"], "unit": target, "loc": loc}
            if len(h["values"]) > 1:
                have[var]["values"] = h["values"]
                have[var]["note"] = f"并列/区间值 {h['values']}：须逐项配对，不能拿第一个值当唯一输入"
                ranged = True
            elif len(hits) > 1:
                have[var]["note"] = f"本句出现 {len(hits)} 处，取第一处；须核实是否同一对象"
            spans.append((h["start"], h["end"]))
        missing = [v for v in rule["vars"] if v not in have]
        if not missing:
            continue                       # 输入齐全却 skip：规则另有原因（如并列无法配对），不造半成品
        base_ix = order.get(loc, 0)
        base_sec = p.get("section")
        # 同一段里还有同一关系的其他量（“设6台立式轴流泵，单机装机功率4200kW，泵站总装机25200kW”），
        # 比孤零零的一个“15台”可信得多：每多一个同关系的量加 4 分，高于对象名命中。
        co = _CO.get((g["rule"], id(paras)))
        if co is None:
            co = {}
            for q in paras:
                t = q.get("text") or ""
                if t.strip():
                    co[q["pid"]] = {v for v, spec in rule["vars"].items()
                                    if _find_all(t, spec[1], spec[2])
                                    and (spec[1] or any(c in t for c in spec[4]))}
            _CO.clear()
            _CO[(g["rule"], id(paras))] = co
        cands = {}
        for var in missing:
            label, kw, unit, target, ctx = rule["vars"][var]
            found = []
            for q in paras:
                t = q.get("text") or ""
                if q["pid"] == loc or not t.strip():
                    continue
                if ctx and not any(c in t for c in ctx):
                    continue              # “程控电话10台”不是机组台数：台数/单机功率只在泵站语境里找
                for h in _find_all(t, kw, unit):
                    dist = abs(order.get(q["pid"], 0) - base_ix)
                    others = co.get(q["pid"], set()) & set(rule["vars"]) - {var}
                    score = (5 if subject and subject in t else 0) + 4 * len(others) + \
                            (2 if (base_sec and q.get("section") == base_sec) else 0) + (1 if dist <= 10 else 0)
                    why = "、".join(x for x in (
                        f"同段还有{('、'.join(rule['vars'][o][0] for o in sorted(others)))}" if others else "",
                        f"同对象“{subject}”" if subject and subject in t else "",
                        "同一章" if (base_sec and q.get("section") == base_sec) else "",
                        f"相距 {dist} 段") if x)
                    found.append({"value": _norm_unit(h["value"], h["unit"], target) or h["value"],
                                  **({"values": h["values"]} if len(h["values"]) > 1 else {}),
                                  "raw": h["raw"], "unit": target, "loc": q["pid"], "quote": _snippet(t, h),
                                  "score": score, "dist": dist, "why": why})
            found.sort(key=lambda x: (-x["score"], x["dist"]))
            cands[var] = found[:5]
        pid = f"PP{len(items) + 1:04d}"
        tmpl = {"pending_id": pid, "formula": rule["formula"], "subject": subject,
                "loc": g["loc"], "quote": g["quote"],
                "inputs": {v: {"value": have[v]["value"], "unit": have[v]["unit"], "loc": loc} for v in have}}
        for var in missing:
            tmpl["inputs"][var] = {"value": None, "unit": rule["vars"][var][3], "loc": "", "quote": "待核实后填写"}
        items.append({
            "id": pid, "rule": g["rule"], "rule_name": rule["name"], "formula": rule["expr"],
            "from_calc": g["from_calc"], "loc": g["loc"], "subject": subject, "quote": g["quote"],
            "skip_reasons": g["reasons"], "have": have, "missing": missing, "ranged": ranged,
            "missing_labels": {v: rule["vars"][v][0] for v in missing},
            "candidates": cands,
            "candidate_found": {v: bool(cands.get(v)) for v in missing},
            "todo": (f"核实 {('、'.join(rule['vars'][v][0] for v in missing))} 与本句是否同对象同口径"
                     f"（片名/圩型/现状或规划/设计阶段）"
                     + ("；本句是并列/区间值，须先逐项配对再算" if ranged else "")
                     + "；成立则补全命题并给出 loc 与逐字 quote 交 formula_lib 复算；"
                     f"全文确实没有或口径不同的，写入 unresolved 并说明。"),
            "proposition_template": tmpl,
        })
    return items


def merge_propositions(run: Path, items):
    """把 S4-calc*.json 里的 propositions / unresolved 并入 <run>/calc_propositions.json（供 calc_review 复算）。"""
    out = run / "calc_propositions.json"
    tdir = run / "tasks" / "out"
    srcs = sorted(tdir.glob("S4-calc*.json")) + sorted(tdir.glob("calc_propositions*.json"))
    if not srcs:
        # 没有任务输出时不碰已有文件：人工直接写的 calc_propositions.json 照旧由 calc_review 读取
        return {"file": str(out), "propositions": 0, "unresolved": 0, "task_files": [],
                "skipped": "tasks/out 下没有命题文件，保留现有 calc_propositions.json"}
    props, unresolved = [], []      # 有任务输出就只认任务输出：删掉的命题不会从旧文件里复活
    seen_p, seen_u, files = set(), set(), []
    for f in srcs:
        try:
            data = json.loads(f.read_text(encoding="utf-8-sig"))
        except Exception:
            continue
        files.append(f.name)
        for x in (data.get("propositions") or []) if isinstance(data, dict) else []:
            if isinstance(x, dict) and x.get("inputs"):
                k = json.dumps(x, ensure_ascii=False, sort_keys=True)
                if k not in seen_p:
                    seen_p.add(k)
                    props.append(x)
        for x in (data.get("unresolved") or []) if isinstance(data, dict) else []:
            if isinstance(x, dict) and x.get("pending_id"):
                k = json.dumps(x, ensure_ascii=False, sort_keys=True)
                if k not in seen_u:
                    seen_u.add(k)
                    unresolved.append(x)
    dump = {"schema": "dr-dr/calc-propositions@1", "source_files": files,
            "propositions": props, "unresolved": unresolved}
    out.write_text(json.dumps(dump, ensure_ascii=False, indent=1), encoding="utf-8")
    return {"file": str(out), "propositions": len(props), "unresolved": len(unresolved), "task_files": files}


def processed_ids(run: Path):
    """已处理的待复核命题：写了命题的、或明确写了补不上的。"""
    done = {}
    p = run / "calc_propositions.json"
    if not p.exists():
        return done
    try:
        raw = json.loads(p.read_text(encoding="utf-8-sig"))
    except Exception:
        return done
    for x in (raw.get("propositions") or []) if isinstance(raw, dict) else []:
        if isinstance(x, dict) and x.get("pending_id"):
            done[x["pending_id"]] = "proposition"
    for x in (raw.get("unresolved") or []) if isinstance(raw, dict) else []:
        if isinstance(x, dict) and x.get("pending_id"):
            done.setdefault(x["pending_id"], "unresolved")
    return done


def main():
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    ap = argparse.ArgumentParser(description="待复核计算命题：生成 / 回收")
    ap.add_argument("--extract", required=True)
    ap.add_argument("--out", required=True, help="<run>/calc 目录")
    ap.add_argument("--collect", action="store_true", help="回收 tasks/out/S4-calc*.json 的命题到 calc_propositions.json")
    a = ap.parse_args()
    run = Path(a.out).resolve().parent
    if a.collect:
        info = merge_propositions(run, [])
        print(f"[pending_props] 回收命题：{info['propositions']} 条、补不上 {info['unresolved']} 条"
              f"（来自 {len(info['task_files'])} 个 S4-calc 文件）→ {info['file']}")
        return 0

    doc = json.loads((Path(a.extract) / "doc.json").read_text(encoding="utf-8"))
    calc_path = Path(a.out) / "calc_checks.json"
    calc = json.loads(calc_path.read_text(encoding="utf-8")) if calc_path.exists() else []
    if isinstance(calc, dict):
        calc = calc.get("checks") or []
    items = build_pending(doc, calc)
    done = processed_ids(run)
    for it in items:
        it["processed"] = done.get(it["id"], "")
    out = Path(a.out) / "pending_propositions.json"
    out.write_text(json.dumps({
        "schema": SCHEMA, "generated_at": _dt.datetime.now().isoformat(timespec="seconds"),
        "count": len(items), "processed": sum(1 for x in items if x["processed"]),
        "items": items,
        "note": ("待复核命题不是问题，也不改任何判定。它列出计算复核因句内缺输入而跳过的关系、本句已有的输入、"
                 "还缺什么、全文里可能补上的候选。候选只是线索：必须核实同对象同口径后才能写成命题；"
                 "命题由 formula_lib 复算并回扫，结果进 calc_checks.json（source=calc_proposition）。"
                 "补不上的写入 tasks/out/S4-calc*.json 的 unresolved，不要硬凑。"),
    }, ensure_ascii=False, indent=1), encoding="utf-8")
    # 汇总里带上数量，报告与任务书都从这里读
    sp = Path(a.out) / "calc_summary.json"
    if sp.exists():
        try:
            summ = json.loads(sp.read_text(encoding="utf-8"))
            summ["pending_propositions"] = {"count": len(items),
                                            "processed": sum(1 for x in items if x["processed"]),
                                            "file": "calc/pending_propositions.json"}
            sp.write_text(json.dumps(summ, ensure_ascii=False, indent=1), encoding="utf-8")
        except Exception:
            pass
    n_nocand = sum(1 for x in items if not all(x["candidate_found"].values()))
    print(f"[pending_props] 待复核计算命题 {len(items)} 条（已处理 {sum(1 for x in items if x['processed'])}；"
          f"其中 {n_nocand} 条全文没有可用的候选输入）→ {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
