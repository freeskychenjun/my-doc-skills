# -*- coding: utf-8 -*-
"""formula_lib.py — P2.4 计算库：公式复算 + 单位换算 + 受限四则表达式（E1-自定义）。

本模块只做“给定输入 → 数值复算”，不判哪句话是问题；调用方（calc_review / formula_eval）
把复算结果包装成 calc_checks 条目。容差默认按文中值的末位 ±1（方案 §8），
也可由命题显式给 tolerance 或 tolerance_rel（如简化公式用 0.10）。

内置 formula id（也接受常见别名）:
  drainage_discharge        Q = q × F
  volume_flow_time          W = Q × T      （Q: m³/s，T: h → W: m³，内部 ×3600）
  runoff_depth              R = W / F      （W: m³，F: km² → R: mm）
  runoff_coefficient        α = R / P
  peak_modulus              Q / F          （→ m³/s/km²）
  frequency_period          P = 1 / T      （默认小数；stated_unit="%" 时按百分数比较）
  component_sum             S = Σ x_i
  share                     x / total      （默认比值；stated_unit="%" 时按百分数比较）
  unit_conversion           按 numeric_units.py 的系数做同量纲换算
  custom_expression         受限四则表达式（AST 白名单，不执行任意代码），标 E1-自定义

单位换算不另存系数表：直接从 scripts/evidence/numeric_units.py 的 UNITS / convert 取。
"""
from __future__ import annotations

import ast
import json
import math
import re
import sys
from decimal import Decimal, InvalidOperation
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parents[2]
EVIDENCE_DIR = SKILL_ROOT / "scripts" / "evidence"
if str(EVIDENCE_DIR) not in sys.path:
    sys.path.insert(0, str(EVIDENCE_DIR))
import numeric_units as nu  # noqa: E402

SCHEMA = "dr-dr/calc-proposition@1"
E1_CUSTOM = "E1-自定义"
MAX_EXPR_LEN = 200
MAX_EXPR_NODES = 80
MAX_ABS_VALUE = 1e300

# 单位别名（numeric_units 表里已有大小写/上标写法；这里只补少数控制台常用写法）
UNIT_ALIASES = {
    "m3/s": "m3/s", "m³/s": "m3/s", "L/s": "L/s", "l/s": "L/s", "升/秒": "L/s",
    "km2": "km2", "km²": "km2", "平方公里": "km2", "万亩": "万亩",
    "万m3": "万m³", "万m³": "万m³", "万m3": "万m³", "10⁴m³": "10⁴m³", "10^4m3": "10⁴m³",
    "10⁴m3": "10⁴m³", "10^4m³": "10⁴m³", "亿m3": "亿m³", "亿m³": "亿m³",
    "m3": "m3", "m³": "m3", "立方米": "m3", "万立方米": "万m³", "亿立方米": "亿m³",
    "mm": "mm", "毫米": "mm", "m": "m", "米": "m", "h": "h", "小时": "h", "min": "min",
    "%": "%", "1": "1", "年": "年", "a": "年", "year": "年",
}


def _canon_unit(unit: str) -> str:
    u = str(unit or "").strip().replace(" ", "")
    u = u.replace("^", "^")  # keep
    if not u:
        return ""
    if u in UNIT_ALIASES:
        return UNIT_ALIASES[u]
    if u in nu.UNITS:
        return u
    # 常见乘点/斜杠差异
    alt = u.replace("·", "").replace("（", "(").replace("）", ")")
    for k in nu.UNITS:
        if k.replace(" ", "") == alt:
            return k
    return u


def unit_class(unit: str):
    u = _canon_unit(unit)
    if u == "1":
        return "ratio"
    if u in nu.UNITS:
        return nu.UNITS[u][0]
    return None


