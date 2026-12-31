# -*- coding: utf-8 -*-
"""表格统计值的确定性算术核算（tbl_001 的机器证据）。

只做可以严格复算、且不会把不同口径硬加在一起的检查：
  * 合计/总计行 = 各数据行之和；
  * 平均值行 = 各数据行算术平均；最大/最小行 = 各数据行极值；
  * 表内“小计”列 = 同一父表头下各分项列之和；
  * 表内“合计/总计/总量/供水总量”列 = 各分项叶列之和；
  * 灌溉制度表：各阶段天数 = 起止日期跨度（含首尾），阶段合计 = 各阶段天数之和。

设计原则：宁可漏报，也不误报。
  * 不认识的表头、合计口径、混合单位/量纲、含区间或备注的单元格一律跳过；
  * 容差按单元格显示精度推导（修约误差上界），不拿未显示的小数去苛责表格；
  * 输出只给机器证据与可复算结果，不直接改 Word；由 semantic_collect 调用
    table_arith_merge 补入未被语义覆盖的 comment 问题（语义优先、机器补漏）。
"""
from __future__ import annotations

import calendar
import re
from collections import defaultdict


_NUM_RE = re.compile(r"^[+-]?(?:\d+(?:\.\d+)?|\d{1,3}(?:,\d{3})+(?:\.\d+)?)(%?)$")
_TOTAL_LABELS = {"合计", "总计", "总量", "合计值", "总计值",
                 "供水总量", "用水总量", "总供水量", "总用水量", "总需水量", "需水总量"}
_SUBTOTAL_LABELS = {"小计", "小计值"}
_AVG_LABELS = {"平均", "平均值", "均值", "年平均", "算术平均"}
# “多年平均”可能是加权平均/百分比的多年均值，不能按等权算术平均考核；但它是统计行，
# 列合计核算仍须把它算进去，不能当作普通数据行。
_AVG_SKIP_LABELS = {"多年平均", "多年平均值"}
_MAX_LABELS = {"最大", "最大值"}
_MIN_LABELS = {"最小", "最小值"}
_ID_COL_RE = re.compile(r"^(序号|编号|项次|项别|序次|年份?|年度|水平年|月份?|日期|时间|项目|名称)$")
_DERIVED_ROW_RE = re.compile(r"(%|％|比例|占比|百分|增长率|变幅|复种指数)")


def _norm_label(v):
    if v is None:
        return ""
    return re.sub(r"\s+", "", str(v)).strip("：:")


def parse_number(cell):
    """纯数值/百分比才返回 (kind, value, decimals, quantum)，否则 (None, None, 0, 0)。"""
    if cell is None:
        return None, None, 0, 0.0
    t = str(cell).strip().replace("\u3000", "")
    if not t:
        return None, None, 0, 0.0
    m = _NUM_RE.match(t)
    if not m:
        return None, None, 0, 0.0
    core = t[:-1] if m.group(1) else t
    core = core.replace(",", "")
    dec = len(core.split(".", 1)[1]) if "." in core else 0
    kind = "pct" if m.group(1) else "num"
    return kind, float(core), dec, 10.0 ** (-dec)


def _is_plain_text(cell):
    if cell is None:
        return False
    t = str(cell).strip()
    return bool(t) and parse_number(cell)[0] is None


def _summary_role(label):
    t = _norm_label(label)
    if t in _TOTAL_LABELS:
        return "total"
    if t in _SUBTOTAL_LABELS:
        return "subtotal"
    if t in _AVG_LABELS:
        return "avg"
    if t in _AVG_SKIP_LABELS:
        return "avg_skip"
    if t in _MAX_LABELS:
        return "max"
    if t in _MIN_LABELS:
        return "min"
    return None


def _row_label(grid, ri):
    """统计行标签只取前两列中最先出现的纯文字单元格。"""
    for ci in range(min(2, len(grid[ri]))):
        if _is_plain_text(grid[ri][ci]):
            return str(grid[ri][ci]).strip()
    return ""


def _fmt(x, dec=4):
    if x is None:
        return ""
    if abs(x - round(x)) < 1e-9:
        return str(int(round(x)))
    s = ("%." + str(dec) + "f") % x
    return s.rstrip("0").rstrip(".") if "." in s else s


