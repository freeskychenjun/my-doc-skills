#!/usr/bin/env python3
"""人工标注基准计分（优化方案 §4）。

读标注片段文件（默认 tests/benchmark/clips.json）与一个或多个运行目录，按
对象/指标/工况/证据位置一对一匹配 issue，计算：
  - 问题准确率与召回率（分母为零记 N/A，同时报告原始计数）
  - 错误自动修订数（fix=revise 的 issue 修订 + 运行目录里的 issue 修订写入）
  - 跨对象误报与待核实数（两项并列）
  - 完成时间与返工量（只读得到的部分；端到端墙钟用 --elapsed-seconds 补）

用法：
  python -X utf8 tests/benchmark/score.py --run _run/xishan --include-draft
  python -X utf8 tests/benchmark/score.py --runs-root _run --include-draft
  python -X utf8 tests/benchmark/score.py --run _run/xishan --include-draft --json

默认只统计 review_status=confirmed 的片段；草稿片段必须显式 --include-draft，
此时输出标注 "draft": true，结果只算观察值，不是验收结论。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from collections import Counter
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_LABELS = os.path.join(HERE, "clips.json")


def _load(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def _loc_set(v) -> set[str]:
    if v is None:
        return set()
    if isinstance(v, str):
        items = [v]
    elif isinstance(v, (list, tuple, set)):
        items = list(v)
    else:
        items = [str(v)]
    out = set()
    for x in items:
        s = str(x).strip().upper()
        if s:
            out.add(s)
    return out


def _issues(run_dir: str) -> list[dict]:
    d = _load(os.path.join(run_dir, "issues.json"), [])
    if isinstance(d, dict):
        d = d.get("issues", [])
    return [x for x in d if isinstance(x, dict)] if isinstance(d, list) else []


def _issue_locs(it: dict) -> set[str]:
    locs = it.get("loc")
    if locs is None:
        locs = it.get("locs") or it.get("locations")
    return _loc_set(locs)


def _issue_text(it: dict) -> str:
    parts = [
        it.get("req_name", ""),
        it.get("req", ""),
        it.get("detail", ""),
        it.get("suggest", ""),
        it.get("quote", ""),
        it.get("legacy_type", ""),
    ]
    return " ".join(str(p or "") for p in parts)


def _issue_brief(it: dict) -> dict:
    return {
        "id": it.get("id"),
        "source": it.get("source"),
        "req": it.get("req"),
        "req_name": it.get("req_name"),
        "fix": it.get("fix"),
        "sev": it.get("sev"),
        "loc": sorted(_issue_locs(it)),
        "detail": str(it.get("detail", ""))[:120],
    }


def _match_label(it: dict, clip: dict) -> bool:
    locs = _issue_locs(it)
    if not (locs & _loc_set(clip.get("locs"))):
        return False
    sources = clip.get("match_sources")
    if sources and it.get("source") not in sources:
        return False
    kws = clip.get("match_keywords") or [clip.get("indicator", "")]
    text = _issue_text(it)
    return any(k and k in text for k in kws)


def _pending_entries(run_dir: str) -> list[dict]:
    d = _load(os.path.join(run_dir, "facts", "fact_attribution.json"), None)
    if not isinstance(d, dict):
        return []
    p = d.get("pending", [])
    return [x for x in p if isinstance(x, dict)] if isinstance(p, list) else []


def _pending_matches(p: dict, clip: dict) -> bool:
    if _loc_set([p.get("loc")]) & _loc_set(clip.get("locs")):
        return True
    kws = clip.get("match_keywords") or [clip.get("indicator", "")]
    text = f"{p.get('field', '')} {p.get('text', '')}"
    return any(k and k in text for k in kws)


def _rewrites(run_dir: str) -> list[dict]:
    d = _load(os.path.join(run_dir, "writeback", "rewrites.json"), [])
    return [x for x in d if isinstance(x, dict)] if isinstance(d, list) else []


def _timing_rework(run_dir: str, elapsed_seconds: float | None) -> dict:
    cfg = _load(os.path.join(run_dir, "run_config.json"), {}) or {}
    last_sec = None
    try:
        a = datetime.fromisoformat(str(cfg.get("started_at")))
        b = datetime.fromisoformat(str(cfg.get("finished_at")))
        last_sec = max(0.0, (b - a).total_seconds())
    except (TypeError, ValueError):
        pass
    board = _load(os.path.join(run_dir, "tasks", "squad", "board.json"), {}) or {}
    tasks = board.get("tasks", board) if isinstance(board, dict) else {}
    if isinstance(tasks, dict):
        tlist = list(tasks.values())
    elif isinstance(tasks, list):
        tlist = tasks
    else:
        tlist = []
    retries = 0
    failed = 0
    by_state = Counter()
    for t in tlist:
        if not isinstance(t, dict):
            continue
        try:
            attempts = int(t.get("attempts", 1) or 1)
        except (TypeError, ValueError):
            attempts = 1
        retries += max(0, attempts - 1)
        state = str(t.get("state", ""))
        by_state[state] += 1
        if state in ("failed", "dead"):
            failed += 1
    issue_revs = [str(r.get("id")) for r in _rewrites(run_dir) if not str(r.get("id", "")).upper().startswith("POL")]
    return {
        "last_run_seconds": round(last_sec, 1) if last_sec is not None else None,
        "elapsed_seconds": elapsed_seconds,
        "squad_tasks": len(tlist),
        "task_retries": retries,
        "failed_tasks": failed,
        "task_states": dict(by_state),
        "issue_revision_ids": issue_revs,
        "note": "last_run_seconds 只是最后一次 run.py 的耗时，不含语义子代理阶段；"
                "端到端墙钟用 --elapsed-seconds 传入；回收后需重做的任务数须人工记录，这里不推算。",
    }


def score_run(run_dir: str, clips: list[dict], elapsed_seconds: float | None = None) -> dict:
    run_name = os.path.basename(os.path.normpath(run_dir))
    issues = _issues(run_dir)
    pending_all = _pending_entries(run_dir)

    per_clip = []
    matched_by_label: dict[str, list[dict]] = {}
    scoped_issue_ids: set[str] = set()
    for c in clips:
        hits = [it for it in issues if _match_label(it, c)]
        matched_by_label[c["id"]] = hits
        for it in hits:
            scoped_issue_ids.add(str(it.get("id")))
        pend = [p for p in pending_all if _pending_matches(p, c)]
        per_clip.append({
            "id": c["id"],
            "category": c.get("category"),
            "object": c.get("object"),
            "indicator": c.get("indicator"),
            "label": c.get("label"),
            "expected": c.get("expected"),
            "allow_auto_revise": c.get("allow_auto_revise", False),
            "matched_issues": [_issue_brief(it) for it in hits],
            "matched_pending": [{"field": p.get("field"), "loc": p.get("loc"), "reason": p.get("reason")} for p in pend],
            "review_status": c.get("review_status", "draft"),
        })

    id_to_issue = {str(it.get("id")): it for it in issues}
    flag_clips = [c for c in clips if c.get("expected") == "flag_conflict"]
    no_conflict_clips = [c for c in clips if c.get("expected") == "no_conflict"]
    pending_clips = [c for c in clips if c.get("expected") == "pending_verify"]

    hit_ids = []
    for c in flag_clips:
        hit_ids += [str(it.get("id")) for it in matched_by_label[c["id"]]]
    hit_ids = sorted(set(hit_ids))
    submitted_scoped = len(scoped_issue_ids)
    hits = len(hit_ids)

    precision = round(hits / submitted_scoped, 4) if submitted_scoped else None
    recall = round(hits / len(flag_clips), 4) if flag_clips else None

    # 错误自动修订：作用域内 fix=revise 且该片段不允许自动修订；另外列出写入的 issue 修订
    wrong_rev = []
    for c in clips:
        if c.get("allow_auto_revise"):
            continue
        for it in matched_by_label[c["id"]]:
            if it.get("fix") == "revise":
                wrong_rev.append({"clip": c["id"], **_issue_brief(it)})
    rewrite_issue_ids = [str(r.get("id")) for r in _rewrites(run_dir)
                         if not str(r.get("id", "")).upper().startswith("POL")]
    for rid in rewrite_issue_ids:
        if not any(x["id"] == rid for x in wrong_rev):
            it = id_to_issue.get(rid)
            wrong_rev.append({"clip": None, "id": rid, "source": (it or {}).get("source"),
                              "fix": (it or {}).get("fix", "revise"), "detail": str((it or {}).get("detail", ""))[:120]})

    # 跨对象/条件误报：expected=no_conflict 的片段却命中了 issue
    fp = []
    fp_cats = Counter()
    for c in no_conflict_clips:
        for it in matched_by_label[c["id"]]:
            fp.append({"clip": c["id"], "category": c.get("category"), **_issue_brief(it)})
            fp_cats[str(c.get("category"))] += 1
    fp_ids = sorted({str(x["id"]) for x in fp})

    pending_in_scope = [p for p in pending_all
                        if any(_pending_matches(p, c) for c in clips)]

    insufficient = []
    for c in pending_clips:
        hits_l = matched_by_label[c["id"]]
        pend_l = [p for p in pending_all if _pending_matches(p, c)]
        if hits_l:
            status = "reported_as_issue"
        elif pend_l:
            status = "pending_verification"
        else:
            status = "unreported"
        insufficient.append({"id": c["id"], "indicator": c.get("indicator"), "status": status,
                             "matched_issues": [it.get("id") for it in hits_l],
                             "matched_pending": len(pend_l)})

    timing = _timing_rework(run_dir, elapsed_seconds)

    return {
        "run": run_name,
        "run_dir": run_dir,
        "clips_used": len(clips),
        "draft": any(c.get("review_status") != "confirmed" for c in clips),
        "metrics": {
            "accuracy": {"hits": hits, "submitted_scoped": submitted_scoped, "value": precision,
                         "note": "命中数 / 基准片段范围内的已提交问题数；分母为零记 N/A"},
            "recall": {"hits": hits, "expected_flagged": len(flag_clips), "value": recall,
                       "note": "命中数 / 标注为真实冲突的问题数；分母为零记 N/A"},
            "wrong_auto_revisions": {"count": len(wrong_rev), "items": wrong_rev,
                                     "rewrite_issue_ids": rewrite_issue_ids},
            "cross_object_false_positives": {"count": len(fp_ids), "items_total": len(fp), "by_category": dict(fp_cats),
                                             "items": fp},
            "pending_verifications": {"total_in_run": len(pending_all), "in_scope": len(pending_in_scope),
                                      "items_in_scope": [{"field": p.get("field"), "loc": p.get("loc"),
                                                          "reason": p.get("reason")} for p in pending_in_scope]},
            "evidence_insufficient": insufficient,
            "timing_rework": timing,
        },
        "per_clip": per_clip,
    }


def _filter_clips(clips: list[dict], report: str | None, include_draft: bool) -> list[dict]:
    out = []
    for c in clips:
        if report is not None and c.get("report") != report:
            continue
        if not include_draft and c.get("review_status") != "confirmed":
            continue
        out.append(c)
    return out


def _nice(v):
    return "N/A" if v is None else f"{v:.1%}" if isinstance(v, float) else str(v)


def _print_report(rep: dict) -> None:
    m = rep["metrics"]
    tag = "（含草稿片段，仅观察值）" if rep.get("draft") else ""
    print(f"== {rep['run']}{tag}  clips={rep['clips_used']}")
    if not rep["clips_used"]:
        print("   (没有匹配的片段；跳过)")
        return
    acc, rec = m["accuracy"], m["recall"]
    print(f"  准确率 {_nice(acc['value'])}（命中 {acc['hits']} / 范围内已提交 {acc['submitted_scoped']}）")
    print(f"  召回率 {_nice(rec['value'])}（命中 {rec['hits']} / 标注真实冲突 {rec['expected_flagged']}）")
    print(f"  错误自动修订 {m['wrong_auto_revisions']['count']} 条"
          + (f"：{m['wrong_auto_revisions']['rewrite_issue_ids']}" if m['wrong_auto_revisions']['rewrite_issue_ids'] else ""))
    fp = m["cross_object_false_positives"]
    print(f"  跨对象/条件误报 {fp['count']} 条 {fp['by_category']}；待核实 {m['pending_verifications']['in_scope']} 条"
          f"（运行内共 {m['pending_verifications']['total_in_run']} 条）")
    for x in fp["items"]:
        print(f"    误报 {x['clip']} {x['id']} [{x.get('source')}] {x.get('req_name') or x.get('req')} | {x.get('detail', '')[:60]}")
    for x in m["evidence_insufficient"]:
        print(f"    证据不足 {x['id']}（{x['indicator']}）：{x['status']}")
    t = m["timing_rework"]
    print(f"  耗时/返工：last_run={t['last_run_seconds']}s, retries={t['task_retries']}, failed={t['failed_tasks']}"
          + (f", elapsed={t['elapsed_seconds']}s" if t['elapsed_seconds'] else ""))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--labels", default=DEFAULT_LABELS, help="标注片段 JSON")
    ap.add_argument("--run", help="单个运行目录；不给时按片段里的 report 到 --runs-root 下找")
    ap.add_argument("--report", help="只计 report 字段等于它的片段（--run 的目录名与片段里的 report 不同时用，如 _run/_benchmark/xishan）")
    ap.add_argument("--runs-root", default="_run", help="多报告模式的运行目录根（默认 _run）")
    ap.add_argument("--include-draft", action="store_true", help="把 review_status=draft 的草稿片段也计入（结果仅观察值）")
    ap.add_argument("--elapsed-seconds", type=float, default=None, help="端到端墙钟耗时（秒），来自外部计时")
    ap.add_argument("--json", action="store_true", help="输出 JSON")
    args = ap.parse_args(argv)

    data = _load(args.labels)
    if not isinstance(data, dict) or not isinstance(data.get("clips"), list):
        print(f"[score] 读不到标注片段：{args.labels}", file=sys.stderr)
        return 2
    all_clips = data["clips"]

    reports = []
    if args.run:
        report_key = args.report or os.path.basename(os.path.normpath(args.run))
        clips = _filter_clips(all_clips, report_key, args.include_draft)
        rep = score_run(args.run, clips, args.elapsed_seconds)
        if args.report:
            rep["report_key"] = args.report
        reports.append(rep)
    else:
        names = []
        for c in all_clips:
            r = c.get("report")
            if r and r not in names:
                names.append(r)
        for name in names:
            run_dir = os.path.join(args.runs_root, name)
            clips = _filter_clips(all_clips, name, args.include_draft)
            if not clips:
                continue
            if not os.path.isdir(run_dir):
                reports.append({"run": name, "run_dir": run_dir, "clips_used": len(clips),
                                "draft": any(c.get("review_status") != "confirmed" for c in clips),
                                "error": "运行目录不存在", "metrics": None})
                continue
            reports.append(score_run(run_dir, clips, args.elapsed_seconds))

    if args.json:
        print(json.dumps({"labels": args.labels, "include_draft": args.include_draft, "reports": reports},
                         ensure_ascii=False, indent=2))
        return 0
    for rep in reports:
        if rep.get("error"):
            print(f"== {rep['run']}：{rep['error']}（{rep['run_dir']}）")
            continue
        _print_report(rep)
    if not reports:
        print("[score] 没有可计分的片段（草稿需要 --include-draft）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