def convert_unit(value: float, from_unit: str, to_unit: str) -> float:
    """同量纲单位换算，系数来自 numeric_units.UNITS/convert。跨量纲/未知单位抛 ValueError。"""
    f = _canon_unit(from_unit)
    t = _canon_unit(to_unit)
    if not f or not t:
        raise ValueError(f"单位不能为空: {from_unit!r} -> {to_unit!r}")
    # numeric_units 的 ratio（%、‰）基准单位写作 "1"，但没有把裸 "1" 列为可检索的键；
    # 这里补一个无量纲单位 "1"（系数 1），使 α、P、share 可在 0.4 与 40% 之间换算。
    info = {"1": ("ratio", "1", 1.0), **nu.UNITS}
    if f not in info or t not in info:
        raise ValueError(f"未知单位: {from_unit!r} -> {to_unit!r}")
    if info[f][0] != info[t][0]:
        raise ValueError(f"量纲不一致: {from_unit!r}({info[f][0]}) -> {to_unit!r}({info[t][0]})")
    if info[f][1] != info[t][1]:
        raise ValueError(f"基准单位不一致: {from_unit!r}({info[f][1]}) -> {to_unit!r}({info[t][1]})")
    return float(value) * info[f][2] / info[t][2]


def conversion_factor(from_unit: str, to_unit: str) -> float:
    return convert_unit(1.0, from_unit, to_unit)


# ---------------------------------------------------------------------------
# 内置公式元数据与计算
# ---------------------------------------------------------------------------
FORMULAS = {
    "drainage_discharge": {
        "name": "排涝流量复核（Q=q·F）", "formula": "Q = q × F",
        "vars": {"q": ("m3/s/km2", "排涝模数q"), "F": ("km2", "排涝面积F")},
        "result_unit": "m3/s",
        "aliases": ["q_f_discharge", "q=q*f", "Q=qF", "discharge_from_modulus"],
    },
    "volume_flow_time": {
        "name": "洪量复核（W=Q·T）", "formula": "W = Q × T",
        "vars": {"Q": ("m3/s", "流量Q"), "T": ("h", "历时T")},
        "result_unit": "m3", "seconds_factor": 3600.0,
        "aliases": ["w=q*t", "w=q·t", "W=Q×T", "volume_from_flow_time", "volume_flow"],
    },
    "runoff_depth": {
        "name": "径流深复核（R=W/F）", "formula": "R = W / F",
        "vars": {"W": ("m3", "径流量W"), "F": ("km2", "面积F")},
        "result_unit": "mm",
        "aliases": ["r=w/f", "r=w÷f", "runoff_depth_wf", "depth_from_volume"],
    },
    "runoff_coefficient": {
        "name": "径流系数复核（α=R/P）", "formula": "α = R / P",
        "vars": {"R": ("mm", "径流深R"), "P": ("mm", "降雨量P")},
        "result_unit": "1",
        "aliases": ["α=r/p", "alpha=r/p", "runoff_coefficient_rp", "alpha"],
    },
    "peak_modulus": {
        "name": "洪峰模数复核（Q/F）", "formula": "Q / F",
        "vars": {"Q": ("m3/s", "洪峰流量Q"), "F": ("km2", "面积F")},
        "result_unit": "m3/s/km2",
        "aliases": ["q/f", "q÷f", "peak_discharge_modulus", "flood_peak_modulus"],
    },
    "frequency_period": {
        "name": "重现期换算（P=1/T）", "formula": "P = 1 / T",
        "vars": {"T": ("年", "重现期T")}, "result_unit": "1",
        "aliases": ["p=1/t", "p=1÷t", "return_period", "frequency_from_return_period"],
    },
    "component_sum": {
        "name": "分项求和复核（Σ）", "formula": "S = Σ x_i",
        "vars": {}, "result_unit": "km2",
        "aliases": ["sum", "total_sum", "component_sum_any"],
    },
    "share": {
        "name": "占比复核（部分/合计）", "formula": "share = x / total",
        "vars": {"x": ("", "分项x"), "total": ("", "合计total")},
        "result_unit": "%",
        "aliases": ["ratio", "proportion", "percent", "占比"],
    },
    "unit_conversion": {
        "name": "单位换算复核", "formula": "target = value × factor",
        "vars": {}, "result_unit": "",
        "aliases": ["convert", "unit", "换算"],
    },
    "custom_expression": {
        "name": E1_CUSTOM, "formula": "E1-自定义（受限四则表达式）",
        "vars": {}, "result_unit": "",
        "aliases": ["custom", "expression", "E1-自定义", "自定义"],
    },
}

