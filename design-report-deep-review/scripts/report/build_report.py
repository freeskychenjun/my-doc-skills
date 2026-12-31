# -*- coding: utf-8 -*-
"""build_report.py — 深度校审报告（自包含 HTML + Markdown）。

读 <run>/issues.json、facts/、calc/、findings.json、writeback/verify_report.json、gate/gate_report.json，
输出 <run>/校审报告.html、<run>/校审报告.md，并把 facts.json / calc_checks.json 复制一份到 run 根，
方便直接取用。

用法: python scripts/report/build_report.py --run _run/anhui
"""
from __future__ import annotations

import argparse
import datetime as _dt
import html
import json
import shutil
import sys
from collections import Counter
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parents[2]

VERDICT_ORDER = ["符合", "部分符合", "不符合", "不适用", "未检出"]
VERDICT_CLASS = {"符合": "ok", "部分符合": "warn", "不符合": "bad", "不适用": "muted", "未检出": "bad"}
FACT_STATUS = {
    "consistent": ("一致", "ok"),
    "single": ("仅一处", "muted"),
    "conflict_majority": ("冲突·有明确多数派", "warn"),
    "conflict_tie": ("冲突·无多数派", "bad"),
}
CALC_STATUS = {"pass": ("通过", "ok"), "fail": ("不通过", "bad"), "skip": ("跳过", "muted")}
SEV_LABEL = {"A": "A · 严重", "B": "B · 重要", "C": "C · 一般", "D": "D · 提示"}
FIX_LABEL = {"revise": "自动修订", "comment": "批注提示"}
SRC_LABEL = {"legacy42": "旧 42 条", "facts": "事实卡", "calc": "计算复核", "semantic": "深度语义(S4–S6)",
             "open": "开放审查(S8)", "table_arith": "表内算术复算",
             "unit_consistency": "单位一致性检查"}


def load(p, default):
    p = Path(p)
    if not p.exists():
        return default
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception as e:  # noqa: BLE001
        print(f"[build_report] WARN 无法读取 {p}: {e}")
        return default


def esc(x):
    return html.escape("" if x is None else str(x), quote=True)


def fmt_num(x):
    if isinstance(x, bool):
        return str(x)
    if isinstance(x, float):
        if x.is_integer():
            return str(int(x))
        return ("%.6g" % x)
    if isinstance(x, (list, tuple)):
        return "、".join(fmt_num(v) for v in x)
    return str(x)


def chip(text, cls="muted"):
    return f'<span class="chip {cls}">{esc(text)}</span>'


def dedup_accounting(issue_dedup, n_issues):
    """把问题级去重口径与本轮最终问题数对齐，避免把追加条目误说成经过去重。

    semantic_collect 在开放审查等条目追加之前执行归并：raw_issues 是参与
    归并的条目数，merged_issues 是被并入主条目的重复数，kept=raw-merged
    是归并后留下的独立条目；n_issues 是写回/报告使用的最终问题单条数，
    其超出 kept 的部分是之后追加的条目（如实列示，不混进去重数字）。
    """
    if not isinstance(issue_dedup, dict) or not issue_dedup:
        return {}
    total = max(0, int(n_issues or 0))
    raw = max(0, int(issue_dedup.get("raw_issues") or total))
    merged = max(0, int(issue_dedup.get("merged_issues") or 0))
    kept = max(0, raw - merged)
    return {"raw": raw, "merged": merged, "kept": kept, "extra": max(0, total - kept),
            "total": total, "groups": len(issue_dedup.get("groups") or [])}


def kv_table(rows, header=("项", "值")):
    h = "".join(f"<th>{esc(x)}</th>" for x in header)
    body = "".join("<tr>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>" for r in rows)
    return f"<table class=\"kv\"><thead><tr>{h}</tr></thead><tbody>{body}</tbody></table>"


def fact_value(f):
    v = f.get("value")
    return f"{fmt_num(v)} {f.get('unit') or ''}".strip()


