# -*- coding: utf-8 -*-
"""计算复核引擎：从正文抽取数字+单位三元组，按 packages/hydro/formulas.json 的规则重算。
另支持模型给出的“计算命题”（<run>/calc_propositions.json 或 --propositions 文件），
由 formula_lib 做 W=Q·T、R=W/F、α=R/P、Q/F、P=1/T、单位换算、占比、分项求和，
以及受限四则表达式（E1-自定义）；数值一律由本脚本复算，不允许模型直接下错数结论。
输出 <out>/calc_checks.json、<out>/calc_summary.json。
用法: python scripts/calc/calc_review.py --extract _run/anhui/extract --out _run/anhui/calc [--propositions file.json]
"""
import argparse, json, re, sys
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(Path(__file__).resolve().parent))
from formula_lib import evaluate_propositions  # noqa: E402
U_FLOW = r"(?:m3|m³|m\^3)\s*/\s*s"
U_AREA = r"(?:km2|km²|km\^2|平方公里)"


def split_sentences(text):
    return [s for s in re.split(r"[。\n]", text) if s.strip()]


def dec_places(numstr):
    return len(numstr.split(".")[1]) if "." in numstr else 0


def fmt(x, nd=3):
    return f"{x:.{nd}f}".rstrip("0").rstrip(".")


class Calc:
    def __init__(self):
        self.checks = []

    def add(self, **kw):
        cid = f"C{len(self.checks)+1:04d}"
        rec = {"id": cid, **kw}
        self.checks.append(rec)
        return rec


def extract_area(sent):
    m = re.search(r"(?:抽排面积|排区面积|排涝面积|片区面积|控制面积|集雨面积)(?:约|共|为)?\s*(\d+(?:\.\d+)?)\s*" + U_AREA, sent)
    return (m.group(1), m.group(0)) if m else None


def extract_flow(sent):
    m = re.search(r"(?:抽排流量共|抽排流量|排涝总流量|排涝流量共|排涝流量|设计排涝流量|设计流量)(?:约|共|为)?\s*(\d+(?:\.\d+)?)\s*" + U_FLOW, sent)
    return (m.group(1), m.group(0)) if m else None