_ALIAS_TO_ID = {}
for _fid, _meta in FORMULAS.items():
    _ALIAS_TO_ID[_fid.lower()] = _fid
    for _a in _meta.get("aliases", []):
        _ALIAS_TO_ID[re.sub(r"\s+", "", str(_a)).lower()] = _fid


def resolve_formula(name: str):
    """把 formula id / 别名 / 公式字样归一为内置 id；认不出返回 None。"""
    if not name:
        return None
    raw = str(name).strip()
    key = re.sub(r"\s+", "", raw).lower()
    if key in _ALIAS_TO_ID:
        return _ALIAS_TO_ID[key]
    return None


def _num_token(x) -> str:
    """展示用数字：去掉无意义尾零。"""
    try:
        v = float(x)
    except Exception:
        return str(x)
    if abs(v - round(v)) < 1e-12:
        return str(int(round(v)))
    return (f"{v:.10f}").rstrip("0").rstrip(".")


def _input_half_ulp(v) -> float:
    """带小数的输入按自身末位取半个单位（3.2→0.05，4.33→0.005）；整数输入按精确值，返回 0。"""
    val = v.get("value") if isinstance(v, dict) else v
    s = str(val).strip().replace(",", "")
    if "." not in s.lower().split("e")[0]:
        return 0.0
    try:
        return float(Decimal(1).scaleb(Decimal(s).as_tuple().exponent)) / 2
    except (InvalidOperation, ValueError):
        return 0.0


def _input_round_tol(inputs, reval) -> float:
    """输入取整传到结果的误差：各带小数输入按末位半个单位扰动，取结果摆动幅度之和。

    报告里的量多半取整过：排涝模数 3.2 是 57.7/17.8=3.24 留一位小数，拿 3.2×17.8=56.96
    去对 57.7，差 0.74 只是输入取整，不是报告算错。整数输入（台数等）按精确值，不放宽。
    reval(name, delta) 返回把该输入加上 delta 后的复算值；delta=None 即原值。
    """
    if not isinstance(inputs, dict):
        return 0.0
    total = 0.0
    for name, v in inputs.items():
        if not isinstance(v, (int, float, dict)):
            continue
        d = _input_half_ulp(v)
        if not d:
            continue
        try:
            base, hi, lo = reval(name, None), reval(name, d), reval(name, -d)
        except Exception:  # noqa: BLE001 - 扰动后求不出值就不计这一项
            continue
        if not all(isinstance(x, (int, float)) for x in (base, hi, lo)):
            continue
        total += (abs(hi - base) + abs(base - lo)) / 2
    return total


def _norm_input(v):
    """接受数值或 {value,unit,loc}；返回 (float, unit|None, loc|None)。"""
    if isinstance(v, dict):
        if "value" not in v:
            raise ValueError("输入缺少 value")
        try:
            fv = float(str(v.get("value")).replace(",", ""))
        except Exception as e:
            raise ValueError(f"输入 value 不是数字: {v.get('value')!r}") from e
        return fv, (v.get("unit") or None), v.get("loc")
    try:
        return float(str(v).replace(",", "")), None, None
    except Exception as e:
        raise ValueError(f"输入不是数字: {v!r}") from e


def _default_tol(stated) -> float:
    """按文中值末位 ±1（方案 §8）。"""
    s = str(stated).strip().replace(",", "")
    try:
        d = Decimal(s)
        exp = d.as_tuple().exponent
        # Decimal('0.238') -> -3 → 0.001；整数 127 -> 0 → 1；0.5 -> 0.1
        return float(Decimal(1).scaleb(exp)) if exp < 0 else float(10 ** exp)
    except (InvalidOperation, ValueError):
        return 0.0


# ---------------------------------------------------------------------------
# 受限四则表达式：只允许数字常量、变量名、+ - * /、括号、一元正负号
# ---------------------------------------------------------------------------
_ALLOWED_NODES = (ast.Expression, ast.BinOp, ast.UnaryOp, ast.Add, ast.Sub, ast.Mult,
                  ast.Div, ast.UAdd, ast.USub, ast.Pow, ast.Constant, ast.Name, ast.Load)


class SafeExprError(ValueError):
    pass


