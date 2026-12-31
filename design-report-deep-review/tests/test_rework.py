# -*- coding: utf-8 -*-
"""返工 P0/P1/P2 自测（unittest，无额外依赖）——默认套件，不依赖任何历史运行目录。

运行前提：无。只用仓库内的小样本（tests/fixtures）与临时目录（`_run/_selftest/`，可随时删除）；
不读 `_run/<历史运行目录>`、源文档或 findings_golden，也不写金标准。
中间产物只写 `_run/_selftest/`；不改源文档、金标准或 findings_golden。

    python -X utf8 -m unittest discover -s tests -p "test_*.py"     # 默认套件（含本文件）
    python -X utf8 tests/test_rework.py -v

必须用真实源稿才能验证的断言（安徽四条数字候选降级、门禁七项、润色写回终检、1650 段/98 表规模的
整章切分、七星门禁）在显式运行的集成套件 `tests/integration_real.py` 里，断言原样迁入；
迁移对照表见 tests/SELF_TEST.md。这里用合成数据保住同样的逻辑覆盖：
数字三检验（允许修订 / 降级批注 / 强改被门禁拦下）、长章切分与边界覆盖、候选逐字回扫与重复证据去重。
"""
from __future__ import annotations

import copy
import json
import os
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SELFTEST = ROOT / "_run" / "_selftest"
sys.path.insert(0, str(ROOT / "scripts" / "issues"))
sys.path.insert(0, str(ROOT / "scripts" / "calc"))
sys.path.insert(0, str(ROOT / "scripts" / "evidence"))


def load(p: Path):
    return json.loads(Path(p).read_text(encoding="utf-8"))


def env():
    e = dict(os.environ)
    e["PYTHONUTF8"] = "1"
    e["PYTHONIOENCODING"] = "utf-8"
    return e


def run_py(args):
    return subprocess.run([sys.executable, "-X", "utf8", *map(str, args)], cwd=str(ROOT),
                          capture_output=True, text=True, encoding="utf-8", errors="replace", env=env())


def _fresh(path: Path) -> Path:
    """临时目录：先清掉上一次的产物，避免读到旧结果。"""
    if path.exists():
        shutil.rmtree(path)
    path.mkdir(parents=True, exist_ok=True)
    return path


def _para(pid, text):
    return {"pid": pid, "ix": int(pid[1:]), "kind": "body", "section": "", "text": text}


def _modulus_issue(pid, text, before, after, expected, q, a):
    """排涝模数复核候选（q = Q / A）：文中值 before，复算值 after。"""
    return {
        "id": "I0001", "pkg": "hydro", "req": "calc_drainage_modulus", "req_name": "排涝模数复核",
        "sev": "B", "evi": "E1", "loc": [pid], "quote": f"排涝模数{before}m3/s/km2",
        "detail": f"复算 {expected}", "suggest": "", "fix": "revise", "source": "calc",
        "revision": {"para": pid, "para_index": int(pid[1:]), "before": before, "after": after,
                     "new_para_text": text.replace(f"排涝模数{before}m3/s/km2", f"排涝模数{after}m3/s/km2"),
                     "basis": {"type": "calc", "rule": "drainage_modulus", "unit": "m3/s/km2",
                               "stated": float(before), "expected": expected, "formula": "q = Q / A",
                               "expression": "Q ÷ A",
                               "inputs": [{"name": "Q", "value": q, "unit": "m3/s", "loc": pid},
                                          {"name": "A", "value": a, "unit": "km2", "loc": pid}]}}}


# 复算值 0.75 在别处有同值佐证（P0001），且落在 ci_drainage_001 的“10 年一遇农田 0.70～0.90”区间内。
_ELSWHERE = "本排涝区排涝标准为10年一遇，农田排涝模数按0.75m3/s/km2复核。"
_ISSUE_TEXT = "乙站排涝标准为10年一遇，农田抽排流量15m3/s，排涝面积20km2，排涝模数0.5m3/s/km2。"
_RESIDUAL_TEXT = "丙站排涝标准为10年一遇，农田抽排流量10m3/s，排涝面积20km2，排涝模数0.5m3/s/km2。"
_THREE_OPTIONS = ("改文中值", "改输入A", "改输入B")


