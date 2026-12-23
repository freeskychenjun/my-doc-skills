#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""polish_stage.py — 一期 S6b：逐段润色（两遍改写 → 合并/仲裁 → 查证 → 收口）自动编排。

本脚本把自 docx-paragraph-polish 迁入的脚本串成 run.py 可调用的两个阶段：

  prepare  : prep.py（抽取/预检/分片）→ scan_protect.py → make_prompts.py pass
             → 生成两遍改写任务书。若运行目录中尚无任何 pass 结果，生成一份
               **确定性预改写**（lint_paragraphs.auto_fix，仅零风险规则）作为
               两遍的相同候选，让全链路能在无人值守下走通；两遍一致者由投票采纳。
  finalize : check_parts → merge_passes（带 --arb，若有）→ 必要时生成仲裁任务书
             → collect_flags → 必要时生成查证任务书/应用裁决 → finalize.py 收口
             → <run>/polish/final.json（后续 build_rewrites 会并入写回）。

有外部（模型/人）产物时优先使用它们：
  * <run>/polish/pass1_partN.json, pass2_partN.json（瘦身契约，旧 skill 的格式）
  * <run>/polish/arb_partN.json（或已合成的 arb.json）
  * <run>/polish/verify*.json（裁决：{"verdicts":[...]}）

状态写入 <run>/polish/polish_status.json：
  complete / awaiting_rewrites / awaiting_arbitration / awaiting_verification / error
只有 complete 时 run.py 才把 final.json 并入写回。
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
WB = ROOT / "scripts" / "writeback"
PY = sys.executable


def _load(p, default=None):
    p = Path(p)
    if not p.exists():
        return default
    return json.loads(p.read_text(encoding="utf-8"))


def _save(p, obj):
    Path(p).parent.mkdir(parents=True, exist_ok=True)
    Path(p).write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding="utf-8")