def safe_eval(expr: str, variables: dict) -> float:
    """安全求值受限表达式：四则运算加受限的幂。拒绝函数调用、属性、比较、字符串、下标等其它语法。

    幂只开放给非负底数、|指数| ≤ 10 的情形（泄流公式 Q∝H^1.5、面积∝B^2 这类够用）；`^` 按 `**` 处理。
    溪山试点里调查员算 H^1.5 被拒，白用了 2 步预算。
    """
    if not isinstance(expr, str) or not expr.strip():
        raise SafeExprError("表达式为空")
    s = expr.strip()
    s = (s.replace("×", "*").replace("÷", "/").replace("−", "-").replace("—", "-")
           .replace("（", "(").replace("）", ")").replace("^", "**"))
    if len(s) > MAX_EXPR_LEN:
        raise SafeExprError(f"表达式过长（>{MAX_EXPR_LEN} 字符）")
    if any(ord(ch) < 32 for ch in s):
        raise SafeExprError("表达式含控制字符")
    try:
        tree = ast.parse(s, mode="eval")
    except SyntaxError as e:
        raise SafeExprError(f"表达式语法错误: {e.msg}") from e
    nodes = list(ast.walk(tree))
    if len(nodes) > MAX_EXPR_NODES:
        raise SafeExprError(f"表达式过于复杂（节点 >{MAX_EXPR_NODES}）")
    for node in nodes:
        if not isinstance(node, _ALLOWED_NODES):
            raise SafeExprError(f"不支持的语法节点: {type(node).__name__}（仅允许四则运算与受限的幂）")
        if isinstance(node, ast.Name) and (node.id not in variables):
            raise SafeExprError(f"未知变量: {node.id}")
        if isinstance(node, ast.Constant):
            if isinstance(node.value, bool) or not isinstance(node.value, (int, float)):
                raise SafeExprError("常量只能是数字")
            if not math.isfinite(float(node.value)):
                raise SafeExprError("常量不是有限数")
    vals = {}
    for k, v in (variables or {}).items():
        try:
            fv = float(v)
        except Exception as e:
            raise SafeExprError(f"变量 {k} 不是数字") from e
        if not math.isfinite(fv):
            raise SafeExprError(f"变量 {k} 不是有限数")
        vals[str(k)] = fv

    def ev(node):
        if isinstance(node, ast.Expression):
            return ev(node.body)
        if isinstance(node, ast.Constant):
            return float(node.value)
        if isinstance(node, ast.Name):
            return vals[node.id]
        if isinstance(node, ast.UnaryOp):
            x = ev(node.operand)
            return +x if isinstance(node.op, ast.UAdd) else -x
        if isinstance(node, ast.BinOp):
            a, b = ev(node.left), ev(node.right)
            if isinstance(node.op, ast.Add):
                r = a + b
            elif isinstance(node.op, ast.Sub):
                r = a - b
            elif isinstance(node.op, ast.Mult):
                r = a * b
            elif isinstance(node.op, ast.Pow):
                if abs(b) > 10:
                    raise SafeExprError("幂运算的指数绝对值不能超过 10")
                if a < 0:
                    raise SafeExprError("幂运算只支持非负底数")
                try:
                    r = a ** b
                except (OverflowError, ZeroDivisionError, ValueError) as e:
                    raise SafeExprError("幂运算溢出") from e
            else:  # Div
                if b == 0:
                    raise SafeExprError("除数为 0")
                r = a / b
            if not math.isfinite(r) or abs(r) > MAX_ABS_VALUE:
                raise SafeExprError("计算结果不是有限数或过大")
            return r
        raise SafeExprError(f"不支持的语法节点: {type(node).__name__}")

    out = ev(tree)
    if not math.isfinite(out) or abs(out) > MAX_ABS_VALUE:
        raise SafeExprError("计算结果不是有限数或过大")
    return float(out)


# ---------------------------------------------------------------------------
# 命题求值
# ---------------------------------------------------------------------------
def _input_records(names, raw_inputs):
    """规范化 inputs 字典为记录列表与数值表。"""
    recs, nums = [], {}
    for nm in names:
        if nm not in raw_inputs:
            raise ValueError(f"缺少输入变量 {nm}")
        fv, unit, loc = _norm_input(raw_inputs[nm])
        recs.append({"name": nm, "value": fv, "unit": unit or "", "loc": loc})
        nums[nm] = fv
    return recs, nums


