# -*- coding: utf-8 -*-
"""数值单位层（一期补充，不改旧 numbers.json 口径）。

从统一文档模型的正文与表格网格中抽取“数值 + 单位”三元组，标注单位类别并换算到
各类基准单位，输出 <extract>/number_units.json 与 number_units_summary.json。
定位与引文均来自 doc.json；该层只提供可复核的数据，不自行判错。
用法: python scripts/evidence/numeric_units.py _run/<slug>/extract
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path

# 长单位优先；带 ³² 的写法与 ASCII 写法都收。
UNITS = {
    # 排涝模数（复合单位）：先列完整写法；UNIT_ALT 按长度倒序，故不会被 m3/s 抢先。
    "m3/s/km2": ("modulus", "m3/s/km2", 1.0), "m³/s/km²": ("modulus", "m3/s/km2", 1.0),
    "m3/s/km²": ("modulus", "m3/s/km2", 1.0), "m³/s/km2": ("modulus", "m3/s/km2", 1.0),
    "m3/(s·km2)": ("modulus", "m3/s/km2", 1.0), "m3/(s·km²)": ("modulus", "m3/s/km2", 1.0),
    "m3/s·km-2": ("modulus", "m3/s/km2", 1.0), "m3/(s·km-2)": ("modulus", "m3/s/km2", 1.0),
    "m3/s/km^2": ("modulus", "m3/s/km2", 1.0),
    "m3/s": ("flow", "m3/s", 1.0), "m³/s": ("flow", "m3/s", 1.0),
    "L/s": ("flow", "m3/s", 0.001), "l/s": ("flow", "m3/s", 0.001),
    "万m3/s": ("flow", "m3/s", 1e4), "万m³/s": ("flow", "m3/s", 1e4),
    "km2": ("area", "km2", 1.0), "km²": ("area", "km2", 1.0), "km^2": ("area", "km2", 1.0),
    "平方公里": ("area", "km2", 1.0), "万亩": ("area", "km2", 1.0 / 0.15),
    "亩": ("area", "km2", 1.0 / 1500.0), "公顷": ("area", "km2", 0.01),
    "hm2": ("area", "km2", 0.01), "hm²": ("area", "km2", 0.01),
    "万m3": ("volume", "m3", 1e4), "万m³": ("volume", "m3", 1e4),
    "亿m3": ("volume", "m3", 1e8), "亿m³": ("volume", "m3", 1e8),
    "10⁴m³": ("volume", "m3", 1e4), "10⁴m3": ("volume", "m3", 1e4),
    "万立方米": ("volume", "m3", 1e4), "亿立方米": ("volume", "m3", 1e8),
    "10^4m3": ("volume", "m3", 1e4), "10^4m³": ("volume", "m3", 1e4),
    "10⁴m3": ("volume", "m3", 1e4),
    "m3": ("volume", "m3", 1.0), "m³": ("volume", "m3", 1.0),
    "立方米": ("volume", "m3", 1.0),
    "km": ("length", "km", 1.0), "公里": ("length", "km", 1.0), "千米": ("length", "km", 1.0),
    "mm": ("length", "km", 1e-6), "cm": ("length", "km", 1e-5), "m": ("length", "km", 1e-3),
    "米": ("length", "km", 1e-3), "毫米": ("length", "km", 1e-6),
    "万kW": ("power", "kW", 1e4), "万kw": ("power", "kW", 1e4),
    "MW": ("power", "kW", 1000.0), "kW": ("power", "kW", 1.0), "kw": ("power", "kW", 1.0),
    "亿元": ("money", "元", 1e8), "万元": ("money", "元", 1e4),
    "元": ("money", "元", 1.0),
    "万人": ("population", "人", 1e4), "人": ("population", "人", 1.0),
    "台": ("count", "台", 1.0), "套": ("count", "台", 1.0), "座": ("count", "座", 1.0),
    "处": ("count", "处", 1.0), "条": ("count", "条", 1.0), "孔": ("count", "孔", 1.0),
    "口": ("count", "口", 1.0), "个": ("count", "个", 1.0),
    # 时间类统一以 h 为基准（天=24h，年=365.25d=8766h）。原先 h/d/a 各用各的基准且系数都是 1，
    # 会把"天→小时""年→小时"按 1:1 误换算（2026-12-19 代码审查 P0-4）。
    "小时": ("time", "h", 1.0), "h": ("time", "h", 1.0), "min": ("time", "h", 1.0 / 60.0),
    "天": ("time", "h", 24.0), "日": ("time", "h", 24.0), "年": ("time", "h", 8766.0),
    "‰": ("ratio", "1", 1e-3), "%": ("ratio", "1", 1e-2),
    "MPa": ("pressure", "MPa", 1.0), "m/s": ("velocity", "m/s", 1.0),
    "℃": ("temperature", "℃", 1.0), "°C": ("temperature", "℃", 1.0),
}
# 最长的排前面，避免 m 抢在 m3/s 前面（后面还用 (?![A-Za-z]) 防误配）。
UNIT_ALT = "|".join(re.escape(u) for u in sorted(UNITS, key=len, reverse=True))
NUM_UNIT = re.compile(
    r"(?<![A-Za-z0-9_.])(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)"
    r"\s*(" + UNIT_ALT + r")(?![A-Za-z])"
)


_PURE_NUM_RE = re.compile(r"^[+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?$")
_HDR_UNIT_RE = re.compile(r"[（(]([^（）()]{1,16})[）)]")


def unit_from_header(text):
    """表头里的单位：取括号内的写法并归一到 UNITS 的键；认不出返回 None。"""
    for m in _HDR_UNIT_RE.finditer(str(text or "")):
        raw = m.group(1).strip()
        if not raw:
            continue
        for cand in (raw, raw.replace(" ", ""), raw.replace(" ", "").replace("·", "/")):
            if cand in UNITS:
                return cand
    return None


def unit_class(unit):
    """单位 → 量纲类；未知单位返回 None。"""
    return UNITS.get(unit, (None,))[0]


def convert(value, from_unit, to_unit):
    """按 numeric_units.UNITS 的基准换算系数做单位换算（事实卡统一走这里）。

    只允许同量纲换算；同单位直接返回原值。未知单位/跨量纲抛 ValueError，
    由调用方显式处理（不允许静默按 1 处理）。
    """
    if from_unit == to_unit:
        return float(value)
    if from_unit not in UNITS or to_unit not in UNITS:
        raise ValueError(f"unknown unit: {from_unit!r} -> {to_unit!r}")
    c1, b1, f1 = UNITS[from_unit]
    c2, b2, f2 = UNITS[to_unit]
    if b1 != b2:
        raise ValueError(f"unit class mismatch: {from_unit!r} ({c1}) -> {to_unit!r} ({c2})")
    # 先回基准再乘目标基准的系数：value*f1/f2；与 from→base→to 完全一致。
    return float(value) * f1 / f2


def conversion_factor(from_unit, to_unit):
    """unit→target 的乘数（等价 convert(1, ...)）。"""
    return convert(1.0, from_unit, to_unit)


def _item(num, unit, *, loc, source, quote, context=None):
    unit_class, base_unit, factor = UNITS[unit]
    val = float(num.replace(",", ""))
    rec = {
        "value": val, "raw_num": num, "unit": unit,
        "unit_class": unit_class, "base_unit": base_unit,
        "normalized": round(val * factor, 12),
        "loc": loc, "source": source, "quote": quote[:240],
    }
    if context:
        rec["context"] = context
    return rec


def collect(doc):
    items = []
    for p in doc.get("paragraphs", []):
        text = p.get("text") or ""
        pid = p.get("pid") or ""
        for m in NUM_UNIT.finditer(text):
            lo = max(0, m.start() - 40)
            hi = min(len(text), m.end() + 40)
            items.append(_item(m.group(1), m.group(2), loc=pid, source="body",
                               quote=text[lo:hi], context=text[lo:hi]))
    for t in doc.get("tables", []):
        tid = t.get("tid") or t.get("id") or ""
        grid = t.get("grid") or []
        header = (grid[0] if grid else []) or []
        for r, row in enumerate(grid):
            row = row or []
            row_label = str(row[0]) if row else ""
            for c, cell in enumerate(row):
                text = str(cell or "")
                for m in NUM_UNIT.finditer(text):
                    ctx = f"{row_label} / {header[c] if c < len(header) else ''}".strip(" /")
                    rec = _item(m.group(1), m.group(2), loc=[tid, r, c], source="table",
                                quote=text, context=ctx)
                    rec["row_label"] = row_label
                    rec["col_header"] = str(header[c]) if c < len(header) else ""
                    items.append(rec)
        # 表头带单位的列：表头如"排涝模数(m3/s/km2)"，数据单元格是裸数字。
        # 不收这些单元格，三检验的同值扫描就看不到表格里的数（2026-12-19 代码审查 P0-2）。
        ncol = max((len(r or []) for r in grid), default=0)
        for c in range(ncol):
            hdr_cells = []
            first_num = None
            for r, row in enumerate(grid):
                row = row or []
                cell = str(row[c]).strip() if c < len(row) else ""
                if _PURE_NUM_RE.match(cell):
                    first_num = r
                    break
                hdr_cells.append(cell)
            if first_num is None or first_num == 0 or not hdr_cells:
                continue
            unit = unit_from_header(" ".join(hdr_cells))
            if not unit:
                continue
            col_header = " ".join(x for x in hdr_cells if x)
            for r in range(first_num, len(grid)):
                row = grid[r] or []
                cell = str(row[c]).strip() if c < len(row) else ""
                if not _PURE_NUM_RE.match(cell) or NUM_UNIT.search(cell):
                    continue
                row_label = str(row[0]) if row else ""
                rec = _item(cell, unit, loc=[tid, r, c], source="table", quote=cell,
                            context=f"{row_label} / {col_header}".strip(" /"))
                rec["row_label"] = row_label
                rec["col_header"] = col_header
                rec["unit_from"] = "header"
                items.append(rec)
    return items


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("extract")
    a = ap.parse_args()
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    ext = Path(a.extract)
    doc = json.loads((ext / "doc.json").read_text(encoding="utf-8"))
    items = collect(doc)
    (ext / "number_units.json").write_text(json.dumps(items, ensure_ascii=False, indent=1), encoding="utf-8")
    by_class = Counter(x["unit_class"] for x in items)
    by_src = Counter(x["source"] for x in items)
    summary = {"schema": "dr-dr/numeric-units@1", "total": len(items),
               "by_unit_class": dict(sorted(by_class.items())),
               "by_source": dict(by_src),
               "note": "数值+单位三元组；normalized 按 base_unit 换算，未判错，供事实/计算/模型任务书复核"}
    (ext / "number_units_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    print("numeric units:", summary["total"], dict(by_src), dict(sorted(by_class.items())))


if __name__ == "__main__":
    main()