class NumericGuardTests(unittest.TestCase):
    """合成可判定的数字候选：三检验全过才保留 revise；任一不过降级批注并给三种修法；
    门禁独立复算（只信 doc.json 原文）会把强改回 revise 的条目拦下。"""

    def test_decidable_candidate_keeps_revise_and_passes_gate_recheck(self):
        import numeric_guard
        doc = {"paragraphs": [_para("P0001", _ELSWHERE), _para("P0002", _ISSUE_TEXT)], "tables": []}
        issue = _modulus_issue("P0002", _ISSUE_TEXT, "0.5", "0.75", 0.75, 15, 20)
        report = numeric_guard.apply_guard([issue], doc)
        self.assertEqual((report["evaluated"], report["passed"], report["downgraded"]), (1, 1, 0), report)
        self.assertEqual(issue["fix"], "revise")
        checks = issue["numeric_guard"]["checks"]
        for name in ("unique", "plausibility", "no_new_conflict"):
            self.assertTrue(checks[name]["passed"], (name, checks[name]["reason"]))
        self.assertTrue(issue["revision"]["guard"]["passed"])
        errors, evidence = numeric_guard.verify_guard([issue], doc, "hydro")
        self.assertEqual(errors, [])
        self.assertEqual(evidence["revise_checked"], 1)
        self.assertEqual(evidence["downgraded_comments"], 0)

    def test_residual_same_value_downgrades_to_comment_with_three_options(self):
        import numeric_guard
        # 丙站还写着同一个错值：改了乙站会与丙站矛盾，③ 修订后无新矛盾不过
        doc = {"paragraphs": [_para("P0001", _ELSWHERE), _para("P0002", _ISSUE_TEXT),
                              _para("P0003", _RESIDUAL_TEXT)], "tables": []}
        issue = _modulus_issue("P0002", _ISSUE_TEXT, "0.5", "0.75", 0.75, 15, 20)
        report = numeric_guard.apply_guard([issue], doc)
        self.assertEqual((report["evaluated"], report["passed"], report["downgraded"]), (1, 0, 1), report)
        self.assertEqual(issue["fix"], "comment")
        self.assertFalse(issue["numeric_guard"]["passed"])
        self.assertFalse(issue["revision"]["guard"]["passed"])
        self.assertEqual(issue["numeric_guard"]["downgraded_from"], "revise")
        checks = issue["numeric_guard"]["checks"]
        self.assertTrue(checks["unique"]["passed"])
        self.assertTrue(checks["plausibility"]["passed"])
        self.assertFalse(checks["no_new_conflict"]["passed"])
        self.assertEqual([str(x["loc"]) for x in checks["no_new_conflict"]["same_value_remaining"]], ["P0003"])
        for token in _THREE_OPTIONS:
            self.assertIn(token, issue["suggest"], token)

    def test_unsupported_recalc_value_cannot_be_uniquely_decided(self):
        import numeric_guard
        # 复算值 1.2 在文档别处没有同值，公式输入也没有别处佐证，且超出 10 年一遇农田区间：①② 都不过
        text = "丁站排涝标准为10年一遇，农田抽排流量24m3/s，排涝面积20km2，排涝模数0.5m3/s/km2。"
        doc = {"paragraphs": [_para("P0001", text)], "tables": []}
        issue = _modulus_issue("P0001", text, "0.5", "1.2", 1.2, 24, 20)
        report = numeric_guard.apply_guard([issue], doc)
        self.assertEqual((report["evaluated"], report["passed"], report["downgraded"]), (1, 0, 1), report)
        self.assertEqual(issue["fix"], "comment")
        checks = issue["numeric_guard"]["checks"]
        self.assertFalse(checks["unique"]["passed"])
        self.assertIn("复算值 1.2 在文档别处无同值佐证", checks["unique"]["reason"])
        self.assertFalse(checks["plausibility"]["passed"])
        self.assertIn("不在 ci_drainage_001 的 10 年一遇农田 区间", checks["plausibility"]["reason"])
        for token in _THREE_OPTIONS:
            self.assertIn(token, issue["suggest"], token)

    def test_gate_recheck_rejects_forced_revise(self):
        import numeric_guard
        # 降级项（③ 不过）：强改回 revise 必须被独立复算拦下
        doc = {"paragraphs": [_para("P0001", _ELSWHERE), _para("P0002", _ISSUE_TEXT),
                              _para("P0003", _RESIDUAL_TEXT)], "tables": []}
        residual = _modulus_issue("P0002", _ISSUE_TEXT, "0.5", "0.75", 0.75, 15, 20)
        numeric_guard.apply_guard([residual], doc)
        forced = copy.deepcopy(residual)
        forced["fix"] = "revise"
        errors, _ = numeric_guard.verify_guard([forced], doc, "hydro")
        self.assertTrue(errors)
        self.assertTrue(any("出现新矛盾" in e for e in errors), errors)
        # 门禁不能只信任 issue 自述：把自报 passed 的护杠结果也一并改成通过，仍然按原文重算拦下
        forced["numeric_guard"]["passed"] = True
        forced["revision"]["guard"]["passed"] = True
        errors2, _ = numeric_guard.verify_guard([forced], doc, "hydro")
        self.assertTrue(any("出现新矛盾" in e for e in errors2), errors2)
        # 唯一性不过的条目强改回 revise：报“无法唯一判定错数”
        text = "丁站排涝标准为10年一遇，农田抽排流量24m3/s，排涝面积20km2，排涝模数0.5m3/s/km2。"
        doc2 = {"paragraphs": [_para("P0001", text)], "tables": []}
        undecided = _modulus_issue("P0001", text, "0.5", "1.2", 1.2, 24, 20)
        numeric_guard.apply_guard([undecided], doc2)
        forced2 = copy.deepcopy(undecided)
        forced2["fix"] = "revise"
        errors3, _ = numeric_guard.verify_guard([forced2], doc2, "hydro")
        self.assertTrue(any("无法唯一判定错数" in e for e in errors3), errors3)

    def test_fact_majority_without_plausibility_source_is_downgraded(self):
        import numeric_guard
        import facts as facts_mod
        # 事实多数派（127 万亩 2 处对 100 万亩 1 处）：① 过、③ 过，但事实多数派没有明确合理性区间来源，② 不过
        doc = {"paragraphs": [
            _para("P0001", "两湖耕地面积127万亩，其中圩内耕地80万亩。"),
            _para("P0002", "两湖耕地面积为127万亩，占涝区总面积的六成。"),
            _para("P0003", "两湖耕地面积100万亩，涉及人口46.5万人。"),
        ], "tables": []}
        spec = facts_mod.load_spec("hydro")
        spec["_area"] = "两湖"
        fact = next(x for x in facts_mod.build_facts(facts_mod.extract_mentions(doc, spec), spec)[0]
                    if x["key"] == "耕地面积")
        self.assertEqual(fact["status"], "conflict_majority")
        majority = next(c for c in fact["clusters"] if c["value"] == 127.0)
        minority = next(c for c in fact["clusters"] if c["value"] == 100.0)
        issue = {
            "id": "I0002", "pkg": "hydro", "req": "facts", "req_name": "耕地面积", "sev": "B", "evi": "E1",
            "loc": minority["locs"], "quote": "两湖耕地面积100万亩", "detail": "与多数表述不一致", "suggest": "",
            "fix": "revise", "source": "facts",
            "revision": {"para": minority["locs"][0], "para_index": 2, "before": "100", "after": "127",
                         "new_para_text": "两湖耕地面积127万亩，涉及人口46.5万人。",
                         "basis": {"type": "fact_majority", "fact": "耕地面积", "unit": "万亩", "stated": 100,
                                   "majority": 127.0, "majority_count": majority["count"],
                                   "total": fact["mention_count"], "support_locs": majority["locs"],
                                   "clusters": fact["clusters"]}}}
        report = numeric_guard.apply_guard([issue], doc, pkg="hydro", area="两湖")
        self.assertEqual((report["evaluated"], report["passed"], report["downgraded"]), (1, 0, 1), report)
        self.assertEqual(issue["fix"], "comment")
        checks = issue["numeric_guard"]["checks"]
        self.assertTrue(checks["unique"]["passed"])
        self.assertFalse(checks["plausibility"]["passed"])
        self.assertIn("没有明确合理性区间来源", checks["plausibility"]["reason"])
        self.assertTrue(checks["no_new_conflict"]["passed"])
        for token in _THREE_OPTIONS:
            self.assertIn(token, issue["suggest"], token)
        forced = copy.deepcopy(issue)
        forced["fix"] = "revise"
        errors, _ = numeric_guard.verify_guard([forced], doc, pkg="hydro", area="两湖")
        self.assertTrue(any("复算值不在明确合理性区间" in e for e in errors), errors)