def _builtin_calc(fid, prop):
    """返回 dict: expected_canonical, canonical_unit, inputs(list), expr_numbers。"""
    meta = FORMULAS[fid]
    raw = prop.get("inputs")
    if raw is None:
        raw = prop.get("values")
    if raw is None:
        raise ValueError("缺少 inputs")
    if not isinstance(raw, dict):
        raise ValueError("inputs 需为 {变量: 数值或 {value,unit,loc}} 的对象")
    out_unit = _canon_unit(prop.get("stated_unit") or prop.get("unit") or meta["result_unit"])
    subject = prop.get("subject") or ""

    if fid == "component_sum":
        # 允许 inputs={"items":[..]} 或直接 {"A":..,"B":..}（排除控制键）
        items = raw.get("items") if isinstance(raw.get("items"), list) else None
        if items is None:
            items = {k: v for k, v in raw.items() if k not in ("unit", "result_unit")}
            seq = list(items.items())
        else:
            seq = [(x.get("name") or f"x{i+1}" if isinstance(x, dict) else f"x{i+1}", x)
                   for i, x in enumerate(items)]
        if len(seq) < 2:
            raise ValueError("component_sum 至少需要两个分项")
        target = out_unit or prop.get("result_unit") or meta["result_unit"]
        if not target:
            raise ValueError("component_sum 需要 stated_unit/unit 或 result_unit")
        recs, total = [], 0.0
        terms = []
        for nm, v in seq:
            fv, unit, loc = _norm_input(v)
            u = _canon_unit(unit or target)
            cv = convert_unit(fv, u, target)
            recs.append({"name": str(nm), "value": fv, "unit": u, "loc": loc, "value_converted": cv})
            total += cv
            terms.append(_num_token(fv))
        return {"expected_canonical": total, "canonical_unit": target, "inputs": recs,
                "expr_numbers": " + ".join(terms), "out_unit": target}

    if fid == "share":
        need = ["x", "total"]
        recs, nums = _input_records(need, raw)
        # 两个输入必须同量纲；以 x 的单位为基准换算 total
        ux = _canon_unit(recs[0]["unit"] or (prop.get("result_unit") or ""))
        ut = _canon_unit(recs[1]["unit"] or ux)
        if ux and ut and ux != ut:
            try:
                tv = convert_unit(nums["total"], ut, ux)
            except ValueError as e:
                raise ValueError(f"share 输入量纲必须一致: {e}") from e
        elif ux and not recs[1]["unit"]:
            tv = nums["total"]
        else:
            tv = nums["total"]
        if tv == 0:
            raise ValueError("share 的合计 total 为 0")
        exp = nums["x"] / tv
        target = out_unit or "%"
        if target in ("1", "ratio", "ratio_unit"):
            target = "1"
        exp_out = convert_unit(exp, "1", target) if target not in ("1", "") else exp
        recs[0]["unit"] = recs[0]["unit"] or ux
        recs[1]["unit"] = recs[1]["unit"] or (ux or "")
        return {"expected_canonical": exp_out, "canonical_unit": target, "inputs": recs,
                "expr_numbers": f"{_num_token(nums['x'])} / {_num_token(tv)}", "out_unit": target}

    if fid == "unit_conversion":
        # 接受 inputs={"value": n} + from_unit/to_unit；或 inputs={"x": n}
        from_u = prop.get("from_unit") or prop.get("from") or ""
        to_u = prop.get("to_unit") or prop.get("to") or ""
        raw_val = None
        if isinstance(raw, dict):
            if "value" in raw:
                raw_val = raw["value"]
            elif "x" in raw:
                raw_val = raw["x"]
            elif len(raw) == 1:
                raw_val = next(iter(raw.values()))
        if raw_val is None:
            raw_val = prop.get("value")
        fv, u0, loc = _norm_input(raw_val)
        fu = _canon_unit(from_u or u0 or "")
        tu = _canon_unit(to_u or prop.get("stated_unit") or prop.get("unit") or "")
        exp = convert_unit(fv, fu, tu)
        return {"expected_canonical": exp, "canonical_unit": tu,
                "inputs": [{"name": "value", "value": fv, "unit": fu, "loc": loc}],
                "expr_numbers": f"{_num_token(fv)} {fu} → {tu}", "out_unit": tu}

    if fid == "custom_expression":
        raise ValueError("custom_expression 不由 _builtin_calc 处理")

    # ---- 简单内置公式 ----
    names = list(meta["vars"].keys())
    recs, nums = _input_records(names, raw)
    vals = {}
    for rec, nm in zip(recs, names):
        canon_default, _ = meta["vars"][nm]
        u = _canon_unit(rec["unit"] or canon_default)
        rec["unit"] = u
        # 对 T/年 等单位做本公式内特殊换算
        if fid == "frequency_period" and nm == "T":
            if u in ("年", "a", "year"):
                vals[nm] = rec["value"]
            else:
                # 不再把"天/小时"折算成年：P=1/T 的频率时间基准与文中值无法自动对齐，
                # 强行换算会产出错误的"不通过"。记 skip 交人工确认（2026-12-19 代码审查 P0-4）。
                raise ValueError(f"重现期 T 的单位是 {u!r} 而不是「年」：P=1/T 的频率时间基准与文中值"
                                 f"无法自动对齐，需人工确认（记 skip，不判 fail）")
            rec["unit_canonical"] = "年"
            continue
        try:
            cv = convert_unit(rec["value"], u, canon_default)
        except ValueError as e:
            raise ValueError(f"变量 {nm} 单位 {u!r} 不能换算为 {canon_default!r}: {e}") from e
        vals[nm] = cv
        rec["unit_canonical"] = canon_default
        rec["value_converted"] = cv

    if fid == "drainage_discharge":
        exp_c = vals["q"] * vals["F"]
    elif fid == "volume_flow_time":
        exp_c = vals["Q"] * vals["T"] * meta["seconds_factor"]
    elif fid == "runoff_depth":
        if vals["F"] == 0:
            raise ValueError("面积 F 为 0")
        exp_c = vals["W"] / (vals["F"] * 1e6) * 1000.0
    elif fid == "runoff_coefficient":
        if vals["P"] == 0:
            raise ValueError("降雨量 P 为 0")
        exp_c = vals["R"] / vals["P"]
    elif fid == "peak_modulus":
        if vals["F"] == 0:
            raise ValueError("面积 F 为 0")
        exp_c = vals["Q"] / vals["F"]
    elif fid == "frequency_period":
        if vals["T"] <= 0:
            raise ValueError("重现期 T 必须大于 0")
        exp_c = 1.0 / vals["T"]
    else:  # pragma: no cover
        raise ValueError(f"未实现的公式 {fid}")

    target = out_unit or meta["result_unit"]
    if target == "1" or target == "":
        exp_out = exp_c if target == "1" else exp_c
        target = target or meta["result_unit"]
    else:
        try:
            exp_out = convert_unit(exp_c, meta["result_unit"], target)
        except ValueError as e:
            raise ValueError(f"结果单位 {target!r} 不能由 {meta['result_unit']!r} 换算: {e}") from e
    expr_numbers = ", ".join(f"{r['name']}={_num_token(r['value'])}{(' ' + r['unit']) if r['unit'] else ''}" for r in recs)
    return {"expected_canonical": exp_out, "canonical_unit": target, "inputs": recs,
            "expr_numbers": expr_numbers, "out_unit": target}


