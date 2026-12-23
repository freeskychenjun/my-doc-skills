# -*- coding: utf-8 -*-
"""quality_gate.py — design-report-deep-review 一期质量门禁

在旧 review skill 的五项回归门禁（tests/regression_check.py findings）之外，补上：
  - artifacts 回归（预期变更须由 run_config.json 的 artifacts_allow 显式豁免）
  - 引文核对：每条 issue 的 quote 必须能在原文档找到（正文/表格/文本框 XML）
  - 数字修订机械护栏：单点替换、依据批注、终检数字差异清单与接受/拒绝视图
    （机械属性只证明写回没写坏，不提供“改对了”的语义保证；“两遍一致”不是门禁项）
  - 数字修订语义护栏（P0）：唯一判定 / 合理性区间 / 修订后无新矛盾
  - 旧 42 条不漏项（由 findings 门禁覆盖）与反幻觉/黑话（复用旧脚本）
  - 深度能力回归：facts/calc 复核快照一致（若提供 --deep-baseline）

用法:
  python scripts/quality_gate.py --run _run/anhui --golden tests/golden/anhui
  python scripts/quality_gate.py --run _run/anhui            # 无金标准时只跑通用门禁
输出: <run>/gate/gate_report.json（同时打印摘要）；退出码 0=PASS, 1=FAIL
"""
from __future__ import annotations

import argparse
import copy
import datetime as _dt
import json
import os
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parents[1]
ISSUES_DIR = SKILL_ROOT / "scripts" / "issues"
for _d in (ISSUES_DIR, SKILL_ROOT / "scripts"):
    if str(_d) not in sys.path:
        sys.path.insert(0, str(_d))
from doc_text import doc_hay, norm_frag, table_hay
from fact_review import audit_coverage, load_fact_notes, review_conflicts
W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def load_json(p, default=None):
    p = Path(p)
    if not p.exists():
        return default
    return json.loads(p.read_text(encoding="utf-8"))


def _run(args, cwd):
    env = dict(os.environ)
    env.setdefault("PYTHONIOENCODING", "utf-8")
    pr = subprocess.run(args, cwd=str(cwd), capture_output=True, text=True, encoding="utf-8",
                        errors="replace", env=env)
    return pr.returncode, (pr.stdout or "") + (pr.stderr or "")


def textbox_hay(docx_path):
    """原文档所有文本框内的文本（按文本框拼接），只用于核验旧引文是否真实存在。"""
    if not docx_path or not Path(docx_path).exists():
        return ""
    try:
        from docx import Document
        d = Document(str(docx_path))
        out = []
        for box in d.element.body.iter(f"{W}txbxContent"):
            out.append("".join(t.text or "" for t in box.iter(f"{W}t")))
        return norm_frag("\n".join(out))
    except Exception:
        return ""


def check_quotes(run_dir, doc, docx_path):
    issues = load_json(run_dir / "issues.json", [])
    pm = {p["pid"]: p for p in doc.get("paragraphs", [])}
    tm = {t["tid"]: t for t in doc.get("tables", [])}
    tb = textbox_hay(docx_path)
    missing = []
    stats = Counter()
    for it in issues:
        qn = norm_frag(it.get("quote") or "")
        if not qn:
            missing.append({"id": it.get("id"), "loc": it.get("loc"), "why": "quote 为空"})
            continue
        ok, scope = False, ""
        for loc in (it.get("loc") or []):
            if loc in pm and qn in norm_frag(pm[loc].get("text") or ""):
                ok, scope = True, "body"
                break
            if loc in tm:
                t = tm[loc]
                if qn in table_hay(t):
                    ok, scope = True, "table"
                    break
            if loc in pm and tb and qn in tb:
                ok, scope = True, "textbox"
                break
        if ok:
            stats[scope] += 1
        else:
            missing.append({"id": it.get("id"), "loc": it.get("loc"), "why": "quote 在文档中找不到",
                            "quote": (it.get("quote") or "")[:60]})
    return {"total": len(issues), "by_scope": dict(stats), "missing": missing}