class FormulaLibTests(unittest.TestCase):
    def test_required_formula_family(self):
        from formula_lib import evaluate_proposition
        props = [
            {"formula": "drainage_discharge", "inputs": {"q": 0.5, "F": 10}, "stated": 5, "stated_unit": "m3/s"},
            {"formula": "W=Q*T", "inputs": {"Q": 100, "T": 24}, "stated": 864, "stated_unit": "万m³"},
            {"formula": "R=W/F", "inputs": {"W": 1e8, "F": 100}, "stated": 1000, "stated_unit": "mm"},
            {"formula": "α=R/P", "inputs": {"R": 300, "P": 600}, "stated": 0.5, "stated_unit": "1"},
            {"formula": "Q/F", "inputs": {"Q": 100, "F": 50}, "stated": 2, "stated_unit": "m3/s/km2"},
            {"formula": "P=1/T", "inputs": {"T": 50}, "stated": 2, "stated_unit": "%"},
            {"formula": "unit_conversion", "inputs": {"value": 1.5}, "from_unit": "km2", "to_unit": "万亩",
             "stated": 0.225, "stated_unit": "万亩"},
            {"formula": "share", "inputs": {"x": 10, "total": 40}, "stated": 25, "stated_unit": "%"},
            {"formula": "component_sum", "inputs": {"A": 2, "B": 3}, "stated": 5, "stated_unit": "km2"},
        ]
        for p in props:
            with self.subTest(formula=p["formula"]):
                r = evaluate_proposition(p)
                self.assertEqual(r["status"], "pass", r.get("detail") or r.get("error"))
        self.assertEqual(evaluate_proposition(props[1])["expected"], 864.0)

    def test_custom_expression_evaluated_by_script(self):
        from formula_lib import evaluate_proposition
        r = evaluate_proposition({"expr": "(W-V)/8.64", "inputs": {"W": 153, "V": 48},
                                  "stated": 12.2, "stated_unit": "m3/s",
                                  "quote": "确定姚家湖排涝站重建设计抽排流量为12.2m3/s", "loc": "P0580"})
        self.assertEqual(r["status"], "pass")
        self.assertAlmostEqual(r["expected"], 153 / 8.64 - 48 / 8.64, places=6)
        self.assertEqual(r["evidence_label"], "E1-自定义")

    def test_unsafe_expression_rejected(self):
        from formula_lib import safe_eval, SafeExprError
        with self.assertRaises(SafeExprError) as cm:
            safe_eval('__import__("os").system("echo PWN")', {})
        self.assertIn("不支持的语法节点", str(cm.exception))
        # 幂已开放给受限场景（泄流公式 Q∝H^1.5）：只认非负底数、|指数|≤10
        self.assertEqual(safe_eval("2 ** 8", {}), 256)
        self.assertAlmostEqual(safe_eval("H^1.5", {"H": 4}), 8)
        for bad, vars_ in (("2 ** 800", {}), ("(-2) ** 1.5", {}), ("2 ** H", {"H": 50})):
            with self.assertRaises(SafeExprError):
                safe_eval(bad, vars_)