def _result_record(prop, *, rule_name, formula_text, expected, unit, inputs, expr_numbers, status=None):
    """生成与 calc_review.Calc 条目兼容的记录（id 由调用方补）。"""
    loc = prop.get("loc")
    if isinstance(loc, str):
        loc = [loc]
    if not isinstance(loc, list):
        loc = []
    quote = str(prop.get("quote") or "")
    stated_raw = prop.get("stated")
    stated = None
    if stated_raw is not None:
        try:
            stated = float(str(stated_raw).replace(",", ""))
        except Exception:
            stated = None
    rec = {
        "rule": prop.get("rule") or None,
        "rule_name": rule_name,
        "status": status or "skip",
        "loc": loc, "quote": quote, "inputs": inputs or [],
        "formula": formula_text, "expression": f"{expr_numbers} = {_num_token(expected)} {unit}" if expr_numbers else formula_text,
        "stated": stated, "expected": round(expected, 10) if isinstance(expected, (int, float)) else expected,
        "unit": unit, "tolerance": None, "deviation": None, "deviation_rel": None,
        "subject": prop.get("subject") or "",
        "detail": "",
        "evidence_label": prop.get("evidence_label") or "E1",
        "source": "calc_proposition",
    }
    if prop.get("id"):
        rec["proposition_id"] = prop.get("id")
    if stated is not None and not isinstance(expected, (int, float)):
        # 无法求值（单位/量纲问题）的命题没有期望值，不能与文中值相减
        rec["detail"] = f"{formula_text} 无法求值（见 reason），未与文中值比对。"
    elif stated is not None:
        if prop.get("tolerance") is not None:
            tol = float(prop["tolerance"])
        elif prop.get("tolerance_rel") is not None:
            tol = abs(stated) * float(prop["tolerance_rel"]) + 1e-12
        else:
            tol = _default_tol(stated_raw)
            if prop.get("_irt") and float(prop["_irt"]) > tol:
                tol = float(prop["_irt"])                # 输入取整传过来的误差大于文中值末位时，以它为准
                prop["_irt_used"] = True
        diff = abs(expected - stated)
        ok = diff <= tol + 1e-12
        tol_src = ("命题指定" if (prop.get("tolerance") is not None or prop.get("tolerance_rel") is not None)
                   else ("输入取整" if prop.get("_irt_used") else "末位±1"))
        rec.update({"status": "pass" if ok else "fail", "tolerance": tol, "tolerance_source": tol_src,
                    "deviation": round(diff, 10),
                    "deviation_rel": round(diff / abs(stated), 6) if stated else None})
        rec["detail"] = (f"{formula_text}：{expr_numbers} = {_num_token(expected)} {unit}；"
                         f"文中 {stated_raw}{(' ' + unit) if unit else ''}，差 {_num_token(diff)}，"
                         f"容差 ±{_num_token(tol)}（{tol_src}）"
                         f"→ {'通过' if ok else '不通过'}。")
    else:
        rec["detail"] = f"{formula_text}：{expr_numbers} = {_num_token(expected)} {unit}；命题未给 stated，仅留存复算。"
    return rec


