# -*- coding: utf-8 -*-
"""attach_comments.py — 给带修订的 docx 挂上非修订类 issue 的 Word 批注（一段一条）。

- 修订类 issue（fix=revise）的依据批注已由 apply_track_changes.py 的 flags 挂好，这里跳过，
  保证「一条 issue 恰好一条批注」。
- 锚点：loc 首个为 P#### → 该段；为 T#### → doc.json tables 里的 para_idx_before（表前段）。
- 批注用 python-docx 1.2.0 comments API 写入 comments.xml，锚点用 commentRangeStart/End +
  commentReference 手写。

用法:
  python scripts/writeback/attach_comments.py --run _run/anhui --in <带修订.docx> --out <最终.docx>
输出: <run>/writeback/attach_report.json
"""
from __future__ import annotations

import argparse
import json
import sys
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from apply_track_changes import add_flag_comment, AUTHOR  # noqa: E402
from comment_format import issue_comment  # noqa: E402


def jload(p):
    return json.loads(Path(p).read_text(encoding="utf-8"))


def comment_text(it, pm=None, tm=None, brief=None):
    """Word 批注文字：一行要点 + 一行建议（S7 提要优先，缺省走确定性压缩）。"""
    return issue_comment(it, pm or {}, tm or {}, brief=brief)


def load_briefs(run):
    """读 S7 提要；用 loc+quote 校验是否与当前问题单对得上，防止重跑后错配。"""
    path = run / "writeback" / "comment_briefs.json"
    if not path.exists():
        return {}
    try:
        d = jload(path)
    except Exception:  # noqa: BLE001
        return {}
    raw = d.get("briefs") if isinstance(d, dict) else d
    return raw if isinstance(raw, dict) else {}


def comment_count(docx_path):
    with zipfile.ZipFile(docx_path) as z:
        if "word/comments.xml" not in z.namelist():
            return 0
        import re
        xml = z.read("word/comments.xml").decode("utf-8", "ignore")
        return len(re.findall(r"<w:comment\b", xml))


SEV_RANK = {"A": 0, "B": 1, "C": 2, "D": 3}