class SemanticCollectorTests(unittest.TestCase):
    def test_probe_fixture(self):
        src = ROOT / "tests" / "fixtures" / "semantic_probe_inputs"
        dst = SELFTEST / "semantic"
        if dst.exists():
            shutil.rmtree(dst)
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(src, dst)
        p = run_py([ROOT / "scripts/issues/semantic_collect.py", "--run", dst])
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        rep = load(dst / "semantic_report.json")
        self.assertEqual(rep["counts"], {"candidates": 9, "accepted": 2, "suggestions": 7, "supplements": 0,
                                         "replaced_previous_semantic": 0, "strong_results": 0,
                                         "fact_review_fields": 0, "merged_duplicates": 0,
                                         "accepted_after_dedup": 2})
        # 低置信候选不再在第一道门被打成 low_confidence：没经 S5 复核的如实记 pending_s5
        self.assertEqual(rep["by_status"], {"accepted": 2, "duplicate": 1, "invalid": 1,
                                            "pass_conflict": 2, "rejected_by_s6": 1, "pending_s5": 2})
        issues = load(dst / "issues.json")
        self.assertEqual(len(issues), 3)  # I0001 base + two accepted semantic comments
        sem = [x for x in issues if x.get("source") == "semantic"]
        self.assertEqual({x["id"] for x in sem}, {"I0002", "I0003"})
        for x in sem:
            self.assertEqual(x["fix"], "comment")
            self.assertIn("candidate_key", x["semantic"])
            self.assertTrue(any(tok in x["quote"] for tok in ("排涝面积 21 km²", "总工期24个月")))
            # 证据等级不采信候选自报：一律 E4（T#5 自报 E3）
            self.assertEqual(x["evi"], "E4")
        sug = load(dst / "suggestions.json")
        self.assertEqual(len(sug), 7)
        # 低置信候选没经 S5 复核的也记 pending_s5，所以按原因文本找“只有一遍判定”那一条
        single = [s for s in sug if s["status"] == "pending_s5" and "只有一遍判定" in s["reason"]]
        self.assertEqual(len(single), 1)
        self.assertIn("只有一遍判定", single[0]["reason"])

    def test_special_schemas_are_collected_not_dropped(self):
        """s4_calc_review / s4_strong_articles / s4_fact_review 三种输出必须被识别，
        不能像 2026-12-19 代码审查 P0-3 那样被静默丢弃。"""
        src = ROOT / "tests" / "fixtures" / "semantic_probe_inputs"
        dst = SELFTEST / "semantic_schema"
        if dst.exists():
            shutil.rmtree(dst)
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(src, dst)
        out = dst / "tasks" / "out"
        (out / "S4-calc.json").write_text(json.dumps(
            {"task_id": "S4-calc", "rows": [{"id": "C0001", "verdict": "计算错误", "recalc": "5 ÷ 21 = 0.238",
                                             "suggest_fix": "comment", "note": "文中 0.33 与输入不符"}]},
            ensure_ascii=False, indent=1), encoding="utf-8")
        (out / "S4-strong-articles.json").write_text(json.dumps(
            {"task_id": "S4-strong-articles", "results": [
                {"id": "mp_001", "verdict": "部分符合", "loc": "P0001", "quote": "排涝面积 21 km²",
                 "conclusion": "缺少合理性论证", "suggest": "补充对比分析"},
                {"id": "mp_002", "verdict": "符合", "loc": "P0002", "quote": "总工期24个月",
                 "conclusion": "已论证", "suggest": ""}]},
            ensure_ascii=False, indent=1), encoding="utf-8")
        (out / "S4-facts.json").write_text(json.dumps(
            {"task_id": "S4-facts", "fields": [{"key": "工程总投资", "judgement": "口径不同",
                                                "recommend_fix": "comment", "rationale": "两处口径不同",
                                                "evidence_locs": ["P0002"]}]},
            ensure_ascii=False, indent=1), encoding="utf-8")
        (out / "S4-mystery.json").write_text(json.dumps({"task_id": "S4-mystery", "foo": 1},
                                                        ensure_ascii=False), encoding="utf-8")
        (out / "S4-broken.json").write_text("{not json", encoding="utf-8")
        p = run_py([ROOT / "scripts/issues/semantic_collect.py", "--run", dst])
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        rep = load(dst / "semantic_report.json")
        self.assertIn("S4-calc.json", rep["candidate_files"])
        self.assertIn("S4-strong-articles.json", rep["candidate_files"])
        self.assertIn("S4-facts.json", rep["candidate_files"])
        self.assertEqual([u["file"] for u in rep["unrecognized_schema"]], ["S4-mystery.json"])
        self.assertEqual([e["file"] for e in rep["parse_errors"]], ["S4-broken.json"])
        self.assertEqual(rep["counts"]["strong_results"], 2)
        self.assertEqual(rep["counts"]["fact_review_fields"], 1)
        strong = load(dst / "strong_articles.json")
        self.assertEqual([r["verdict"] for r in strong["groups"][0]["results"]], ["部分符合", "符合"])
        notes = load(dst / "fact_review_notes.json")
        self.assertEqual(notes["notes"][0]["fields"][0]["key"], "工程总投资")


