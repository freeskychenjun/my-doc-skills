# -*- coding: utf-8 -*-
"""comment_briefs.py — S7 批注提要：给每条 Word 批注写一行要点 + 问题描述 + 一行建议。

Word 批注框放三行（【等级】要点 / 问题描述 / 建议：动作），完整依据留
校审报告。摘要交给使用本 skill 的模型写（脚本不调用 LLM），脚本只做两件事：

  --prepare  读 issues.json → 生成任务书 tasks/S7-comment-brief.md 与输入
             tasks/S7-comment-brief.input.json（每条带 id/等级/主题/引文/问题/建议）
  --collect  校验 tasks/out/S7-comment-brief.json（每条 {id,title,detail,advice}，标题≤22字、
             问题描述≤150字、建议≤50字、无段落号/问题编号/证据等级）→ 写 writeback/comment_briefs.json，
             供 attach_comments 使用

没有提要文件时 attach_comments 仍可工作（用 comment_format 的确定性压缩兜底），
但提要写得好不好直接决定作者能不能扫读。

用法:
  python scripts/writeback/comment_briefs.py --run _run/leping --prepare
  python scripts/writeback/comment_briefs.py --run _run/leping --collect
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE))

from comment_format import (ADVICE_MAX, BRIEF_DETAIL_MAX, TITLE_MAX, SEV_LABEL,  # noqa: E402
                            validate_brief, _clean)

TEMPLATE = ROOT / "templates" / "prompts" / "s7_comment_brief.md"


def jload(p):
    return json.loads(Path(p).read_text(encoding="utf-8"))


def _comment_issues(issues):
    return [it for it in issues if it.get("fix") != "revise"]


def prepare(run: Path):
    issues = jload(run / "issues.json")
    todo = _comment_issues(issues)
    tasks = run / "tasks"
    out_dir = tasks / "out"
    out_dir.mkdir(parents=True, exist_ok=True)
    payload = []
    for it in todo:
        payload.append({
            "id": it.get("id"),
            "sev": it.get("sev"),
            "req_name": it.get("req_name"),
            "source": it.get("source"),
            "anchor": (it.get("loc") or [""])[0],
            "quote": it.get("quote"),
            "detail": it.get("detail"),
            "suggest": it.get("suggest"),
        })
    inp = tasks / "S7-comment-brief.input.json"
    inp.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")

    lines = []
    lines.append("# S7 批注提要任务书")
    lines.append("")
    lines.append(f"- 输入：`tasks/S7-comment-brief.input.json`（{len(payload)} 条）")
    lines.append("- 输出：`tasks/out/S7-comment-brief.json`")
    lines.append(f"- 每条字段：`id`、`title`（≤{TITLE_MAX} 字）、`detail`（问题描述，≤{BRIEF_DETAIL_MAX} 字）、"
                 f"`advice`（≤{ADVICE_MAX} 字）")
    lines.append("")
    if TEMPLATE.exists():
        lines.append(TEMPLATE.read_text(encoding="utf-8").strip())
        lines.append("")
    lines.append("## 逐条输入")
    lines.append("")
    for p in payload:
        sev = SEV_LABEL.get(str(p.get("sev") or "").upper(), "一般")
        lines.append(f"### {p['id']}【{sev}】{p.get('req_name') or ''}")
        lines.append(f"- 锚点引文：{p.get('quote') or ''}")
        lines.append(f"- 问题：{p.get('detail') or ''}")
        lines.append(f"- 建议：{p.get('suggest') or ''}")
        lines.append("")
    tb = tasks / "S7-comment-brief.md"
    tb.write_text("\n".join(lines), encoding="utf-8")
    print(f"[S7] 任务书: {tb}")
    print(f"[S7] 输入:   {inp}（{len(payload)} 条）")
    print(f"[S7] 请写:   {out_dir / 'S7-comment-brief.json'}，再运行 --collect")


def collect(run: Path, src: str = ""):
    issues = jload(run / "issues.json")
    by_id = {str(it.get("id")): it for it in issues}
    todo_ids = [str(it.get("id")) for it in _comment_issues(issues)]
    path = Path(src) if src else run / "tasks" / "out" / "S7-comment-brief.json"
    if not path.exists():
        print(f"[S7] 找不到提要文件: {path}")
        return 1
    raw = jload(path)
    items = raw.get("briefs") if isinstance(raw, dict) else raw
    if not isinstance(items, list):
        print("[S7] 提要文件应为数组，或 {'briefs': [...]}")
        return 1
    errors, briefs, seen = [], {}, set()
    for b in items:
        if not isinstance(b, dict):
            errors.append("条目不是对象")
            continue
        iid = str(b.get("id") or "").strip()
        if not iid:
            errors.append("条目缺 id")
            continue
        if iid in seen:
            errors.append(f"{iid} 重复")
            continue
        seen.add(iid)
        if iid not in by_id:
            errors.append(f"{iid} 不在 issues.json 里")
            continue
        it = by_id[iid]
        if str(it.get("fix")) == "revise":
            errors.append(f"{iid} 是修订类（依据批注由 build_rewrites 生成），不需要提要")
            continue
        title, advice, errs = validate_brief(b)
        if errs:
            errors.append(f"{iid}: " + "；".join(errs))
            continue
        briefs[iid] = {
            "title": title, "detail": _clean(b.get("detail")), "advice": advice,
            "loc": it.get("loc"), "quote": it.get("quote"),
        }
    missing = [i for i in todo_ids if i not in briefs]
    rep = {
        "source": str(path), "issues": len(todo_ids), "briefs": len(briefs),
        "missing": missing, "errors": errors,
        "limits": {"title": TITLE_MAX, "detail": BRIEF_DETAIL_MAX, "advice": ADVICE_MAX},
        "collected_at": _dt.datetime.now().isoformat(timespec="seconds"),
    }
    wb = run / "writeback"
    wb.mkdir(parents=True, exist_ok=True)
    if not errors and briefs:
        (wb / "comment_briefs.json").write_text(
            json.dumps({"briefs": briefs, "source": str(path),
                        "collected_at": rep["collected_at"]}, ensure_ascii=False, indent=1),
            encoding="utf-8")
    print(json.dumps(rep, ensure_ascii=False, indent=1))
    if errors:
        print("[S7] FAIL：提要校验不通过，未写入 writeback/comment_briefs.json")
        return 1
    if missing:
        print(f"[S7] 警告：{len(missing)} 条缺提要，写回时用确定性兜底：{'、'.join(missing)}")
    return 0


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", required=True)
    ap.add_argument("--prepare", action="store_true")
    ap.add_argument("--collect", action="store_true")
    ap.add_argument("--in", dest="src", default="", help="提要文件路径（默认 tasks/out/S7-comment-brief.json）")
    a = ap.parse_args()
    run = Path(a.run).resolve()
    if not (a.prepare or a.collect):
        ap.error("请指定 --prepare 或 --collect")
    rc = 0
    if a.prepare:
        prepare(run)
    if a.collect:
        rc = collect(run, a.src)
    sys.exit(rc)


if __name__ == "__main__":
    main()