def calc_expr(c):
    """取一条计算复核的可读说明。"""
    if c.get("status") == "skip":
        return c.get("reason") or c.get("detail") or ""
    return c.get("expression") or c.get("detail") or ""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", required=True)
    ap.add_argument("--out", default="")
    a = ap.parse_args()
    run = Path(a.run).resolve()
    ext = run / "extract"
    out_dir = Path(a.out).resolve() if a.out else run
    out_dir.mkdir(parents=True, exist_ok=True)

    meta = load(ext / "meta.json", {})
    doc = load(ext / "doc.json", {})
    facts = load(run / "facts" / "facts.json", [])
    conflicts = load(run / "facts" / "fact_conflicts.json", [])
    calc = load(run / "calc" / "calc_checks.json", [])
    calc_summary = load(run / "calc" / "calc_summary.json", {})
    issues = load(run / "issues.json", [])
    stats = load(run / "issues_stats.json", {})
    fact_review = load(run / "fact_review_result.json", {}) or {}
    review_clear = fact_review.get("clearances") or []
    review_ann = fact_review.get("annotations") or []
    review_cleared_issues = sum(int(x.get("removed_count") or 0) for x in review_clear)
    semantic_report = load(run / "semantic_report.json", {}) or {}
    issue_dedup = stats.get("issue_dedup") or semantic_report.get("issue_dedup") or {}
    if not isinstance(issue_dedup, dict):
        issue_dedup = {}
    dacc = dedup_accounting(issue_dedup, len(issues))
    table_arith_stats = stats.get("table_arithmetic") or semantic_report.get("table_arithmetic") or {}
    unit_stats = stats.get("unit_consistency") or semantic_report.get("unit_consistency") or {}
    machine_checks = []
    if isinstance(table_arith_stats, dict) and table_arith_stats.get("tables_scanned") is not None:
        machine_checks.append((table_arith_stats, "表内算术复算"))
    if isinstance(unit_stats, dict) and unit_stats.get("items_scanned") is not None:
        machine_checks.append((unit_stats, "单位/数量级检查"))
    suggestions = load(run / "suggestions.json", []) or []
    supplements = load(run / "supplements.json", []) or []     # 低置信补充建议：不进问题单、不写批注
    sup_threshold = (supplements[0].get("min_confidence") if supplements else None)

    # 2026-12-23 起置信度低于阈值的候选不做 S6 查证（近四次运行 446 条查证只拦下 1 条，46 条低置信候选也全部通过）。
    # 这类补充建议的 s6.state 是 not_run，表里如实标“未查证”，不笼统写成“查证通过”。
    def _sup_check(sp):
        return {"ok": "已查证", "failed": "查证未通过"}.get((sp.get("s6") or {}).get("state"), "未查证")
    sup_unverified = sum(1 for sp in supplements if _sup_check(sp) == "未查证")
    findings = load(run / "findings.json", None)
    if findings is None:
        findings = load(ext / "det_findings.json", [])
    gate = load(run / "gate" / "gate_report.json", {})
    verify = load(run / "writeback" / "verify_report.json", {})
    cfg = load(run / "run_config.json", {})
    rewrites = load(run / "writeback" / "rewrites.json", [])

    # ---- 完成情况：首页先回答“审完了吗”。与 assemble_report.py、run.py 收尾输出共用 completion.collect() 这一份，
    #      并落 completion.json 供最终回复引用；算不出来时如实写明，不默认“全部完成”。
    try:
        import completion
        done = completion.collect(run)
        completion.write(out_dir, done)
    except Exception as e:  # noqa: BLE001
        done = None
        print(f"[build_report] WARN 完成情况无法生成：{type(e).__name__}: {e}")
    if done:
        completion_html = completion.render_html(done)
        completion_md = completion.render_markdown(done)
        completion_head = (f'<a href="#completion">审完了吗：{esc(done["verdict_label"])}</a>')
        hero_verdict = f" ｜ 审完了吗 {esc(done['verdict_label'])}"
    else:
        completion_html = ('<section id="completion"><h2>零、审完了吗</h2>'
                           '<p class="lead">完成情况无法生成（见运行日志），不能据此认为审查已完成。</p></section>')
        completion_md = ("## 审完了吗\n\n完成情况无法生成（见运行日志），不能据此认为审查已完成。\n")
        completion_head, hero_verdict = '<a href="#completion">审完了吗</a>', ""

    # root-level copies, convenient for acceptance
    for src, name in ((run / "facts" / "facts.json", "facts.json"),
                      (run / "calc" / "calc_checks.json", "calc_checks.json"),
                      (run / "suggestions.json", "suggestions.json"),
                      (run / "supplements.json", "supplements.json"),
                      (run / "issue_dedup.json", "issue_dedup.json"),
                      (run / "semantic_report.json", "semantic_report.json")):
        if src.exists():
            dst = out_dir / name
            if src.resolve() != dst.resolve():
                shutil.copyfile(src, dst)

    doc_name = meta.get("file") or Path(cfg.get("docx") or "报告").stem
    docx_path = meta.get("docx_path") or cfg.get("docx") or ""
    final_docx = ""
    for p in run.glob("*校审修订*.docx"):
        final_docx = p.name
        break
    if not final_docx:
        for p in run.glob("*校审*.docx"):
            final_docx = p.name
            break

    n_para = meta.get("paragraphs") or len(doc.get("paragraphs", []))
    n_tab = meta.get("tables") or len(doc.get("tables", []))

    results = []
    for grp in findings or []:
        cat = grp.get("category", "")
        for r in grp.get("results", []) or []:
            results.append((cat, r))
    vc = Counter((r.get("verdict") or "未检出") for _, r in results)
    iss_by_src = Counter(i.get("source", "?") for i in issues)
    iss_by_sev = Counter(i.get("sev", "?") for i in issues)
    iss_by_fix = Counter(i.get("fix", "?") for i in issues)
    calc_cnt = Counter(c.get("status", "?") for c in calc)
    fact_cnt = Counter(f.get("status", "?") for f in facts)
    gate_ok = gate.get("passed")
    generated = _dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    # ------------------------------------------------------------------ HTML
    css = r"""
:root{--bg:#f3f5f8;--card:#fff;--ink:#16202e;--muted:#647083;--line:#dfe5ec;--brand:#0b4f6c;--brand2:#0e7490;
--ok:#0f7b4f;--ok-bg:#e7f6ee;--warn:#9a6200;--warn-bg:#fff4d9;--bad:#b3261e;--bad-bg:#fdebea;--muted-bg:#eef1f5;--accent:#e9f5fa}
*{box-sizing:border-box}html{scroll-behavior:smooth}
body{margin:0;font-family:"Segoe UI","Microsoft YaHei","PingFang SC",system-ui,sans-serif;color:var(--ink);background:var(--bg);line-height:1.62;font-size:14.5px}
header.hero{background:linear-gradient(125deg,#08344a 0%,#0b4f6c 48%,#0e7490 100%);color:#fff;padding:36px 44px 26px}
header.hero .eyebrow{font-size:12px;letter-spacing:.16em;text-transform:uppercase;opacity:.8}
header.hero h1{margin:6px 0 8px;font-size:27px;line-height:1.35;font-weight:650}
header.hero p{margin:4px 0;opacity:.92;word-break:break-all;font-size:13px}
.wrap{max-width:1280px;margin:0 auto;padding:0 24px}
nav.toc{background:#fff;border-bottom:1px solid var(--line);position:sticky;top:0;z-index:5;box-shadow:0 2px 10px rgba(15,35,60,.05)}
nav.toc .wrap{display:flex;flex-wrap:wrap;gap:2px 4px;padding:3px 24px}
nav.toc a{display:inline-block;padding:10px 11px;color:#274a63;text-decoration:none;font-size:13px;border-bottom:2px solid transparent}
nav.toc a:hover{background:var(--accent);border-bottom-color:var(--brand2)}
main{padding:24px 0 56px}
section{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:22px 24px;margin:0 0 20px;box-shadow:0 2px 8px rgba(20,40,60,.035)}
h2{font-size:19px;margin:0 0 14px;padding-left:10px;border-left:4px solid var(--brand2);line-height:1.3}
h3{font-size:15px;margin:20px 0 8px}
p.lead{margin:0 0 8px}
.small{font-size:12.5px;color:var(--muted)}
code{background:#eef2f6;padding:.1em .35em;border-radius:4px;font-size:12.5px}
.cards{display:flex;flex-wrap:wrap;gap:12px}
.card{flex:1 1 150px;background:#f8fafc;border:1px solid var(--line);border-radius:10px;padding:12px 14px;min-width:140px}
.card .num{font-size:27px;font-weight:650;line-height:1.25;color:var(--brand)}
.card .lab{font-size:12.5px;color:var(--muted)}
.card.ok .num{color:var(--ok)} .card.bad .num{color:var(--bad)} .card.warn .num{color:var(--warn)}
.chips{display:flex;flex-wrap:wrap;gap:6px;margin:8px 0}
.chip{display:inline-block;padding:2px 9px;border-radius:999px;font-size:12px;white-space:nowrap;background:var(--muted-bg);color:#445062}
.chip.ok{background:var(--ok-bg);color:var(--ok)} .chip.warn{background:var(--warn-bg);color:var(--warn)}
.chip.bad{background:var(--bad-bg);color:var(--bad)} .chip.muted{background:var(--muted-bg);color:#5b6779}
.chip.acc{background:var(--accent);color:var(--brand)}
.table-wrap{overflow:auto;border:1px solid var(--line);border-radius:8px;max-height:640px}
table{border-collapse:collapse;width:100%;font-size:13px}
th,td{padding:7px 9px;text-align:left;vertical-align:top;border-bottom:1px solid #edf0f4}
thead th{background:#f2f6fa;color:#31455a;font-weight:600;position:sticky;top:0;z-index:1;white-space:nowrap}
tbody tr:nth-child(even){background:#fbfcfd}
tbody tr:hover{background:#f1f8fc}
table.kv td:first-child{width:26%;color:#45556a;white-space:nowrap}
table.kv th{position:static}
details{margin:6px 0 0}
details summary{cursor:pointer;color:var(--brand2);font-size:13px}
details > div, details > pre{margin-top:6px}
pre{white-space:pre-wrap;word-break:break-word;background:#f8fafc;border:1px solid var(--line);border-radius:6px;padding:8px 10px;font-size:12.5px;margin:0}
.finding-card{border:1px solid var(--line);border-radius:10px;padding:12px 14px;margin:10px 0;background:#fcfdfe}
.finding-card .head{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin-bottom:4px}
.finding-card .head b{font-size:14px}
.issue-quote{border-left:3px solid var(--brand2);padding:2px 8px;margin:5px 0;color:#334155;background:#f6fafc}
.issue-detail{white-space:pre-wrap}
.revise-row{background:#fff8e6 !important}
.toolbar{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin:0 0 10px}
.toolbar select,.toolbar input{padding:6px 8px;border:1px solid var(--line);border-radius:6px;font-size:13px;background:#fff;color:var(--ink)}
.toolbar input{flex:1 1 220px;min-width:180px}
.status-big{font-size:22px;font-weight:700}
.pass{color:var(--ok)} .fail{color:var(--bad)}
ul.tight{margin:4px 0 0 18px;padding:0} ul.tight li{margin:2px 0}
footer{padding:18px 0 0;color:var(--muted);font-size:12px;text-align:center}
@media (max-width:720px){header.hero{padding:24px 18px 18px}header.hero h1{font-size:21px}section{padding:16px 14px}.wrap{padding:0 12px}}
@media print{nav.toc{display:none}body{background:#fff}section{box-shadow:none;break-inside:avoid}.table-wrap{max-height:none;overflow:visible}header.hero{-webkit-print-color-adjust:exact;print-color-adjust:exact}}
"""

    # ---- section 1: summary
    cards = [
        ("%d" % len(issues), "独立问题数（同根因归并后）" if issue_dedup else "问题总数", ""),
    ]
    if dacc:
        cards.append(("%d" % dacc["merged"], f"已归并重复（{dacc['raw']} 条中）", "muted" if dacc["merged"] else ""))
    cards += [
        ("%d" % len(results), "旧 42 条检查项", ""),
        ("%d" % iss_by_sev.get("A", 0), "A 级严重", "bad" if iss_by_sev.get("A") else ""),
        ("%d" % iss_by_sev.get("B", 0), "B 级重要", "warn" if iss_by_sev.get("B") else ""),
        ("%d" % iss_by_fix.get("revise", 0), "自动修订（单个数值）", "ok"),
        ("%d" % len(facts), "跨章事实卡", ""),
        ("%d/%d" % (calc_cnt.get("pass", 0), len(calc)), "计算复核通过/总数", "ok" if calc_cnt.get("fail", 0) == 0 else "warn"),
        ("%d" % len(supplements), "低置信补充建议（未入单）", "muted" if not supplements else "warn"),
        ("PASS" if gate_ok else ("FAIL" if gate is not None and gate else "未运行"), "质量门禁", "ok" if gate_ok else ("bad" if gate else "muted")),
    ]
    cards_html = "".join(
        f'<div class="card {c}"><div class="num">{esc(n)}</div><div class="lab">{esc(lbl)}</div></div>'
        for n, lbl, c in cards
    )
    vchips = "".join(f'{chip(f"{v} {vc.get(v, 0)}", VERDICT_CLASS.get(v, "muted"))}' for v in VERDICT_ORDER if vc.get(v) or v in ("符合", "部分符合", "不符合"))
    srcchips = "".join(chip(f"{SRC_LABEL.get(k, k)} {n}", "acc") for k, n in iss_by_src.items())
    fixchips = "".join(chip(f"{FIX_LABEL.get(k, k)} {n}", "ok" if k == "revise" else "muted") for k, n in iss_by_fix.items())
    dedup_chip = ""
    dedup_note = ""
    machine_chips = ""
    machine_note = ""
    if machine_checks:
        _mc = []
        for _ms, _mn in machine_checks:
            _subject = f"{_ms.get('tables_scanned', 0)} 张表" if "tables_scanned" in _ms else f"{_ms.get('items_scanned', 0)} 条数值+单位"
            _mc.append(f"{_mn}：{_subject}，确定性异常 {_ms.get('anomalies', 0)} 处，语义已覆盖 {_ms.get('covered', 0)}、机器补漏 {_ms.get('added', 0)}")
        machine_chips = "".join(chip(x, "acc") for x in _mc)
        machine_note = "；".join(_mc) + "。确定性检查只补语义未覆盖的异常，不重复立条；明细见 table_arithmetic.json、unit_consistency.json。"
    h2_dedup = ""
    if dacc:
        extra_chip = f"；另追加 {dacc['extra']} 条" if dacc["extra"] else ""
        dedup_chip = chip(f"同根因归并 {dacc['merged']} 条重复：{dacc['raw']}→{dacc['kept']} 个独立问题（{dacc['groups']} 组）{extra_chip}", "acc")
        if dacc["merged"]:
            h2_dedup = f"；参与归并的 {dacc['raw']} 条中另已归并 {dacc['merged']} 条重复，追加 {dacc['extra']} 条"
        extra_note = (f"其后另有 {dacc['extra']} 条开放审查等追加条目（未参与本轮归并），"
                      if dacc["extra"] else "")
        dedup_note = (f" 问题级去重（同类问题只占一个号、只写一条批注）在参与归并的 {dacc['raw']} 条中把 {dacc['merged']} 条同根因重复"
                      f"并入 {dacc['groups']} 个证据更充分的主条目，剩 {dacc['kept']} 条；{extra_note}"
                      f"最终问题单共 {dacc['total']} 条独立问题。并入条目的 ID、定位、原文、问题与建议完整保存在主条目的"
                      f" <code>merged_duplicates</code>（见 <a href=\"issue_dedup.json\">issue_dedup.json</a> 与主条目“同根因已归并”展开区），"
                      f"不删证据。自动修订（revise）不参与归并。")

    docx_link = ""
    if final_docx:
        docx_link = f'<a href="{esc(final_docx)}">{esc(final_docx)}</a>（带修订与批注，直接下载/打开）'
    else:
        docx_link = '<span class="small">本次运行未生成写回文档（可能使用了 --no-writeback）。</span>'

    summary_html = f"""
<section id="summary">
<h2>一、结论摘要</h2>
<div class="cards">{cards_html}</div>
<h3>旧 42 条检查结论分布</h3>
<div class="chips">{vchips}</div>
<h3>问题来源与处置</h3>
<div class="chips">{srcchips}</div>
<div class="chips">{fixchips}</div>
{f'<div class="chips">{machine_chips}</div>' if machine_chips else ''}
{f'<div class="chips">{dedup_chip}</div>' if dedup_chip else ''}
<p class="small">说明：旧 42 条为逐条回归（口令与判定保持一致，共 {len(results)} 条检查项、{iss_by_src.get("legacy42", 0)} 条原问题）；新能力在其上追加事实卡一致性问题 {iss_by_src.get("facts", 0)} 条、计算复核问题 {iss_by_src.get("calc", 0)} 条、深度语义(S4–S6)问题 {iss_by_src.get("semantic", 0)} 条（合计 {len(issues)} 条）。语义候选一律 fix=comment，不自动改字；未并入的候选/待复核建议见 <a href="suggestions.json">suggestions.json</a>（{len(suggestions)} 条）。另有置信度低于阈值但两遍复核一致的 <a href="#supplements">低置信补充建议 {len(supplements)} 条</a>，只列不并、不写批注{f'（其中 {sup_unverified} 条未做 S6 查证，表里已标）' if sup_unverified else ''}。</p>
{f'<p class="small" id="dedupNote">{dedup_note}</p>' if dedup_note else ''}
{f'<p class="small" id="machineNote">{esc(machine_note)}</p>' if machine_note else ''}
<p class="small">源文档：<code>{esc(docx_path)}</code>；{n_para} 段 / {n_tab} 表；报告生成时间 {esc(generated)}。</p>
</section>"""

    # ---- section 2: facts
    fact_rows = []
    for f in facts:
        st = f.get("status", "")
        label, cls = FACT_STATUS.get(st, (st, "muted"))
        clusters = f.get("clusters") or []
        vals = "；".join(f"{fmt_num(cl.get('value'))}（{cl.get('count')} 处：{'、'.join(cl.get('locs', []) or [])}）" for cl in clusters)
        fact_rows.append([
            f"<b>{esc(f.get('key'))}</b>",
            chip(f.get("layer", ""), "acc"),
            f"<b>{esc(fact_value(f))}</b>",
            chip(label, cls),
            str(f.get("mention_count", len(f.get("mentions", [])) or 0)),
            esc(vals),
        ])
    facts_table = "<table><thead><tr><th>事实卡</th><th>层级</th><th>值</th><th>状态</th><th>提及</th><th>取值分布</th></tr></thead><tbody>" + "".join(
        "<tr>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>" for r in fact_rows) + "</tbody></table>"

    conflict_html = []
    for c in conflicts:
        clusters = c.get("clusters") or []
        cl = "".join(
            f'<li>{chip(fmt_num(x.get("value")), "acc")} {x.get("count")} 处 · {esc("、".join(x.get("locs", []) or []))}'
            + (f'<div class="small">{esc("；".join(str(a.get("raw")) for a in (x.get("alls") or [])[:6]))}</div>' if x.get("alls") else "")
            # 取值前的限定语（“下游十年一遇”“原设计”…）：冲突是不是工况不同，读的人一眼能看到
            + (f'<div class="small">限定语：{esc("」「".join(str(q) for q in x["conditions"][:4]))}</div>' if x.get("conditions") else "")
            + "</li>"
            for x in clusters
        )
        st = c.get("status", "")
        label, cls = FACT_STATUS.get(st, (st, "muted"))
        conflict_html.append(
            f'<div class="finding-card"><div class="head"><b>{esc(c.get("key"))}</b>{chip(label, cls)}'
            f'{chip(f"多数派 {fmt_num(c.get("majority_value"))}" if c.get("has_majority") else "无多数派", "ok" if c.get("has_majority") else "bad")}</div>'
            f'<ul class="tight">{cl}</ul><div class="small">{esc(c.get("summary", ""))}</div></div>'
        )
    conflict_note = "".join(conflict_html) if conflict_html else '<p class="small">未发现事实冲突。</p>'
    review_cards = []
    for d in review_clear + review_ann:
        is_clear = d.get("action") == "clear"
        label = "已撤单 · 转口径说明" if is_clear else "保留批注 · 附复核意见"
        removes = (f"撤下 {d.get('removed_count', 0)} 条问题" if is_clear else "问题单保留")
        review_cards.append(
            f'<div class="finding-card"><div class="head"><b>{esc(d.get("key"))}</b>'
            + chip(label, "ok" if is_clear else "warn")
            + chip(removes, "muted")
            + '</div>'
            + f'<div><b>复核判断：</b>{esc(d.get("judgement") or "")}。{esc(d.get("rationale") or "")}</div>'
            + f'<div class="small">证据位置：{esc("、".join(d.get("evidence_locs") or []))}'
            + (f'；任务 {esc(d.get("task_id"))}' if d.get("task_id") else "")
            + '</div>'
            + (f'<div class="small">原冲突：{esc(d.get("summary") or "")}</div>' if d.get("summary") else "")
            + '</div>'
        )
    review_html = ""
    if review_cards:
        review_html = (
            f'<h3>S4 事实卡复核口径说明（撤单 {len(review_clear)} 个冲突 / {review_cleared_issues} 条问题；'
            f'仍批注 {len(review_ann)} 个）</h3>'
            '<p class="small">以下是 S4-facts 对冲突的逐项复核结论。判为「口径不同 / 不成立」的冲突已从问题单与 Word 批注中撤下，'
            '改为本节的说明性口径；判为「同口径不同值 / 证据不足」的仍在问题单与批注中，并附复核依据。'
            '复核意见是模型判断，不自动改字。</p>'
            + "".join(review_cards)
            + '<p class="small">机器可读：<a href="fact_review_result.json">fact_review_result.json</a>。</p>'
        )
    _hyd_cards = [f for f in facts if f.get("layer") in ("规模参数", "投资", "建设内容")]
    _res_cards = [f for f in facts if f.get("layer") == "水库特征参数"]
    _miss_h = [f for f in _hyd_cards if f.get("status") == "no_mention"]
    _miss_r = [f for f in _res_cards if f.get("status") == "no_mention"]
    facts_notice_html = ""
    if (_hyd_cards and len(_miss_h) * 2 >= len(_hyd_cards)) or (_res_cards and len(_miss_r) * 2 >= len(_res_cards)):
        # hydro 与水库分开算：溪山实测 hydro 12 张全未命中是作用域使然，水库 12 张命中 11 张，混在一起会说成“大半未命中”
        facts_notice_html = (f'<p class="small">提示：数值字段未命中——hydro {len(_miss_h)}/{len(_hyd_cards)} 张'
                             + (f'、水库特征参数 {len(_miss_r)}/{len(_res_cards)} 张'
                                + (f'（{"、".join(esc(f.get("key")) for f in _miss_r)}）' if _miss_r else '') if _res_cards else '')
                             + ' 为“未提及”；未命中的字段跨章数值一致性本次未生效（hydro 包字段按安徽排涝样例定制）。'
                             '项目身份与水文成果层只罗列证据、不裁决对错。'
                             f'事实卡按对象名匹配（本次 <code>--area {esc(cfg.get("fact_area") or "两湖")}</code>），'
                             f'换报告请用 <code>--area</code> 指定本工程的对象名。</p>')
    # 对象归属（水库包）：--area 没命中的提示、判断不了属于谁的取值（待核实）、各归属依据的条数
    attribution = load(run / "facts" / "fact_attribution.json", {}) or {}
    attr_html, attr_md = "", []
    if attribution.get("notice"):
        attr_html += (f'<p class="lead" style="color:var(--warn)"><b>对象归属提示：</b>{esc(attribution["notice"])}</p>')
        attr_md.append(f"> 对象归属提示：{attribution['notice']}\n")
    _pend = attribution.get("pending") or []
    if _pend:
        _groups = {}
        for _x in _pend:
            _groups.setdefault((_x.get("field"), _x.get("reason")), []).append(f"{_x.get('loc')}={_x.get('raw')}")
        attr_html += (f'<h3>待核实的取值（{len(_pend)} 条，未参与冲突判定）</h3>'
                      '<p class="small">这些取值判断不了属于哪个对象，或所在表格列的口径不明：保留原文列在这里，'
                      '不计入事实卡比对，也不参与数字修订。</p>'
                      '<div class="table-wrap" style="max-height:420px"><table><thead><tr><th>字段</th><th>原因</th>'
                      '<th>位置 = 取值</th></tr></thead><tbody>'
                      + "".join(f'<tr><td><b>{esc(k[0])}</b></td><td>{esc(k[1])}</td>'
                                f'<td>{esc("、".join(v[:12]))}{" 等" if len(v) > 12 else ""}</td></tr>'
                                for k, v in _groups.items()) + "</tbody></table></div>")
        attr_md.append(f"\n### 待核实的取值（{len(_pend)} 条，未参与冲突判定）\n")
        attr_md.append("这些取值判断不了属于哪个对象，或所在表格列的口径不明：保留原文列在这里，不计入事实卡比对，也不参与数字修订。\n")
        attr_md += [f"- **{k[0]}**：{k[1]}。{'、'.join(v[:12])}{' 等' if len(v) > 12 else ''}" for k, v in _groups.items()]
    if attribution.get("basis_counts"):
        _basis = "；".join(f"{esc(k)} {n} 条" for k, n in attribution["basis_counts"].items())
        attr_html += (f'<p class="small">对象归属：{_basis}；归到别的对象或水文站而排除 '
                      f'{attribution.get("excluded_other_object", 0)} 条。机器可读：<a href="facts/fact_attribution.json">'
                      'fact_attribution.json</a>。</p>')
    facts_html = f"""
<section id="facts">
<h2>二、跨章事实卡</h2>
{facts_notice_html}
{attr_html}
<p class="lead">共 <b>{len(facts)}</b> 张事实卡（层：{esc("、".join(sorted(set(f.get("layer", "") for f in facts))))}），按文档多数派/唯一值/冲突策略归并；取值一致的卡片 {fact_cnt.get("consistent", 0)} 张，仅一处出现 {fact_cnt.get("single", 0)} 张，存在冲突 {fact_cnt.get("conflict_majority", 0) + fact_cnt.get("conflict_tie", 0)} 张。</p>
<div class="table-wrap">{facts_table}</div>
<h3>冲突卡片明细（{len(conflicts)} 张）</h3>
{conflict_note}
{review_html}
<p class="small">机器可读：<a href="facts.json">facts.json</a>（副本）、<a href="facts/facts.json">facts/facts.json</a>、<a href="facts/fact_conflicts.json">facts/fact_conflicts.json</a>、<a href="facts/facts.md">facts/facts.md</a>。</p>
</section>"""

    # ---- section 3: calc
    calc_rows = []
    for c in calc:
        st = CALC_STATUS.get(c.get("status", ""), (c.get("status", ""), "muted"))
        expected = c.get("expected")
        stated = c.get("stated")
        if isinstance(expected, (int, float)):
            expected_s = fmt_num(expected)
        else:
            expected_s = fmt_num(expected) if expected is not None else ""
        if isinstance(stated, (int, float)):
            stated_s = fmt_num(stated)
        elif stated is not None:
            stated_s = fmt_num(stated)
        else:
            stated_s = ""
        calc_rows.append([
            esc(c.get("id", "")),
            esc(c.get("rule_name") or c.get("rule", "")),
            chip(st[0], st[1]),
            esc("、".join(c.get("loc", []) or [])),
            f"<b>{esc(expected_s)}</b>",
            esc(stated_s),
            esc(fmt_num(c.get("tolerance")) if c.get("tolerance") is not None else ""),
            f"<div class='small'>{esc(calc_expr(c))}</div>",
        ])
    calc_table = "<table><thead><tr><th>ID</th><th>规则</th><th>状态</th><th>定位</th><th>复算值</th><th>文中值</th><th>容差</th><th>算式 / 说明</th></tr></thead><tbody>" + "".join(
        "<tr>" + "".join(f"<td>{x}</td>" for x in r) + "</tr>" for r in calc_rows) + "</tbody></table>"

    cov = calc_summary.get("coverage") or {}
    cov_items = []
    for k, v in cov.items():
        if isinstance(v, dict):
            cov_items.append(f"<li><code>{esc(k)}</code>：{esc(json.dumps(v, ensure_ascii=False))}</li>")
        else:
            cov_items.append(f"<li><code>{esc(k)}</code>：{esc(v)}</li>")
    calc_rules = calc_summary.get("rules") or sorted(set(c.get("rule", "") for c in calc))

    # ---- 待复核计算命题（计算复核因句内缺输入而跳过的关系；不是问题，只列缺口与线索）----
    _pend = load(run / "calc" / "pending_propositions.json", {}) or {}
    pitems = _pend.get("items") or []
    _pdone = [x for x in pitems if x.get("processed")]
    PSTATUS = {"proposition": "已写命题", "unresolved": "确认补不上"}

    def _cand_txt(v, cs):
        return "；".join(f"{c.get('values') or c.get('raw')}@{c.get('loc')}（{c.get('why')}）" for c in (cs or [])[:2]) or "全文无候选"

    def _hv(x):
        return "；".join(f"{k}={v.get('raw')}" for k, v in (x.get("have") or {}).items()) or "—"

    def _mv(x):
        return "、".join((x.get("missing_labels") or {}).get(v, v) for v in x.get("missing") or [])

    def _cd(x):
        return "；".join(f"{(x.get('missing_labels') or {}).get(v, v)}：{_cand_txt(v, cs)}"
                         for v, cs in (x.get("candidates") or {}).items())

    pend_rows = [
        f"<tr><td><b>{esc(x.get('id'))}</b></td><td>{esc(x.get('rule_name'))}</td>"
        f"<td>{esc('、'.join(x.get('loc', []) or []))}</td><td>{esc(_hv(x))}</td><td>{esc(_mv(x))}</td>"
        f"<td>{esc(_cd(x))}</td><td>{esc(PSTATUS.get(x.get('processed'), '未处理'))}</td></tr>"
        for x in pitems
    ]
    pending_html = ""
    if pitems:
        pending_html = f"""
<h3>待复核计算命题（{len(pitems)} 条：已处理 {len(_pdone)}，未处理 {len(pitems) - len(_pdone)}）</h3>
<p class="small">计算复核只认同一句里的输入；下列关系因句内缺输入被跳过。这里列出本句已有的量、还缺什么、全文里可能补上的候选。<b>候选只是线索</b>，须核实同对象同口径后写成命题交 formula_lib 复算；补不上的记入 unresolved。完整内容见 <a href="calc/pending_propositions.json">calc/pending_propositions.json</a>。</p>
<div class="table-wrap" style="max-height:420px"><table><thead><tr><th>ID</th><th>关系</th><th>定位</th><th>本句已有</th><th>缺</th><th>候选（前 2）</th><th>状态</th></tr></thead><tbody>{''.join(pend_rows)}</tbody></table></div>
"""
    calc_html = f"""
<section id="calc">
<h2>三、计算复核</h2>
<div class="cards">
<div class="card"><div class="num">{len(calc)}</div><div class="lab">复核条目</div></div>
<div class="card ok"><div class="num">{calc_cnt.get("pass", 0)}</div><div class="lab">通过</div></div>
<div class="card bad"><div class="num">{calc_cnt.get("fail", 0)}</div><div class="lab">不通过</div></div>
<div class="card"><div class="num">{calc_cnt.get("skip", 0)}</div><div class="lab">跳过（已写明原因）</div></div>
</div>
<p class="lead">公式库：{esc("、".join(calc_rules))}。每条记录包含 formula、inputs、expected、stated、tolerance、deviation、loc；不通过条目已进入问题单并按依据批注规则处理。</p>
<ul class="tight">{''.join(cov_items)}</ul>
<div class="table-wrap">{calc_table}</div>
{pending_html}
<p class="small">机器可读：<a href="calc_checks.json">calc_checks.json</a>（副本）、<a href="calc/calc_checks.json">calc/calc_checks.json</a>、<a href="calc/calc_summary.json">calc/calc_summary.json</a>、<a href="calc/pending_propositions.json">calc/pending_propositions.json</a>（待复核命题）。</p>
</section>"""

    # ---- section 4: issues
    issue_rows = []
    for it in issues:
        sev = it.get("sev", "?")
        src = it.get("source", "?")
        fix = it.get("fix", "?")
        sev_cls = {"A": "bad", "B": "warn", "C": "muted"}.get(sev, "muted")
        src_cls = {"facts": "acc", "calc": "acc", "semantic": "acc", "table_arith": "acc", "unit_consistency": "acc"}.get(src, "muted")
        fix_cls = "ok" if fix == "revise" else "muted"
        rev = it.get("revision") or {}
        rev_html = ""
        if rev:
            rev_html = f'<div class="small">修订：<code>{esc(rev.get("before"))}</code> → <code>{esc(rev.get("after"))}</code>（段 {esc(rev.get("para"))}）</div>'
        related = it.get("related_locs") or []
        loc_html = esc("、".join(it.get("loc", []) or []))
        if related:
            loc_html += f'<div class="small">同根因另涉：{esc("、".join(related))}</div>'
        dups = it.get("merged_duplicates") or []
        merged_html = ""
        if dups:
            dup_parts = []
            for d in dups:
                dup_parts.append(
                    f'<div class="issue-quote"><b>{esc(d.get("id"))}</b>（{esc(d.get("sev"))}，{esc(d.get("evi"))}）'
                    f' · {esc("、".join(d.get("loc", []) or []))}</div>'
                    f'<div class="issue-detail"><b>原文：</b>{esc(d.get("quote"))}<br><b>问题：</b>{esc(d.get("detail"))}'
                    f'<br><b>建议：</b>{esc(d.get("suggest"))}</div>')
            merged_html = (f'<details class="dedup-box"><summary>同根因已归并 {len(dups)} 条重复：'
                           f'{esc("、".join(str(d.get("id")) for d in dups))}（不单列、不重复批注）</summary>'
                           + "".join(dup_parts) + "</details>")
        issue_rows.append(
            f'<tr data-src="{esc(src)}" data-sev="{esc(sev)}" class="{"revise-row" if fix == "revise" else ""}">'
            f'<td><b>{esc(it.get("id"))}</b></td>'
            f'<td>{chip(sev, sev_cls)}</td>'
            f'<td>{chip(SRC_LABEL.get(src, src), src_cls)}</td>'
            f'<td>{esc(it.get("req"))}<div class="small">{esc(it.get("req_name"))}</div></td>'
            f'<td>{loc_html}</td>'
            f'<td><div class="issue-quote">{esc(it.get("quote"))}</div><details><summary>问题与建议</summary><div class="issue-detail"><b>问题：</b>{esc(it.get("detail"))}<br><b>建议：</b>{esc(it.get("suggest"))}</div></details>{merged_html}{rev_html}</td>'
            f'<td>{chip(FIX_LABEL.get(fix, fix), fix_cls)}</td>'
            f"</tr>"
        )
    issues_html = f"""
<section id="issues">
<h2>四、问题清单（{len(issues)} 个独立问题{h2_dedup}）</h2>
<div class="toolbar">
<select id="fSrc"><option value="">全部来源</option><option value="legacy42">旧 42 条（{iss_by_src.get("legacy42", 0)}）</option><option value="facts">事实卡（{iss_by_src.get("facts", 0)}）</option><option value="calc">计算复核（{iss_by_src.get("calc", 0)}）</option><option value="semantic">深度语义 S4–S6（{iss_by_src.get("semantic", 0)}）</option><option value="open">开放审查 S8（{iss_by_src.get("open", 0)}）</option><option value="table_arith">表内算术复算（{iss_by_src.get("table_arith", 0)}）</option><option value="unit_consistency">单位一致性检查（{iss_by_src.get("unit_consistency", 0)}）</option></select>
<select id="fSev"><option value="">全部严重度</option><option value="A">A 严重</option><option value="B">B 重要</option><option value="C">C 一般</option></select>
<input id="fText" type="search" placeholder="搜索 ID / 要求 / 原文 / 建议…">
<span class="small" id="fCount"></span>
</div>
<div class="table-wrap" style="max-height:760px"><table id="issueTable"><thead><tr><th>ID</th><th>严重度</th><th>来源</th><th>检查要求</th><th>定位</th><th>原文片段 / 问题与建议</th><th>处置</th></tr></thead><tbody>
{''.join(issue_rows)}
</tbody></table></div>
<p class="small">全部 {len(issues)} 条的 “quote” 已在门禁中逐条核对可在文档中命中（正文 / 表格 / 文本框）；点击每行 “问题与建议” 可展开。同根因重复已并入主条目（在“同根因已归并”中可展开查看原 ID、定位、原文与建议），不再单独占号或重复写批注。</p>
</section>"""

    # ---- section 4b: 低置信补充建议（只差置信度：去重、两遍复核都过了；查证与否逐条标）----
    sup_rows = [
        f'<tr><td><b>{esc(sp.get("id"))}</b></td><td>{esc(sp.get("sev"))}</td><td>{esc(sp.get("evi"))}</td>'
        f'<td>{float(sp.get("confidence") or 0):.2f}</td><td>{esc("、".join(sp.get("loc", []) or []))}</td>'
        f'<td>{esc(_sup_check(sp))}</td>'
        f'<td><div class="issue-quote">{esc(sp.get("quote"))}</div><div class="issue-detail"><b>问题：</b>{esc(sp.get("detail"))}<br><b>建议：</b>{esc(sp.get("suggest"))}</div></td>'
        f"</tr>"
        for sp in supplements
    ]
    sup_lead = (f"置信度低于本次阈值（{esc(sup_threshold)}），但去重、S5 两遍复核一致（或经仲裁）的候选。"
                + (f"其中 {sup_unverified} 条<b>未做 S6 查证</b>：置信度这么低的候选不值得再花查证的功夫"
                   f"（近四次运行 446 条查证只拦下 1 条，46 条低置信候选也全部通过），只凭两遍复核列出，请按“未查证”看待。"
                   if sup_unverified else "S6 查证也都通过。")
                + "<b>只列在这里：不进问题单、不写批注。</b>要把它们并入主清单，用更低的 <code>--semantic-min-confidence</code> 重跑。")
    sup_html = f"""
<section id="supplements">
<h2>四·补、低置信补充建议（{len(supplements)} 条）</h2>
<p class="lead">{sup_lead}</p>
{('<div class="table-wrap"><table><thead><tr><th>ID</th><th>严重度</th><th>证据</th><th>置信度</th><th>定位</th><th>查证</th><th>原文 / 问题与建议</th></tr></thead><tbody>' + ''.join(sup_rows) + '</tbody></table></div>') if supplements else '<p class="small">没有补充建议。</p>'}
<p class="small">机器可读：<a href="supplements.json">supplements.json</a>。</p>
</section>"""

    # ---- section 7b: 开放审查（S8）——模型自主追线、脚本把关；过了复核和定论的发现默认入单写批注 ----
    _os = load(run / "open" / "summary.json", {}) or {}
    _of = load(run / "open" / "findings.json", []) or []
    OUTCOME_LABEL = {"finding": "有发现", "none": "查无实据", "abandoned": "放弃（被原文反驳）",
                     "unfinished": "未查完", "not_started": "未启动"}
    _SEV_CLS = {"A": "bad", "B": "warn"}

    def _otxt(x):
        return OUTCOME_LABEL.get(x.get("outcome"), str(x.get("outcome")))

    def _ttl(x):
        # 原样重发的线：同一个怀疑、另一个独立调查员，用来量两遍重合度
        return f"{x.get('title')}（线 {x.get('repeat_of')} 的重发）" if x.get("repeat_of") else x.get("title")

    def _stmt(x):
        return esc(str(x.get("final_statement") or x.get("statement") or "").replace("\n", " "))

    def _reb(f):
        return esc("；".join(f"{q.get('loc')}“{str(q.get('text'))[:80]}”" for q in (f.get("rebuttal") or (f.get("disposition") or {}).get("rebuttal") or [])[:3]))

    def _ovr(f):
        # 复核者推翻写的是复核理由；定论者认定不成立写的是它给的事实
        return (f.get("disposition") or {}).get("problem") if f.get("rejected_by") == "disposer" else f.get("review_reason") or f.get("second_reason") or ""

    open_html = ""
    open_md = []
    if _os and ((_os.get("lines") or {}).get("launched") or _of):
        _ol, _fm = _os.get("lines") or {}, _os.get("findings") or {}
        def _dk(f):
            return (f.get("disposition") or {}).get("disposition") or ""

        def _d(f):
            return f.get("disposition") or {}

        def _ord(f):
            return ({"A": 0, "B": 1, "C": 2, "D": 3}.get(f.get("sev"), 9), str(f.get("id")))

        # 保留的发现按“要作者做什么”分：直接改 / 需补充 / 需核实；还没定论的（定论环节没跑完）单列
        _ok = [f for f in _of if f.get("verdict") in ("upheld", "weakened") and not f.get("dup_of_open")
               and not f.get("rejected_by")]
        _kept = sorted(_ok, key=_ord)
        _fix = [f for f in _kept if _dk(f) == "fix"]
        _supply = [f for f in _kept if _dk(f) == "supply"]
        _verify = [f for f in _kept if _dk(f) == "verify"]
        _undecided = [f for f in _kept if _dk(f) not in ("fix", "supply", "verify")]
        _merged = [f for f in _of if f.get("verdict") in ("upheld", "weakened") and f.get("dup_of_open")]
        _over = [f for f in _of if f.get("verdict") in ("overturned", "second") or f.get("rejected_by") == "disposer"]
        _unrev = [f for f in _of if f.get("verdict") is None]
        _wb = "是（已入问题单，source=open，按处置写批注）" if _os.get("writeback") else "否（只进报告）"
        _cor = {"unit": "新值在报告别处有带单位的同值", "value": "新值在报告别处有同值（仅数值）"}
        # 速审档（§15.18）：读者各读一块、直接写处置，没有独立复核；措辞里的“定论者”换成“读者”
        _fast = _os.get("tier") == "fast"
        _who = "读者" if _fast else "定论者"
        _tier = _os.get("tier_label") or _os.get("tier") or ""
        _units = _os.get("units") or {}

        _down_txt_map = {
            "fix": f"{_who}给了改法，但没过脚本的核对或陈述不肯定，退为需核实",
            "fix_cascade": "A 级发现的数字改法带连锁修正，不进直接改；建议改法留在“核实什么”里",
            "fix_structural": "结构性改动写不成逐字替换，退为需补充",
            "supply": "“补什么”的措辞不肯定，退为需核实",
            "reject": f"{_who}认为不成立，但没给出可核对的原文反证"}

        def _down_txt(d):
            if d.get("downgraded") == "audit":          # 终审抽查回原文后改判的：原来的定论和改判理由都摆出来
                was = {"fix": "直接改", "supply": "需补充", "verify": "需核实"}.get((d.get("prev") or {}).get("disposition"), "")
                return f"抽查改判（原定论：{was or '—'}）。{d.get('audit_reason') or ''}"
            if d.get("downgraded") in ("none", "verify") and _fast:
                return f"{_who}没给出合规的处置，脚本按原陈述退为需核实"
            return _down_txt_map.get(d.get("downgraded"), "")

        def _edits(d):
            return "；".join(f"{e.get('loc')}{'[' + e['cell'] + ']' if e.get('cell') else ''}「{e.get('before')}」→「{e.get('after')}」"
                             + (f"（{_cor[e['corroboration']]}）" if e.get("corroboration") else
                                (f"（新值报告内无同值：{e['why_new']}）" if e.get("why_new") else "")) for e in d.get("edits") or [])

        def _tail_bits(f):
            """同一问题的其他条目、并入条目多出的事实、一期同题条目、定论者自己的补充说明。"""
            bits = []
            if str(_d(f).get("addendum") or "").strip():
                bits.append("补充说明：" + str(_d(f)["addendum"]).strip())
            if f.get("sev_note"):
                bits.append(f["sev_note"])
            if f.get("edit_overlap"):
                bits.append("改法与 " + "、".join(dict.fromkeys(f["edit_overlap"])) + " 落在同一处，改时一并处理")
            if f.get("related"):
                bits.append("同一处另见 " + "、".join(f["related"]) + "（处置不同，是同一处的两件事）")
            if _d(f).get("downgraded") == "audit" and _d(f).get("disposition") == "fix":   # 直接改表里没有“退为”一栏，改判理由挂在这里
                bits.append("抽查改判：" + str(_d(f).get("audit_reason") or ""))
            adds = [g for g in _merged if (g.get("dup_of_open") or []) == [f.get("id")]]
            if adds:
                bits.append("同一问题另见 " + "、".join(str(g.get("id")) for g in adds))
                extra = [str(_d(g).get("addendum")).strip() for g in adds]
                if any(extra):
                    bits.append("并入条目多出的事实：" + "；".join(x for x in extra if x))
            if f.get("dup_of_phase1"):
                bits.append("一期同题 " + "、".join(f["dup_of_phase1"]))
            return "；".join(bits)

        def _id(f):
            t = _tail_bits(f)
            return f"<td><b>{esc(f.get('id'))}</b>{('<div class=small>' + esc(t) + '</div>') if t else ''}</td>"

        def _sev(f):
            return f"<td>{chip(str(f.get('sev')), _SEV_CLS.get(f.get('sev'), 'muted'))}</td>"

        def _loc(f):
            return f"<td>{esc('、'.join(f.get('loc') or []))}</td>"

        def _why(f):
            why = _d(f).get("why") or ""
            return esc(why) + (f"<div class=small>（{_down_txt(_d(f))}）</div>" if _d(f).get("downgraded") else "")

        _line_rows = "".join(
            f"<tr><td><b>{esc(x.get('line_id'))}</b></td><td>{esc(_ttl(x))}</td><td>{esc(x.get('source'))}</td>"
            f"<td>{esc(_otxt(x))}</td><td>{x.get('steps', 0)}</td><td>{esc(x.get('reason'))}</td><td>{x.get('n_findings', 0)}</td></tr>"
            for x in (_ol.get("detail") or []))
        _tp = "".join(f"<div class=\"card\"><div class=\"num\">{t.get('overlap_rate')}</div>"
                      f"<div class=\"lab\">两遍重合度（按定位相交，线 {esc(str(t.get('line')))} 重发为 {esc(str(t.get('repeat_line')))}）</div></div>"
                      for t in (_os.get("two_pass") or []))
        _cov = "".join((f'<span class="chip ok">{esc(c.get("chapter"))}：{"、".join(c.get("lines") or [])}</span> '
                        if c.get("lines") else f'<span class="chip bad">{esc(c.get("chapter"))}：{"未查" if _fast else "无人读"}</span> ')
                       for c in (_os.get("coverage") or []))
        # 速审档的说明：分块、排队、未查完的块；完整档沿用它自己的说明
        _lead = (f"速审档：全文分成 {_units.get('total', 0)} 块，读者各读一块、直接写下处置，<b>没有独立复核</b>。"
                 "每条发现的引文由脚本逐条核对，处置过与定论同一套核对：改法由报告自身唯一确定的进“直接改”"
                 "（给出逐字的改法和依据，脚本核对过原文唯一命中、新数值在报告别处有同值）；缺什么已确定、内容要作者补的进“需补充”；"
                 "哪个对取决于报告之外资料的进“需核实”，写明核实什么、去哪核实。两块各报一次的同一个问题由脚本并。数字只给改法，不自动改。"
                 if _fast else
                 "调查员自己决定看什么、追哪条线；每条发现的引文由脚本逐条核对，复核者的职责是推翻。没推翻的发现<b>逐条定论</b>："
                 "改法由报告自身唯一确定的进“直接改”（给出逐字的改法和依据，脚本核对过原文唯一命中、新数值在报告别处有同值）；"
                 "缺什么已确定、内容要作者补的进“需补充”；哪个对取决于报告之外资料的进“需核实”，写明核实什么、去哪核实。数字只给改法，不自动改。")
        _role, _unit = ("读者", "块") if _fast else ("调查线", "条")
        _units_note = (f"这一拨已派 {_units.get('launched', 0)} 块，没排进时间预算的 {_units.get('queued', 0)} 块"
                       f"（要查就 s8_host.py --stage launch-queued 再派一拨），没交卷或没读完的 {_units.get('unfinished', 0)} 块"
                       + (f"；截止 {str(_units.get('deadline'))[11:16]}" if _units.get('deadline') else "") + "。" if _fast else "")
        _fix_rows = "".join(
            f"<tr>{_id(f)}{_sev(f)}{_loc(f)}<td>{esc(_d(f).get('problem'))}</td><td>{esc(_edits(_d(f)))}</td>"
            f"<td>{esc(_d(f).get('basis'))}"
            + (f"<div class=small>没列入的改法：{esc('；'.join(_d(f)['edit_notes']))}</div>" if _d(f).get("edit_notes") else "")
            + (f"<div class=small>另需处理：{esc(_d(f)['need'])}</div>" if _d(f).get("need") else "")
            + "</td></tr>" for f in _fix)
        _supply_rows = "".join(
            f"<tr>{_id(f)}{_sev(f)}{_loc(f)}<td>{esc(_d(f).get('problem'))}</td><td>{esc(_d(f).get('need'))}</td>"
            f"<td>{esc(_d(f).get('where'))}{('<div class=small>（' + esc(_down_txt(_d(f))) + '）</div>') if _d(f).get('downgraded') else ''}</td></tr>"
            for f in _supply)
        _verify_rows = "".join(
            f"<tr>{_id(f)}{_sev(f)}{_loc(f)}<td>{esc(_d(f).get('problem'))}</td><td>{esc(_d(f).get('what'))}</td>"
            f"<td>{esc(_d(f).get('where'))}</td><td>{_why(f)}</td><td>{esc(_d(f).get('then'))}</td></tr>" for f in _verify)
        _undecided_rows = "".join(
            f"<tr>{_id(f)}{_sev(f)}{_loc(f)}<td><div class='issue-detail'>{_stmt(f)}<br><b>调查员的建议：</b>{esc(f.get('suggest'))}</div></td></tr>"
            for f in _undecided)
        _over_rows = "".join(
            f"<tr><td><b>{esc(f.get('id'))}</b>{'<div class=small>定论者认定不成立</div>' if f.get('rejected_by') == 'disposer' else ''}</td>"
            f"<td>{esc('、'.join(f.get('loc') or []))}</td><td>{_stmt(f)}</td>"
            f"<td>{_reb(f)}</td><td>{esc(_ovr(f))}</td></tr>" for f in _over)
        _unrev_rows = "".join(
            f"<tr><td><b>{esc(f.get('id'))}</b></td><td>{esc(f.get('review_packet') or '')}</td>"
            f"<td>{esc('、'.join(f.get('loc') or []))}</td><td>{_stmt(f)}</td></tr>" for f in _unrev)
        open_html = f"""
<section id="open">
<h2>七·补、开放审查（S8{'·速审档：读者通读' if _fast else '：模型自主追线'}），脚本把关</h2>
<p class="lead">档位 {esc(_tier)}；写回 Word：{_wb}。{_lead}</p>
<div class="cards">
<div class="card"><div class="num">{_ol.get("launched", 0)}</div><div class="lab">{_role}（另 {_ol.get("queued", 0)} {_unit}排队）</div></div>
<div class="card"><div class="num">{_ol.get("steps", 0)}</div><div class="lab">工具调用步数</div></div>
<div class="card warn"><div class="num">{len(_kept)}</div><div class="lab">保留的发现（并入同一问题后）</div></div>
<div class="card ok"><div class="num">{len(_fix)}</div><div class="lab">直接改</div></div>
<div class="card"><div class="num">{len(_supply)}</div><div class="lab">需补充</div></div>
<div class="card"><div class="num">{len(_verify)}</div><div class="lab">需核实</div></div>
{('<div class="card bad"><div class="num">' + str(len(_undecided)) + '</div><div class="lab">未定论</div></div>') if _undecided else ''}
<div class="card"><div class="num">{_fm.get("overturned", 0)}</div><div class="lab">被推翻</div></div>
<div class="card"><div class="num">{_fm.get("unreviewed", 0)}</div><div class="lab">待复核</div></div>
<div class="card {('ok' if (_fm.get("dup_rate_phase1") or 0) <= 0.5 else 'bad')}"><div class="num">{_fm.get("dup_rate_phase1")}</div><div class="lab">与一期重复率</div></div>
{_tp}
</div>
<p class="small">引文核对不通过 {_fm.get("rejected", 0)} 条（已丢弃）；钉不住证据的疑点 {_fm.get("doubts", 0)} 条（只记录，不入单）。{_units_note}{_os.get("stop_note") or ""}</p>
<h3>{_role}</h3>
<div class="table-wrap" style="max-height:420px"><table><thead><tr><th>线</th><th>{'负责的块' if _fast else '标题'}</th><th>来源</th><th>结果</th><th>步数</th><th>停止原因</th><th>发现</th></tr></thead><tbody>{_line_rows or '<tr><td colspan=7 class=small>尚未发线</td></tr>'}</tbody></table></div>
<h3>章节覆盖</h3><p class="small">{_cov or '—'}</p>
<h3>直接改（{len(_fix)} 条）</h3>
<p class="small">改法由报告自身唯一确定。脚本核对过：原文片段在该段逐字且只出现一次；新数值在报告别处有同值。数字只给改法、不自动改（自动改数字仍只走一期的三检验）。</p>
{('<div class="table-wrap" style="max-height:640px"><table><thead><tr><th>ID</th><th>等级</th><th>定位</th><th>问题</th><th>改法</th><th>依据</th></tr></thead><tbody>' + _fix_rows + '</tbody></table></div>') if _fix else '<p class="small">无。</p>'}
<h3>需补充（{len(_supply)} 条）</h3>
<p class="small">缺什么已经确定，内容只有报告作者能补。</p>
{('<div class="table-wrap" style="max-height:640px"><table><thead><tr><th>ID</th><th>等级</th><th>定位</th><th>问题</th><th>补什么</th><th>补在哪</th></tr></thead><tbody>' + _supply_rows + '</tbody></table></div>') if _supply else '<p class="small">无。</p>'}
<h3>需核实（{len(_verify)} 条）</h3>
<p class="small">哪个对、怎么改，取决于报告之外的资料或事实。每条写明核实什么、去哪核实、为什么报告里定不了、核实后怎么改。</p>
{('<div class="table-wrap" style="max-height:640px"><table><thead><tr><th>ID</th><th>等级</th><th>定位</th><th>已确定的事实</th><th>核实什么</th><th>去哪核实</th><th>报告内定不了的原因</th><th>核实后怎么改</th></tr></thead><tbody>' + _verify_rows + '</tbody></table></div>') if _verify else '<p class="small">无。</p>'}
{('<h3>未定论（' + str(len(_undecided)) + ' 条）</h3><p class="small">定论环节还没给出结论：跑 <code>python -X utf8 scripts/open/s8_host.py --run &lt;out&gt; --stage dispose</code> 出定论任务书，派定论者后重跑。</p><div class="table-wrap" style="max-height:520px"><table><thead><tr><th>ID</th><th>等级</th><th>定位</th><th>陈述与调查员的建议</th></tr></thead><tbody>' + _undecided_rows + '</tbody></table></div>') if _undecided else ''}
{('<p class="small">另有 ' + str(len(_merged)) + ' 条与保留的发现是同一个问题，已并入不重复计数：' + esc('；'.join(f"{f.get('id')}→{'、'.join(f.get('dup_of_open') or [])}" for f in _merged)) + '</p>') if _merged else ''}
<h3>已排查未成立（{len(_over)} 条，推翻都带定位与反证）</h3>
{('<div class="table-wrap"><table><thead><tr><th>ID</th><th>定位</th><th>原陈述</th><th>反证</th><th>理由</th></tr></thead><tbody>' + _over_rows + '</tbody></table></div>') if _over else '<p class="small">无。</p>'}
<h3>待复核（{len(_unrev)} 条）</h3>
{('<div class="table-wrap"><table><thead><tr><th>ID</th><th>复核包</th><th>定位</th><th>陈述</th></tr></thead><tbody>' + _unrev_rows + '</tbody></table></div>') if _unrev else '<p class="small">无。</p>'}
<p class="small">机器可读：<a href="open/summary.json">open/summary.json</a>、<a href="open/findings.json">open/findings.json</a>、<a href="open/dispositions.json">open/dispositions.json</a>（定论结果）、<a href="open/trace.jsonl">open/trace.jsonl</a>（每次工具调用一行）。</p>
</section>"""
        def _row(cells):
            return "| " + " | ".join(str(c if c is not None else "").replace("|", "\\|").replace("\n", " ") for c in cells) + " |"

        def _tbl(title, head, rows, note=""):
            if not rows:
                return [f"\n### {title}（0 条）\n", "无。"]
            return [f"\n### {title}（{len(rows)} 条）\n"] + ([note + "\n"] if note else []) + \
                ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)] + rows

        def _mid(f):
            t = _tail_bits(f)
            return str(f.get("id")) + (f"（{t}）" if t else "")

        by = _ol.get("by_outcome") or {}
        open_md = [
            f"\n## 七·补、开放审查（S8{'·速审档' if _fast else ''}）\n",
            (f"档位 {_tier}；写回 Word：{_wb}。速审档：读者各读一块、直接写处置，**没有独立复核**；" if _fast else
             f"档位 {_tier}；写回 Word：{_wb}。没推翻的发现逐条定论：")
            + f"直接改 {len(_fix)}、需补充 {len(_supply)}、需核实 {len(_verify)}、未定论 {len(_undecided)}；数字只给改法，不自动改。\n",
            (f"- {_role}：已启动 {_ol.get('launched', 0)}（"
             + "、".join(f"{OUTCOME_LABEL.get(k, k)} {v}" for k, v in by.items()) + f"），另 {_ol.get('queued', 0)} {_unit}排队；工具调用 {_ol.get('steps', 0)} 步{_units_note}\n"
             f"- 发现：共 {_fm.get('total', 0)}，保留 {len(_kept)}（并入同一问题后），被推翻 {len(_over)}，待复核 {_fm.get('unreviewed', 0)}；"
             f"与一期重复率 {_fm.get('dup_rate_phase1')}；引文核对不通过 {_fm.get('rejected', 0)}，钉不住证据的疑点 {_fm.get('doubts', 0)}\n"),
        ]
        open_md += [f"- 两遍重合度（按定位相交，偏宽；发现是否相同要逐条对读）：线 {t.get('line')} 原样重发为 {t.get('repeat_line')}，第一遍 {t.get('a_matched')}/{t.get('a')}、"
                    f"第二遍 {t.get('b_matched')}/{t.get('b')} 条定位有交集，重合度 {t.get('overlap_rate')}\n" for t in (_os.get("two_pass") or [])]
        if _ol.get("detail"):
            open_md.append(f"\n### {_role}\n\n| 线 | {'负责的块' if _fast else '标题'} | 来源 | 结果 | 步数 | 停止原因 | 发现 |\n|---|---|---|---|---|---|---|---|")
            open_md += [f"| {x.get('line_id')} | {_ttl(x)} | {x.get('source')} | {_otxt(x)} | {x.get('steps', 0)} | {str(x.get('reason') or '').replace(chr(10), ' ')} | {x.get('n_findings', 0)} |"
                        for x in _ol["detail"]]
        open_md.append("\n章节覆盖：" + ("；".join(f"{c.get('chapter')}（{'、'.join(c.get('lines') or [])}）" if c.get("lines") else f"{c.get('chapter')}（{'未查' if _fast else '无人读'}）"
                                           for c in (_os.get("coverage") or [])) or "—") + "\n")
        if _kept:
            open_md += _tbl("直接改", ["ID", "等级", "定位", "问题", "改法", "依据"],
                            [_row([_mid(f), f.get("sev"), "、".join(f.get("loc") or []), _d(f).get("problem"), _edits(_d(f)),
                                   _d(f).get("basis") + ("（没列入的改法：" + "；".join(_d(f)["edit_notes"]) + "）" if _d(f).get("edit_notes") else "")
                                   + (f"（另需处理：{_d(f)['need']}）" if _d(f).get("need") else "")])
                             for f in _fix],
                            note="改法由报告自身唯一确定；脚本核对过原文唯一命中、新数值在报告别处有同值。数字只给改法，不自动改。")
            open_md += _tbl("需补充", ["ID", "等级", "定位", "问题", "补什么", "补在哪"],
                            [_row([_mid(f), f.get("sev"), "、".join(f.get("loc") or []), _d(f).get("problem"), _d(f).get("need"),
                                   (_d(f).get("where") or "") + (f"（{_down_txt(_d(f))}）" if _d(f).get("downgraded") else "")])
                             for f in _supply], note="缺什么已确定，内容要作者补。")
            open_md += _tbl("需核实", ["ID", "等级", "定位", "已确定的事实", "核实什么", "去哪核实", "报告内定不了的原因", "核实后怎么改"],
                            [_row([_mid(f), f.get("sev"), "、".join(f.get("loc") or []), _d(f).get("problem"), _d(f).get("what"), _d(f).get("where"),
                                   (_d(f).get("why") or "") + (f"（{_down_txt(_d(f))}）" if _d(f).get("downgraded") else ""), _d(f).get("then")])
                             for f in _verify], note="哪个对取决于报告之外的资料；每条写明核实什么、去哪核实、为什么报告内定不了、核实后怎么改。")
            if _undecided:
                open_md += _tbl("未定论", ["ID", "等级", "定位", "陈述与调查员的建议"],
                                [_row([_mid(f), f.get("sev"), "、".join(f.get("loc") or []),
                                       (f.get("final_statement") or f.get("statement") or "") + " 建议：" + str(f.get("suggest") or "")]) for f in _undecided])
        if _merged:
            open_md.append("\n另有 " + str(len(_merged)) + " 条与保留的发现是同一个问题，已并入不重复计数："
                           + "；".join(f"{f.get('id')}→{'、'.join(f.get('dup_of_open') or [])}" for f in _merged) + "\n")
        if _over:
            open_md.append(f"\n### 已排查未成立（{len(_over)} 条）\n\n| ID | 定位 | 原陈述 | 反证 | 理由 |\n|---|---|---|---|---|")
            open_md += ["| " + " | ".join(str(c).replace("|", "\\|").replace("\n", " ") for c in [
                f.get("id") + ("（定论者认定不成立）" if f.get("rejected_by") == "disposer" else ""), "、".join(f.get("loc") or []), f.get("statement"),
                "；".join(f"{q.get('loc')}“{str(q.get('text'))[:80]}”" for q in (f.get("rebuttal") or _d(f).get("rebuttal") or [])[:3]),
                _ovr(f)]) + " |" for f in _over]
        if _unrev:
            open_md.append(f"\n### 待复核（{len(_unrev)} 条）\n\n| ID | 复核包 | 定位 | 陈述 |\n|---|---|---|---|")
            open_md += [f"| {f.get('id')} | {f.get('review_packet')} | {'、'.join(f.get('loc') or [])} | {str(f.get('statement')).replace('|', '\\|')} |" for f in _unrev]

    # ---- section 5: revisions
    rev_issues = [it for it in issues if it.get("fix") == "revise"]
    rev_rows = []
    for it in rev_issues:
        r = it.get("revision") or {}
        basis = r.get("basis") or {}
        btype = basis.get("type", "")
        if btype == "fact_majority":
            reason = f'事实卡多数派：{basis.get("fact", "")} = {fmt_num(basis.get("majority"))} {basis.get("unit", "")}（{basis.get("majority_count")}/{basis.get("total")} 处）'
        elif btype == "calc":
            reason = f'计算复核：{basis.get("rule_name") or basis.get("rule", "")} · {basis.get("expression", "")}'
        else:
            reason = btype or ""
        rev_rows.append([
            f"<b>{esc(it.get('id'))}</b>", esc("、".join(it.get("loc", []) or [])),
            f"<code>{esc(r.get('before'))}</code> → <code>{esc(r.get('after'))}</code>", esc(reason),
        ])
    revise_table = "<table><thead><tr><th>Issue</th><th>段落</th><th>原值 → 新值</th><th>依据（可拒绝）</th></tr></thead><tbody>" + "".join(
        "<tr>" + "".join(f"<td>{x}</td>" for x in r) + "</tr>" for r in rev_rows) + "</tbody></table>"
    revise_html = f"""
<section id="revisions">
<h2>五、自动修订清单（{len(rev_issues)} 条）</h2>
<p class="lead">修订仅限 “原文数值错误、依据可复算/可核对、单点替换” 的条目。每条修订在 Word 中以 <code>w:ins</code>/<code>w:del</code> 呈现，并带一条含公式、输入、复算值与容差的依据批注；其余问题只加批注，不改原文。</p>
{revise_table if rev_issues else '<p class="small">本次没有自动修订。</p>'}
<p class="small">数字护栏：修订只改 1 个数值 token；不把任何数字改为 0；修订后的接受视图等于单点替换结果，拒绝视图等于原文。终检结果：<code>ok={esc(verify.get("ok"))}</code>，accept_view_mismatch={esc(len(verify.get("accept_view_mismatch") or []))}，reject_view_mismatch={esc(len(verify.get("reject_view_mismatch") or []))}，numeric_extra={esc(json.dumps(verify.get("numeric_extra", []), ensure_ascii=False))}。</p>
</section>"""

    # ---- section 6: legacy 42 cards
    cat_order = []
    for cat, _ in results:
        if cat not in cat_order:
            cat_order.append(cat)
    grouped = {c: [] for c in cat_order}
    for cat, r in results:
        grouped[cat].append(r)
    legacy_html = []
    for cat in cat_order:
        rs = grouped[cat]
        rows = []
        for r in rs:
            verdict = r.get("verdict") or "未检出"
            n_iss = len(r.get("issues") or [])
            concl = r.get("conclusion") or ""
            ev = r.get("evidence") or []
            ev_html = ""
            if ev:
                items = []
                for e in ev[:6]:
                    if isinstance(e, dict):
                        items.append(f'<li>{esc(e.get("loc", ""))} {esc((e.get("quote") or e.get("text") or ""))[:160]}</li>')
                    else:
                        items.append(f"<li>{esc(e)}</li>")
                ev_html = f'<details><summary>依据（{len(ev)}）</summary><ul class="tight">{"".join(items)}</ul></details>'
            rows.append(
                f'<tr><td>{esc(r.get("id"))}</td><td>{esc(r.get("name"))}</td>'
                f'<td>{chip(verdict, VERDICT_CLASS.get(verdict, "muted"))}</td><td>{n_iss}</td>'
                f'<td><details><summary>结论（{len(concl)} 字）</summary><div>{esc(concl)}</div>{ev_html}</details></td></tr>'
            )
        legacy_html.append(
            f'<h3>{esc(cat)}（{len(rs)} 项）</h3>'
            f'<div class="table-wrap" style="max-height:none"><table><thead><tr><th>ID</th><th>要求</th><th>判定</th><th>问题数</th><th>结论</th></tr></thead><tbody>{"".join(rows)}</tbody></table></div>'
        )
    has_legacy = bool(cfg.get("legacy_findings"))
    legacy_title = ("六、旧 42 条检查结论（逐条回归）" if has_legacy
                    else "六、确定性直出结论（本次未提供旧 42 条结论）")
    if has_legacy:
        legacy_lead = (f"共 {len(results)} 条结果："
                       + esc("，".join(f"{v} {vc.get(v, 0)}" for v in VERDICT_ORDER if vc.get(v)))
                       + f"。原问题 {iss_by_src.get('legacy42', 0)} 条全部保留、不静默丢条；"
                       + f"旧引文在需要时按原文修复/改挂定位（stats: legacy_repaired={esc(stats.get('legacy_repaired'))}, "
                       + f"legacy_relocated={esc(stats.get('legacy_relocated'))}, legacy_excluded={esc(stats.get('legacy_excluded'))}）。")
    else:
        legacy_lead = (f"本次未提供旧 42 条结论（--legacy-findings），这里只列出确定性直出的 {len(results)} 条；"
                       f"其余语义条目须按 tasks/ 任务书产出后用 --semantic-collect 回收。")
    legacy_sec = f"""
<section id="legacy42">
<h2>{legacy_title}</h2>
<p class="lead">{legacy_lead}</p>
{''.join(legacy_html)}
</section>"""

    # ---- section 7: gate & writeback
    gate_rows = []
    if gate:
        for ck in gate.get("checks", []) or []:
            status = ck.get("status", "")
            cls = {"PASS": "ok", "FAIL": "bad", "N/A": "muted"}.get(status, "muted")
            detail = ck.get("detail") or ""
            out = ck.get("output") or ""
            det = esc(detail)
            if out:
                det += f'<details><summary>命令输出</summary><pre>{esc(out[-3000:])}</pre></details>'
            gate_rows.append(f'<tr><td><b>{esc(ck.get("id"))}</b></td><td>{esc(ck.get("name"))}</td><td>{chip(status, cls)}</td><td>{det}</td></tr>')
    gate_table = ("<table><thead><tr><th>检查</th><th>名称</th><th>结果</th><th>详情</th></tr></thead><tbody>" + "".join(gate_rows) + "</tbody></table>") if gate_rows else "<p class='small'>未找到 gate/gate_report.json（先运行 scripts/quality_gate.py）。</p>"
    gate_badge = chip("PASS" if gate_ok else ("FAIL" if gate else "未运行"), "ok" if gate_ok else ("bad" if gate else "muted"))
    gate_html = f"""
<section id="gate">
<h2>七、质量门禁与写回终检</h2>
<p class="lead">门禁：{gate_badge}　<span class="small">gate_report.json 生成于 {esc(gate.get("checked_at", ""))}</span></p>
<div class="table-wrap" style="max-height:none">{gate_table}</div>
<h3>写回终检（writeback/verify_report.json）</h3>
{kv_table([
    ("段落数", esc(verify.get("paragraphs", ""))),
    ("应修订 / 已写入", f'{esc(verify.get("revise_issues", ""))} / {esc(verify.get("revisions_written", ""))}'),
    ("批注数 / 期望问题数", f'{esc(verify.get("comments_written", ""))} / {esc(len(issues))}'),
    ("w:ins / w:del", f'{esc((verify.get("revision_markers") or {}).get("w_ins", ""))} / {esc((verify.get("revision_markers") or {}).get("w_del", ""))}'),
    ("接受修订后不一致段", esc(len(verify.get("accept_view_mismatch") or []))),
    ("拒绝修订后不一致段", esc(len(verify.get("reject_view_mismatch") or []))),
    ("记录外数字改动", esc(json.dumps(verify.get("numeric_extra", []), ensure_ascii=False))),
    ("新增数字 0", esc(verify.get("zero_new", ""))),
    ("ok", esc(verify.get("ok", ""))),
])}
<p class="small">机器可读：<a href="gate/gate_report.json">gate/gate_report.json</a>、<a href="writeback/verify_report.json">writeback/verify_report.json</a>、<a href="issues.json">issues.json</a>、<a href="issues_stats.json">issues_stats.json</a>、<a href="run_config.json">run_config.json</a>。</p>
</section>"""

    # ---- section 8: artifacts
    artifacts = [
        ("issues.json", "问题单（统一 schema，含 quote/loc/suggest/fix/revision）"),
        ("issues_stats.json", "问题统计"),
        ("issues_excluded.json", "因原文无法定位而隔离的旧问题"),
        ("facts.json", "事实卡汇总（根目录副本）"),
        ("facts/facts.json", "事实卡（完整机器可读）"),
        ("facts/fact_conflicts.json", "事实冲突"),
        ("facts/facts.md", "事实卡表格（Markdown）"),
        ("calc_checks.json", "计算复核明细（根目录副本）"),
        ("calc/calc_checks.json", "计算复核明细（完整）"),
        ("calc/calc_summary.json", "计算复核汇总/覆盖率"),
        ("calc/pending_propositions.json", "待复核计算命题（计算复核的跨段缺口与候选线索）"),
        ("calc_propositions.json", "回收后的计算命题（来自 tasks/out 的 S4-calc*.json）"),
        ("supplements.json", "低置信补充建议（不进问题单、不写批注）"),
        ("open/summary.json", "开放审查（S8）汇总：调查线统计、发现三态、与一期重复率、章节覆盖"),
        ("open/findings.json", "开放审查发现（两根轴定级；过了复核和定论的默认入单写批注）"),
        ("open/dispositions.json", "开放审查定论（直接改 / 需补充 / 需核实 / 并入同一问题 / 认定不成立；脚本核对记录）"),
        ("open/trace.jsonl", "调查线轨迹（每次工具调用一行）"),
        ("findings.json", "旧 42 条逐条结论"),
        ("extract/doc.json", f"统一文档模型（{n_para} 段、{n_tab} 表）"),
        ("extract/fulltext.md", "全文 Markdown（去除文本框）"),
        ("extract/_slices/", "分组任务切片 5 个（A1/A2/B/C/D）"),
        ("writeback/rewrites.json", "自动修订计划"),
        ("writeback/verify_report.json", "写回终检"),
        ("gate/gate_report.json", "质量门禁报告"),
        ("run_config.json", "运行配置与 artifacts 允许清单"),
        ("completion.json", "完成情况：质量门禁、各阶段委托任务的交卷与回收、证据限制（与首页“审完了吗”同一份）"),
    ]
    art_rows = []
    for rel, desc in artifacts:
        p = run / rel
        exists = p.exists()
        link = f'<a href="{esc(rel)}"><code>{esc(rel)}</code></a>' if exists else f'<code>{esc(rel)}</code>'
        art_rows.append(f"<tr><td>{link}</td><td>{esc(desc)}</td><td>{'存在' if exists else '未生成'}</td></tr>")
    artifacts_html = f"""
<section id="artifacts">
<h2>八、产物清单</h2>
<div class="table-wrap" style="max-height:none"><table><thead><tr><th>文件</th><th>说明</th><th>状态</th></tr></thead><tbody>{''.join(art_rows)}</tbody></table></div>
<p class="small">带修订与批注的交付 Word：{docx_link}</p>
</section>"""

    script = r"""
(function(){
  var rows = Array.prototype.slice.call(document.querySelectorAll('#issueTable tbody tr'));
  var fs = document.getElementById('fSrc'), fv = document.getElementById('fSev'),
      ft = document.getElementById('fText'), fc = document.getElementById('fCount');
  function norm(s){return (s||'').toLowerCase().replace(/\s+/g,'');}
  function apply(){
    var s = fs.value, v = fv.value, q = norm(ft.value), n = 0;
    rows.forEach(function(tr){
      var ok = (!s || tr.getAttribute('data-src') === s) &&
               (!v || tr.getAttribute('data-sev') === v) &&
               (!q || norm(tr.textContent).indexOf(q) >= 0);
      tr.style.display = ok ? '' : 'none';
      if (ok) n++;
    });
    fc.textContent = '显示 ' + n + ' / ' + rows.length + ' 条';
  }
  fs.addEventListener('change', apply); fv.addEventListener('change', apply); ft.addEventListener('input', apply);
  apply();
})();
"""

    html_doc = f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>校审报告 · {esc(doc_name)}</title>
