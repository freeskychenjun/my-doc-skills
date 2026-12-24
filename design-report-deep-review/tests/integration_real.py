# -*- coding: utf-8 -*-
"""真实源稿集成套件（显式运行，不属于默认单测）。

默认单测 `python -X utf8 -m unittest discover -s tests -p "test_*.py"` 只依赖仓库内的小样本与临时目录，
在没有历史运行目录的机器上也能跑。这里放必须用真实报告才能验证的断言。它们原先在 tests/test_rework.py
里直接读 `_run/anhui-rework`、`_run/qixing-rework` 两个历史运行目录：新机器没有这两个目录就报错，
分不清是环境缺件还是逻辑回退。现在改为先检查源稿在不在，再在独立目录里重跑流水线生成本轮结果，然后断言。
断言逐条从原测试迁入，没有删减；对照表见 tests/SELF_TEST.md。

用法（在 skill 根目录）：
    python -X utf8 tests/integration_real.py --anhui-docx "<安徽源docx>" --qixing-docx "<七星源docx>"
    python -X utf8 tests/integration_real.py --list            # 只列用例，不执行
    python -X utf8 tests/integration_real.py --require-all     # 完整验收：缺件或不通过都返回非零

* 源稿路径也可用环境变量 DRDR_ANHUI_DOCX / DRDR_QIXING_DOCX 给出；都不给时按默认位置查找。
* 本轮结果写 --out-root（默认 _run/_integration/<样例>），只清理带标记的、本套件自己建的目录；
  不读、不写任何历史运行目录；源稿只读；不改金标准。
* 缺件：列出缺失路径，对应用例逐条报“未验证”（不算通过、也不算跳过），默认退出码 0；
  加 --require-all（请求完整验收）时返回 2。任一用例失败或出错返回 1，全部通过返回 0。
* 山许只有冻结产物、没有源 docx，不在这里：产物级回归仍是 `python tests/shanxu_product_regression.py`。
"""
from __future__ import annotations

import argparse
import copy
import json
import os
import shutil
import subprocess
import sys
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for _d in ("scripts/issues", "scripts/calc", "scripts/evidence"):
    sys.path.insert(0, str(ROOT / _d))

GOLDEN_ANHUI = "tests/golden/anhui"
LEGACY_ANHUI = "tests/golden/anhui/findings_golden.json"
SCRATCH_MARK = ".integration-scratch"      # 只有带这个标记的目录才是本套件自己建的，才可以清理后重建
HISTORICAL = {"anhui": "_run/anhui-rework", "qixing": "_run/qixing-rework"}   # 断言原先读的历史目录（已不再读）
MARK_TEXT = "integration_real.py 的临时结果目录，可随时删除\n"

SAMPLES = {
    "anhui": {"label": "安徽两湖", "env": "DRDR_ANHUI_DOCX",
              "default": r"D:\Claude Code\报告智能检查skill\安徽两湖涝区项建第2、3、5章.docx",
              "cmd": ["--golden", GOLDEN_ANHUI, "--legacy-findings", LEGACY_ANHUI, "--polish", "yes"]},
    "qixing": {"label": "七星水库", "env": "DRDR_QIXING_DOCX",
               "default": str(ROOT / "测试报告" / "0七星水库放空评估报告（审定稿）.docx"),
               "cmd": ["--polish", "yes"]},
}
PASS, FAIL, ERROR, UNVERIFIED = "PASS", "FAIL", "ERROR", "未验证"


class Abort(RuntimeError):
    """结果目录无法准备（不是本套件建的目录，拒绝清理）。"""


def load(p: Path):
    return json.loads(Path(p).read_text(encoding="utf-8"))


def expect(cond, msg):
    if not cond:
        raise AssertionError(msg)


# ---------------------------------------------------------------- 安徽：数字三检验（原 NumericGuardTests）
def anhui_four_candidates(run: Path, scratch: Path):
    issues = load(run / "issues.json")
    guard_issues = [x for x in issues if (x.get("numeric_guard") or {}).get("downgraded_from") == "revise"]
    expect({x["id"] for x in guard_issues} == {"I0237", "I0241", "I0242", "I0243"},
           f"降级候选应为 I0237/I0241/I0242/I0243，实际 {sorted(x['id'] for x in guard_issues)}")
    expect(sum(1 for x in issues if x.get("fix") == "revise") == 0, "安徽不应有任何 fix=revise")
    for it in guard_issues:
        expect(it["fix"] == "comment", f"{it['id']} 应为 comment")
        expect(it["numeric_guard"]["passed"] is False and it["revision"]["guard"]["passed"] is False,
               f"{it['id']} 三检验不应通过")
        for token in ("改文中值", "改输入A", "改输入B"):
            expect(token in it["suggest"], f"{it['id']} 的 suggest 缺“{token}”")
    report = load(run / "numeric_guard_report.json")
    expect((report["evaluated"], report["passed"], report["downgraded"]) == (4, 0, 4),
           f"numeric_guard_report 应为 evaluated4/passed0/downgraded4，"
           f"实际 {report['evaluated']}/{report['passed']}/{report['downgraded']}")