def check_revisions(run_dir, doc, verify):
    """数字修订护栏检查。verify 缺失（未跑写回）时 FAIL。"""
    issues = load_json(run_dir / "issues.json", [])
    pm = {p["pid"]: p for p in doc.get("paragraphs", [])}
    rev_iss = [it for it in issues if it.get("fix") == "revise"]
    errs = []
    single_point = 0
    for it in rev_iss:
        r = it.get("revision") or {}
        pid = r.get("para") or (it.get("loc") or [""])[0]
        p = pm.get(pid)
        if p is None:
            errs.append(f"{it['id']} 修订段 {pid} 不存在"); continue
        before, after = str(r.get("before", "")), str(r.get("after", ""))
        text = p.get("text") or ""
        if not before or before == after:
            errs.append(f"{it['id']} before/after 无效"); continue
        if before not in text:
            errs.append(f"{it['id']} before 不在原段"); continue
        if text.count(before) != 1:
            errs.append(f"{it['id']} before 在原段不唯一（{text.count(before)}）"); continue
        expected = text.replace(before, after, 1)
        if r.get("new_para_text") and expected.strip() != r["new_para_text"].strip():
            errs.append(f"{it['id']} new_para_text 不等于单点替换结果"); continue
        # 单点：按“数值 token 序列”对齐，恰有 1 个位置由 before 变为 after。
        # 注意不能直接用 SequenceMatcher 要求唯一 replace opcode 恰等于整个 token：
        # 100→127、0.33→0.24 这类同位数修订会被它切成只覆盖变化字符的片段，
        # 之前的写法因此把 4 条合法单点修订全判成“不是单点替换”。
        import difflib
        if re.fullmatch(r"\d+(?:\.\d+)?", before) and re.fullmatch(r"\d+(?:\.\d+)?", after):
            tb = re.findall(r"\d+(?:\.\d+)?", text)
            ta = re.findall(r"\d+(?:\.\d+)?", expected)
            diffs = [(i, x, y) for i, (x, y) in enumerate(zip(tb, ta)) if x != y] if len(tb) == len(ta) else None
            if diffs != [(diffs[0][0] if diffs else -1, before, after)]:
                errs.append(f"{it['id']} 不是单点数值替换（{before}→{after}；diffs={diffs[:5] if diffs is not None else 'len mismatch'}）"); continue
        else:
            sm = difflib.SequenceMatcher(None, text, expected, autojunk=False)
            ops = [o for o in sm.get_opcodes() if o[0] != "equal"]
            if len(ops) != 1 or ops[0][0] != "replace" or text[ops[0][1]:ops[0][2]] != before \
                    or expected[ops[0][3]:ops[0][4]] != after:
                errs.append(f"{it['id']} 不是单点替换（ops={[(o[0], o[1], o[2], o[3], o[4]) for o in ops[:5]]}）"); continue
        # 数字差异清单：按数字 token 多重集差
        num = lambda s: Counter(re.findall(r"\d+(?:\.\d+)?", s))
        cb, ca = num(text), num(expected)
        removed, added = cb - ca, ca - cb
        if removed != Counter([before]) or added != Counter([after]):
            errs.append(f"{it['id']} 数字差异清单与记录不符：删{sorted(removed.elements())} 增{sorted(added.elements())}"); continue
        # 依据必填：没有依据的自动修订不允许过门禁
        b = r.get("basis") or {}
        if not b.get("type"):
            errs.append(f"{it['id']} 缺 revision.basis（修订依据）"); continue
        if b.get("type") == "calc" and not (b.get("expression") or b.get("formula")):
            errs.append(f"{it['id']} 计算修订缺公式/算式依据"); continue
        single_point += 1
    # 写回终检
    wb = verify or {}
    if not verify:
        errs.append("缺 writeback/verify_report.json（未执行写回终检）")
    else:
        if not wb.get("ok"):
            errs.append("writeback 终检 ok=false")
        if wb.get("revise_issues") != len(rev_iss):
            errs.append(f"修订问题数 {len(rev_iss)} ≠ 写回修订数 {wb.get('revise_issues')}")
        exp_rev = wb.get("expected_revisions_total")
        if exp_rev is None:
            exp_rev = len(rev_iss)
        if wb.get("revisions_written") != exp_rev:
            errs.append(f"写回修订 {wb.get('revisions_written')} ≠ 应修订 {exp_rev}"
                        f"（issue revise {len(rev_iss)} + 逐段润色 {wb.get('polish_revisions', 0)}）")
        extra = wb.get("numeric_extra") or []
        if extra:
            errs.append(f"出现记录外数字改动：{extra[:5]}")
        exp_com = wb.get("expected_comments_total")
        if exp_com is None:
            exp_com = len(issues)
        if wb.get("comments_written") != exp_com:
            errs.append(f"批注 {wb.get('comments_written')} ≠ 期望 {exp_com}"
                        f"（issue {len(issues)} + 润色带 flag 修订 {wb.get('polish_flag_revisions', 0)}"
                        f" + 润色仅批注 {wb.get('polish_flag_only_comments', 0)}）")
        if wb.get("accept_view_mismatch"):
            errs.append(f"接受修订后文本不一致 {len(wb['accept_view_mismatch'])} 段")
        if wb.get("reject_view_mismatch"):
            errs.append(f"拒绝修订后恢复原文不一致 {len(wb['reject_view_mismatch'])} 段")
        if rev_iss:
            att = load_json(run_dir / "writeback" / "attach_report.json")
            if att is None:
                errs.append("缺 writeback/attach_report.json，无法核对依据批注")
            elif int(att.get("comments_before") or 0) < len(rev_iss):
                errs.append(f"依据批注不足：写回阶段批注 {att.get('comments_before')} 条 < 修订 {len(rev_iss)} 条")
    return {"expected_revisions": len(rev_iss), "single_point_ok": single_point,
            "errors": errs, "numeric_expected": [
                {"issue": it["id"], "loc": it.get("loc"), "before": it["revision"]["before"],
                 "after": it["revision"]["after"], "basis_type": (it["revision"].get("basis") or {}).get("type")}
                for it in rev_iss]}


