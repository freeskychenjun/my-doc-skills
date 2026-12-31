# -*- coding: utf-8 -*-
"""把表内算术复算未覆盖的异常并入问题单（语义回收之后的确定性补漏）。

为什么不在 build_issues 里直接并入：
  * 同一条算术错误，S4–S6 语义审查也可能已经提出（本技能实测 T001/T012/T017 全部已覆盖）。
    若先放确定性条目再让语义候选去重，会把两遍复核后更准确的语义条目当成重复丢掉，
    甚至把 A 级降成机器保守给出的 B 级。
  * 因此采用“语义优先、机器补漏”：semantic_collect 完成并写入 issues.json 后，
    逐条检查表内算术异常是否已被现有问题（语义/开放/旧 42 条等）在文字中说明；
    只有未覆盖的表才按表汇总成一条确定性条目（E1，fix=comment）。
  * 每次重建 issues.json 后由 semantic_collect 自动重跑；本模块自身幂等，旧 table_arith
    条目先移除再按本次语义结果重新判定。
"""
from __future__ import annotations

import json
import re
from collections import OrderedDict
from pathlib import Path

from .table_arithmetic import audit_tables

SOURCE = "table_arith"
REQ_ID = "tbl_001"
REQ_NAME = "统计值检查"
REPORT_NAME = "table_arithmetic.json"