def _synth_doc_for_split():
    """合成一份要切章的文档：带二级标题的短章、超过 400 段的长章（只能按段落边界硬切）、
    段落很少但字节超限的长段落章（只能按字节上限切）、有锚点的表与一张无锚点的孤儿表。"""
    paras, tables = [], []

    def add(kind, text, level=0):
        paras.append({"pid": f"P{len(paras):04d}", "ix": len(paras), "kind": kind,
                      "text": text, "heading_level": level})

    add("heading", "1 概况", 1)
    add("body", "工程概况说明。")
    add("heading", "1.1 基本情况", 2)
    add("body", "水库总库容366万m³。")
    tables.append({"tid": "T001", "caption": "表1 特性表", "para_idx_before": paras[-1]["pid"]})
    add("heading", "2 计算", 1)
    for i in range(450):
        add("body", f"第{i + 1}段计算说明。")
    tables.append({"tid": "T002", "caption": "表2 计算表", "para_idx_before": paras[-1]["pid"]})
    add("heading", "3 长段落", 1)
    for _ in range(30):
        add("body", "很长的一段说明文字。" * 400)      # 每段约 30KB，30 段远超 120KB
    tables.append({"tid": "T003", "caption": "表3 长段落表", "para_idx_before": paras[-1]["pid"]})
    add("heading", "4 结语", 1)
    add("body", "结语。")
    tables.append({"tid": "T004", "caption": "表4 无锚点", "para_idx_before": "P9999"})   # 孤儿表：不参与切分
    return {"paragraphs": paras, "tables": tables}