def evaluate_proposition(prop: dict) -> dict:
    """求值一条命题，返回 calc_checks 兼容记录。

    命题字段（最小）:
      {"formula":"W=Q*T", "inputs":{"Q":{"value":100,"unit":"m3/s","loc":"P1"}, "T":{"value":24,"unit":"h"}},
       "stated":864, "stated_unit":"万m³", "loc":"P0123", "quote":"..."}
    自选: id, subject, tolerance / tolerance_rel, subject; custom 用 "expr" 或 "formula":"Q*T/100"。
    单位换算: {"formula":"unit_conversion","inputs":{"value":1.5},"from_unit":"km2","to_unit":"万亩","stated":22.5}
    """
    if not isinstance(prop, dict):
        raise ValueError("命题必须是 JSON 对象")
    # 局部拷贝，避免改调用方对象
    p = dict(prop)
    fname = p.get("formula_id") or p.get("formula") or p.get("rule") or p.get("expr")
    fid = resolve_formula(fname) if isinstance(fname, str) else None
    custom_expr = p.get("expr")
    if custom_expr is None and fid is None and isinstance(fname, str) and re.search(r"[+\-*/×÷()（）]", fname):
        custom_expr = fname
    if custom_expr is not None:
        fid = "custom_expression"
    if fid is None:
        fid = "custom_expression" if custom_expr else None
    if fid is None:
        raise ValueError(f"未知公式: {fname!r}")
    meta = FORMULAS[fid]

    if fid == "custom_expression":
        expr = custom_expr if custom_expr is not None else (p.get("formula") if isinstance(p.get("formula"), str) else None)
        if not expr:
            raise ValueError("custom_expression 需要 expr 或 formula 表达式")
        raw = p.get("inputs") or p.get("values") or {}
        if not isinstance(raw, dict):
            raise ValueError("custom_expression 的 inputs 需为 {变量: 数值或 {value,unit,loc}} 对象")
        recs, nums = [], {}
        for nm, v in raw.items():
            fv, unit, loc = _norm_input(v)
            recs.append({"name": nm, "value": fv, "unit": unit or "", "loc": loc})
            nums[nm] = fv
        try:
            expected = safe_eval(expr, nums)
        except SafeExprError as e:
            # 不是可求值的命题：抛给调用方记 skip
            raise ValueError(f"E1-自定义表达式被拒绝: {e}") from e
        unit = p.get("stated_unit") or p.get("unit") or ""
        sub = ", ".join(f"{k}={_num_token(v)}" for k, v in nums.items())

        def _reval_custom(nm, delta):
            n2 = dict(nums)
            if delta is not None:
                n2[nm] = n2[nm] + delta
            return safe_eval(expr, n2)
        p["_irt"] = _input_round_tol(raw, _reval_custom)
        rec = _result_record(p, rule_name=E1_CUSTOM, formula_text=str(expr), expected=expected,
                             unit=unit, inputs=recs, expr_numbers=f"{expr}（{sub}）")
        rec["rule"] = "custom_expression"
        rec["evidence_label"] = E1_CUSTOM
        rec["formula_id"] = fid
        return rec

    try:
        br = _builtin_calc(fid, p)
    except ValueError as e:
        rec = _result_record(p, rule_name=meta["name"], formula_text=meta["formula"], expected=None,
                             unit="", inputs=[], expr_numbers="", status="skip")
        rec["rule"] = "formula_" + fid
        rec["formula_id"] = fid
        rec["reason"] = str(e)
        rec["detail"] = f"{meta['formula']} 无法求值：{e}"
        return rec

    _raw_in = p.get("inputs") or p.get("values") or {}

    def _reval_builtin(nm, delta):
        pp = dict(p)
        ins = dict(_raw_in) if isinstance(_raw_in, dict) else {}
        v = ins.get(nm)
        if delta is not None:
            if isinstance(v, dict):
                v = dict(v)
                v["value"] = float(str(v.get("value")).replace(",", "")) + delta
            else:
                v = float(v) + delta
        ins[nm] = v
        pp["inputs"] = ins
        return _builtin_calc(fid, pp)["expected_canonical"]
    p["_irt"] = _input_round_tol(_raw_in, _reval_builtin)

    rule = "formula_" + fid
    rec = _result_record(p, rule_name=meta["name"], formula_text=meta["formula"],
                         expected=br["expected_canonical"], unit=br["canonical_unit"],
                         inputs=br["inputs"], expr_numbers=br["expr_numbers"])
    rec["rule"] = rule
    rec["formula_id"] = fid
    rec["evidence_label"] = "E1"
    rec["expression"] = (f"{meta['formula']}；{br['expr_numbers']} = "
                         f"{_num_token(br['expected_canonical'])} {br['canonical_unit']}")
    return rec


