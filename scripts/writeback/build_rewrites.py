# -*- coding: utf-8 -*-
"""build_rewrites.py — 把 issues.json 里的 revise 条目转成 apply_track_changes.py 的 rewrites.json

护栏（一期新增）：
  1. **单点替换**：before 必须在原段恰出现一次；新段 == 原段.replace(before, after, 1)，
     且与 issue.revision.new_para_text（若有）一致。
  2. **只改数字**：数值 token 序列对齐后只能有 1 个位置不同，且恰为 before→after；
     不允许因改写把别的数字/数字个数改掉，更不允许把非零数字改成 0。
  3. **依据批注**：每个修订段带一条依据批注（事实卡多数派 / 计算复核过程与输入定位），
     审查者可按批注拒绝；计算复核的批注明确「若输入有误请改源数据」。

用法:
  python scripts/writeback/build_rewrites.py --run _run/anhui
输出: <run>/writeback/rewrites.json, <run>/writeback/rewrite_plan.json
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path

NUM = re.compile(r"\d+(?:\.\d+)?")
SUP = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹₀₁₂₃₄₅₆₇₈₉", "01234567890123456789")


def _numbag(s):
    """与 apply_track_changes 的数字护栏同口径（上/下标数字归一）。"""
    return Counter(NUM.findall(str(s).translate(SUP)))


def jload(p):
    return json.loads(Path(p).read_text(encoding="utf-8"))


def jdump(p, obj):
    Path(p).parent.mkdir(parents=True, exist_ok=True)
    Path(p).write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding="utf-8")


def numeric_exchange(old_text, new_text):
    """返回唯一发生变化的数值 token 下标；不满足「只换了一个数值」返回 None。"""
    a = NUM.findall(old_text)
    b = NUM.findall(new_text)
    if len(a) != len(b):
        return None
    diff = [i for i, (x, y) in enumerate(zip(a, b)) if x != y]
    if len(diff) != 1:
        return None
    return diff[0], a[diff[0]], b[diff[0]]


def _fmt(v):
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v)


def basis_comment(it):
    """生成挂在修订段上的依据批注（Word 批注，作者 AI校正）。"""
    rv = it.get("revision") or {}
    b = rv.get("basis") or {}
    head = f"【{it.get('req_name', it.get('req', '复核'))}｜自动修订依据】{it.get('id')}"
    lines = [head, f"片段（{', '.join(it.get('loc') or [])}）：「{rv.get('before_context') or it.get('quote', '')}」",
             f"修订：{rv.get('before')} → {rv.get('after')}"]
    if b.get("type") == "fact_majority":
        clusters = b.get("clusters") or []
        cl = "；".join(f"{_fmt(c.get('value'))}{b.get('unit', '')}×{c.get('count')}（{','.join(c.get('locs') or [])}）"
                      for c in clusters)
        lines.append(f"事实卡：{b.get('fact')}；多数派 {_fmt(b.get('majority'))}{b.get('unit', '')}"
                     f"（{b.get('majority_count')}/{b.get('total')} 处）")
        lines.append("取值分布：" + cl)
        lines.append("注：多数派只说明文内一致性，不等于设计依据。若为统计口径/亩与 km² 换算差异，"
                     "请拒绝本修订并核对源数据后改原文。")
    elif b.get("type") == "calc":
        lines.append(f"规则：{b.get('rule_name') or b.get('rule')}（{b.get('calc_id') or it.get('calc_id', '')}）")
        lines.append(f"公式：{b.get('formula', '')}")
        parts = []
        for i in b.get("inputs") or []:
            if "value" in i:
                s = f"{i.get('name')}={_fmt(i.get('value'))}{i.get('unit') or ''}"
            elif "count" in i:
                s = f"{i.get('name')}：{i.get('count')}台×{_fmt(i.get('unit_power_kW'))}kW"
            else:
                s = str(i)
            if i.get("loc"):
                s += f"（{i.get('loc')}）"
            parts.append(s)
        if parts:
            lines.append("输入：" + "；".join(parts))
        lines.append(f"复算：{b.get('expression', '')}")
        tol = b.get("tolerance")
        tol_s = ""
        if tol is not None:
            tol_s = f"，容差 ±{tol:.6g}"
        lines.append(f"文中值 {_fmt(b.get('stated'))}，复算值 {_fmt(b.get('expected'))}{tol_s}")
        lines.append("注：本次自动修订只改结果数字；若输入值本身有误（取数、单位、分区不一致），"
                     "请拒绝本修订并改源数据。")
    else:
        lines.append(str(it.get("detail") or ""))
    return "\n".join(lines)


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", required=True)
    a = ap.parse_args()
    run = Path(a.run).resolve()
    doc = jload(run / "extract" / "doc.json")
    issues = jload(run / "issues.json")
    pm = {p["pid"]: p for p in doc["paragraphs"]}
    by_ix = {p["ix"]: p for p in doc["paragraphs"]}

    # 源文档自带的修订：这些段不能写新修订（抽取按拒绝视图读文本，写回按接受视图比对）
    pre_rev_ix = set()
    try:
        _src = jload(run / "extract" / "meta.json").get("docx_path")
        if _src and Path(_src).exists():
            from docx import Document as _Doc
            _W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
            _d = _Doc(str(_src))
            for _i, _p in enumerate([c for c in _d.element.body if c.tag == _W + "p"]):
                if _p.findall(".//" + _W + "ins") or _p.findall(".//" + _W + "del"):
                    pre_rev_ix.add(_i)
    except Exception:
        pre_rev_ix = set()

    rewrites, plan, errors = [], [], []
    for it in issues:
        if it.get("fix") != "revise":
            continue
        rv = it.get("revision") or {}
        pid = rv.get("para") or (it.get("loc") or [""])[0]
        p = pm.get(pid)
        if p is None:
            errors.append(f"{it.get('id')}: 修订段 {pid} 不存在"); continue
        text = p.get("text") or ""
        before, after = str(rv.get("before", "")), str(rv.get("after", ""))
        if not before or not after or before == after:
            errors.append(f"{it.get('id')}: before/after 无效"); continue
        if text.count(before) != 1:
            errors.append(f"{it.get('id')}: before 在 {pid} 出现 {text.count(before)} 次（须恰 1 次）"); continue
        new = text.replace(before, after, 1)
        if rv.get("new_para_text") and new.strip() != str(rv["new_para_text"]).strip():
            errors.append(f"{it.get('id')}: 单点替换结果与 new_para_text 不一致"); continue
        ex = numeric_exchange(text, new)
        if ex is None or ex[1] != before or ex[2] != after:
            errors.append(f"{it.get('id')}: 不是唯一数值 token 的 before→after 替换（{ex}）"); continue
        try:
            if float(after) == 0.0 and before != after:
                errors.append(f"{it.get('id')}: 修订目标为 0，疑似误改，拒绝自动修订"); continue
        except ValueError:
            pass
        if rv.get("para_index") is not None and int(rv["para_index"]) != int(p["ix"]):
            errors.append(f"{it.get('id')}: para_index {rv.get('para_index')} ≠ 抽取序 {p['ix']}"); continue
        if int(p["ix"]) in pre_rev_ix:
            errors.append(f"{it.get('id')}: 源段 {pid} 含既有修订，无法写入新修订；"
                          f"请先在 Word 里接受或拒绝源文档的修订"); continue
        rewrite = {"id": it.get("id"), "paraIndex": p["ix"], "original": text, "newText": new,
                   "flags": [basis_comment(it)], "issue_ids": [it.get("id")],
                   # 有意的数字改动，豁免写回层的数字 guard（润色条目不豁免）；改对与否由三检验与终检负责
                   "numExempt": True,
                   "numeric_change": {"before": before, "after": after}}
        rewrites.append(rewrite)
        plan.append({"issue": it.get("id"), "para": pid, "ix": p["ix"], "before": before,
                     "after": after, "basis_type": (rv.get("basis") or {}).get("type")})

    # 同一段多条修订：检查不重叠并合并 flags（当前案例一人一段，护栏防止静默覆盖）
    seen = {}
    for r in rewrites:
        if r["paraIndex"] in seen:
            errors.append(f"同一段 {r['paraIndex']} 命中多条 revise（{seen[r['paraIndex']]} 与 {r['id']}），一期不自动合并")
        seen[r["paraIndex"]] = r["id"]

    out = run / "writeback"
    out.mkdir(parents=True, exist_ok=True)

    # ---- 5b 逐段润色结果并入（仅当 polish_stage 收口为 complete）----
    polish_stats = {"applied": False}
    extra_comments = []
    pst_path = run / "polish" / "polish_status.json"
    pfin_path = run / "polish" / "final.json"
    pst = jload(pst_path) if pst_path.exists() else {}
    if pst.get("status") == "complete" and pfin_path.exists():
        pfin = jload(pfin_path)
        issue_rev_ix = {r["paraIndex"] for r in rewrites}
        p_changed = p_flag_changed = p_flag_only = 0
        skipped = {"para_conflict": [], "text_mismatch": [], "numeric_mismatch": [], "missing_para": [],
                   "pre_existing_revision": [], "protected": []}
        # 保护清单（润色收口脚本产物，键是润色段 id）：写回时这些段一律不写修订。收口脚本对保护段仍做了
        # 体例改动并留在 final.json 里；计划若照单全收，写回时会被跳过，终检就按“计划 57、写入 44”判失败
        # （安徽全新目录 --polish yes 实测）。这里提前拿掉并留痕
        protect = set()
        prot_path = run / "polish" / "protected_ids.json"
        if prot_path.exists():
            _pd = jload(prot_path)
            protect = {str(k) for k in (_pd.keys() if isinstance(_pd, dict) else _pd)}
        for e in pfin:
            new = str(e.get("newText") if e.get("newText") is not None else "")
            orig = str(e.get("original") if e.get("original") is not None else "")
            ix = e.get("paraIndex")
            flag = str(e.get("flag") or "").strip()
            pid = "POL-" + str(e.get("id"))
            if new.strip() == orig.strip():
                if flag:
                    extra_comments.append({"id": pid, "ix": ix, "flag": flag})
                    p_flag_only += 1
                continue
            if str(e.get("id")) in protect:
                skipped["protected"].append(pid); continue
            p = by_ix.get(ix)
            if p is None:
                skipped["missing_para"].append(pid); continue
            if str(p.get("text") or "").strip() != orig.strip():
                skipped["text_mismatch"].append(pid); continue
            if int(ix) in pre_rev_ix:
                skipped["pre_existing_revision"].append(pid); continue
            if ix in issue_rev_ix:
                skipped["para_conflict"].append(pid); continue
            if _numbag(p["text"]) != _numbag(new):
                skipped["numeric_mismatch"].append(pid); continue
            rewrites.append({"id": pid, "paraIndex": ix, "original": p["text"], "newText": new,
                             "flags": ([flag] if flag else []), "polish_only": True})
            issue_rev_ix.add(ix)
            p_changed += 1
            if flag:
                p_flag_changed += 1
        jdump(out / "polish_extra_comments.json", extra_comments)
        polish_stats = {"applied": True, "final_total": len(pfin), "changed": p_changed,
                        "changed_with_flag": p_flag_changed, "flag_only": p_flag_only,
                        "skipped": {k: len(v) for k, v in skipped.items()},
                        "skipped_ids": skipped, "rewrites_total": len(rewrites),
                        "issue_revise": len(rewrites) - p_changed}
    else:
        # 无润色或润色未收口：清掉上一轮遗留的 extra comments，避免与本次 rewrites 不一致
        jdump(out / "polish_extra_comments.json", [])

    jdump(out / "rewrites.json", rewrites)
    jdump(out / "rewrite_plan.json", plan)
    res = {"revise_issues": sum(1 for it in issues if it.get("fix") == "revise"),
           "rewrites": len(rewrites), "errors": errors,
           "polish": polish_stats,
           "numeric_changes": [{"issue": p["issue"], "para": p["para"], "before": p["before"], "after": p["after"]}
                               for p in plan]}
    jdump(out / "build_rewrites_report.json", res)
    print(json.dumps({k: v for k, v in res.items() if k != "numeric_changes"}, ensure_ascii=False, indent=1))
    if errors:
        sys.exit(1)


if __name__ == "__main__":
    main()
