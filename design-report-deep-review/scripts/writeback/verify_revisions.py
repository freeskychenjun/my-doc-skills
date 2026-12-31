# -*- coding: utf-8 -*-
"""verify_revisions.py — 写回后的独立终检（不信任写回脚本的自述报告）

逐段读取最终 docx 的 OpenXML，构造两套「视图」：
  - 接受全部修订：普通 w:t + w:ins 内的 w:t（跳过 w:del/w:delText）
  - 拒绝全部修订：普通 w:t + w:del 内的 w:delText（跳过 w:ins）
然后核对：
  1. 接受视图 = 原抽取文本按 issue.revision 的 before→after 单点替换结果（其余段 = 原文）
  2. 拒绝视图 = 原抽取文本（逐段一致）
  3. 全文数字 token 多重集变化 = 恰好 4 条修订的 before/after 清单，无记录外数字改动
  4. 批注数 = issue 总数
任一不满足 → ok=false，退出码 1。

用法: python scripts/writeback/verify_revisions.py --run _run/anhui --docx <最终校审docx>
输出: <run>/writeback/verify_report.json
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import zipfile
from collections import Counter
from pathlib import Path

from docx import Document

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "extract"))
from lib_docx import wt_text  # noqa: E402

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
SUP = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹₀₁₂₃₄₅₆₇₈₉", "01234567890123456789")
NUM = re.compile(r"\d+(?:\.\d+)?")


def jload(p):
    return json.loads(Path(p).read_text(encoding="utf-8"))


def _anc(el, tag):
    a = el.getparent()
    while a is not None:
        if a.tag == tag:
            return a
        a = a.getparent()
    return None


def views(p, normalize=True):
    """返回 (接受视图, 拒绝视图)。normalize=True 时把 run 级上下标换算成 Unicode 字符
    （与新版抽取同口径）；False 保留 XML 纯文本（兼容旧 run 的 doc.json）。"""
    acc, rej = [], []
    # python-docx 1.2.0 的 Paragraph.text 会把下列内联元素折算为字符；终检必须与
    # 抽取所用口径一致，否则目录段里的 w:tab（如“概述\t1”）会被误报为丢字。
    special = {
        W + "tab": "\t", W + "ptab": "\t",
        W + "br": "\n", W + "cr": "\n",
        W + "noBreakHyphen": "-",
    }
    for t in p.iter():
        # 抽取口径：正文段落文本排除文本框（已验证结论直接采信）——终检视图同样排除，
        # 否则文本框内容会让 P0503/P1611 这类空段被误报，且重复计入数字差异。
        if _anc(t, W + "txbxContent") is not None:
            continue
        if t.tag == W + "t":
            txt = wt_text(t) if normalize else (t.text or "")
            if _anc(t, W + "ins") is not None:
                acc.append(txt)
            elif _anc(t, W + "del") is not None:
                pass  # deleted text is w:delText, not w:t
            else:
                acc.append(txt); rej.append(txt)
        elif t.tag in special:
            txt = special[t.tag]
            if _anc(t, W + "del") is not None:
                if _anc(t, W + "ins") is None:
                    rej.append(txt)
            elif _anc(t, W + "ins") is not None:
                acc.append(txt)
            else:
                acc.append(txt); rej.append(txt)
        elif t.tag == W + "delText":
            if _anc(t, W + "ins") is None:
                rej.append(wt_text(t) if normalize else (t.text or ""))
    return "".join(acc), "".join(rej)


def nums(s):
    return Counter(NUM.findall(s.translate(SUP)))


def comment_count(docx_path):
    with zipfile.ZipFile(docx_path) as z:
        if "word/comments.xml" not in z.namelist():
            return 0
        xml = z.read("word/comments.xml").decode("utf-8", "ignore")
        return len(re.findall(r"<w:comment\b", xml))


def rev_counts(docx_path):
    with zipfile.ZipFile(docx_path) as z:
        xml = z.read("word/document.xml").decode("utf-8", "ignore")
        return {"w_ins": len(re.findall(r"<w:ins\b", xml)), "w_del": len(re.findall(r"<w:del\b", xml))}


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", required=True)
    ap.add_argument("--docx", required=True)
    ap.add_argument("--out", default="")
    a = ap.parse_args()
    run = Path(a.run).resolve()
    docx_path = Path(a.docx).resolve()
    docj = jload(run / "extract" / "doc.json")
    issues = jload(run / "issues.json")
    revise = [it for it in issues if it.get("fix") == "revise"]
    pm = {p["pid"]: p for p in docj["paragraphs"]}
    rw_path = run / "writeback" / "rewrites.json"
    rewrites = jload(rw_path) if rw_path.exists() else []
    polish_rev = [r for r in rewrites if r.get("polish_only")]
    extra_path = run / "writeback" / "polish_extra_comments.json"
    extra_flags = jload(extra_path) if extra_path.exists() else []

    doc = Document(str(docx_path))
    paras = [c for c in doc.element.body if c.tag == W + "p"]
    errs = []
    if len(paras) != len(docj["paragraphs"]):
        errs.append(f"段数 {len(paras)} ≠ 抽取段数 {len(docj['paragraphs'])}")

    # 源文档自带的修订与批注：这些段不写新修订、不算"计划外修订"，接受视图以源文档自身为准；
    # 批注总数 = 源文档原有 + 本次新增（2026-12-19 溪山实测：自带 50 处修订、31 条批注）。
    pre_rev, src_acc = set(), {}
    src_path = None
    try:
        src_path = jload(run / "extract" / "meta.json").get("docx_path")
    except Exception:
        src_path = None
    comments_before = 0
    if src_path and Path(src_path).exists():
        _sdoc = Document(str(src_path))
        for _i, _p in enumerate([c for c in _sdoc.element.body if c.tag == W + "p"]):
            if _p.findall(".//" + W + "ins") or _p.findall(".//" + W + "del"):
                pre_rev.add(_i)
                src_acc[_i] = views(_p)[0]
        comments_before = comment_count(src_path)

    expected_after = {}
    for it in revise:
        rv = it["revision"]
        pid = rv["para"]; p = pm[pid]
        expected_after[int(p["ix"])] = (str(p["text"]).replace(rv["before"], rv["after"], 1), it.get("id"))
        if p["text"].count(rv["before"]) != 1:
            errs.append(f"{it.get('id')}: 原段 before 不唯一，终止比对")
    # 逐段润色修订：以 rewrite 的 original→newText 为期望（同一段不得与 issue 修订重叠）
    for r in polish_rev:
        ix = int(r["paraIndex"])
        if ix in expected_after:
            errs.append(f"写回计划同一段 {ix} 同时有 issue 修订与润色修订")
            continue
        expected_after[ix] = (str(r["newText"]), str(r.get("id")))
        if str(docj["paragraphs"][ix].get("text") or "") != str(r.get("original", "")):
            errs.append(f"润色 rewrite {r.get('id')} 的 original 与抽取原文不一致")
            continue
        # 润色不得改数字 token 多重集（数字修订只允许来自 issue revise）
        if nums(str(r["newText"])) != nums(str(r.get("original", ""))):
            errs.append(f"润色 rewrite {r.get('id')} 改了数字 token")
    if rewrites and len(rewrites) != len(revise) + len(polish_rev):
        errs.append(f"rewrites {len(rewrites)} ≠ issue revise {len(revise)} + polish {len(polish_rev)}")
    # 批注期望 = 达到写回严重度门槛的批注类 issue + 全部修订类 issue（依据批注）+ 带 flag 的润色修订 + 仅存疑不改原文的润色段
    _sev_rank = {"A": 0, "B": 1, "C": 2, "D": 3}
    cfg_path = run / "run_config.json"
    _cfg = jload(cfg_path) if cfg_path.exists() else {}
    min_sev = str((_cfg.get("writeback_min_sev") if isinstance(_cfg, dict) else None) or "D").upper()
    _limit = _sev_rank.get(min_sev, 3)
    comment_expected_issues = sum(
        1 for it in issues
        if it.get("fix") == "revise" or _sev_rank.get(str(it.get("sev") or "C").upper(), 2) <= _limit
    )
    polish_flag_revs = sum(1 for r in polish_rev if r.get("flags"))
    extra_count = len([e for e in extra_flags if str(e.get("flag") or "").strip()])
    expected_comments = comments_before + comment_expected_issues + polish_flag_revs + extra_count
    expected_revisions_total = len(expected_after)

    accept_mm, reject_mm = [], []
    acc_all, orig_all = [], []
    actual_changed = []
    for i, p in enumerate(paras):
        orig = str(docj["paragraphs"][i]["text"] or "")
        # 含既有修订的段不会进修订计划（build_rewrites 已排除），期望接受视图 = 抽取文本
        exp_acc = expected_after.get(i, (orig, ""))[0]
        acc, rej = views(p)
        acc_raw, rej_raw = views(p, normalize=False)
        acc_all.append(acc); orig_all.append(orig)
        if acc.strip() != rej.strip() and i not in pre_rev:
            actual_changed.append(i)
        # doc.json 可能是新版抽取（已换算上下标）或旧 run（XML 纯文本），两种视图任一吻合即算一致
        if acc.strip() != exp_acc.strip() and acc_raw.strip() != exp_acc.strip():
            accept_mm.append({"ix": i, "pid": docj["paragraphs"][i]["pid"], "issue": expected_after.get(i, ("", ""))[1],
                              "got": acc[:200], "want": exp_acc[:200]})
        if i not in pre_rev and rej.strip() != orig.strip() and rej_raw.strip() != orig.strip():
            # 含既有修订的段：抽取按接受视图读文本，拒绝视图本来就不同，不参与比对
            reject_mm.append({"ix": i, "pid": docj["paragraphs"][i]["pid"], "got": rej[:200], "want": orig[:200],
                              "orig_len": len(orig), "rej_len": len(rej)})

    # 实际修订段数（接受视图≠拒绝视图）必须等于计划；计划外的修订段说明源文档自带修订
    if len(actual_changed) != len(expected_after):
        _extra_ix = sorted(set(actual_changed) - set(expected_after))[:8]
        errs.append(f"实际修订段数 {len(actual_changed)} ≠ 计划 {len(expected_after)}"
                    + (f"；计划外修订段 {_extra_ix}（若源文档自带修订，请先接受/拒绝后再校审）" if _extra_ix else ""))

    # 表格内容与段内附加元素（书签/公式/域/图片/tab）：写回不应改动表格，也不应丢元素
    try:
        _src = jload(run / "extract" / "meta.json").get("docx_path")
    except Exception:
        _src = None
    table_mm, extras_mm = [], []
    if _src and Path(_src).exists():
        def _tbl_sig(d):
            return ["".join(t.text or "" for t in tbl.iter(W + "t")
                            if _anc(t, W + "txbxContent") is None)
                    for tbl in d.element.body.findall(W + "tbl")]

        def _extras(d):
            c = Counter()
            for name in ("tab", "drawing", "fldChar", "bookmarkStart", "br", "noBreakHyphen"):
                c[name] = len(d.element.body.findall(".//" + W + name))
            c["oMath"] = len(d.element.body.findall(
                ".//{http://schemas.openxmlformats.org/officeDocument/2006/math}oMath"))
            return c

        _sdoc = Document(str(_src))
        _ts, _to = _tbl_sig(_sdoc), _tbl_sig(doc)
        if len(_ts) != len(_to):
            table_mm.append(f"表数 {len(_ts)} → {len(_to)}")
        else:
            for _k, (_a, _b) in enumerate(zip(_ts, _to)):
                if _a != _b:
                    table_mm.append(f"表 {_k} 文本变化（{len(_a)}→{len(_b)} 字）")
        _es, _eo = _extras(_sdoc), _extras(doc)
        for _k in _es:
            if _es[_k] != _eo[_k]:
                extras_mm.append(f"{_k} {_es[_k]}→{_eo[_k]}")
        if table_mm:
            errs.append("表格内容变化: " + "; ".join(table_mm[:5]))
        if extras_mm:
            errs.append("段内附加元素计数变化: " + "; ".join(extras_mm[:8]))

    before_nums = nums("\n".join(str(p.get("text") or "") for p in docj["paragraphs"]))
    after_nums = nums("\n".join(acc_all))
    removed, added = before_nums - after_nums, after_nums - before_nums
    exp_removed = Counter(r["revision"]["before"] for r in revise)
    exp_added = Counter(r["revision"]["after"] for r in revise)
    numeric_extra_removed = removed - exp_removed
    numeric_extra_added = added - exp_added
    numeric_missing_removed = exp_removed - removed
    numeric_missing_added = exp_added - added
    extra = []
    for k, v in numeric_extra_removed.items():
        extra.append(f"多删数字 {k}×{v}")
    for k, v in numeric_extra_added.items():
        extra.append(f"多改数字 {k}×{v}")
    for k, v in numeric_missing_removed.items():
        extra.append(f"少删数字 {k}×{v}")
    for k, v in numeric_missing_added.items():
        extra.append(f"少改数字 {k}×{v}")
    # 「数字被误改成 0」专项：接受视图中新增的 0 值 token 即判 FAIL
    zero_new = numeric_extra_added.get("0", 0)
    # 显式检查：修订目标数字不得为 0
    zero_targets = []
    for i, (exp, iid) in expected_after.items():
        r = next((x for x in revise if x.get("id") == iid), None)
        if r and str(r["revision"]["after"]).strip() == "0":
            zero_targets.append(iid)

    rev = rev_counts(docx_path)
    comments = comment_count(docx_path)
    if accept_mm:
        errs.append(f"接受视图不一致 {len(accept_mm)} 段")
    if reject_mm:
        errs.append(f"拒绝视图不一致 {len(reject_mm)} 段")
    if extra:
        errs.append(f"记录外数字改动: {extra}")
    if zero_targets:
        errs.append(f"修订目标为 0: {zero_targets}")
    if numeric_extra_added.get("0"):
        errs.append(f"出现新的 0 值数字 token: {numeric_extra_added['0']}")
    if comments != expected_comments:
        errs.append(f"批注数 {comments} ≠ 期望 {expected_comments}（源文档原有 {comments_before} + issue {len(issues)} "
                    f"+ 润色带flag修订 {polish_flag_revs} + 润色仅批注 {extra_count}）")
    if rev["w_ins"] < len(revise) or rev["w_del"] < len(revise):
        errs.append(f"修订标记不足: ins={rev['w_ins']} del={rev['w_del']} revise={len(revise)}")

    report = {
        "ok": not errs, "errors": errs,
        "docx": str(docx_path), "paragraphs": len(paras),
        "revise_issues": len(revise), "revisions_written": len(actual_changed),
        "expected_revisions_total": expected_revisions_total,
        "comments_before": comments_before, "pre_existing_revision_paragraphs": len(pre_rev),
        "comments_written": comments, "expected_comments_total": expected_comments,
        "polish_revisions": len(polish_rev), "polish_flag_revisions": polish_flag_revs,
        "polish_flag_only_comments": extra_count,
        "accept_view_mismatch": accept_mm[:30], "accept_view_mismatch_count": len(accept_mm),
        "reject_view_mismatch": reject_mm[:30], "reject_view_mismatch_count": len(reject_mm),
        "numeric_removed": dict(removed), "numeric_added": dict(added),
        "numeric_expected_removed": dict(exp_removed), "numeric_expected_added": dict(exp_added),
        "numeric_extra": extra, "zero_new": numeric_extra_added.get("0", 0),
        "revision_markers": rev,
    }
    out = Path(a.out) if a.out else run / "writeback" / "verify_report.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({k: report[k] for k in ("ok", "errors", "paragraphs", "revise_issues", "revisions_written",
                                              "expected_revisions_total", "comments_written",
                                              "expected_comments_total", "polish_revisions",
                                              "accept_view_mismatch_count",
                                              "reject_view_mismatch_count", "numeric_removed", "numeric_added",
                                              "numeric_extra", "zero_new", "revision_markers")},
                     ensure_ascii=False, indent=1))
    print("report: " + str(out))
    sys.exit(0 if report["ok"] else 1)


if __name__ == "__main__":
    main()
