# -*- coding: utf-8 -*-
"""formula_eval.py — P2.4 计算库命令行（公式复算 / 单位换算 / 受限四则 E1-自定义）。

例子:
  # 洪量 W=Q·T；Q=100 m3/s，T=24 h，文中 864 万m³（末位±1）
  python scripts/calc/formula_eval.py --formula W=Q*T --inputs "{\"Q\":100,\"T\":24}" --stated 864 --stated-unit 万m³

  # 单位换算
  python scripts/calc/formula_eval.py --convert 1.5 --from km2 --to 万亩   # → 0.225 万亩

  # 批量命题（calc_review 也会自动读取 <run>/calc_propositions.json）
  python scripts/calc/formula_eval.py --propositions _run/anhui/calc_propositions.json --out _run/anhui/calc/proposition_results.json

  # 库外四则表达式 → rule_name "E1-自定义"
  python scripts/calc/formula_eval.py --formula "expr" --expr "(W-V)/8.64" --inputs "{\"W\":153,\"V\":48}" --stated 12.15
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from formula_lib import (FORMULAS, E1_CUSTOM, convert_unit, conversion_factor,  # noqa: E402
                        evaluate_proposition, evaluate_propositions, resolve_formula)


def _print(obj):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    print(json.dumps(obj, ensure_ascii=False, indent=1))


def main():
    ap = argparse.ArgumentParser(description="design-report-deep-review 计算库 CLI（P2.4）")
    ap.add_argument("--list", action="store_true", help="列出内置公式")
    ap.add_argument("--propositions", default="", help="批量命题 JSON 文件（数组或 {propositions:[...]}）")
    ap.add_argument("--out", default="", help="批量结果写文件；缺省打印到 stdout")
    ap.add_argument("--formula", default="", help="formula id / 公式别名，或 'expr'（自定义）")
    ap.add_argument("--expr", default="", help="受限四则表达式（不填 --formula 时也可单独使用）")
    ap.add_argument("--inputs", default="{}", help="JSON 对象 {变量: 数值 或 {value,unit,loc}}")
    ap.add_argument("--inputs-file", default="", help="从 UTF-8 JSON 文件读 inputs（PowerShell 引号更省心）")
    ap.add_argument("--stated", default=None, help="文中声明的值（数字）")
    ap.add_argument("--stated-unit", default="", help="文中声明的单位 / 结果单位")
    ap.add_argument("--unit", default="", help="同 --stated-unit（别名）")
    ap.add_argument("--tolerance", type=float, default=None, help="绝对容差；缺省按文中值末位 ±1")
    ap.add_argument("--tolerance-rel", type=float, default=None, help="相对容差（如简化公式 0.10）")
    ap.add_argument("--loc", default="", help="段落号，如 P0123")
    ap.add_argument("--quote", default="", help="原文片段（核对用）")
    ap.add_argument("--subject", default="", help="对象/站名")
    ap.add_argument("--from", dest="from_unit", default="", help="单位换算源单位")
    ap.add_argument("--to", dest="to_unit", default="", help="单位换算目标单位")
    ap.add_argument("--convert", default=None, help="单位换算的数值")
    a = ap.parse_args()

    if a.list:
        _print({"schema": "dr-dr/formula-lib-cli@1",
                "formulas": [{"id": k, "name": v["name"], "formula": v["formula"], "result_unit": v["result_unit"]}
                             for k, v in FORMULAS.items()]})
        return 0

    if a.convert is not None:
        try:
            v = float(a.convert)
            out = convert_unit(v, a.from_unit, a.to_unit)
            _print({"ok": True, "value": v, "from_unit": a.from_unit, "to_unit": a.to_unit,
                    "result": out, "factor": conversion_factor(a.from_unit, a.to_unit)})
            return 0
        except Exception as e:  # noqa: BLE001
            _print({"ok": False, "error": str(e)})
            return 1

    if a.propositions:
        p = Path(a.propositions)
        try:
            raw = json.loads(p.read_text(encoding="utf-8-sig"))
            props = raw.get("propositions") if isinstance(raw, dict) else raw
            recs = evaluate_propositions(props)
        except Exception as e:  # noqa: BLE001
            _print({"ok": False, "error": f"{p}: {e}"})
            return 1
        out_obj = {"schema": "dr-dr/calc-proposition-results@1", "source": str(p),
                   "total": len(recs), "results": recs}
        if a.out:
            Path(a.out).parent.mkdir(parents=True, exist_ok=True)
            Path(a.out).write_text(json.dumps(out_obj, ensure_ascii=False, indent=1), encoding="utf-8")
            print(f"[formula_eval] {len(recs)} 条命题 → {a.out}")
        else:
            _print(out_obj)
        return 0

    if not a.formula and not a.expr:
        ap.print_help()
        return 2
    try:
        if a.inputs_file:
            inputs = json.loads(Path(a.inputs_file).read_text(encoding="utf-8-sig"))
        else:
            inputs = json.loads(a.inputs or "{}")
    except Exception as e:  # noqa: BLE001
        _print({"ok": False, "error": f"--inputs 不是 JSON: {e}"})
        return 1
    prop = {"formula": a.formula or "expr", "inputs": inputs, "loc": a.loc, "quote": a.quote,
            "subject": a.subject}
    if a.expr:
        prop["expr"] = a.expr
    if a.stated is not None:
        try:
            prop["stated"] = float(a.stated)
        except ValueError:
            prop["stated"] = a.stated
    if a.unit or a.stated_unit:
        prop["unit"] = a.unit or a.stated_unit
        prop["stated_unit"] = a.stated_unit or a.unit
    if a.tolerance is not None:
        prop["tolerance"] = a.tolerance
    if a.tolerance_rel is not None:
        prop["tolerance_rel"] = a.tolerance_rel
    try:
        rec = evaluate_proposition(prop)
    except Exception as e:  # noqa: BLE001
        _print({"ok": False, "error": str(e)})
        return 1
    rec["ok"] = rec.get("status") in ("pass", "skip")
    _print(rec)
    return 0 if rec.get("status") in ("pass", "skip") else 1


if __name__ == "__main__":
    sys.exit(main())