def anhui_fact_majority_100_to_127(run: Path, scratch: Path):
    it = next(x for x in load(run / "issues.json") if x["id"] == "I0237")
    checks = it["numeric_guard"]["checks"]
    expect(checks["unique"]["passed"] is True, "I0237 ① 唯一性应通过")
    expect(checks["plausibility"]["passed"] is False, "I0237 ② 合理性区间应不过")
    expect(checks["no_new_conflict"]["passed"] is True, "I0237 ③ 无新矛盾应通过")
    expect("没有明确合理性区间来源" in checks["plausibility"]["reason"], "I0237 ② 的理由应写明无明确区间来源")


def anhui_gate_recheck(run: Path, scratch: Path):
    import numeric_guard
    issues = load(run / "issues.json")
    doc = load(run / "extract" / "doc.json")
    errors, evidence = numeric_guard.verify_guard(issues, doc, "hydro")
    expect(errors == [], f"门禁独立复算应无错误：{errors[:3]}")
    expect(evidence["revise_checked"] == 0, "应没有 fix=revise 条目")
    expect(evidence["downgraded_comments"] == 4, f"降级批注应为 4，实际 {evidence['downgraded_comments']}")
    # 门禁不能只信任 issue 自述：把降级项强改回 revise，必须被独立复算拦下。
    bad = copy.deepcopy(issues)
    target = next(x for x in bad if x["id"] == "I0241")
    target["fix"] = "revise"
    errors2, _ = numeric_guard.verify_guard(bad, doc, "hydro")
    expect(bool(errors2), "强改 I0241 为 revise 应被拦下")
    expect(any("无法唯一判定错数" in e for e in errors2), f"应报“无法唯一判定错数”：{errors2}")


def anhui_gate_seven_checks(run: Path, scratch: Path):
    gate = load(run / "gate" / "gate_report.json")
    expect(gate["passed"] is True, "安徽门禁应 PASS")
    ids = {c["id"] for c in gate["checks"]}
    for need in ("legacy_five", "artifacts", "quotes", "number_revision",
                 "revision_semantic_guard", "deep_snapshot", "legacy_issues_preserved"):
        expect(need in ids, f"门禁缺检查项 {need}：{sorted(ids)}")


# ---------------------------------------------------------------- 安徽：整章切分（原 SplitChaptersTests）
def anhui_split_chapters(run: Path, scratch: Path):
    import split_chapters
    doc = load(run / "extract" / "doc.json")
    blocks = split_chapters.split_document(doc)
    v = split_chapters.validate_blocks(doc, blocks)
    expect(v["ok"], f"切章质检不过：{v['errors'][:3]}")
    expect(v["blocks"] >= 2, f"块数应 ≥2，实际 {v['blocks']}")
    expect(v["max_paragraphs"] <= 400, f"最大块段数 {v['max_paragraphs']} > 400")
    expect(v["max_bytes"] <= 120 * 1024, f"最大块字节 {v['max_bytes']} > 122880")
    expect(v["paragraphs"] == len(doc["paragraphs"]), "覆盖段数与 doc.json 不一致")
    expect(v["tables_covered"] + v["tables_orphan"] == len(doc["tables"]), "表格覆盖数与 doc.json 不一致")