def drainage_modulus_rule(doc, calc):
    keyword_ps = 0
    for p in doc["paragraphs"]:
        text = p.get("text") or ""
        if "排涝模数" not in text:
            continue
        keyword_ps += 1
        for sent in split_sentences(text):
            if "排涝模数" not in sent:
                continue
            quote = sent.strip()
            # --- 并列多站：排涝模数分别为 a、b和c ---
            mlist = re.search(r"排涝模数分别为\s*([\d.]+(?:\s*[、，,和及]\s*[\d.]+)+)", sent)
            if mlist:
                qs = [x for x in re.findall(r"\d+(?:\.\d+)?", mlist.group(1))]
                am = re.search(r"(?:抽排面积|排区面积|排涝面积)分别为\s*([^，。]+)", sent)
                areas = re.findall(r"(\d+(?:\.\d+)?)\s*" + U_AREA, am.group(1)) if am else []
                flows = []
                unif = re.search(r"排涝流量均为\s*(\d+(?:\.\d+)?)\s*" + U_FLOW, sent)
                expl = re.search(r"排涝流量为\s*(\d+(?:\.\d+)?)\s*" + U_FLOW, sent)
                if unif and expl and len(areas) == len(qs) and len(areas) >= 2:
                    flows = [expl.group(1)] + [unif.group(1)] * (len(areas) - 1)
                if len(areas) == len(qs) == len(flows) and areas:
                    # 站点名（取"现有"之后到"站"前，粗略）
                    nm = re.search(r"现有(.+?)\d+座排涝泵站", sent)
                    names = [re.sub(r"[、，和及]", "", x).strip() for x in nm.group(1).split("、")] if nm else []
                    for i, (a, fl, q) in enumerate(zip(areas, flows, qs)):
                        an, fn, qn = float(a), float(fl), float(q)
                        exp = fn / an
                        tol = 0.5 * 10 ** (-dec_places(q)) + 1e-9
                        ok = abs(exp - qn) <= tol
                        calcb = f"{fl} ÷ {a} = {fmt(exp, 4)}；文中排涝模数 {q}，差 {fmt(abs(exp-qn),4)}，容差 ±{fmt(tol,4)}"
                        station = names[i] if i < len(names) else f"第{i+1}站"
                        calc.add(rule="drainage_modulus", rule_name="排涝模数复核", status="pass" if ok else "fail",
                                 loc=[p["pid"]], quote=quote, inputs=[
                                     {"name": "排涝面积A", "value": an, "unit": "km2", "loc": p["pid"]},
                                     {"name": "排涝流量Q", "value": fn, "unit": "m3/s", "loc": p["pid"]}],
                                 formula="q = Q / A", expression=calcb, stated=qn, expected=round(exp, 4),
                                 unit="m3/s/km2", tolerance=tol, deviation=round(abs(exp - qn), 4),
                                 deviation_rel=round(abs(exp - qn) / qn, 4) if qn else None,
                                 subject=station, detail=f"{station}站：{calcb}。")
                else:
                    calc.add(rule="drainage_modulus", rule_name="排涝模数复核", status="skip",
                             loc=[p["pid"]], quote=quote, reason="并列模数，但面积/流量列表无法唯一配对（缺面积或流量列表）")
                continue
            # --- 单值 / 区间 ---
            qm = re.findall(r"排涝模数(?:约为|约|为)?\s*(\d+(?:\.\d+)?)(?:\s*[～~—\-至]\s*(\d+(?:\.\d+)?))?\s*" + U_FLOW + r"\s*/\s*" + U_AREA, sent)
            if len(qm) == 0:
                continue
            if len(qm) > 1:
                calc.add(rule="drainage_modulus", rule_name="排涝模数复核", status="skip",
                         loc=[p["pid"]], quote=quote, reason=f"同一句出现 {len(qm)} 个排涝模数（如保庄圩/农田区分别列值），无法唯一配对")
                continue
            q, q2 = qm[0]
            area = extract_area(sent); flow = extract_flow(sent)
            if not area or not flow:
                calc.add(rule="drainage_modulus", rule_name="排涝模数复核", status="skip", loc=[p["pid"]], quote=quote,
                         reason="句中缺排涝面积" if not area else "句中缺排涝流量")
                continue
            an, fn = float(area[0]), float(flow[0])
            exp = fn / an
            if q2:
                lo, hi = sorted((float(q), float(q2)))
                tol = 0.05
                ok = (lo - tol) <= exp <= (hi + tol)
                calcb = f"{fn} ÷ {an} = {fmt(exp,4)}；文中区间 {q}～{q2}，{'落在区间内' if ok else '落在区间外'}"
                calc.add(rule="drainage_modulus", rule_name="排涝模数复核", status="pass" if ok else "fail",
                         loc=[p["pid"]], quote=quote, inputs=[
                             {"name": "排涝面积A", "value": an, "unit": "km2", "loc": p["pid"]},
                             {"name": "排涝流量Q", "value": fn, "unit": "m3/s", "loc": p["pid"]}],
                         formula="q = Q / A", expression=calcb, stated=[lo, hi], expected=round(exp, 4),
                         unit="m3/s/km2", tolerance=tol, deviation=0, deviation_rel=0,
                         subject="", detail=f"区间复核：{calcb}。")
            else:
                qn = float(q)
                tol = 0.5 * 10 ** (-dec_places(q)) + 1e-9
                ok = abs(exp - qn) <= tol
                calcb = f"{fn} ÷ {an} = {fmt(exp,4)}；文中排涝模数 {q}，差 {fmt(abs(exp-qn),4)}，容差 ±{fmt(tol,4)}"
                calc.add(rule="drainage_modulus", rule_name="排涝模数复核", status="pass" if ok else "fail",
                         loc=[p["pid"]], quote=quote, inputs=[
                             {"name": "排涝面积A", "value": an, "unit": "km2", "loc": p["pid"]},
                             {"name": "排涝流量Q", "value": fn, "unit": "m3/s", "loc": p["pid"]}],
                         formula="q = Q / A", expression=calcb, stated=qn, expected=round(exp, 4),
                         unit="m3/s/km2", tolerance=tol, deviation=round(abs(exp - qn), 4),
                         deviation_rel=round(abs(exp - qn) / qn, 4) if qn else None,
                         subject="", detail=f"排涝模数复核：{calcb}。")
    return {"paragraphs_with_keyword": keyword_ps}


