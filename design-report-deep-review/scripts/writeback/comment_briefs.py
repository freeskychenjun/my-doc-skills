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
import math
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE))

from comment_format import (ADVICE_MAX, BRIEF_DETAIL_MAX, TITLE_MAX, SEV_LABEL,  # noqa: E402
                            validate_brief, _clean)

TEMPLATE = ROOT / "templates" / "prompts" / "s7_comment_brief.md"
S7_CHUNK_TARGET = 20
S7_MAX_PARTS = 4


def jload(p):
    return json.loads(Path(p).read_text(encoding="utf-8-sig"))


def _shown_run(run: Path) -> str:
    try:
        return '"' + run.resolve().relative_to(ROOT).as_posix() + '"'
    except ValueError:
        return '"' + run.resolve().as_posix() + '"'


def _comment_issues(issues):
    return [it for it in issues if it.get("fix") != "revise"]


def _split_even(items: list, parts: int) -> list[list]:
    parts = max(1, min(parts, len(items))) if items else 1
    q, r = divmod(len(items), parts)
    out, idx = [], 0
    for i in range(parts):
        sz = q + (1 if i < r else 0)
        out.append(items[idx:idx + sz])
        idx += sz
    return [x for x in out if x]


def _render_entries(payload: list) -> list[str]:
    lines = []
    for p in payload:
        sev = SEV_LABEL.get(str(p.get("sev") or "").upper(), "一般")
        lines.append(f"### {p['id']}【{sev}】{p.get('req_name') or ''}")
        lines.append(f"- 锚点引文：{p.get('quote') or ''}")
        lines.append(f"- 问题：{p.get('detail') or ''}")
        lines.append(f"- 建议：{p.get('suggest') or ''}")
        lines.append("")
    return lines


def prepare(run: Path, parts: int = 0):
    run = Path(run).resolve()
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

    tpl_text = TEMPLATE.read_text(encoding="utf-8").strip() if TEMPLATE.exists() else ""
    lines = [
        "# S7 批注提要任务书",
        "",
        f"- 输入：`tasks/S7-comment-brief.input.json`（{len(payload)} 条）",
        "- 输出：`tasks/out/S7-comment-brief.json`",
        f"- 每条字段：`id`、`title`（≤{TITLE_MAX} 字）、`detail`（问题描述，≤{BRIEF_DETAIL_MAX} 字）、"
        f"`advice`（≤{ADVICE_MAX} 字）",
        "",
    ]
    if tpl_text:
        lines += [tpl_text, ""]
    lines += ["## 逐条输入", ""] + _render_entries(payload)
    tb = tasks / "S7-comment-brief.md"
    tb.write_text("\n".join(lines), encoding="utf-8")

    # 分片任务书（供 squad.py 4 路并行派发，自动合并回收）
    n_parts = int(parts) if parts and parts > 0 else (
        1 if len(payload) <= 24 else min(S7_MAX_PARTS, max(2, math.ceil(len(payload) / S7_CHUNK_TARGET)))
    )
    pdir = tasks / "s7_packets"
    pdir.mkdir(parents=True, exist_ok=True)
    for old in list(pdir.glob("part*.json")) + list(tasks.glob("S7-brief-p*.md")):
        try:
            old.unlink()
        except OSError:
            pass
    chunks = _split_even(payload, n_parts) if payload else []
    part_entries = []
    shown = _shown_run(run)
    for i, chunk in enumerate(chunks, 1):
        tid = f"S7-brief-p{i:02d}"
        pinp = pdir / f"part{i:02d}.json"
        pinp.write_text(json.dumps(chunk, ensure_ascii=False, indent=1), encoding="utf-8")
        out_rel = f"tasks/out/{tid}.json"
        vcmd = f"python -X utf8 scripts/issues/validate_out.py --run {shown} {out_rel} --task {tid} --mark-done"
        ids = [str(x["id"]) for x in chunk]
        plines = [
            f"# S7 批注提要分片任务书 · {tid}（第 {i}/{len(chunks)} 片）",
            "",
            f"- 输入：`tasks/s7_packets/part{i:02d}.json`（{len(chunk)} 条，下方已内嵌全部原文，无需另读大文件）",
            f"- 输出：`{out_rel}`（JSON 数组，只写本片这 {len(chunk)} 个 id：`{'`, `'.join(ids)}`）",
            f"- 每条字段：`id`、`title`（≤{TITLE_MAX} 字）、`detail`（必填，≤{BRIEF_DETAIL_MAX} 字）、`advice`（≤{ADVICE_MAX} 字）",
            "",
        ]
        if tpl_text:
            plines += [tpl_text.replace("tasks/out/S7-comment-brief.json", out_rel), ""]
        plines += [
            "## 写完后自检并自动写完成标记（必做）",
            "",
            f"`{vcmd}`",
            "",
            "全部通过（最后一行 `OK`）时会自动写入完成标记；有问题就改到通过。",
            "",
            "## 本片逐条输入",
            "",
        ] + _render_entries(chunk)
        ptb = tasks / f"{tid}.md"
        ptb.write_text("\n".join(plines), encoding="utf-8")
        part_entries.append({
            "part": i, "task_id": tid, "count": len(chunk), "ids": ids,
            "input": f"tasks/s7_packets/part{i:02d}.json",
            "taskbook": f"tasks/{tid}.md",
            "output": out_rel,
        })
    idx_obj = {
        "schema": "dr-dr/s7-packets@1", "total": len(payload),
        "generated_at": _dt.datetime.now().isoformat(timespec="seconds"),
        "parts": part_entries,
    }
    (pdir / "index.json").write_text(json.dumps(idx_obj, ensure_ascii=False, indent=1), encoding="utf-8")

    print(f"[S7] 任务书: {tb}")
    print(f"[S7] 输入:   {inp}（{len(payload)} 条；已拆 {len(part_entries)} 片至 tasks/s7_packets/ 供派单板并行）")
    print(f"[S7] 请写:   {out_dir / 'S7-comment-brief.json'}（或分片 tasks/out/S7-brief-p*.json），再运行 --collect")
    return idx_obj