# ---------------------------------------------------------------- 安徽：模型候选回扫（原 FactCandidateTests 第一条）
def anhui_fact_candidates(run: Path, scratch: Path):
    doc = load(run / "extract" / "doc.json")
    target = "安徽省淮南两湖区排涝工程"
    para = next(p for p in doc["paragraphs"] if target in (p.get("text") or ""))
    before_fact = next(x for x in load(run / "facts.json") if x["key"] == "工程名称")
    dst = scratch / "facts_candidates"
    if dst.exists():
        shutil.rmtree(dst)
    dst.mkdir(parents=True, exist_ok=True)
    # 两遍独立模型候选：pass1/pass2 都命中同一处；第二条引文不存在。
    good = {"field": "工程名称", "loc": para["pid"], "quote": target, "value": target, "unit": ""}
    bad = {"field": "工程名称", "loc": para["pid"], "quote": "不存在的原文", "value": "x", "unit": ""}
    (dst / "pass1_candidates.json").write_text(json.dumps({"candidates": [good, bad]},
                                                          ensure_ascii=False, indent=1), encoding="utf-8")
    (dst / "pass2_candidates.json").write_text(json.dumps({"candidates": [good]},
                                                          ensure_ascii=False, indent=1), encoding="utf-8")
    out = dst / "facts"
    cmd = [sys.executable, "-X", "utf8", str(ROOT / "scripts/facts/facts.py"), "--extract", str(run / "extract"),
           "--pkg", "hydro", "--out", str(out), "--candidates",
           str(dst / "pass1_candidates.json"), str(dst / "pass2_candidates.json")]
    p = subprocess.run(cmd, cwd=str(ROOT), stdin=subprocess.DEVNULL, capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    expect(p.returncode == 0, f"facts.py 退出码 {p.returncode}：{p.stdout[-400:]}{p.stderr[-400:]}")
    log = load(out / "fact_candidate_log.json")
    expect(len(log) == 3, f"候选日志应 3 条，实际 {len(log)}")
    expect([x["accepted"] for x in log] == [True, False, True], f"accepted 应为 [T,F,T]：{log}")
    expect([x["appended"] for x in log] == [False, False, False], f"appended 应全为 False：{log}")
    # 工程名称已由确定性抽取命中；两遍模型候选也不能再把它算一遍。
    expect(log[0]["reason"] == "confirmed_already_present", f"第一条应 confirmed_already_present：{log[0]}")
    expect(log[1]["reason"] == "quote_not_found", f"第二条应 quote_not_found：{log[1]}")
    expect(log[2]["reason"] == "confirmed_already_present", f"第三条应 confirmed_already_present：{log[2]}")
    expect([x["pass"] for x in log] == ["pass1", "pass1", "pass2"], "pass 标记不对")
    facts = load(out / "facts.json")
    expect(len(facts) == 23, f"事实卡应 23 张，实际 {len(facts)}")
    f = next(x for x in facts if x["key"] == "工程名称")
    expect(len(f["mentions"]) == len(before_fact["mentions"]), "模型候选不应增加工程名称的提及数")
    expect(not any(m.get("source") == "model_candidate_confirmed" and m.get("loc") == para["pid"]
                   for m in f["mentions"]), "同一处不应再记一条 model_candidate_confirmed")


# ---------------------------------------------------------------- 安徽：润色写回终检（原 PolishIntegrationTests）
def anhui_polish_verify(run: Path, scratch: Path):
    v = load(run / "writeback" / "verify_report.json")
    expect(v["ok"] is True, "写回终检 ok 应为 true")
    expect(v["revise_issues"] == 0, f"revise_issues 应为 0，实际 {v['revise_issues']}")
    expect(v["polish_revisions"] > 0, "应有润色体例修订")
    expect(v["revisions_written"] == v["expected_revisions_total"], "写入修订数与期望不等")
    expect(v["comments_written"] == v["expected_comments_total"], "写入批注数与期望不等")
    expect(v["accept_view_mismatch_count"] == 0, "接受视图不一致应 0")
    expect(v["reject_view_mismatch_count"] == 0, "拒绝视图不一致应 0")
    expect(v["numeric_extra"] == [], f"记录外数字改动应为空：{v['numeric_extra']}")
    expect(v["zero_new"] == 0, "不应把数字改成 0")


# ---------------------------------------------------------------- 七星：门禁（原 QixingRunTests）
def qixing_gate(run: Path, scratch: Path):
    gate = load(run / "gate" / "gate_report.json")
    expect(gate["passed"] is True, "七星门禁应 PASS")
    ids = {c["id"]: c["status"] for c in gate["checks"]}
    expect(ids.get("legacy_five") == "N/A", f"七星没有金标准，legacy_five 应为 N/A：{ids.get('legacy_five')}")
    expect(ids.get("quotes") == "PASS", f"quotes 应 PASS：{ids.get('quotes')}")
    expect(ids.get("revision_semantic_guard") == "PASS",
           f"revision_semantic_guard 应 PASS：{ids.get('revision_semantic_guard')}")
    expect(load(run / "run_config.json")["exit_code"] == 0, "run_config.exit_code 应为 0")


# 名称保留原“测试类.方法名”，便于与迁移前的 tests/test_rework.py 逐条对照
PIPELINE_EXIT = "pipeline.run_py_exit_code"      # 伪用例：本轮流水线的退出码（0 以外记为错误）
CASES = [
    ("anhui", "NumericGuardTests.test_four_number_candidates_downgraded_not_revised", anhui_four_candidates),
    ("anhui", "NumericGuardTests.test_fact_majority_100_to_127_fails_only_plausibility", anhui_fact_majority_100_to_127),
    ("anhui", "NumericGuardTests.test_independent_gate_recheck_passes_and_rejects_forced_revise", anhui_gate_recheck),
    ("anhui", "NumericGuardTests.test_gate_report_has_all_seven_checks", anhui_gate_seven_checks),
    ("anhui", "SplitChaptersTests.test_anhui_blocks_cover_and_respect_limits", anhui_split_chapters),
    ("anhui", "FactCandidateTests.test_model_candidate_rescan_accepts_only_verbatim_quote_and_does_not_double_count",
     anhui_fact_candidates),
    ("anhui", "PolishIntegrationTests.test_polish_revisions_and_comments_are_verified_in_docx", anhui_polish_verify),
    ("qixing", "QixingRunTests.test_qixing_rework_gate_passed", qixing_gate),
]


def find_source(sample: str, cli: str) -> tuple[str, str]:
    """源稿路径的来源：命令行 > 环境变量 > 默认位置。"""
    env = os.environ.get(SAMPLES[sample]["env"], "").strip()
    if cli:
        return cli, f"--{sample}-docx"
    if env:
        return env, SAMPLES[sample]["env"]
    return SAMPLES[sample]["default"], "默认位置"


def prepare_dir(path: Path) -> None:
    """建（或重建）本套件自己的目录；不是本套件建的既有目录不清理。"""
    if path.exists():
        if not (path / SCRATCH_MARK).is_file():
            raise Abort(f"{path} 已存在，且不是本套件建的目录（没有 {SCRATCH_MARK} 标记）。"
                        f"为避免误删，请换一个 --out-root，或自行确认后移走该目录。")
        shutil.rmtree(path)
    path.mkdir(parents=True)
    (path / SCRATCH_MARK).write_text(MARK_TEXT, encoding="utf-8")


def run_pipeline(sample: str, docx: str, out_dir: Path, console_log: Path) -> tuple[int, float]:
    prepare_dir(out_dir)
    cmd = [sys.executable, "-X", "utf8", str(ROOT / "scripts" / "run.py"), docx,
           "--out", str(out_dir), "--yes", *SAMPLES[sample]["cmd"]]
    t0 = time.time()
    with open(console_log, "w", encoding="utf-8", errors="replace") as fh:
        p = subprocess.run(cmd, cwd=str(ROOT), stdin=subprocess.DEVNULL, stdout=fh, stderr=subprocess.STDOUT)
    return p.returncode, time.time() - t0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="真实源稿集成套件（显式运行；不属于默认单测）")
    ap.add_argument("--anhui-docx", default="", help="安徽两湖源 docx（也可用环境变量 DRDR_ANHUI_DOCX）")
    ap.add_argument("--qixing-docx", default="", help="七星水库源 docx（也可用环境变量 DRDR_QIXING_DOCX）")
    ap.add_argument("--out-root", default=str(ROOT / "_run" / "_integration"),
                    help="本轮结果的独立目录（默认 _run/_integration；只清理带标记的本套件目录）")
    ap.add_argument("--require-all", action="store_true",
                    help="请求完整验收：缺源稿返回 2，任一用例失败或出错返回 1")
    ap.add_argument("--list", action="store_true", help="只列出集成用例与来源，不执行")
    a = ap.parse_args(argv)
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

    if a.list:
        print("集成用例（显式运行；断言从 tests/test_rework.py 原样迁入）：")
        for sample, name, _ in CASES:
            print(f"  {SAMPLES[sample]['label']}  {name}")
        print(f"共 {len(CASES)} 条。执行：python -X utf8 tests/integration_real.py [--anhui-docx …] [--qixing-docx …]")
        return 0

    cli_paths = {"anhui": a.anhui_docx.strip(), "qixing": a.qixing_docx.strip()}
    print("=" * 78)
    print(" 真实源稿集成套件（显式运行；不属于默认单测）")
    print("=" * 78)
    print("源稿：")
    sources, absent = {}, set()
    for sample in SAMPLES:
        raw, origin = find_source(sample, cli_paths[sample])
        path = Path(raw)
        if path.is_file():
            sources[sample] = str(path)
            print(f"  [有]   {SAMPLES[sample]['label']}  {path}  （{origin}）")
        else:
            absent.add(sample)
            print(f"  [缺件] {SAMPLES[sample]['label']}  {path}  （{origin}，不存在）")
    if absent:
        n = sum(1 for s, _, _ in CASES if s in absent)
        print(f"  → {len(absent)} 份源稿缺失，对应 {n} 条用例“未验证”（不算通过、也不算跳过）。"
              "补齐后重跑，或用 --anhui-docx / --qixing-docx"
              "（环境变量 DRDR_ANHUI_DOCX / DRDR_QIXING_DOCX）指定路径。")
    else:
        print("  → 两份源稿都在；下面在独立目录重跑流水线，只断言本轮结果，不读历史运行目录"
              f"（原先直接读 {HISTORICAL['anhui']}、{HISTORICAL['qixing']}）。")

    out_root = Path(a.out_root).resolve()
    results = []          # (sample, name, status, detail)
    runs = {}             # sample -> 本轮运行目录
    if sources:
        print("流水线：")
    for sample in SAMPLES:
        if sample not in sources:
            continue
        out_dir = out_root / sample
        try:
            rc, secs = run_pipeline(sample, sources[sample], out_dir, out_root / f"{sample}.console.log")
        except Abort as e:
            print(f"  [中止] {SAMPLES[sample]['label']}  {e}")
            results += [(s, name, ERROR, "本轮结果目录无法准备") for s, name, _ in CASES if s == sample]
            continue
        try:
            rel = out_dir.relative_to(ROOT).as_posix()
        except ValueError:
            rel = str(out_dir)
        verdict = "退出码 0" if rc == 0 else f"退出码 {rc}（控制台输出见 {out_root / (sample + '.console.log')}）"
        print(f"  {SAMPLES[sample]['label']} → {rel}   {verdict}，{secs:.1f} 秒")
        runs[sample] = out_dir
        if rc != 0:
            # 退出码非零不等于每条断言都不成立：单列退出码，下面仍逐条断言本轮产物，定位到具体是哪一项不过
            results.append((sample, PIPELINE_EXIT, ERROR, f"流水线{verdict}"))

    todo = list(CASES)
    runnable = [(s, name, fn) for s, name, fn in todo if s in runs]
    if todo:
        print("用例（断言从 tests/test_rework.py 原样迁入）：")
    scratch = None
    if runnable:                                      # 没有可执行的用例就不建临时目录
        scratch = out_root / "_scratch"
        try:
            prepare_dir(scratch)
        except Abort:                                 # 临时目录不是本套件建的：换一个，不动它
            scratch = out_root / f"_scratch-{time.time_ns()}"
            prepare_dir(scratch)
    for sample, name, fn in todo:
        if sample not in runs:
            results.append((sample, name, UNVERIFIED, "缺源稿，未执行"))
            continue
        try:
            fn(runs[sample], scratch)
            results.append((sample, name, PASS, ""))
        except AssertionError as e:
            results.append((sample, name, FAIL, str(e)))
        except Exception:                             # noqa: BLE001
            results.append((sample, name, ERROR, traceback.format_exc(limit=3).strip().splitlines()[-1]))
    base = {s: 1000 * i for i, s in enumerate(SAMPLES)}          # 先列该样例的退出码，再按原顺序列用例
    order = {(s, PIPELINE_EXIT): base[s] for s in SAMPLES}
    order.update({(s, n): base[s] + 1 + j for j, (s, n, _) in enumerate(CASES)})
    for sample, name, status, detail in sorted(results, key=lambda r: order[(r[0], r[1])]):
        print(f"  {status:<6} {SAMPLES[sample]['label']}  {name}"
              + (f"\n           └ {detail}" if detail and status != UNVERIFIED else ""))
    tally = {k: sum(1 for r in results if r[2] == k) for k in (PASS, FAIL, ERROR, UNVERIFIED)}
    print("-" * 78)
    print(f"汇总：{len(results)} 条 = 通过 {tally[PASS]} + 失败 {tally[FAIL]} + 错误 {tally[ERROR]} + 未验证 {tally[UNVERIFIED]}"
          + ("；未验证的用例不计为通过" if tally[UNVERIFIED] else ""))
    print("另：山许只有冻结产物、没有源 docx，产物级回归单独跑：python tests/shanxu_product_regression.py")
    if tally[FAIL] or tally[ERROR]:
        return 1
    if tally[UNVERIFIED]:
        return 2 if a.require_all else 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