def installed_capacity_rule(doc, calc):
    keyword_ps = 0
    for p in doc["paragraphs"]:
        text = p.get("text") or ""
        if "总装机" not in text or "kW" not in text:
            continue
        keyword_ps += 1
        for sent in split_sentences(text):
            if "总装机" not in sent or "kW" not in sent:
                continue
            quote = sent.strip()
            # 多组单机容量
            n_single = len(re.findall(r"单机容量(?:为)?\s*[\d.]+\s*kW", sent))
            groups = re.findall(r"(\d+)\s*台[^，。；、（）()]*?[（(]单机容量为?\s*([\d.]+)\s*kW[）)]", sent)
            total_m = re.search(r"总装机(?:容量)?\s*(?:为|约|共)?\s*(\d+(?:\.\d+)?)\s*kW", sent)
            if len(groups) >= 2 and total_m:
                total = float(total_m.group(1))
                s = sum(int(n) * float(pw) for n, pw in groups)
                ok = abs(s - total) <= 0.5
                expr = " + ".join(f"{n}×{pw}" for n, pw in groups) + f" = {fmt(s,2)}"
                calc.add(rule="installed_capacity_groups", rule_name="总装机=Σ(台数×单机功率)", status="pass" if ok else "fail",
                         loc=[p["pid"]], quote=quote,
                         inputs=[{"name": f"第{i+1}组", "count": int(n), "unit_power_kW": float(pw), "loc": p["pid"]} for i, (n, pw) in enumerate(groups)],
                         formula="P_total = Σ n_i × P_i", expression=f"{expr}；文中总装机 {total_m.group(1)}kW，差 {fmt(abs(s-total),2)}kW",
                         stated=total, expected=round(s, 2), unit="kW", tolerance=0.5,
                         deviation=round(abs(s - total), 2), deviation_rel=round(abs(s - total) / total, 4) if total else None,
                         subject="", detail=f"装机分组复核：{expr}；文称总装机 {total_m.group(1)}kW。")
                continue
            if n_single > 1:
                calc.add(rule="installed_capacity_groups", rule_name="总装机=Σ(台数×单机功率)", status="skip",
                         loc=[p["pid"]], quote=quote, reason="句中多个单机容量但未能配对台数/括号单位")
                continue
            # 单一单机容量。先定位“单机…kW”，再向前取紧邻的那组台数：瓦埠湖实测“布置6台…单机功率4200kW…”
            # “设6台…单机装机功率 4200kW…”三个数齐全却因句式不认而 skip；取紧邻台数又避免把句中别的“N台设备”当成泵组数。
            rule = "installed_capacity_uniform"
            n_s = pw_s = tot_s = None
            m_unit = re.search(r"单机(?:装机)?(?:容量|容重|功率)?\s*(?:为|约|是)?\s*([\d.]+)\s*kW", sent)
            m_tot = re.search(r"总装机(?:容量)?\s*(?:为|约|共|是)?\s*([\d.]+)\s*kW", sent)
            if m_unit and m_tot and m_unit.end() <= m_tot.start():
                heads = list(re.finditer(r"(?:装机|共设|布置|设|安装|选用|配置)\s*(\d+)\s*台", sent[:m_unit.start()]))
                if heads:
                    n_s, pw_s, tot_s = heads[-1].group(1), m_unit.group(1), m_tot.group(1)
            if n_s is None:
                m = re.search(r"装机\s*(\d+)\s*台\s*([\d.]+)\s*kW\s*[，,]\s*总装机\s*(?:为|约|共)?\s*([\d.]+)\s*kW", sent)
                if m:
                    n_s, pw_s, tot_s = m.group(1), m.group(2), m.group(3)
            if n_s is None:
                calc.add(rule=rule, rule_name="总装机=台数×单机功率", status="skip",
                         loc=[p["pid"]], quote=quote, reason="句中未同时给出 台数/单机功率/总装机（或句式不支持）")
                continue
            exp = int(n_s) * float(pw_s)
            tot = float(tot_s)
            ok = abs(exp - tot) <= 0.5
            calc.add(rule=rule, rule_name="总装机=台数×单机功率", status="pass" if ok else "fail",
                     loc=[p["pid"]], quote=quote,
                     inputs=[{"name": "台数N", "value": int(n_s), "unit": "台", "loc": p["pid"]},
                             {"name": "单机功率", "value": float(pw_s), "unit": "kW", "loc": p["pid"]}],
                     formula="P_total = N × P_unit", expression=f"{n_s} × {pw_s} = {fmt(exp,2)}；文中总装机 {tot_s}kW",
                     stated=tot, expected=round(exp, 2), unit="kW", tolerance=0.5,
                     deviation=round(abs(exp - tot), 2), deviation_rel=round(abs(exp - tot) / tot, 4) if tot else None,
                     subject="", detail=f"装机功率复核：{n_s}×{pw_s}={fmt(exp,2)}kW，文称总装机 {tot_s}kW。")
    return {"paragraphs_with_keyword": keyword_ps}