class SplitChaptersTests(unittest.TestCase):
    def test_long_chapters_split_within_limits_and_cover_every_paragraph_once(self):
        import split_chapters
        doc = _synth_doc_for_split()
        blocks = split_chapters.split_document(doc)
        v = split_chapters.validate_blocks(doc, blocks)
        self.assertTrue(v["ok"], v["errors"])
        self.assertGreaterEqual(v["blocks"], 2)
        self.assertLessEqual(v["max_paragraphs"], 400)
        self.assertLessEqual(v["max_bytes"], 120 * 1024)
        self.assertEqual(v["paragraphs"], len(doc["paragraphs"]))
        self.assertEqual(v["tables_covered"] + v["tables_orphan"], len(doc["tables"]))
        # 边界：从首段到末段每个段落恰好落在一个块里，按原文顺序不重不漏
        covered = [p["pid"] for b in blocks for p in b["paragraphs"]]
        self.assertEqual(covered, [p["pid"] for p in doc["paragraphs"]])
        # 超过 400 段的“2 计算”只能按段落边界硬切成多块，每块都不超限
        hard = [b for b in blocks if b["role"] == "hard-split" and b["heading_path"][0] == "2 计算"]
        self.assertGreaterEqual(len(hard), 2)
        self.assertEqual(sum(b["paragraph_count"] for b in hard), 451)      # 章标题 + 450 段正文
        self.assertTrue(all(b["paragraph_count"] <= 400 for b in hard))
        # “3 长段落”段落很少但字节超限：按字节上限切块，块内段落保持连续
        long_blocks = [b for b in blocks if b["heading_path"][0] == "3 长段落"]
        self.assertGreaterEqual(len(long_blocks), 2)
        self.assertTrue(all(len(json.dumps(b, ensure_ascii=False, indent=1).encode("utf-8")) <= 120 * 1024
                            for b in long_blocks))
        self.assertEqual([b["paragraph_count"] for b in long_blocks],
                         [len(b["paragraphs"]) for b in long_blocks])
        # 表随锚点所在的段落归块；无锚点的表不归任何块
        by_table = {t["tid"]: b["chapter_id"] for b in blocks for t in b["tables"]}
        self.assertEqual(set(by_table), {"T001", "T002", "T003"})
        self.assertEqual(v["tables_orphan"], 1)

    def test_small_document_stays_in_heading_order(self):
        import split_chapters
        doc = {"paragraphs": [
            {"pid": "P0000", "ix": 0, "kind": "heading", "text": "1 概况", "heading_level": 1},
            {"pid": "P0001", "ix": 1, "kind": "body", "text": "概况正文。"},
            {"pid": "P0002", "ix": 2, "kind": "heading", "text": "2 设计", "heading_level": 1},
            {"pid": "P0003", "ix": 3, "kind": "body", "text": "设计正文。"},
        ], "tables": []}
        blocks = split_chapters.split_document(doc)
        v = split_chapters.validate_blocks(doc, blocks)
        self.assertTrue(v["ok"], v["errors"])
        # 顶层章一律先按二级标题切；章下没有二级标题时，章标题到第一个二级标题之间是“章首”块
        self.assertEqual([b["title"] for b in blocks], ["1 概况（章首）", "2 设计（章首）"])
        self.assertEqual([b["heading_path"] for b in blocks], [["1 概况"], ["2 设计"]])
        self.assertEqual([b["range"] for b in blocks], [["P0000", "P0001"], ["P0002", "P0003"]])