def _header_layout(grid):
    """返回 (header_rows, data_start, top, leaf)。

    表首整行只有一个单元格的题名/单位行不计入多级表头。第一层表头按合并单元格
    语义向右填充；下层子表头只认显式非空单元格，缺省时回退到上层标签。
    """
    data_start = None
    for ri, row in enumerate(grid):
        if not row:
            continue
        first = row[0]
        if first is None or str(first).strip() == "" or parse_number(first)[0] == "pct":
            continue
        # 数据行：首格为记录标识（年份/序号/项目名），且后续有数值；
        # 子表头的首格为空（或为“起/迄”一类标记）且通常只有百分数标识，不能当数据起点。
        if any(parse_number(c)[0] is not None for c in row[1:]):
            data_start = ri
            break
    if data_start is None:
        return None
    header_rows = []
    for ri in range(data_start):
        nonempty = sum(1 for c in grid[ri] if c is not None and str(c).strip() != "")
        if nonempty >= 2:
            header_rows.append(ri)
    if not header_rows:
        return None
    ncols = max(len(grid[ri]) for ri in header_rows)

    # 第一层：向右填充合并表头
    top, last = [""] * ncols, ""
    r0 = grid[header_rows[0]]
    for ci in range(ncols):
        v = _norm_label(r0[ci]) if ci < len(r0) else ""
        if v:
            last = v
        top[ci] = last

    # 更深层：只认显式值（子表头缺省不继承同层左邻）
    leaf = list(top)
    explicit_deep = [False] * ncols
    for ri in header_rows[1:]:
        row = grid[ri]
        for ci in range(ncols):
            v = _norm_label(row[ci]) if ci < len(row) else ""
            if v:
                leaf[ci] = v
                explicit_deep[ci] = True
    return header_rows, data_start, top, leaf, explicit_deep


def _is_total_label(s):
    return s in _TOTAL_LABELS


def _is_subtotal_label(s):
    return s in _SUBTOTAL_LABELS


def _cell_ok(row, ci):
    return ci < len(row) and parse_number(row[ci])[0] is not None


def _anomaly(tid, kind, loc, text, **extra):
    d = {"tid": f"T{int(tid):03d}", "kind": kind, "loc": loc, "text": text}
    d.update(extra)
    return d


def _check_summary_rows(tb, grid, data_start, roles, out):
    tid = tb["id"]
    ncols = tb["ncols"]
    body = list(range(data_start, len(grid)))
    # 汇总统计只对“原始记录行”做：排除统计行本身，也排除“比例(%)/占比”等派生行。
    data_rows = [ri for ri in body
                 if roles.get(ri) is None
                 and not _DERIVED_ROW_RE.search(_row_label(grid, ri))]
    summary_rows = [(ri, roles[ri]) for ri in body if roles.get(ri)]

    # 多个同类统计行可能分属不同区块，无法确定口径时不猜
    for role in ("total", "avg", "max", "min"):
        if sum(1 for _, r in summary_rows if r == role) > 1:
            return

    for ri, role in summary_rows:
        if role == "avg_skip":
            continue
        row = grid[ri]
        for ci in range(ncols):
            sk, stated, sdec, sq = parse_number(row[ci] if ci < len(row) else None)
            if sk is None:
                continue
            if _ID_COL_RE.match(_norm_label(_leaf_of(ci)) or ""):
                continue
            vals = []
            for rj in data_rows:
                r = grid[rj]
                if ci >= len(r):
                    continue
                k, v, d, q = parse_number(r[ci])
                if k == sk:
                    vals.append((v, q))
            if len(vals) < 2:
                continue
            # 统计列须为纯数值列：非空却不是数值的正文单元格过多时不猜
            raw_nonempty = sum(1 for rj in data_rows if ci < len(grid[rj])
                               and grid[rj][ci] is not None and str(grid[rj][ci]).strip() != "")
            if raw_nonempty > len(vals) + 1:
                continue
            nums = [v for v, _ in vals]
            comp = None
            tol = 0.0
            if role == "total":
                comp = sum(nums)
                tol = sq / 2.0 + sum(q for _, q in vals) / 2.0 + 1e-9
            elif role == "avg":
                comp = sum(nums) / len(nums)
                # 平均值的显示修约下界 + 粗粒度取整容忍（如“906.00”实为按整数取整）。
                tol = max(sq / 2.0 + sum(q for _, q in vals) / len(nums) / 2.0
                          + 1e-9, 0.5)
            elif role == "max":
                comp = max(nums)
                tol = sq / 2.0 + max(q for _, q in vals) / 2.0 + 1e-9
            elif role == "min":
                comp = min(nums)
                tol = sq / 2.0 + max(q for _, q in vals) / 2.0 + 1e-9
            if comp is None or abs(stated - comp) <= tol:
                continue
            label = _norm_label(row[ci] if ci < len(row) else "")
            colname = _leaf_of(ci) if _leaf_of(ci) else label
            rid = _row_label(grid, ri)
            kind = {"total": "合计行", "avg": "平均值行",
                    "max": "最大值行", "min": "最小值行"}[role]
            rid_head = f"“{rid}”行" if rid else f"第{ri + 1}行"
            col_head = f"“{colname}”" if colname else f"第{ci + 1}列"
            out.append(_anomaly(
                tid, kind, f"R{ri + 1}C{ci + 1}",
                f"{rid_head}{col_head}列示{stated:g}，"
                f"按{len(vals)}个数据行复算应为{_fmt(comp)}，差{stated - comp:+.4g}",
                stated=stated, computed=round(comp, 6), row_label=rid, col_label=colname,
                stated_raw=str(row[ci]).strip(),
            ))