<style>{css}</style></head>
<body>
<header class="hero"><div class="wrap">
<div class="eyebrow">design-report-deep-review · 深度校审报告</div>
<h1>{esc(doc_name)}</h1>
<p>源文档：{esc(docx_path)}</p>
<p>{n_para} 段 · {n_tab} 表 ｜ 检查项 {len(results)} ｜ 问题 {len(issues)} ｜ 自动修订 {iss_by_fix.get("revise", 0)} ｜ 门禁 {esc("PASS" if gate_ok else ("FAIL" if gate else "未运行"))}{hero_verdict}</p>
</div></header>
<nav class="toc"><div class="wrap">
{completion_head}<a href="#summary">结论摘要</a><a href="#facts">事实卡</a><a href="#calc">计算复核</a><a href="#issues">问题清单</a><a href="#revisions">自动修订</a><a href="#legacy42">旧 42 条</a><a href="#gate">质量门禁</a><a href="#artifacts">产物</a>
</div></nav>
<main class="wrap">
{completion_html}
{summary_html}
{facts_html}
{calc_html}
{issues_html}
{sup_html}
{open_html}
{revise_html}
{legacy_sec}
{gate_html}
{artifacts_html}
<footer>design-report-deep-review 一期 · 自包含离线 HTML（无外部资源）· 生成于 {esc(generated)}</footer>
</main>
<script>{script}</script>
</body></html>
"""
    (out_dir / "校审报告.html").write_text(html_doc, encoding="utf-8")

    # ------------------------------------------------------------- Markdown
    md = []
    md.append(f"# 校审报告 · {doc_name}\n")
    md.append(f"- 源文档：`{docx_path}`")
    md.append(f"- 规模：{n_para} 段 / {n_tab} 表；检查项 {len(results)}；问题 {len(issues)}；自动修订 {iss_by_fix.get('revise', 0)}；批注 {verify.get('comments_written', len(issues))}")
    md.append(f"- 门禁：**{'PASS' if gate_ok else ('FAIL' if gate else '未运行')}**；报告生成：{generated}")
    md.append(f"- 带修订与批注的 Word：`{final_docx}`" if final_docx else "- 本次未生成写回 Word")
    md.append("\n" + completion_md)
    md.append("## 一、结论摘要\n")
    md.append("| 指标 | 值 |\n|---|---|")
    for n, lbl, _ in cards:
        md.append(f"| {lbl} | {n} |")
    if cfg.get("legacy_findings"):
        md.append("\n旧 42 条判定：" + "；".join(f"{v} {vc.get(v, 0)}" for v in VERDICT_ORDER if vc.get(v)))
    else:
        md.append(f"\n本次未提供旧 42 条结论，仅有确定性直出 {len(results)} 条。")
    md.append("\n问题来源：" + "；".join(f"{SRC_LABEL.get(k, k)} {n}" for k, n in iss_by_src.items()))
    if machine_note:
        md.append("\n确定性复核：" + machine_note)
    md.append("；处置：" + "；".join(f"{FIX_LABEL.get(k, k)} {n}" for k, n in iss_by_fix.items()) + "\n")
    if dacc:
        extra_note = (f"其后另有 {dacc['extra']} 条开放审查等追加条目（未参与本轮归并），"
                      if dacc["extra"] else "")
        md.append(f"\n问题级去重：参与归并的 {dacc['raw']} 条中 {dacc['merged']} 条同根因重复已并入 {dacc['groups']} 个主条目，"
                  f"剩 {dacc['kept']} 条；{extra_note}最终问题单共 {dacc['total']} 条独立问题。"
                  f"被并条目的 ID、定位、原文、问题与建议保留在主条目 `merged_duplicates` "
                  f"（机器可读见 `issue_dedup.json` 与 `issues.json`）。自动修订不参与归并。\n")
    md.append("\n## 二、跨章事实卡\n")
    _hyd_cards = [f for f in facts if f.get("layer") in ("规模参数", "投资", "建设内容")]
    _res_cards = [f for f in facts if f.get("layer") == "水库特征参数"]
    _miss_h = [f for f in _hyd_cards if f.get("status") == "no_mention"]
    _miss_r = [f for f in _res_cards if f.get("status") == "no_mention"]
    if (_hyd_cards and len(_miss_h) * 2 >= len(_hyd_cards)) or (_res_cards and len(_miss_r) * 2 >= len(_res_cards)):
        md.append(f"> 提示：数值字段未命中——hydro {len(_miss_h)}/{len(_hyd_cards)} 张"
                  + (f"、水库特征参数 {len(_miss_r)}/{len(_res_cards)} 张"
                     + (f"（{'、'.join(str(f.get('key')) for f in _miss_r)}）" if _miss_r else "") if _res_cards else "")
                  + " 为“未提及”；未命中的字段跨章数值一致性本次未生效（hydro 包字段按安徽排涝样例定制）。"
                  "项目身份与水文成果层只罗列证据、不裁决对错。"
                  f"事实卡按对象名匹配（本次 --area {cfg.get('fact_area') or '两湖'}），换报告请用 --area 指定本工程的对象名。\n")
    md.append("| 事实卡 | 层级 | 值 | 状态 | 提及 | 取值分布 |\n|---|---|---|---|---|---|")
    for f in facts:
        st = f.get("status", "")
        label, _ = FACT_STATUS.get(st, (st, ""))
        clusters = f.get("clusters") or []
        vals = "；".join(f"{fmt_num(cl.get('value'))}×{cl.get('count')}（{'、'.join(cl.get('locs', []) or [])}）" for cl in clusters)
        if f.get("pending_count"):
            label = f"{label}（另 {f['pending_count']} 条待核实）"
        md.append(f"| {f.get('key')} | {f.get('layer')} | {fact_value(f)} | {label} | {f.get('mention_count', len(f.get('mentions', [])))} | {vals} |")
    md.append("\n### 冲突明细\n")
    if conflicts:
        for c in conflicts:
            md.append(f"- **{c.get('key')}**（{FACT_STATUS.get(c.get('status'), (c.get('status'), ''))[0]}）：{c.get('summary', '')}")
            cond = "；".join(f"{x.get('raw')}{c.get('unit', '')}←「{'」「'.join(x.get('conditions') or [])}」"
                            for x in c.get("clusters") or [] if x.get("conditions"))
            if cond:
                md.append(f"  - 取值前的限定语（判断是不是工况不同）：{cond}")
    else:
        md.append("未发现事实冲突。")
    md.extend(attr_md)
    if review_clear or review_ann:
        md.append(f"\n### S4 事实卡复核口径说明（撤单 {len(review_clear)} 个冲突 / {review_cleared_issues} 条问题；仍批注 {len(review_ann)} 个）\n")
        md.append("模型判为「口径不同 / 不成立」的冲突已从问题单与 Word 批注撤下，改为本节说明；"
                  "判为「同口径不同值 / 证据不足」的仍保留批注并附依据。复核结论是模型判断，不自动改字。\n")
        for d in review_clear + review_ann:
            act = "已撤单" if d.get("action") == "clear" else "保留批注"
            md.append(f"- **{d.get('key')}**（{act}；{d.get('judgement') or ''}）：{d.get('rationale') or ''}"
                      f"（依据：{'、'.join(d.get('evidence_locs') or [])}）")
        md.append("")
    md.append("\n## 三、计算复核\n")
    md.append(f"共 {len(calc)} 条：通过 {calc_cnt.get('pass', 0)}，不通过 {calc_cnt.get('fail', 0)}，跳过 {calc_cnt.get('skip', 0)}；公式库：{'、'.join(calc_rules)}。\n")
    md.append("| ID | 规则 | 状态 | 定位 | 复算值 | 文中值 | 容差 | 算式/说明 |\n|---|---|---|---|---|---|---|---|")
    for c in calc:
        st = CALC_STATUS.get(c.get("status", ""), (c.get("status", ""), ""))[0]
        md.append("| " + " | ".join([
            str(c.get("id", "")), str(c.get("rule_name") or c.get("rule", "")), st,
            "、".join(c.get("loc", []) or []), fmt_num(c.get("expected")), fmt_num(c.get("stated")),
            fmt_num(c.get("tolerance")) if c.get("tolerance") is not None else "",
            calc_expr(c).replace("|", "\\|").replace("\n", " "),
        ]) + " |")
    if pitems:
        md.append(f"\n### 待复核计算命题（{len(pitems)} 条：已处理 {len(_pdone)}，未处理 {len(pitems) - len(_pdone)}）\n")
        md.append("计算复核只认同一句里的输入；下列关系因句内缺输入被跳过。候选只是线索，须核实同对象同口径后写成命题交 formula_lib 复算；"
                  "补不上的记入 unresolved。完整内容见 `calc/pending_propositions.json`。\n")
        md.append("| ID | 关系 | 定位 | 本句已有 | 缺 | 候选（前 2） | 状态 |\n|---|---|---|---|---|---|---|")
        for x in pitems:
            md.append("| " + " | ".join(str(c).replace("|", "\\|").replace("\n", " ") for c in [
                x.get("id"), x.get("rule_name"), "、".join(x.get("loc") or []), _hv(x), _mv(x), _cd(x),
                PSTATUS.get(x.get("processed"), "未处理")]) + " |")
    md.append("\n## 四、问题清单\n")
    if dacc:
        _acc_txt = f"参与归并的 {dacc['raw']} 条归并掉 {dacc['merged']} 条同根因重复，剩 {dacc['kept']} 条"
        if dacc["extra"]:
            _acc_txt += f"；另追加 {dacc['extra']} 条"
        md.append(f"现存 {len(issues)} 个独立问题（{_acc_txt}）的可筛选表格见 `校审报告.html`；"
                  f"下面按来源逐条列出（ID｜严重度｜证据｜要求｜定位｜处置｜原文｜问题），主条目后附同根因归并明细。\n")
    else:
        md.append(f"现存 {len(issues)} 个独立问题的可筛选表格见 `校审报告.html`；"
                  f"下面按来源逐条列出（ID｜严重度｜证据｜要求｜定位｜处置｜原文｜问题）。\n")
    # 按来源逐条列出：瓦埠湖实测时这里只列事实卡/计算两段，旧 42 条直出的 7 条与深度语义 131 条在 MD 里全缺，
    # 还打印“本次无旧 42 条问题”，与 issues.json 自相矛盾。
    _src_order = [("semantic", "深度语义（S4–S6）"), ("open", "开放审查（S8，默认入单；过了复核和定论的发现）"),
                  ("facts", "事实卡一致性"), ("calc", "计算复核"), ("table_arith", "表内算术复算"),
                  ("unit_consistency", "单位一致性检查"),
                  ("legacy42", "旧 42 条直出问题")]
    _listed = False
    for skey, stitle in _src_order:
        rows = [it for it in issues if it.get("source") == skey]
        if not rows:
            continue
        _listed = True
        md.append(f"\n### {stitle}（{len(rows)} 条）\n")
        if skey == "legacy42" and not cfg.get("legacy_findings"):
            md.append("本次未提供旧结论重放，这些是确定性规则直出的条目。\n")
        if skey == "semantic":
            md.append("证据等级：E4 为模型判断，E3 为报告原文交叉比对证实，E2 为标准法规清单核实；全部只批注、不改字。\n")
        md.append("| ID | 严重度 | 证据 | 要求 | 定位 | 处置 | 原文 | 问题 |\n|---|---|---|---|---|---|---|---|")
        merged_lines = []
        for it in rows:
            related = it.get("related_locs") or []
            loc_text = "、".join(it.get("loc", []) or [])
            if related:
                loc_text += "（同根因另涉：" + "、".join(related) + "）"
            md.append("| " + " | ".join([
                str(it.get("id")), str(it.get("sev")), str(it.get("evi")), str(it.get("req_name")),
                loc_text, str(it.get("fix")),
                str(it.get("quote", "")).replace("|", "\\|").replace("\n", " "),
                str(it.get("detail", "")).replace("|", "\\|").replace("\n", " "),
            ]) + " |")
            for d in it.get("merged_duplicates") or []:
                merged_lines.append(
                    f"- **{it.get('id')} ← {d.get('id')}**（{d.get('sev')}／{d.get('evi')}，定位 "
                    + "、".join(d.get("loc", []) or []) + f"）：{d.get('detail')} 建议：{d.get('suggest')}")
        if merged_lines:
            md.append(f"\n**{stitle}：同根因归并明细（{len(merged_lines)} 条已并入上表主条目，不单列、不重复批注）**\n")
            md.extend(merged_lines)
            md.append("")
    if supplements:
        md.append(f"\n### 低置信补充建议（{len(supplements)} 条，未进问题单、未写批注）\n")
        md.append(f"置信度低于阈值 {sup_threshold}，但去重、S5 两遍复核一致（或经仲裁）。"
                  + (f"其中 {sup_unverified} 条未做 S6 查证（置信度低的候选不再花查证的功夫），请按“未查证”看待。"
                     if sup_unverified else "S6 查证均通过。")
                  + "并入主清单需降低 `--semantic-min-confidence` 重跑。\n")
        md.append("| ID | 严重度 | 证据 | 置信度 | 定位 | 查证 | 原文 | 问题 | 建议 |\n|---|---|---|---|---|---|---|---|---|")
        for sp in supplements:
            md.append("| " + " | ".join([
                str(sp.get("id")), str(sp.get("sev")), str(sp.get("evi")), f"{float(sp.get('confidence') or 0):.2f}",
                "、".join(sp.get("loc", []) or []), _sup_check(sp),
                str(sp.get("quote", "")).replace("|", "\\|").replace("\n", " "),
                str(sp.get("detail", "")).replace("|", "\\|").replace("\n", " "),
                str(sp.get("suggest", "")).replace("|", "\\|").replace("\n", " "),
            ]) + " |")
    if not _listed:
        md.append("\n未发现问题。\n")
    md.append("\n## 五、自动修订清单\n")
    md.append("| Issue | 段落 | 原值 → 新值 | 依据 |\n|---|---|---|---|")
    for rrow in rev_rows:
        md.append("| " + " | ".join(x.replace("<code>", "`").replace("</code>", "`").replace("<b>", "**").replace("</b>", "**") for x in rrow) + " |")
    md.append(f"\n逐段润色修订 {verify.get('polish_revisions', 0)} 段（见 writeback/rewrites.json 中 polish_only 条目）。")
    md.append(f"\n终检：ok={verify.get('ok')}；accept_view_mismatch={len(verify.get('accept_view_mismatch') or [])}；reject_view_mismatch={len(verify.get('reject_view_mismatch') or [])}；numeric_extra={json.dumps(verify.get('numeric_extra', []), ensure_ascii=False)}。\n")
    md.append("\n## " + ("六、旧 42 条检查结论" if cfg.get("legacy_findings") else "六、确定性直出结论（未提供旧 42 条结论）") + "\n")
    md.append("| 类别 | ID | 要求 | 判定 | 问题数 |\n|---|---|---|---|---|")
    for cat, r in results:
        md.append("| " + " | ".join([str(cat), str(r.get("id")), str(r.get("name")), str(r.get("verdict")), str(len(r.get("issues") or []))]) + " |")
    md.append("\n结论全文见 `findings.json` 与 `校审报告.html` 的“旧 42 条检查结论”折叠区。\n")
    md.extend(open_md)
    md.append("\n## 七、质量门禁与写回终检\n")
    if gate:
        for ck in gate.get("checks", []) or []:
            md.append(f"- [{ck.get('status')}] {ck.get('name')}：{str(ck.get('detail', '')).replace(chr(10), ' ')}")
    else:
        md.append("未找到 gate/gate_report.json。")
    md.append("\n## 八、产物\n")
    for rel, desc in artifacts:
        md.append(f"- `{rel}` — {desc}")
    (out_dir / "校审报告.md").write_text("\n".join(md) + "\n", encoding="utf-8")

    print(f"[build_report] 校审报告.html ({len(html_doc)/1024:.0f} KB) / 校审报告.md -> {out_dir}")
    print(f"[build_report] issues={len(issues)} facts={len(facts)} calc={len(calc)} gate={'PASS' if gate_ok else ('FAIL' if gate else 'N/A')}")


if __name__ == "__main__":
    main()