def _maybe_merge_parts(run: Path, mono_path: Path, todo_ids: list[str]) -> bool:
    """若存在分片产出 tasks/out/S7-brief-p*.json 且比汇总文件新（或汇总文件不存在），自动合并写回汇总文件。"""
    part_files = sorted((run / "tasks" / "out").glob("S7-brief-p*.json"))
    if not part_files:
        return False
    newest_part = max(p.stat().st_mtime for p in part_files)
    if mono_path.exists() and mono_path.stat().st_mtime >= newest_part:
        return False
    merged = []
    for pf in part_files:
        raw = jload(pf)
        items = raw.get("briefs") if isinstance(raw, dict) else raw
        if isinstance(items, list):
            merged.extend(items)
    order = {iid: i for i, iid in enumerate(todo_ids)}
    merged.sort(key=lambda b: order.get(str((b or {}).get("id") or "").strip(), 10 ** 9) if isinstance(b, dict) else 10 ** 9)
    mono_path.parent.mkdir(parents=True, exist_ok=True)
    mono_path.write_text(json.dumps(merged, ensure_ascii=False, indent=1), encoding="utf-8")
    return True


def collect(run: Path, src: str = ""):
    run = Path(run).resolve()
    issues = jload(run / "issues.json")
    by_id = {str(it.get("id")): it for it in issues}
    todo_ids = [str(it.get("id")) for it in _comment_issues(issues)]
    path = Path(src) if src else run / "tasks" / "out" / "S7-comment-brief.json"
    if not src:
        _maybe_merge_parts(run, path, todo_ids)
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
    ap.add_argument("--parts", type=int, default=0, help="分片数（0=自动，≤24 条 1 片，否则最多 4 片）")
    ap.add_argument("--in", dest="src", default="", help="提要文件路径（默认 tasks/out/S7-comment-brief.json）")
    a = ap.parse_args()
    run = Path(a.run).resolve()
    if not (a.prepare or a.collect):
        ap.error("请指定 --prepare 或 --collect")
    rc = 0
    if a.prepare:
        prepare(run, parts=a.parts)
    if a.collect:
        rc = collect(run, a.src)
    sys.exit(rc)


if __name__ == "__main__":
    main()