def _sev_passes(sev, min_sev: str) -> bool:
    """该条严重度是否达到 Word 批注写回门槛（默认 D=全部写回；B=只写 A/B，C 级留报告）。"""
    limit = SEV_RANK.get(str(min_sev or "D").upper(), 3)
    return SEV_RANK.get(str(sev or "C").upper(), 2) <= limit


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", required=True)
    ap.add_argument("--in", dest="inp", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--min-sev", choices=["A", "B", "C", "D"], default=None,
                    help="写回 Word 批注的最低严重度（默认读取 run_config.json 或 D=全部写回；设为 B 时只写 A/B 级，C 级仍保留在 HTML/MD 报告）")
    a = ap.parse_args()
    run = Path(a.run).resolve()
    cfg_path = run / "run_config.json"
    cfg = jload(cfg_path) if cfg_path.exists() else {}
    min_sev = str(a.min_sev or (cfg.get("writeback_min_sev") if isinstance(cfg, dict) else None) or "D").upper()
    docj = jload(run / "extract" / "doc.json")
    issues = jload(run / "issues.json")
    pm = {p["pid"]: p for p in docj["paragraphs"]}
    tm = {t["tid"]: t for t in docj["tables"]}

    from docx import Document
    doc = Document(str(Path(a.inp)))
    paras = [c for c in doc.element.body if c.tag.endswith("}p")]
    before = comment_count(a.inp)

    added, skipped, applied = 0, [], []
    filtered_by_sev = []
    briefs = load_briefs(run)
    brief_used = brief_fallback = brief_stale = 0
    for it in issues:
        if it.get("fix") == "revise":
            # 依据批注已由 apply_track_changes 的 flags 写入
            applied.append({"id": it.get("id"), "mode": "basis_flag_existing"})
            continue
        if not _sev_passes(it.get("sev"), min_sev):
            filtered_by_sev.append(str(it.get("id")))
            applied.append({"id": it.get("id"), "mode": "filtered_by_sev", "sev": it.get("sev")})
            continue
        iid = str(it.get("id"))
        brief = None
        if iid in briefs:
            b = briefs[iid] or {}
            if b.get("loc") == it.get("loc") and b.get("quote") == it.get("quote"):
                brief = b
                brief_used += 1
            else:
                brief_stale += 1
        if brief is None:
            brief_fallback += 1
        loc = (it.get("loc") or [""])[0]
        pid = loc
        if loc.startswith("T"):
            t = tm.get(loc)
            pid = (t or {}).get("para_idx_before") or ""
        p = pm.get(pid)
        if p is None:
            skipped.append({"id": it.get("id"), "loc": loc, "why": "找不到锚点段"})
            continue
        ix = int(p["ix"])
        if not (0 <= ix < len(paras)):
            skipped.append({"id": it.get("id"), "loc": loc, "why": f"段落序越界 {ix}"})
            continue
        try:
            add_flag_comment(doc, paras[ix], comment_text(it, pm, tm, brief=brief))
            added += 1
            applied.append({"id": it.get("id"), "mode": "comment", "anchor": p["pid"], "ix": ix})
        except Exception as e:  # noqa: BLE001
            skipped.append({"id": it.get("id"), "why": f"批注写入失败: {e}"})

    # ---- 逐段润色「仅批注、不改原文」的存疑段（由 build_rewrites 汇总）----
    extra_path = run / "writeback" / "polish_extra_comments.json"
    extra = jload(extra_path) if extra_path.exists() else []
    extra_added = 0
    extra_skipped = []
    for e in extra:
        try:
            ix = int(e.get("ix"))
            if not (0 <= ix < len(paras)):
                extra_skipped.append({"id": e.get("id"), "why": f"段落序越界 {ix}"}); continue
            add_flag_comment(doc, paras[ix], "【文字体例建议（未改原文）】\n" + str(e.get("flag") or ""))
            extra_added += 1
            applied.append({"id": e.get("id"), "mode": "polish_flag_only", "ix": ix})
        except Exception as ex:  # noqa: BLE001
            extra_skipped.append({"id": e.get("id"), "why": f"批注写入失败: {ex}"})

    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(out))
    after = comment_count(out)
    issues_with_comment = sum(1 for it in issues if it.get("fix") != "revise" and _sev_passes(it.get("sev"), min_sev))
    revise_n = sum(1 for it in issues if it.get("fix") == "revise")
    # 源文档可能自带批注（作者批注、既有修订的依据批注），总数不能直接和本次应加条数比。
    # 校验两件事：本次新增条数对得上；成品总数 = 原有 + 新增（2026-12-19 溪山实测：自带 31 条批注被误判失败）。
    expected_added = issues_with_comment + len(extra)
    expected = before + added + extra_added
    rep = {"issues": len(issues), "comment_issues": issues_with_comment, "revise_issues": revise_n,
           "writeback_min_sev": min_sev, "filtered_by_sev": len(filtered_by_sev),
           "comments_before": before, "comments_added": added, "comments_after": after,
           "expected_added": expected_added, "expected_comments": expected,
           "polish_extra_comments": len(extra),
           "polish_extra_comments_added": extra_added, "extra_skipped": extra_skipped,
           "briefs_used": brief_used, "briefs_fallback": brief_fallback,
           "briefs_stale": brief_stale,
           "skipped": skipped, "author": AUTHOR, "anchors": applied}
    (run / "writeback").mkdir(parents=True, exist_ok=True)
    (run / "writeback" / "attach_report.json").write_text(json.dumps(rep, ensure_ascii=False, indent=1),
                                                          encoding="utf-8")
    print(json.dumps({k: rep[k] for k in ("issues", "comment_issues", "revise_issues",
                                           "writeback_min_sev", "filtered_by_sev",
                                           "comments_before",
                                           "comments_added", "comments_after", "expected_added",
                                           "expected_comments", "polish_extra_comments",
                                           "polish_extra_comments_added", "briefs_used",
                                           "briefs_fallback", "briefs_stale",
                                           "skipped", "extra_skipped")},
                     ensure_ascii=False, indent=1))
    print("out: " + str(out))
    if brief_fallback:
        # 兜底摘要是按字截断的（常见「…在余干县大溪…」这种半句），读者会以为问题没写全。
        # 2026-12-23 进贤实测：跳过 S7 提要时 74 条全部走兜底、40 条带省略号，用户反馈「HTML 里的问题没进 Word」。
        print(f"[警告] S7 批注提要未生效：{brief_fallback}/{issues_with_comment} 条批注走确定性兜底（截断成半句）。"
              f"先跑 comment_briefs.py --run <out> --prepare，写好 tasks/out/S7-comment-brief.json 并 --collect，"
              f"再重跑写回；交付前 attach_report.briefs_fallback 应为 0。")
    if (skipped or extra_skipped or added != issues_with_comment
            or extra_added != len(extra) or after != expected):
        sys.exit(1)


if __name__ == "__main__":
    main()