def component_sum_rule(doc, calc):
    for p in doc["paragraphs"]:
        text = p.get("text") or ""
        if "治理总面积" not in text or "治理面积" not in text:
            continue
        for sent in split_sentences(text):
            if "治理总面积" not in sent:
                continue
            tm = re.search(r"治理面积为?\s*(\d+(?:\.\d+)?)\s*" + U_AREA, sent)
            comps = re.findall(r"治理总面积\s*(\d+(?:\.\d+)?)\s*" + U_AREA, sent)
            if not tm or len(comps) < 2:
                continue
            total = float(tm.group(1)); s = sum(float(c) for c in comps)
            tol = 0.5 * 10 ** (-dec_places(tm.group(1))) + 1e-9
            ok = abs(total - s) <= tol
            calc.add(rule="component_sum_areas", rule_name="分项治理面积合计复核", status="pass" if ok else "fail",
                     loc=[p["pid"]], quote=sent.strip(),
                     inputs=[{"name": f"分项{i+1}", "value": float(c), "unit": "km2", "loc": p["pid"]} for i, c in enumerate(comps)],
                     formula="A_total = Σ A_i",
                     expression=f"{' + '.join(comps)} = {fmt(s,2)}；文中总数 {tm.group(1)}km2，整数精度修约容差 ±{fmt(tol,2)}",
                     stated=total, expected=round(s, 2), unit="km2", tolerance=tol,
                     deviation=round(abs(total - s), 2), deviation_rel=round(abs(total - s) / total, 4) if total else None,
                     subject="", detail=f"治理面积分项合计：{' + '.join(comps)} = {fmt(s,2)} km²，总数 {tm.group(1)} km²，差 {fmt(abs(total-s),2)}，在修约容差内。")
    return {}


def proposition_rule(calc, path):
    """读取模型命题（JSON 数组或 {"propositions":[...]}），逐条由 formula_lib 复算。"""
    path = Path(path)
    if not path.exists():
        return {"file": str(path), "count": 0, "evaluated": 0, "error": "文件不存在"}
    try:
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception as e:
        return {"file": str(path), "count": 0, "evaluated": 0, "error": f"JSON 解析失败: {e}"}
    props = raw.get("propositions") if isinstance(raw, dict) else raw
    if not isinstance(props, list):
        return {"file": str(path), "count": 0, "evaluated": 0, "error": "需为数组或 {propositions:[...]}"}
    recs = evaluate_propositions(props)
    for rec in recs:
        rec.pop("id", None)
        calc.add(**rec)
    return {"file": str(path), "count": len(props), "evaluated": len(recs)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--extract", required=True)
    ap.add_argument("--out", default="")
    ap.add_argument("--propositions", default="", help="模型给出的计算命题 JSON（默认自动找 <run>/calc_propositions.json）")
    a = ap.parse_args()
    ext = Path(a.extract)
    out = Path(a.out) if a.out else ext.parent / "calc"
    out.mkdir(parents=True, exist_ok=True)
    doc = json.loads((ext / "doc.json").read_text(encoding="utf-8"))
    calc = Calc()
    cov = {}
    cov["drainage_modulus"] = drainage_modulus_rule(doc, calc)
    cov["installed_capacity"] = installed_capacity_rule(doc, calc)
    cov["component_sum_areas"] = component_sum_rule(doc, calc)
    props_path = Path(a.propositions) if a.propositions else (out.parent / "calc_propositions.json")
    prop_meta = None
    if a.propositions or props_path.exists():
        prop_meta = proposition_rule(calc, props_path)
        cov["propositions"] = prop_meta
        if prop_meta.get("error"):
            print("[calc_review] propositions:", prop_meta["error"])
    (out / "calc_checks.json").write_text(json.dumps(calc.checks, ensure_ascii=False, indent=1), encoding="utf-8")
    from collections import Counter
    cnt = Counter(c["status"] for c in calc.checks)
    summary = {"total": len(calc.checks), "pass": cnt.get("pass", 0), "fail": cnt.get("fail", 0),
               "skip": cnt.get("skip", 0), "coverage": cov,
               "rules": sorted(set(c["rule"] for c in calc.checks)),
               "propositions": prop_meta or {"count": 0, "evaluated": 0}}
    (out / "calc_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    print("calc checks:", summary)
    for c in calc.checks:
        if c["status"] == "fail":
            print("  FAIL", c["id"], c["rule"], c["loc"], c["expression"][:160])
        elif c["status"] == "skip":
            print("  skip", c["id"], c["rule"], c["loc"], c.get("reason", "")[:80])


if __name__ == "__main__":
    main()