# _check_summary_rows 需要知道列标签；由 audit_table 注入，避免重复算表头
_LEAF = {}


def _leaf_of(ci):
    return _LEAF.get(ci, "")


def _parse_date(v):
    if v is None:
        return None
    t = str(v).strip().replace("、", ".").replace("．", ".").replace("。", ".")
    m = re.match(r"^(\d{1,2})[.月](\d{1,2})日?$", t)
    if not m:
        return None
    mo, da = int(m.group(1)), int(m.group(2))
    if not (1 <= mo <= 12 and 1 <= da <= calendar.monthrange(2023, mo)[1]):
        return None
    return (mo, da)


def _day_of_year(d):
    # 非闰年；跨年不在此表语境
    return sum(calendar.monthrange(2023, m)[1] for m in range(1, d[0])) + d[1]


def _check_irrigation_days(tb, grid, header_rows, out):
    """灌溉制度表：日期跨度、各阶段天数、阶段合计的互相校核。"""
    tid = tb["id"]
    hr = [ri for ri in header_rows]
    # 天数列表头（去空白后以“天数”开头）
    day_col = None
    for ci, c in enumerate(grid[hr[0]]):
        if _norm_label(c).startswith("天数"):
            day_col = ci
            break
    if day_col is None:
        return False
    # 日期起/迄子表头
    start_col = end_col = None
    for ri in hr[1:]:
        for ci, c in enumerate(grid[ri]):
            if _norm_label(c) == "起":
                start_col = ci
            elif _norm_label(c) == "迄":
                end_col = ci
    if start_col is None or end_col is None:
        return False

    # 只在该表确为生长阶段制度表时启用
    stage_hdr = _norm_label(grid[hr[0]][0] if grid[hr[0]] else "")
    if "生长阶段" not in stage_hdr:
        return False

    body = [(ri, grid[ri]) for ri in range(hr[-1] + 1, len(grid))]
    groups, cur = [], None
    for ri, row in body:
        name = str(row[0]).strip() if row and row[0] is not None else ""
        k, day, _, _ = parse_number(row[day_col] if day_col < len(row) else None)
        sd = _parse_date(row[start_col] if start_col < len(row) else None)
        ed = _parse_date(row[end_col] if end_col < len(row) else None)
        is_group = bool(name) and bool(re.match(r"^[一二三四五六七八九十]+、", name))
        rec = {"ri": ri, "name": name, "day": day if k == "num" else None,
               "start": sd, "end": ed, "group": is_group, "children": []}
        if is_group:
            cur = rec
            groups.append(rec)
        elif cur is not None and k == "num":
            cur["children"].append(rec)

    if not groups:
        return False

    for g in groups:
        gname = re.sub(r"^[一二三四五六七八九十]+、", "", g["name"])
        # 分组自身：起止日期跨度 = 天数
        if g["start"] and g["end"] and g["start"] <= g["end"] and g["day"] is not None:
            span = _day_of_year(g["end"]) - _day_of_year(g["start"]) + 1
            if abs(span - g["day"]) > 1e-9:
                out.append(_anomaly(
                    tid, "阶段天数", f"R{g['ri'] + 1}",
                    f"“{g['name']}”：{g['start'][0]}.{g['start'][1]}—"
                    f"{g['end'][0]}.{g['end'][1]}（含首尾{span}d），表列{g['day']:g}d",
                    stated=g["day"], computed=span,
                    stated_raw=str(row[day_col]).strip(),
                ))
        # 分组合计 = 子阶段天数之和
        child_days = [c["day"] for c in g["children"] if c["day"] is not None]
        if g["day"] is not None and len(child_days) >= 2:
            csum = sum(child_days)
            if abs(csum - g["day"]) > 1e-9:
                out.append(_anomaly(
                    tid, "阶段合计", f"R{g['ri'] + 1}",
                    f"“{g['name']}”表列合计{g['day']:g}d，"
                    f"子阶段天数之和{csum:g}d，差{g['day'] - csum:+g}d",
                    stated=g["day"], computed=csum,
                    stated_raw=str(grid[g["ri"]][day_col]).strip(),
                ))

    # 每个子阶段：起止日期（含首尾）应等于表列天数
    for g in groups:
        for c in g["children"]:
            if not (c["start"] and c["end"] and c["day"] is not None):
                continue
            if c["start"] > c["end"]:
                continue
            span = _day_of_year(c["end"]) - _day_of_year(c["start"]) + 1
            if abs(span - c["day"]) <= 1e-9:
                continue
            # 该子阶段所在分组合计若也列明，顺带给出改正后的合计
            extra = ""
            # 只改本阶段后的分组合计
            if g["day"] is not None:
                cdays = [c["day"] for c in g["children"] if c["day"] is not None]
                fixed_sum = sum(cdays) - c["day"] + span
                if fixed_sum != g["day"]:
                    extra = f"（仅改本阶段后{_norm_label(g['name'])}合计为{fixed_sum:g}d）"
            out.append(_anomaly(
                tid, "阶段天数", f"R{c['ri'] + 1}",
                f"“{c['name']}”：{c['start'][0]}.{c['start'][1]}—"
                f"{c['end'][0]}.{c['end'][1]}（含首尾{span}d），表列{c['day']:g}d，"
                f"差{span - c['day']:+g}d{extra}",
                stated=c["day"], computed=span,
                stated_raw=str(grid[c["ri"]][day_col]).strip(),
            ))
    return True