class FactCandidateTests(unittest.TestCase):
    def test_model_candidate_rescan_accepts_only_verbatim_quote_and_does_not_double_count(self):
        target = "安徽省淮南两湖区排涝工程"
        base = _fresh(SELFTEST / "facts_candidates")
        ext = base / "extract"
        ext.mkdir()
        (ext / "doc.json").write_text(json.dumps({
            "schema": "dr-dr/doc-model@1",
            "paragraphs": [_para("P0001", "1 项目概况"),
                           _para("P0002", f"{target}位于淮河流域，治理面积781km2。")],
            "tables": [],
        }, ensure_ascii=False, indent=1), encoding="utf-8")
        # 基线：不带模型候选跑一遍，确定性正则已经抽到 P0002 的工程名称
        p = run_py([ROOT / "scripts/facts/facts.py", "--extract", ext, "--pkg", "hydro",
                    "--out", base / "facts_base"])
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        before_fact = next(x for x in load(base / "facts_base" / "facts.json") if x["key"] == "工程名称")
        self.assertIn("P0002", [m["loc"] for m in before_fact["mentions"]])
        # 两遍独立模型候选：pass1/pass2 都命中同一处；第二条引文不存在。
        good = {"field": "工程名称", "loc": "P0002", "quote": target, "value": target, "unit": ""}
        bad = {"field": "工程名称", "loc": "P0002", "quote": "不存在的原文", "value": "x", "unit": ""}
        (base / "pass1_candidates.json").write_text(json.dumps({"candidates": [good, bad]},
                                                               ensure_ascii=False, indent=1), encoding="utf-8")
        (base / "pass2_candidates.json").write_text(json.dumps({"candidates": [good]},
                                                               ensure_ascii=False, indent=1), encoding="utf-8")
        out = base / "facts"
        p = run_py([ROOT / "scripts/facts/facts.py", "--extract", ext, "--pkg", "hydro",
                    "--out", out, "--candidates", base / "pass1_candidates.json", base / "pass2_candidates.json"])
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        log = load(out / "fact_candidate_log.json")
        self.assertEqual(len(log), 3)
        self.assertEqual([x["accepted"] for x in log], [True, False, True])
        self.assertEqual([x["appended"] for x in log], [False, False, False])
        # 工程名称 P0002 已由确定性抽取命中；两遍模型候选也不能再把它算一遍。
        self.assertEqual(log[0]["reason"], "confirmed_already_present")
        self.assertEqual(log[1]["reason"], "quote_not_found")
        self.assertEqual(log[2]["reason"], "confirmed_already_present")
        self.assertEqual([x["pass"] for x in log], ["pass1", "pass1", "pass2"])
        facts = load(out / "facts.json")
        self.assertEqual(len(facts), 23)
        f = next(x for x in facts if x["key"] == "工程名称")
        self.assertEqual(len(f["mentions"]), len(before_fact["mentions"]))
        self.assertFalse(any(m.get("source") == "model_candidate_confirmed" and m.get("loc") == "P0002"
                             for m in f["mentions"]))

    def test_candidate_with_missing_loc_or_value_outside_quote_is_rejected(self):
        quote = "本工程位于新安江右岸支流练江上游"
        base = _fresh(SELFTEST / "facts_bad_candidates")
        ext = base / "extract"
        ext.mkdir()
        (ext / "doc.json").write_text(json.dumps({
            "paragraphs": [_para("P0001", quote)], "tables": []}, ensure_ascii=False), encoding="utf-8")
        cands = [{"field": "位置", "loc": "P9999", "quote": quote, "value": "新安江右岸支流练江上游", "unit": ""},
                 {"field": "位置", "loc": "P0001", "quote": quote, "value": "不在引文里的值", "unit": ""},
                 {"field": "没有这个字段", "loc": "P0001", "quote": quote, "value": "练江上游", "unit": ""}]
        (base / "c.json").write_text(json.dumps({"candidates": cands}, ensure_ascii=False), encoding="utf-8")
        p = run_py([ROOT / "scripts/facts/facts.py", "--extract", ext, "--pkg", "hydro",
                    "--out", base / "facts", "--candidates", base / "c.json"])
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        log = load(base / "facts" / "fact_candidate_log.json")
        self.assertEqual([(x["accepted"], x["reason"]) for x in log],
                         [(False, "loc_not_found"), (False, "value_not_in_quote"), (False, "unknown_field")])
        self.assertFalse(any(m.get("source") == "model_candidate_confirmed"
                             for f in load(base / "facts" / "facts.json") for m in f["mentions"]))

    def test_two_pass_union_adds_new_evidence_once(self):
        # 合成一段确定性命中不到“位置”卡、但模型两遍都给出的文本，验证并集新增只计一次。
        ext = SELFTEST / "facts_union" / "extract"
        if ext.parent.exists():
            shutil.rmtree(ext.parent)
        ext.mkdir(parents=True, exist_ok=True)
        quote = "本工程位于新安江右岸支流练江上游"
        (ext / "doc.json").write_text(json.dumps({
            "schema": "dr-dr/doc-model@1",
            "paragraphs": [{"pid": "P0001", "ix": 1, "kind": "paragraph", "text": quote}],
            "tables": [],
        }, ensure_ascii=False, indent=1), encoding="utf-8")
        cdir = ext.parent
        one = {"field": "位置", "loc": "P0001", "quote": quote, "value": "新安江右岸支流练江上游", "unit": ""}
        for name in ("pass1.json", "pass2.json"):
            (cdir / name).write_text(json.dumps({"candidates": [one]}, ensure_ascii=False), encoding="utf-8")
        out = ext.parent / "facts"
        p = run_py([ROOT / "scripts/facts/facts.py", "--extract", ext, "--pkg", "hydro",
                    "--out", out, "--candidates", cdir / "pass1.json", cdir / "pass2.json"])
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        log = load(out / "fact_candidate_log.json")
        self.assertEqual([(x["accepted"], x["appended"], x["reason"]) for x in log], [
            (True, True, "confirmed_by_rescan"),
            (True, False, "confirmed_already_present"),
        ])
        f = next(x for x in load(out / "facts.json") if x["key"] == "位置")
        model_mentions = [m for m in f["mentions"] if m.get("source") == "model_candidate_confirmed"]
        self.assertEqual(len(model_mentions), 1)
        self.assertEqual(model_mentions[0]["loc"], "P0001")


if __name__ == "__main__":
    unittest.main(verbosity=2)