def run(cmd, cwd=None):
    print("$ " + " ".join(str(x) for x in cmd))
    env = dict(__import__("os").environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    pr = subprocess.run([str(x) for x in cmd], cwd=str(cwd or ROOT), env=env)
    return pr.returncode


def _set_status(wd, status, **extra):
    obj = {"status": status, **extra}
    _save(wd / "polish_status.json", obj)
    print(f"[S6b] status={status} " + " ".join(f"{k}={v}" for k, v in extra.items() if isinstance(v, (int, str)) and k not in ("msg",)))
    return obj


def _parts_report(wd):
    rep = _load(wd / "prep-report.json", {}) or {}
    n = rep.get("parts") or 0
    if not n:
        n = len(list(wd.glob("paragraphs_part*.json")))
    return n, rep


def _auto_pass_files(wd, run_dir, n):
    """未发现任何外部改写产物时，生成两遍相同的确定性预改写。

    只使用 lint_paragraphs.auto_fix 的零风险规则（无歧义错别字/单位大小写/空格/文号内空格），
    并排除：保护清单段、本轮 issue 已有数字修订的段、以及加入后数字 token 多重集发生变化的段。
    """
    sys.path.insert(0, str(HERE))
    from lint_paragraphs import auto_fix  # noqa: E402

    doc = _load(run_dir / "extract" / "doc.json", {}) or {}
    issues = _load(run_dir / "issues.json", []) or []
    pm = {p["pid"]: p for p in doc.get("paragraphs", [])}
    excluded = set()
    for it in issues:
        if it.get("fix") == "revise":
            pid = (it.get("revision") or {}).get("para")
            if pid in pm:
                excluded.add(int(pm[pid]["ix"]))
    protect = set()
    pp = wd / "protected_ids.json"
    if pp.exists():
        try:
            protect = {str(k) for k in (_load(pp, {}) or {}).keys()}
        except Exception:
            protect = set()

    num_re = re.compile(r"\d+(?:\.\d+)?")

    def numbag(s):
        return __import__("collections").Counter(num_re.findall(s.replace("²", "2").replace("³", "3")))

    total = 0
    for part in range(1, n + 1):
        ps = _load(wd / f"paragraphs_part{part}.json", []) or []
        changes = []
        for p in ps:
            if int(p.get("paraIndex", -1)) in excluded or str(p.get("id")) in protect:
                continue
            new, applied = auto_fix(p.get("text", ""))
            if new == p.get("text", ""):
                continue
            if numbag(new) != numbag(p.get("text", "")):
                continue
            changes.append({"id": p["id"], "newText": new,
                            "why": "确定性预改写(auto_fix): " + ";".join(applied)})
        meta = {"part": part, "examined": len(ps), "changed": len(changes),
                "lastId": ps[-1]["id"] if ps else None,
                "engine": "lint_auto_fix_deterministic"}
        for pn in ("pass1", "pass2"):
            _save(wd / f"{pn}_part{part}.json", {"_meta": meta, "changes": changes})
        total += len(changes)
    print(f"[S6b] 未找到外部 pass 产物：已生成两遍相同的确定性预改写（auto_fix）共 {total} 段")
    return total


def cmd_prepare(a):
    run_dir = Path(a.run).resolve()
    wd = run_dir / "polish"
    wd.mkdir(parents=True, exist_ok=True)
    docx = Path(a.docx).resolve()
    rc = run([PY, HERE / "prep.py", docx, "--workdir", wd, "--parts", str(a.parts), "--lenient"])
    if rc != 0:
        _set_status(wd, "error", msg="prep.py 失败")
        return 1
    n, rep = _parts_report(wd)
    if not n:
        _set_status(wd, "error", msg="prep-report 没有 parts")
        return 1
    rc = run([PY, WB / "scan_protect.py", docx, wd / "paragraphs.json",
              "-o", wd / "protected_ids.json", "--fmt-out", wd / "format_scan.json"])
    if rc != 0:
        _set_status(wd, "error", msg="scan_protect.py 失败")
        return 1
    rc = run([PY, HERE / "make_prompts.py", "pass", "--workdir", wd, "--report", docx.stem,
              "--round", "第一轮", "--parts", str(n)])
    # make_prompts 可能因缺少 lint_part 等失败；降级为提示（确定性预改写不依赖任务书）
    if rc != 0:
        print("[S6b] make_prompts pass 返回非零；任务书生成失败（不影响确定性预改写）")

    # 清掉上一轮自动生成的确定性预改写，避免重跑时被当成外部产物
    for _f in list(wd.glob("pass1_part*.json")) + list(wd.glob("pass2_part*.json")):
        try:
            if (((_load(_f, {}) or {}).get("_meta") or {}).get("engine") == "lint_auto_fix_deterministic"):
                _f.unlink()
        except Exception:
            pass
    have_any = any((wd / f"{pn}_part{i}.json").exists() for pn in ("pass1", "pass2") for i in range(1, n + 1))
    if not have_any:
        _auto_pass_files(wd, run_dir, n)
    else:
        print("[S6b] 发现外部 pass 产物，按外部产物继续（不再生成确定性预改写）")
    # 记录分片数供 finalize 使用
    _save(wd / "polish_plan.json", {"parts": n, "parts_source": "prep-report"})
    return 0


def _merge_report_path(wd):
    for name in ("merged.merge-report.json", "merged.merge_report.json"):
        p = wd / name
        if p.exists():
            return p
    c = sorted(wd.glob("merged*.merge-report.json"))
    return c[-1] if c else None


def _report_has_unresolved(rep):
    """合并报告里 conflict/lowconf 是历史上出现过的全部待裁段；仲裁采纳的段仍会留在
    conflict 列表里，所以必须扣除 arb_resolved / arb_flag_only 后再判是否真有未决。"""
    if not rep:
        return False
    resolved = set(rep.get("arb_resolved") or []) | set(rep.get("arb_flag_only") or [])
    for k in ("conflict", "lowconf", "unresolved"):
        v = rep.get(k)
        if isinstance(v, list):
            ids = {x.get("id") for x in v if isinstance(x, dict) and x.get("id") is not None}
            if len(ids) > len([x for x in v if isinstance(x, dict) and x.get("id") is not None]):
                return True  # 无 id 的杂项条目
            if any(i not in resolved for i in ids) or (not ids and v):
                return True
        elif isinstance(v, (int, dict)) and v:
            return True
    return False


def _flags_count(wd):
    d = _load(wd / "flags.json", None)
    if d is None:
        return 0
    if isinstance(d, list):
        return len(d)
    if isinstance(d, dict):
        for k in ("flags", "items"):
            if isinstance(d.get(k), list):
                return len(d[k])
            if isinstance(d.get(k), int):
                return d[k]
        if "total" in d and isinstance(d["total"], int):
            return d["total"]
    return 0


def cmd_finalize(a):
    run_dir = Path(a.run).resolve()
    wd = run_dir / "polish"
    plan = _load(wd / "polish_plan.json", {}) or {}
    n = int(plan.get("parts") or 0)
    if not n:
        n, _ = _parts_report(wd)
    if not n:
        _set_status(wd, "error", msg="未找到 polish_plan/parts")
        return 1

    missing = [f"{pn}_part{i}.json" for pn in ("pass1", "pass2") for i in range(1, n + 1)
               if not (wd / f"{pn}_part{i}.json").exists()]
    if missing:
        _set_status(wd, "awaiting_rewrites", missing=missing[:20])
        return 0

    for pn in ("pass1", "pass2"):
        rc = run([PY, HERE / "check_parts.py", wd / "paragraphs.json",
                  f"{pn}_part{{}}.json", "--count", str(n)], cwd=wd)
        if rc != 0:
            _set_status(wd, "error", msg=f"check_parts {pn} 未通过")
            return 1

    pass_files = [wd / f"pass1_part{i}.json" for i in range(1, n + 1)] + \
                 [wd / f"pass2_part{i}.json" for i in range(1, n + 1)]
    arb = wd / "arb.json"
    parts_arb = sorted(wd.glob("arb_part*.json"))
    if parts_arb and not arb.exists():
        rp0 = _merge_report_path(wd)
        run([PY, HERE / "build_arb.py", "--combine"] + ([str(rp0)] if rp0 else []) +
            ["--outdir", wd, "-o", arb], cwd=wd)

    def do_merge():
        cmd = [PY, HERE / "merge_passes.py", wd / "paragraphs.json", "-o", wd / "merged.json",
               "--passes", *[str(x) for x in pass_files], "--lint", wd / "paragraphs-lint.json"]
        if arb.exists():
            cmd += ["--arb", str(arb)]
        return run(cmd, cwd=wd)

    rc = do_merge()
    if rc != 0:
        _set_status(wd, "error", msg="merge_passes 失败")
        return 1
    rp = _merge_report_path(wd)
    rep = _load(rp, {}) if rp else {}
    if _report_has_unresolved(rep) and not arb.exists():
        # 生成仲裁输入包与仲裁任务书
        run([PY, HERE / "build_arb.py", str(rp), "--paragraphs", wd / "paragraphs.json",
             "--parts", str(a.arb_parts)], cwd=wd)
        run([PY, HERE / "make_prompts.py", "arb", "--workdir", wd, "--report", a.report or run_dir.name,
             "--arb-parts", str(a.arb_parts)], cwd=wd)
        _set_status(wd, "awaiting_arbitration",
                    msg="存在冲突/低置信段，已生成 arb_input_part*.json 与仲裁任务书；"
                        "补 arb_part*.json 后重跑 run.py --polish yes 即可继续")
        return 0
    if arb.exists():
        rc = do_merge()   # 带 arb 再合并一次（可能形成完整结果）
        if rc != 0:
            _set_status(wd, "error", msg="merge_passes(--arb) 失败")
            return 1
        rp = _merge_report_path(wd)
        rep = _load(rp, {}) if rp else {}
        if _report_has_unresolved(rep):
            _set_status(wd, "awaiting_arbitration", msg="仲裁后仍有未决段")
            return 0

    rc = run([PY, HERE / "collect_flags.py", wd / "merged.json", "--paragraphs", wd / "paragraphs.json"], cwd=wd)
    if rc != 0:
        _set_status(wd, "error", msg="collect_flags 失败")
        return 1
    nflags = _flags_count(wd)
    merged_for_final = wd / "merged.json"
    if nflags > 0:
        run([PY, HERE / "make_prompts.py", "verify", "--workdir", wd,
             "--report", a.report or run_dir.name, "--batch-size", "10"], cwd=wd)
        vfiles = sorted(p for p in wd.glob("verify*.json") if p.name != "apply-verdicts.json")
        if not vfiles:
            _set_status(wd, "awaiting_verification", flags=nflags,
                        msg="存在待查证 flag，已生成查证任务书；补 verify*.json 后重跑即可继续")
            return 0
        rc = run([PY, HERE / "apply_verdicts.py", "--workdir", wd, "--flags", str(wd / "flags.json")], cwd=wd)
        if rc != 0:
            _set_status(wd, "error", msg="apply_verdicts 失败")
            return 1
        if (wd / "merged.verified.json").exists():
            merged_for_final = wd / "merged.verified.json"

    # 括号体例决策：半角括号多于全角时保持原样，否则按全角统一（旧 skill 的判定动作）
    paras = _load(wd / "paragraphs.json", []) or []
    txt = "\n".join(str(p.get("text") or "") for p in paras)
    half, full = txt.count("("), txt.count("（")
    paren = "keep" if half > full else "full"
    print(f"[S6b] 括号体例: 半角 {half} / 全角 {full} → {paren}")

    cmd = [PY, HERE / "finalize.py", wd / "paragraphs.json", "--merged", merged_for_final,
           "-o", wd / "final.json", "--fmt-scan", wd / "format_scan.json",
           "--protect-out", wd / "protected_ids.json", "--paren-mode", paren]
    if (wd / "finalize_config.json").exists():
        cmd += ["--config", wd / "finalize_config.json"]
    if (wd / "format_scan.json").exists():
        cmd += ["--fmt-scan", wd / "format_scan.json"]
    rc = run(cmd, cwd=wd)
    if rc != 0 or not (wd / "final.json").exists():
        _set_status(wd, "error", msg="finalize 失败")
        return 1
    final = _load(wd / "final.json", []) or []
    changed = [e for e in final if str(e.get("newText", "")).strip() != str(e.get("original", "")).strip()]
    flagged = [e for e in final if e.get("flag")]
    engines = set()
    for _f in list(wd.glob("pass1_part*.json")) + list(wd.glob("pass2_part*.json")):
        try:
            engines.add(((_load(_f, {}) or {}).get("_meta") or {}).get("engine") or "external")
        except Exception:
            engines.add("external")
    engine = ";".join(sorted(engines))
    summary = {"status": "complete", "parts": n, "pass_engine": engine or "external",
               "final_total": len(final), "changed": len(changed), "flagged": len(flagged),
               "flags_collected": nflags, "merged_for_final": merged_for_final.name,
               "paren_mode": paren}
    _save(wd / "polish_summary.json", summary)
    _set_status(wd, "complete", changed=len(changed), flagged=len(flagged))
    return 0


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("prepare")
    p.add_argument("--run", required=True)
    p.add_argument("--docx", required=True)
    p.add_argument("--parts", type=int, default=6)
    p.set_defaults(fn=cmd_prepare)
    f = sub.add_parser("finalize")
    f.add_argument("--run", required=True)
    f.add_argument("--docx", default="")
    f.add_argument("--report", default="")
    f.add_argument("--arb-parts", type=int, default=3)
    f.set_defaults(fn=cmd_finalize)
    a = ap.parse_args()
    sys.exit(a.fn(a) or 0)


if __name__ == "__main__":
    main()