def evaluate_propositions(props) -> list:
    """批量求值；单个命题抛错时返回一条 skip 记录而不是中断整批。"""
    out = []
    for i, p in enumerate(props or []):
        try:
            rec = evaluate_proposition(p)
        except Exception as e:  # noqa: BLE001 - 批处理要保留其余命题
            pl = p if isinstance(p, dict) else {}
            loc = pl.get("loc")
            if isinstance(loc, str):
                loc = [loc]
            rec = {"rule": "formula_error", "rule_name": "命题无法求值", "status": "skip",
                   "loc": loc if isinstance(loc, list) else [], "quote": str(pl.get("quote") or ""),
                   "inputs": [], "formula": str(pl.get("formula") or pl.get("formula_id") or ""),
                   "expression": "", "reason": str(e),
                   "detail": f"命题无法求值：{e}", "source": "calc_proposition"}
        rec["proposition_index"] = i
        out.append(rec)
    return out


if __name__ == "__main__":  # 简易自测/命令行：python formula_lib.py
    assert abs(safe_eval("(Q*T)/1000", {"Q": 500, "T": 4}) - 2.0) < 1e-12
    assert abs(convert_unit(1, "km2", "万亩") - 0.15) < 1e-12
    print("formula_lib OK：内置公式", len(FORMULAS), "条；单位换算系数来自 numeric_units")