def audit_table(tb):
    """单表核算，返回异常列表。"""
    global _LEAF
    grid = tb.get("grid") or []
    ncols = tb.get("ncols") or 0
    if len(grid) < 2 or ncols < 2:
        return []
    layout = _header_layout(grid)
    if not layout:
        return []
    header_rows, data_start, top, leaf, explicit_deep = layout
    _LEAF = {ci: leaf[ci] for ci in range(len(leaf))}
    out = []

    # ---- 灌溉制度：日期/天数 ----
    _check_irrigation_days(tb, grid, header_rows, out)

    # ---- 行统计值 ----
    roles = {}
    for ri in range(data_start, len(grid)):
        role = _summary_role(_row_label(grid, ri))
        if role:
            roles[ri] = role
    _check_summary_rows(tb, grid, data_start, roles, out)

    # 数据行（供列类型判断）：只用原始记录行；派生行、统计行不参与类型投票。
    raw_rows = [ri for ri in range(data_start, len(grid))
                if roles.get(ri) is None
                and not _DERIVED_ROW_RE.search(_row_label(grid, ri))]
    # 列级核算（小计/合计）的参与行：统计行也要满足加总恒等式，但派生行不参与。
    calc_rows = [ri for ri in range(data_start, len(grid))
                 if not _DERIVED_ROW_RE.search(_row_label(grid, ri))]

    def numeric_profile(ci):
        kinds, nonempty = set(), 0
        for ri in raw_rows:
            row = grid[ri]
            if ci >= len(row) or row[ci] is None or str(row[ci]).strip() == "":
                continue
            nonempty += 1
            k = parse_number(row[ci])[0]
            if k is None:
                return None
            kinds.add(k)
        if not kinds or len(kinds) != 1:
            return None
        return kinds.pop()

    def is_id_col(ci):
        t = top[ci] if ci < len(top) else ""
        lf = leaf[ci] if ci < len(leaf) else ""
        return bool(_ID_COL_RE.match(t) or _ID_COL_RE.match(lf))

    kind_of = {ci: numeric_profile(ci) for ci in range(ncols)}
    numeric_cols = [ci for ci in range(ncols) if kind_of[ci] is not None and not is_id_col(ci)]

    # 多统计口径并列（如“总需水量”父组下又分多年平均/50%/…）无法按列相加，整表跳过列核算
    total_like = _TOTAL_LABELS | {"总需水量"}
    groups = defaultdict(list)
    for ci in range(ncols):
        groups[top[ci] if ci < len(top) else ""].append(ci)
    ambiguous = False
    for g, cols in groups.items():
        if g in total_like and len(cols) > 1 and not any(
                leaf[ci] in _TOTAL_LABELS or leaf[ci] in _SUBTOTAL_LABELS or len(cols) == 1
                for ci in cols):
            ambiguous = True
    if ambiguous:
        return out

    # ---- 组内小计列 ----
    subtotal_cols = []
    for ci in numeric_cols:
        if leaf[ci] not in _SUBTOTAL_LABELS:
            continue
        g = top[ci]
        comps = [cj for cj in numeric_cols
                 if cj != ci and top[cj] == g and leaf[cj] not in _SUBTOTAL_LABELS]
        if len(comps) < 2:
            continue
        subtotal_cols.append(ci)
        _check_row_sum(tb, grid, calc_rows, ci, comps, "小计列", out,
                       desc=f"“{g}”小计")

    # ---- 合计/总计/总量列 ----
    total_cols = []
    for ci in numeric_cols:
        if not _is_total_label(leaf[ci]):
            continue
        # 右侧仍有其它数值列时不把它当“总计列”
        if any(cj > ci for cj in numeric_cols):
            continue
        comps = [cj for cj in numeric_cols
                 if cj != ci and cj not in subtotal_cols and kind_of[cj] == kind_of[ci]]
        if not comps:
            continue
        total_cols.append(ci)
        rel = "、".join(leaf[cj] for cj in comps[:6])
        _check_row_sum(tb, grid, calc_rows, ci, comps, "合计列", out,
                       desc=f"{leaf[ci]}（分项：{rel}{'等' if len(comps) > 6 else ''}）")

    # 有显式合计列却没有任何可核算分项，或未识别的口径不猜
    return out