def deep_snapshot(run_dir):
    """深度能力确定性输出的稳定摘要（用于回归对比与报告）。"""
    facts = load_json(run_dir / "facts" / "facts.json", [])
    calc = load_json(run_dir / "calc" / "calc_checks.json", [])
    fsnap = [{"key": f.get("key"), "value": f.get("value"), "unit": f.get("unit"),
              "status": f.get("status"), "mentions": sorted(m.get("loc") for m in f.get("mentions", []))}
             for f in facts]
    csnap = [{"id": c.get("id"), "rule": c.get("rule"), "status": c.get("status"),
              "loc": c.get("loc"), "expected": c.get("expected"), "stated": c.get("stated")} for c in calc]
    return {"facts": fsnap, "calc": csnap}


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", required=True)
    ap.add_argument("--golden", default="")
    ap.add_argument("--allow", default="", help="artifacts 回归预期变更（逗号分隔），覆盖 run_config")
    ap.add_argument("--deep-baseline", default="", help="facts/calc 快照基线 json")
    ap.add_argument("--write-deep-baseline", default="",
                    help="维护者显式更新 facts/calc 快照基线（先写文件，再按 --deep-baseline/配置比对）；需评审差异后提交")
    ap.add_argument("--lax", action="store_true", help="没有写回终检时只记录不判 FAIL（仅调试用）")
    ap.add_argument("--out", default="")
    a = ap.parse_args()
    run = Path(a.run).resolve()
    ext = run / "extract"
    cfg = load_json(run / "run_config.json", {}) or {}
    golden = a.golden or cfg.get("golden") or ""
    allow = a.allow or ",".join(cfg.get("artifacts_allow") or [])
    allowed = {x.strip() for x in allow.split(",") if x.strip()}
    doc = load_json(ext / "doc.json", {}) or {}
    meta = load_json(ext / "meta.json", {}) or {}
    issues = load_json(run / "issues.json", [])
    now = _dt.datetime.now().isoformat(timespec="seconds")
    checks = []

    # 1) 旧 42 条五项回归门禁
    if golden:
        gdir = Path(golden)
        if not gdir.is_absolute():
            gdir = SKILL_ROOT / gdir
        rc, out = _run([sys.executable, str(SKILL_ROOT / "tests" / "regression_check.py"),
                        "findings", str(run), "--golden", str(gdir), "--artifacts", str(ext)], SKILL_ROOT)
        checks.append({"id": "legacy_five", "name": "旧 review 五项回归门禁（覆盖/判定/数量/反幻觉/黑话）",
                       "status": "PASS" if rc == 0 else "FAIL", "detail": _tail(out), "output": out})
        # 2) artifacts 回归（预期变更显式 allow）
        rc2, out2 = _run([sys.executable, str(SKILL_ROOT / "tests" / "regression_check.py"),
                          "artifacts", str(ext), "--golden", str(gdir), "--allow", ",".join(sorted(allowed))], SKILL_ROOT)
        _src = cfg.get("artifacts_allow_source") or "config"
        checks.append({"id": "artifacts", "name": "确定性产物/切片回归（预期变更已显式豁免）",
                       "status": "PASS" if rc2 == 0 else "FAIL",
                       "detail": _tail(out2) + (f"；豁免 {len(allowed)} 项未比对（来源 {_src}）：{', '.join(sorted(allowed))}"
                                                 if allowed else ""),
                       "output": out2, "allowed": sorted(allowed), "allow_source": _src})
    else:
        checks.append({"id": "legacy_five", "name": "旧 review 五项回归门禁", "status": "N/A",
                       "detail": "无 --golden，仅通用门禁"})

    # 3) 引文核对
    q = check_quotes(run, doc, meta.get("docx_path", ""))
    checks.append({"id": "quotes", "name": "每条 issue 的原文片段都能在文档中找到",
                   "status": "PASS" if q["missing"] == [] else "FAIL",
                   "detail": f"核对 {q['total']} 条：{q['by_scope']}；找不到 {len(q['missing'])} 条",
                   "missing": q["missing"][:20]})

    # 4) 数字修订护栏
    verify = load_json(run / "writeback" / "verify_report.json")
    rv = check_revisions(run, doc, verify)
    rv_status = "PASS" if not rv["errors"] else ("N/A" if (a.lax and verify is None) else "FAIL")
    checks.append({"id": "number_revision", "name": "数字修订机械护栏（单点替换/依据批注/终检数字清单/接受拒绝视图）",
                   "status": rv_status,
                   "detail": f"应修订 {rv['expected_revisions']} 条，单点替换通过 {rv['single_point_ok']} 条；"
                             f"错误 {len(rv['errors'])}: {rv['errors'][:5]}",
                   "errors": rv["errors"], "numeric_expected": rv["numeric_expected"]})

    # 4b) 数字修订语义护栏：不信任 issue 自述，按 doc.json 独立复算三检验
    try:
        from numeric_guard import verify_guard
        pkg = "hydro" if "hydro" in (cfg.get("packages") or ["core", "hydro"]) else "core"
        g_errors, g_ev = verify_guard(issues, doc, pkg=pkg, area=str(cfg.get("fact_area") or "两湖"))
        checks.append({"id": "revision_semantic_guard",
                       "name": "数字修订语义护栏（三检验：唯一判定/合理性区间/修订后无新矛盾）",
                       "status": "PASS" if not g_errors else "FAIL",
                       "detail": (f"审查 fix=revise {g_ev.get('revise_checked', 0)} 条；降级批注 {g_ev.get('downgraded_comments', 0)} 条带三种修法；"
                                  f"语义护栏错误 {len(g_errors)}" + (": " + "; ".join(g_errors[:3]) if g_errors else "")),
                       "errors": g_errors, "evidence": g_ev.get("items", [])})
    except Exception as e:  # 语义护栏本身失败必须 FAIL，不能静默跳过
        checks.append({"id": "revision_semantic_guard",
                       "name": "数字修订语义护栏（三检验）", "status": "FAIL",
                       "detail": f"运行语义护栏失败: {type(e).__name__}: {e}"})

    # 4c) deep 档章节切分约束（P1.3：按二级/三级标题切；单块≤400段且≤120KB）
    if cfg.get("mode") == "deep":
        try:
            from split_chapters import validate_blocks, MAX_PARAS as CH_MAX_PARAS, MAX_BYTES as CH_MAX_BYTES
            chdir = run / "tasks" / "chapters"
            chfiles = sorted(chdir.glob("CH*.json"))
            cblocks = [json.loads(f.read_text(encoding="utf-8-sig")) for f in chfiles]
            cv = validate_blocks(doc, cblocks)
            cerrs = list(cv["errors"])
            actual_max = 0
            for f in chfiles:
                fs = f.stat().st_size
                actual_max = max(actual_max, fs)
                if fs > CH_MAX_BYTES:
                    cerrs.append(f"{f.name} 实际文件 {fs}B > {CH_MAX_BYTES}B")
            # 任务书按任务组出（2026-12-23 起小章并入相邻块，S4-deep-G01…）：每个章节块必须恰好属于一份 S4 任务书。
            # 旧运行目录是一块一份（S4-deep-CHxx，索引里没有 chapters 字段），按同样口径认。
            tindex = load_json(run / "tasks" / "index.json", {}) or {}
            owner, books = {}, {}
            for e in tindex.get("tasks") or []:
                tid = str(e.get("task_id") or "")
                if not tid.startswith("S4-deep-") or len(tid) <= len("S4-deep-"):
                    continue
                chs = [str(c) for c in (e.get("chapters") or [])] or [tid[len("S4-deep-"):]]
                for c in chs:
                    owner.setdefault(c, []).append(tid)
                if e.get("path"):
                    books[tid] = run / str(e["path"])
            for b in cblocks:
                cid = str(b.get("chapter_id"))
                n = len(owner.get(cid) or [])
                if n == 0:
                    cerrs.append(f"章节块 {cid} 没有对应的 S4 任务书")
                elif n > 1:
                    cerrs.append(f"章节块 {cid} 同时属于 {n} 份 S4 任务书：{','.join(owner[cid])}")
            for tid, tb in sorted(books.items()):
                if not tb.exists():
                    cerrs.append(f"缺少任务书 {tb.name}")
                else:
                    # 任务书里内嵌了这一组的全文（2026-12-23）：中文一字三字节，按字节数卡 120KB 会把正常任务书判死。
                    # 上限按渲染后的字符数算：正文最多 BODY_MAX_CHARS 字，另留规则、上下文与命令的篇幅。
                    from build_taskbooks import BODY_MAX_CHARS
                    n_chars = len(tb.read_text(encoding="utf-8-sig"))
                    if n_chars > BODY_MAX_CHARS + 20000:
                        cerrs.append(f"{tb.name} 共 {n_chars} 字 > {BODY_MAX_CHARS + 20000}（内嵌正文超限）")
            idx = load_json(chdir / "index.json", {}) or {}
            if not chfiles:
                cerrs.append("未找到 tasks/chapters/CH*.json（deep 档未生成章节切片）")
            if not isinstance(idx.get("validation"), dict) or idx.get("validation", {}).get("ok") is not True:
                cerrs.append("tasks/chapters/index.json 缺失或 validation.ok 不为 true")
            if len(idx.get("blocks", []) or []) != len(chfiles):
                cerrs.append("章节索引 blocks 数与文件数不一致")
            checks.append({"id": "deep_chapters",
                           "name": "deep 档章节切分（按二级/三级标题；单块≤400段且≤120KB；段落/表格不重不漏）",
                           "status": "PASS" if not cerrs else "FAIL",
                           "detail": (f"块数 {len(chfiles)}；覆盖段落 {cv['paragraphs']}、表格 {cv['tables_covered']}；"
                                      f"最大段数 {cv['max_paragraphs']}/{CH_MAX_PARAS}，最大文件 {actual_max}/{CH_MAX_BYTES} 字节；"
                                      f"错误 {len(cerrs)}" + (": " + "; ".join(cerrs[:3]) if cerrs else "")),
                           "errors": cerrs})
        except Exception as e:
            checks.append({"id": "deep_chapters", "name": "deep 档章节切分（单块≤400段且≤120KB）",
                           "status": "FAIL", "detail": f"检查失败: {type(e).__name__}: {e}"})

    # 4d) 事实卡冲突必须全部有去向：问题单，或经独立校验的 S4 复核撤单；
    #     命题未过回扫要有记录。复核直接从 doc 与 tasks/out 重算，不信缓存结果。
    stats = load_json(run / "issues_stats.json", {}) or {}
    if "hydro" in (cfg.get("packages") or ["core", "hydro"]):
        _dropped = stats.get("fact_conflicts_dropped") or []
        _unverified = stats.get("calc_unverified") or []
        conflicts = load_json(run / "facts" / "fact_conflicts.json", []) or []
        review = {"decisions": {}}
        coverage = {"conflicts": len(conflicts), "facts_issues": 0, "missing": [], "inconsistent": []}
        review_error = ""
        try:
            notes = load_fact_notes(run / "tasks" / "out")
            review = review_conflicts(notes, conflicts, doc)
            coverage = audit_coverage(conflicts, issues or [], review)
        except Exception as e:
            review_error = f"{type(e).__name__}: {e}"
        _nf = sum(1 for it in (issues or []) if it.get("source") == "facts")
        _clear = review.get("clearances") or []
        _ann = review.get("annotations") or []
        _nclr = sum(int(c.get("removed_count") or 0) for c in _clear)
        if not _nclr:
            # semantic_collect 之后 issues 里已无 facts 条目；撤单条数取本次构建审计的统计
            _nclr = int((stats.get("fact_review") or {}).get("cleared_issues") or 0)
        _okc = (not _dropped) and (not review_error) and (not coverage.get("missing"))\
            and (not coverage.get("inconsistent"))
        checks.append({"id": "facts_conflicts",
                       "name": "事实卡冲突全部有去向（问题单或经校验的 S4 复核撤单）",
                       "status": "PASS" if _okc else "FAIL",
                       "detail": f"冲突 {len(conflicts)} 个 → 问题单 facts {_nf} 条；"
                                 f"S4 复核撤单 {len(_clear)} 个冲突 / {_nclr} 条问题；"
                                 f"复核后仍批注 {len(_ann)} 个；未采用备注 {len(review.get('invalid') or [])} 条；"
                                 f"缺失去向 {len(coverage.get('missing') or [])}；矛盾 {len(coverage.get('inconsistent') or [])}；"
                                 f"丢弃 {len(_dropped)}；计算命题未过回扫 {len(_unverified)} 条"
                                 + (f"；复核重算异常 {review_error}" if review_error else ""),
                       "dropped": _dropped[:10], "calc_unverified": _unverified[:10],
                       "cleared_keys": [c.get("key") for c in _clear],
                       "annotated_keys": [c.get("key") for c in _ann],
                       "review_invalid": (review.get("invalid") or [])[:10],
                       "missing_coverage": (coverage.get("missing") or [])[:10],
                       "inconsistent_coverage": (coverage.get("inconsistent") or [])[:10],
                       "review_error": review_error or None})

    # 4e) 任务书是声明的交付物
    _tidx = load_json(run / "tasks" / "index.json")
    if _tidx is None:
        checks.append({"id": "taskbooks", "name": "S4/S5/S6 任务书已生成", "status": "FAIL",
                       "detail": "缺 tasks/index.json"})
    else:
        _ntb = len(_tidx.get("tasks") or [])
        checks.append({"id": "taskbooks", "name": "S4/S5/S6 任务书已生成",
                       "status": "PASS" if _ntb >= 5 else "FAIL",
                       "detail": f"任务书 {_ntb} 份（档位 {_tidx.get('mode')}）"})

    # 5) 深度能力回归快照
    snap = deep_snapshot(run)
    if a.write_deep_baseline:
        wb = Path(a.write_deep_baseline)
        if not wb.is_absolute():
            wb = SKILL_ROOT / wb
        wb.parent.mkdir(parents=True, exist_ok=True)
        wb.write_text(json.dumps(snap, ensure_ascii=False, indent=1), encoding="utf-8")
        print("deep snapshot baseline written: " + str(wb))
    base_path = a.deep_baseline or cfg.get("deep_baseline") or ""
    if base_path:
        bp = Path(base_path)
        if not bp.is_absolute():
            bp = SKILL_ROOT / bp
        base = load_json(bp)
        ok = base is not None and json.dumps(base, ensure_ascii=False, sort_keys=True) == \
            json.dumps(snap, ensure_ascii=False, sort_keys=True)
        checks.append({"id": "deep_snapshot", "name": "事实卡/计算复核输出快照一致",
                       "status": "PASS" if ok else "FAIL",
                       "detail": f"facts {len(snap['facts'])} 张，calc {len(snap['calc'])} 条；基线 {base_path}"})
    else:
        checks.append({"id": "deep_snapshot", "name": "事实卡/计算复核输出快照一致", "status": "N/A",
                       "detail": "未提供 --deep-baseline"})

    # 6) 旧问题全保留：按（要求编号 + 引文）逐条比对，不只比数量；改挂定位逐条列出
    if golden:
        _gfile = gdir / "findings_golden.json"
        g = load_json(_gfile)
        leg = [it for it in (issues or []) if it.get("source") == "legacy42"]
        if g is None:
            checks.append({"id": "legacy_issues_preserved", "name": "旧 42 条问题全部保留（按要求编号+引文逐条比对）",
                           "status": "FAIL", "detail": f"读不到 {_gfile}"})
        else:
            _gold = Counter()
            for grp in g:
                for r in grp.get("results", []):
                    for isx in r.get("issues", []) or []:
                        _gold[(str(r.get("id")), norm_frag(isx.get("original") or ""))] += 1
            _new = Counter((str(it.get("req")), norm_frag(it.get("legacy_original") or it.get("quote") or ""))
                           for it in leg)
            _missing = _gold - _new
            _reloc = [it for it in leg if it.get("quote_repair") == "relocated"]
            _rtxt = ("；改挂 %d 条：%s" % (len(_reloc), "、".join(
                f"{it.get('id')} {it.get('legacy_loc', '?')}→{(it.get('loc') or ['?'])[0]}" for it in _reloc[:8]))
                if _reloc else "")
            checks.append({"id": "legacy_issues_preserved", "name": "旧 42 条问题全部保留（按要求编号+引文逐条比对）",
                           "status": "PASS" if not _missing else "FAIL",
                           "detail": f"旧金标准 {sum(_gold.values())} 条 → 新问题单 legacy42 {len(leg)} 条；"
                                     f"缺失 {sum(_missing.values())} 条"
                                     + (f"（例 {[(k[0], k[1][:24]) for k in list(_missing)[:3]]}）" if _missing else "")
                                     + _rtxt,
                           "missing": [{"req": k[0], "quote": k[1][:60], "count": v}
                                       for k, v in list(_missing.items())[:20]]})

    failed = [c for c in checks if c["status"] == "FAIL"]
    report = {"run_dir": str(run), "golden": golden, "checked_at": now,
              "run_started_at": cfg.get("started_at"),
              "passed": not failed, "checks": checks,
              "failures": [{"id": c["id"], "detail": c.get("detail")} for c in failed],
              "summary": Counter(c["status"] for c in checks)}
    out = Path(a.out) if a.out else run / "gate" / "gate_report.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")

    print("=" * 62)
    print(" design-report-deep-review 质量门禁  " + ("PASS" if report["passed"] else "FAIL"))
    print("=" * 62)
    for c in checks:
        print(f"[{c['status']:4}] {c['name']}")
        if c.get("detail"):
            print("       " + str(c["detail"]).replace("\n", " ")[:400])
    print("-" * 62)
    print("gate report: " + str(out))
    sys.exit(0 if report["passed"] else 1)


def _tail(out, n=3):
    lines = [l for l in out.strip().splitlines() if l.strip()]
    return " / ".join(lines[-n:])[:500] if lines else ""


if __name__ == "__main__":
    main()