def _load(path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except Exception:
        return default


def _num_re(raw, stated=None):
    """匹配问题描述里对同一表值的写法（19.90 可写作 19.9；20.00 可写作 20）。"""
    t = str(raw or "").strip().replace(",", "")
    if not t and stated is not None:
        t = ("%g" % float(stated))
    if "." in t:
        base = t.rstrip("0").rstrip(".")
        if "." not in base:
            pat = re.escape(base) + r"(?:\.0+)?"
        else:
            pat = re.escape(base) + r"0*"
    else:
        pat = re.escape(t)
    # 右侧还要排除“小数前缀”：原值 20.00 / 6 不能匹配 20.71 / 6.73。
    return re.compile(r"(?<![\d.])" + pat + r"(?!\d)(?!\.\d)")


def _table_title(tb):
    """表题：优先抽取时的 caption；不少表只有 grid 首格题名（如“表3.4.1 焦石坝…”）。"""
    cap = re.sub(r"\s+", " ", str(tb.get("caption") or "")).strip()
    if cap:
        return cap
    grid = tb.get("grid") or []
    if grid and grid[0] and grid[0][0] is not None:
        return re.sub(r"\s+", " ", str(grid[0][0])).strip()
    return ""


def _table_refs(tb):
    tid = "T%03d" % int(tb.get("id", 0))
    refs = {tid}
    title = _table_title(tb)
    cn = str(tb.get("caption_num") or "").strip().lstrip("表").strip()
    if not cn and title:
        m = re.match(r"^表?\s*([0-9]+(?:\.[0-9]+)+)", title)
        cn = m.group(1) if m else ""
    if cn:
        refs.add(cn)
        refs.add("表" + cn)
    if title and title != tid:
        refs.add(title)
    return tid, refs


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


def _covered_by(an, refs, existing):
    """返回覆盖该异常的既有问题 id 列表（须同时提到本表 + 表列原值）。"""
    pat = _num_re(an.get("stated_raw"), an.get("stated"))
    hit = []
    for it in existing:
        if not isinstance(it, dict) or it.get("source") == SOURCE:
            continue
        text = _issue_text(it)
        if not text or not any(ref in text for ref in refs):
            continue
        if pat.search(text):
            hit.append(str(it.get("id") or ""))
    return hit


def _fmt_num(x):
    try:
        return ("%g" % float(x))
    except Exception:
        return str(x)


def _build_issue(tid, tb, items, iid):
    cap = _table_title(tb) or tid
    if not cap.startswith("表"):
        cap = "表 " + cap if re.match(r"^[0-9]", cap) else cap
    lines = []
    kinds = []
    for k, an in enumerate(items, 1):
        kinds.append(an.get("kind") or "")
        lines.append(f"{'①②③④⑤⑥⑦⑧⑨⑩'[min(k - 1, 9)]}{an.get('text', '')}")
    detail = (f"对《{cap}》（{tid}）作表内数值确定性复算，发现 {len(items)} 处算术不等："
              + "；".join(lines) + "。容差按表列显示精度（修约误差上界）取定，复算细节见校审证据。")
    if any(k in ("最大值行", "最小值行") for k in kinds):
        sug = ("核对表尾“最大/最小”行的统计口径：若指年平均序列的极值，应按年平均列改正；"
               "若仅指各月单月极值的平均，请在表注中明确口径，避免被当作年平均极值引用。")
    elif "阶段天数" in kinds or "阶段合计" in kinds:
        sug = "按起止日期（含首尾）复核并更正表列阶段天数，同步核对分组及全生长期合计。"
    else:
        sug = ("按分项之和复核并更正小计/合计值；若表列采用其它统计口径或含未列出的分项，"
               "请在表注中说明。")
    first = items[0]
    return {
        "id": iid, "pkg": "core", "req": REQ_ID, "req_name": REQ_NAME,
        "sev": "B", "evi": "E1", "loc": [tid],
        "quote": str(first.get("stated_raw") or _fmt_num(first.get("stated"))),
        "detail": detail, "suggest": sug,
        "fix": "comment", "source": SOURCE,
        "table_arithmetic": {"anomalies": items},
    }


def merge_into(run_dir, issues):
    """原地更新 issues 列表并返回报告 dict。

    run_dir/extract/tables.json 不存在（例如只跑语义回收的单测）时仅清理旧条目后返回空报告。
    返回结构：{"summary": {...}, "tables": [...], "added_issue_ids": [...]}
    """
    run_dir = Path(run_dir)
    # 幂等：先去掉上一轮机器补漏条目，再按本轮语义结果重判
    issues[:] = [it for it in issues if not (isinstance(it, dict) and it.get("source") == SOURCE)]
    tables = _load(run_dir / "extract" / "tables.json", []) or []
    if not isinstance(tables, list) or not tables:
        return {"summary": {"tables_scanned": 0, "anomalies": 0, "added": 0, "covered": 0},
                "tables": [], "added_issue_ids": []}

    audit = audit_tables(tables)
    by_id = {int(t.get("id", -1)): t for t in tables if isinstance(t, dict)}
    existing = list(issues)
    rows, pending = [], OrderedDict()
    covered_n = 0
    for tsum in audit.get("tables", []):
        tid = tsum.get("tid") or ""
        try:
            tb = by_id.get(int(str(tid).lstrip("T"))) or {}
        except Exception:
            tb = {}
        _, refs = _table_refs(tb) if tb else (tid, {tid})
        if tid:
            refs = set(refs) | {tid}
        for an in tsum.get("anomalies", []):
            by = _covered_by(an, refs, existing)
            if by:
                covered_n += 1
                rows.append({"tid": tid, "loc": an.get("loc"), "kind": an.get("kind"),
                             "status": "covered", "covered_by": by, "text": an.get("text")})
            else:
                rows.append({"tid": tid, "loc": an.get("loc"), "kind": an.get("kind"),
                             "status": "to_add", "covered_by": [], "text": an.get("text")})
                pending.setdefault(tid, {"tb": tb or {"id": tid}, "items": []})["items"].append(an)

    max_id = 0
    for it in issues:
        m = re.match(r"^I(\d+)$", str(it.get("id") or ""))
        if m:
            max_id = max(max_id, int(m.group(1)))
    added_ids = []
    for tid, grp in pending.items():
        max_id += 1
        iid = f"I{max_id:04d}"
        issues.append(_build_issue(tid, grp["tb"], grp["items"], iid))
        added_ids.append(iid)
    for r in rows:
        if r["status"] == "to_add":
            # 按 tid 找到刚生成的条目
            r["covered_by"] = [added_ids[list(pending.keys()).index(r["tid"])]]
            r["status"] = "added"

    report = {
        "schema": "dr-dr/table-arithmetic@1",
        "summary": {"tables_scanned": audit["summary"].get("tables_scanned", 0),
                    "tables_with_anomaly": len(audit.get("tables", [])),
                    "anomalies": len(rows), "covered": covered_n,
                    "added": len(added_ids), "added_issue_ids": added_ids},
        "tables": rows,
        "added_issue_ids": added_ids,
    }
    out = run_dir / REPORT_NAME
    out.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    return report
