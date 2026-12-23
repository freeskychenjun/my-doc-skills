# -*- coding: utf-8 -*-
"""返工 P0/P1/P2 自测（unittest，无额外依赖）。

运行前提：已按 README 跑完 `_run/anhui-rework`（fast + polish yes）。
中间产物只写 `_run/_selftest/`；不改源文档、金标准或 findings_golden。

    python -X utf8 tests/test_rework.py -v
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
RUN = ROOT / "_run" / "anhui-rework"
QIXING = ROOT / "_run" / "qixing-rework"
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


class NumericGuardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.issues = load(RUN / "issues.json")
        cls.doc = load(RUN / "extract" / "doc.json")

    def test_four_number_candidates_downgraded_not_revised(self):
        import numeric_guard
        guard_issues = [x for x in self.issues if (x.get("numeric_guard") or {}).get("downgraded_from") == "revise"]
        self.assertEqual({x["id"] for x in guard_issues}, {"I0237", "I0241", "I0242", "I0243"})
        self.assertEqual(sum(1 for x in self.issues if x.get("fix") == "revise"), 0)
        for it in guard_issues:
            self.assertEqual(it["fix"], "comment")
            self.assertFalse(it["numeric_guard"]["passed"])
            self.assertFalse(it["revision"]["guard"]["passed"])
            for token in ("改文中值", "改输入A", "改输入B"):
                self.assertIn(token, it["suggest"], it["id"])
        report = load(RUN / "numeric_guard_report.json")
        self.assertEqual((report["evaluated"], report["passed"], report["downgraded"]), (4, 0, 4))

    def test_fact_majority_100_to_127_fails_only_plausibility(self):
        it = next(x for x in self.issues if x["id"] == "I0237")
        checks = it["numeric_guard"]["checks"]
        self.assertTrue(checks["unique"]["passed"])
        self.assertFalse(checks["plausibility"]["passed"])
        self.assertTrue(checks["no_new_conflict"]["passed"])
        self.assertIn("没有明确合理性区间来源", checks["plausibility"]["reason"])

    def test_independent_gate_recheck_passes_and_rejects_forced_revise(self):
        import numeric_guard
        errors, evidence = numeric_guard.verify_guard(self.issues, self.doc, "hydro")
        self.assertEqual(errors, [])
        self.assertEqual(evidence["revise_checked"], 0)
        self.assertEqual(evidence["downgraded_comments"], 4)

        # 门禁不能只信任 issue 自述：把降级项强改回 revise，必须被独立复算拦下。
        bad = copy.deepcopy(self.issues)
        target = next(x for x in bad if x["id"] == "I0241")
        target["fix"] = "revise"
        errors2, _ = numeric_guard.verify_guard(bad, self.doc, "hydro")
        self.assertTrue(errors2)
        self.assertTrue(any("无法唯一判定错数" in e for e in errors2))

    def test_gate_report_has_all_seven_checks(self):
        gate = load(RUN / "gate" / "gate_report.json")
        self.assertTrue(gate["passed"])
        ids = {c["id"] for c in gate["checks"]}
        for need in ("legacy_five", "artifacts", "quotes", "number_revision",
                     "revision_semantic_guard", "deep_snapshot", "legacy_issues_preserved"):
            self.assertIn(need, ids)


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
                                         "fact_review_fields": 0})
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


class SplitChaptersTests(unittest.TestCase):
    def test_anhui_blocks_cover_and_respect_limits(self):
        import split_chapters
        doc = load(RUN / "extract" / "doc.json")
        blocks = split_chapters.split_document(doc)
        v = split_chapters.validate_blocks(doc, blocks)
        self.assertTrue(v["ok"], v["errors"])
        self.assertGreaterEqual(v["blocks"], 2)
        self.assertLessEqual(v["max_paragraphs"], 400)
        self.assertLessEqual(v["max_bytes"], 120 * 1024)
        self.assertEqual(v["paragraphs"], len(doc["paragraphs"]))
        self.assertEqual(v["tables_covered"] + v["tables_orphan"], len(doc["tables"]))


class FactCandidateTests(unittest.TestCase):
    def test_model_candidate_rescan_accepts_only_verbatim_quote_and_does_not_double_count(self):
        doc = load(RUN / "extract" / "doc.json")
        target = "安徽省淮南两湖区排涝工程"
        para = next(p for p in doc["paragraphs"] if target in (p.get("text") or ""))
        before = load(RUN / "facts.json")
        before_fact = next(x for x in before if x["key"] == "工程名称")
        dst = SELFTEST / "facts_candidates"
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
        p = run_py([ROOT / "scripts/facts/facts.py", "--extract", RUN / "extract", "--pkg", "hydro",
                    "--out", out, "--candidates", dst / "pass1_candidates.json", dst / "pass2_candidates.json"])
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        log = load(out / "fact_candidate_log.json")
        self.assertEqual(len(log), 3)
        self.assertEqual([x["accepted"] for x in log], [True, False, True])
        self.assertEqual([x["appended"] for x in log], [False, False, False])
        # 工程名称 P0024 已由确定性抽取命中；两遍模型候选也不能再把它算一遍。
        self.assertEqual(log[0]["reason"], "confirmed_already_present")
        self.assertEqual(log[1]["reason"], "quote_not_found")
        self.assertEqual(log[2]["reason"], "confirmed_already_present")
        self.assertEqual([x["pass"] for x in log], ["pass1", "pass1", "pass2"])
        facts = load(out / "facts.json")
        self.assertEqual(len(facts), 23)
        f = next(x for x in facts if x["key"] == "工程名称")
        self.assertEqual(len(f["mentions"]), len(before_fact["mentions"]))
        self.assertFalse(any(m.get("source") == "model_candidate_confirmed" and m.get("loc") == para["pid"]
                             for m in f["mentions"]))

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


class PolishIntegrationTests(unittest.TestCase):
    def test_polish_revisions_and_comments_are_verified_in_docx(self):
        v = load(RUN / "writeback" / "verify_report.json")
        self.assertTrue(v["ok"])
        self.assertEqual(v["revise_issues"], 0)
        self.assertGreater(v["polish_revisions"], 0)
        self.assertEqual(v["revisions_written"], v["expected_revisions_total"])
        self.assertEqual(v["comments_written"], v["expected_comments_total"])
        self.assertEqual(v["accept_view_mismatch_count"], 0)
        self.assertEqual(v["reject_view_mismatch_count"], 0)
        self.assertEqual(v["numeric_extra"], [])
        self.assertEqual(v["zero_new"], 0)


class QixingRunTests(unittest.TestCase):
    def test_qixing_rework_gate_passed(self):
        gate = load(QIXING / "gate" / "gate_report.json")
        self.assertTrue(gate["passed"])
        ids = {c["id"]: c["status"] for c in gate["checks"]}
        self.assertEqual(ids.get("legacy_five"), "N/A")  # no golden for this sample: do not claim regression pass
        self.assertEqual(ids.get("quotes"), "PASS")
        self.assertEqual(ids.get("revision_semantic_guard"), "PASS")
        self.assertEqual(load(QIXING / "run_config.json")["exit_code"], 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