def _check_row_sum(tb, grid, data_rows, ci, comps, kind, out, desc):
    tid = tb["id"]
    for ri in data_rows:
        row = grid[ri]
        sk, stated, sdec, sq = parse_number(row[ci] if ci < len(row) else None)
        if sk is None:
            continue
        vals = []
        ok = True
        for cj in comps:
            k, v, d, q = parse_number(row[cj] if cj < len(row) else None)
            if k != sk:
                # 分项留空按 0 处理仅当它是空；非空却非数值则整行不猜
                raw = row[cj] if cj < len(row) else None
                if raw is None or str(raw).strip() == "":
                    continue
                ok = False
                break
            vals.append((v, q))
        if not ok or len(vals) < 2:
            continue
        comp = sum(v for v, _ in vals)
        tol = sq / 2.0 + sum(q for _, q in vals) / 2.0 + 1e-9
        if abs(stated - comp) <= tol:
            continue
        rowlab = _row_label(grid, ri)
        if not rowlab:
            rowlab = str(row[0]).strip() if row and row[0] is not None else ""
        if rowlab and not rowlab.endswith(("行", "值", "计", "均", "大", "小")) and rowlab[:1].isdigit():
            rowlab += "年"
        elif rowlab:
            rowlab += "行"
        rowlab = rowlab or f"第{ri + 1}行"
        descriptor = desc if desc.startswith("“") else f"“{desc}”"
        out.append(_anomaly(
            tid, kind, f"R{ri + 1}C{ci + 1}",
            f"{rowlab}{descriptor}={stated:g}，"
            f"分项{'＋'.join(_fmt(v) for v, _ in vals)}={_fmt(comp)}，"
            f"差{stated - comp:+.4g}",
            stated=stated, computed=round(comp, 6),
            stated_raw=str(row[ci]).strip(),
        ))


def audit_tables(tables, only_ids=None):
    """全部表格核算。返回 {"summary": {...}, "tables": [{"tid","caption","anomalies"}]}。"""
    found, scanned = [], 0
    only = {int(x) for x in only_ids} if only_ids else None
    for tb in tables:
        if only is not None and int(tb.get("id", -1)) not in only:
            continue
        an = audit_table(tb)
        scanned += 1
        if an:
            found.append({"tid": f"T{int(tb['id']):03d}", "pid": tb.get("pid"),
                          "caption": tb.get("caption", ""), "section": tb.get("section", ""),
                          "anomalies": an})
    kinds = defaultdict(int)
    for t in found:
        for a in t["anomalies"]:
            kinds[a["kind"]] += 1
    return {"summary": {"tables_scanned": scanned, "tables_with_error": len(found),
                        "anomalies": sum(len(t["anomalies"]) for t in found),
                        "by_kind": dict(kinds)},
            "tables": found}
