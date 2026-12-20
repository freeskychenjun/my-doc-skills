# -*- coding: utf-8 -*-
"""2026-12-19 代码审查修复的合成数据测试（不依赖 _run 既有产物）。

    python -X utf8 tests/test_fixes.py -v
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SELFTEST = ROOT / "_run" / "_selftest"
for _d in ("scripts/calc", "scripts/evidence", "scripts/extract", "scripts/issues", "scripts/polish"):
    sys.path.insert(0, str(ROOT / _d))


def run_py(args):
    env = dict(os.environ)
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    return subprocess.run([sys.executable, "-X", "utf8", *map(str, args)], cwd=str(ROOT),
                          capture_output=True, text=True, encoding="utf-8", errors="replace", env=env)


class FormulaTimeTests(unittest.TestCase):
    def test_day_and_year_are_not_hours(self):
        from formula_lib import convert_unit, evaluate_proposition
        self.assertAlmostEqual(convert_unit(1, "天", "h"), 24.0)
        self.assertAlmostEqual(convert_unit(1, "年", "h"), 8766.0)
        self.assertAlmostEqual(convert_unit(1, "天", "年"), 24.0 / 8766.0)
        r = evaluate_proposition({"formula": "P=1/T", "inputs": {"T": {"value": 100, "unit": "天"}},
                                 "stated": 0.01})
        self.assertEqual(r["status"], "skip")
        self.assertIn("时间基准", r["reason"])

    def test_volume_with_duration_in_days(self):
        from formula_lib import evaluate_proposition
        r = evaluate_proposition({"formula": "W=Q*T", "inputs": {"Q": 100, "T": {"value": 1, "unit": "天"}},
                                 "stated": 864, "stated_unit": "万m³"})
        self.assertEqual(r["status"], "pass", r.get("detail") or r.get("reason"))


class LintAutoFixTests(unittest.TestCase):
    def test_auto_fix_does_not_touch_legitimate_words(self):
        from lint_paragraphs import auto_fix, lint
        text = "安排人员进场施工，关注人民群众生活，引进人才，机组开机率高，先进人物，物流人员，外汇人民币。"
        new, applied = auto_fix(text)
        self.assertEqual(new, text)
        self.assertEqual(applied, [])
        self.assertTrue(any(i["rule"].startswith("排人") for i in lint("安排人员进场")))
        new2, _ = auto_fix("该站座落在河边，坝体被淘空")
        self.assertIn("坐落在", new2)
        self.assertIn("掏空", new2)


class HeadingFallbackTests(unittest.TestCase):
    def test_numbered_heading_fallback(self):
        from extract_docx import heading_level_text
        self.assertEqual(heading_level_text("1  概况"), 1)
        self.assertEqual(heading_level_text("1.1 项目背景"), 2)
        self.assertEqual(heading_level_text("1.4.1 工程运行情况"), 3)
        self.assertEqual(heading_level_text("第一章 总则"), 1)
        self.assertIsNone(heading_level_text("（1）大坝"))
        self.assertIsNone(heading_level_text("1. 坝顶高程63.00m，坝顶长175.0m。"))
        self.assertIsNone(heading_level_text("2024年汛期调度结束后，运行单位对工程进行了全面检查。"))


class NumericUnitsTableTests(unittest.TestCase):
    def test_header_unit_cells_are_collected(self):
        import numeric_units as nu
        self.assertEqual(nu.unit_from_header("排涝模数(m3/s/km2)"), "m3/s/km2")
        self.assertEqual(nu.unit_from_header("流量（m³/s）"), "m³/s")
        doc = {"paragraphs": [{"pid": "P0001", "ix": 0, "text": "甲站排涝模数0.5m3/s/km2"}],
               "tables": [{"tid": "T001", "caption": "表1",
                           "grid": [["站名", "排涝模数(m3/s/km2)"], ["乙站", "0.5"]]}]}
        items = nu.collect(doc)
        tbl = [x for x in items if x["source"] == "table"]
        self.assertEqual(len(tbl), 1)
        self.assertEqual(tbl[0]["unit"], "m3/s/km2")
        self.assertEqual(tbl[0]["value"], 0.5)
        self.assertEqual(tbl[0]["loc"], ["T001", 1, 1])


class NumericGuardTableTests(unittest.TestCase):
    def test_table_residual_blocks_revision(self):
        import numeric_guard
        doc = {"paragraphs": [{"pid": "P0001", "ix": 0, "kind": "body", "section": "",
                               "text": "乙站抽排流量5m3/s，抽排面积5.56km2，排涝模数0.5m3/s/km2。"}],
               "tables": [{"tid": "T001", "caption": "表1 排涝模数表",
                           "grid": [["站名", "排涝模数(m3/s/km2)"], ["乙站", "0.5"]]}]}
        issue = {
            "id": "I0001", "pkg": "hydro", "req": "calc_drainage_modulus", "req_name": "排涝模数复核",
            "sev": "B", "evi": "E1", "loc": ["P0001"], "quote": "排涝模数0.5m3/s/km2",
            "detail": "复算 0.9", "suggest": "", "fix": "revise", "source": "calc",
            "revision": {"para": "P0001", "para_index": 0, "before": "0.5", "after": "0.9",
                         "new_para_text": "乙站抽排流量5m3/s，抽排面积5.56km2，排涝模数0.9m3/s/km2。",
                         "basis": {"type": "calc", "rule": "drainage_modulus", "unit": "m3/s/km2",
                                   "stated": 0.5, "expected": 0.9, "formula": "q = Q / A",
                                   "expression": "5 ÷ 5.56 = 0.8993",
                                   "inputs": [{"name": "Q", "value": 5, "unit": "m3/s", "loc": "P0001"},
                                              {"name": "A", "value": 5.56, "unit": "km2", "loc": "P0001"}]}}}
        rep = numeric_guard.apply_guard([issue], doc)
        self.assertEqual(rep["downgraded"], 1, rep)
        checks = issue["numeric_guard"]["checks"]
        self.assertFalse(checks["no_new_conflict"]["passed"])
        locs = [str(x.get("loc")) for x in checks["no_new_conflict"]["same_value_remaining"]]
        self.assertTrue(any("T001" in l for l in locs), locs)


class AttachCommentsTests(unittest.TestCase):
    def test_preexisting_comments_are_counted(self):
        from docx import Document
        base = SELFTEST / "attach"
        if base.exists():
            shutil.rmtree(base)
        (base / "extract").mkdir(parents=True)
        src = base / "src.docx"
        d = Document()
        d.add_paragraph("第一段原文，排涝模数0.5m3/s/km2。")
        d.add_paragraph("第二段。")
        d.comments.add_comment("作者原有批注", author="作者", initials="作")
        d.save(str(src))
        doc = {"paragraphs": [{"pid": "P0000", "ix": 0, "kind": "body", "section": "",
                               "text": "第一段原文，排涝模数0.5m3/s/km2。"},
                              {"pid": "P0001", "ix": 1, "kind": "body", "section": "", "text": "第二段。"}],
               "tables": []}
        (base / "extract" / "doc.json").write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
        issues = [{"id": "I0001", "pkg": "core", "req": "x", "req_name": "测试", "sev": "C", "evi": "E4",
                   "loc": ["P0000"], "quote": "排涝模数0.5m3/s/km2", "detail": "d", "suggest": "s",
                   "fix": "comment", "source": "legacy42"}]
        (base / "issues.json").write_text(json.dumps(issues, ensure_ascii=False), encoding="utf-8")
        out = base / "out.docx"
        p = run_py([ROOT / "scripts/writeback/attach_comments.py", "--run", base, "--in", src, "--out", out])
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        rep = json.loads((base / "writeback" / "attach_report.json").read_text(encoding="utf-8"))
        self.assertEqual(rep["comments_before"], 1)
        self.assertEqual(rep["comments_added"], 1)
        self.assertEqual(rep["comments_after"], 2)


class SemanticCollectorReviewTests(unittest.TestCase):
    """复核者的降级裁决要生效；跨定位的同源矛盾只列一条（2026-12-19 两份报告实测）。"""

    KEYS = [f"S4-test#{i}" for i in range(6)]
    RESTATED = "调度方案未明确汛限水位数值，建议补充"

    def setUp(self):
        base = SELFTEST / "semantic_review"
        if base.exists():
            shutil.rmtree(base)
        paras = [
            ("P0000", "本工程建设征地移民补偿投资为926.16万元。"),
            ("P0001", "第十章列出征地补偿费6060.94万元。"),
            ("P0002", "水库现行调度方案未给出汛限水位。"),
            ("P0003", "管理用房按人均19m2设计，共42人。"),
            ("P0004", "溢洪道全长298.1m。"),
            ("P0005", "报告未附洪水风险图。"),
        ]
        doc = {"paragraphs": [{"pid": p, "ix": i, "kind": "body", "text": t, "section": ""}
                              for i, (p, t) in enumerate(paras)], "tables": []}
        (base / "extract").mkdir(parents=True)
        (base / "tasks" / "out").mkdir(parents=True)
        (base / "extract" / "doc.json").write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
        (base / "issues.json").write_text("[]", encoding="utf-8")
        (base / "findings.json").write_text("[]", encoding="utf-8")

        def cand(loc, quote, detail, sev="B"):
            return {"pkg": "core", "req_name": "语义", "sev": sev, "evi": "E4", "loc": loc, "quote": quote,
                    "detail": detail, "suggest": "核实", "fix": "comment", "confidence": 0.9}

        cands = [
            cand("P0001", "征地补偿费6060.94万元", "P0001 的征地补偿费 6060.94 万元与 P0000 的 926.16 万元不一致"),
            cand("P0000", "征地移民补偿投资为926.16万元", "本处 926.16 万元与第十章的 6060.94 万元不一致"),
            cand("P0002", "未给出汛限水位", "调度方案缺少汛限水位、调度权限、启动条件等多项内容"),
            cand("P0003", "人均19m2", "人均面积取值依据不足，且未说明是否含辅助用房"),
            cand("P0004", "全长298.1m", "分段长度相加为 298.1m，进水渠段未计入"),
            cand("P0005", "未附洪水风险图", "未附洪水风险图，失事后果评估依据不足", sev="C"),
        ]
        (base / "tasks" / "out" / "S4-test.json").write_text(
            json.dumps({"task_id": "S4-test", "candidates": cands}, ensure_ascii=False), encoding="utf-8")

        def e(i, dec, reason, sev=None, restated=None):
            d = {"candidate_key": self.KEYS[i], "decision": dec, "reason": reason}
            if sev:
                d["new_sev"] = sev
            if restated:
                d["restated_detail"] = restated
            return d

        p1 = {"task_id": "S5-pass1-b01", "passes": {"pass1": [
            e(0, "keep", "两处数值不同"), e(1, "keep", "同一矛盾"),
            e(2, "downgrade", "缺多项但仅汛限水位为核心", sev="C", restated="较弱的另一版陈述"),
            e(3, "keep", "属实，属体例", sev="C"), e(4, "keep", "属实", sev="A"), e(5, "downgrade", "仅为建议")]}}

        p2 = {"task_id": "S5-pass2-b01", "passes": {"pass2": [
            e(0, "keep", "一致"), e(1, "keep", "一致"),
            e(2, "downgrade", "仅汛限水位为核心缺项", sev="C", restated=self.RESTATED),
            e(3, "keep", "属实", sev="C"), e(4, "keep", "属实"), e(5, "downgrade", "建议性")]}}
        for name, data in (("S5-pass1-b01.json", p1), ("S5-pass2-b01.json", p2)):
            (base / "tasks" / "out" / name).write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        self.base = base
        self.p = run_py([ROOT / "scripts/issues/semantic_collect.py", "--run", base])

    def test_downgrade_uses_review_severity_and_restated_detail(self):
        self.assertEqual(self.p.returncode, 0, self.p.stdout + self.p.stderr)
        issues = json.loads((self.base / "issues.json").read_text(encoding="utf-8"))
        sem = {x["semantic"]["candidate_key"]: x for x in issues if x.get("source") == "semantic"}
        # #1 是 #0 同一矛盾的另一处定位：不重复列入
        self.assertEqual(set(sem), set(self.KEYS) - {self.KEYS[1]})
        down = sem[self.KEYS[2]]
        self.assertEqual(down["sev"], "C")                       # 复核给的 C，不是机械的 D
        self.assertEqual(down["detail"], self.RESTATED)         # 降级后的陈述取代原陈述
        self.assertEqual(down["semantic"]["s5"]["original_detail"], "调度方案缺少汛限水位、调度权限、启动条件等多项内容")
        self.assertEqual(sem[self.KEYS[3]]["sev"], "C")         # keep 但两遍都认为应降一档：采纳较低者
        self.assertEqual(sem[self.KEYS[4]]["sev"], "B")         # 候选 B，只有一遍说要升到 A：不采纳上调
        plain = sem[self.KEYS[5]]                               # 降级但复核没给严重度：仍机械降一级、陈述不变
        self.assertEqual(plain["sev"], "D")
        self.assertEqual(plain["detail"], "未附洪水风险图，失事后果评估依据不足")
        sug = json.loads((self.base / "suggestions.json").read_text(encoding="utf-8"))
        dup = [s for s in sug if s["candidate_key"] == self.KEYS[1]]
        self.assertEqual(len(dup), 1)
        self.assertEqual(dup[0]["status"], "duplicate")
        self.assertIn("同源", dup[0]["reason"])

    def test_arbitration_restated_detail_is_applied(self):
        arb = {"task_id": "S5-arb-b01", "arbitration": [
            {"candidate_key": self.KEYS[3], "decision": "downgrade", "new_sev": "C", "reason": "仅表述问题",
             "restated_detail": "未说明人均面积是否含辅助用房"}]}
        (self.base / "tasks" / "out" / "S5-arb-b01.json").write_text(json.dumps(arb, ensure_ascii=False), encoding="utf-8")
        p = run_py([ROOT / "scripts/issues/semantic_collect.py", "--run", self.base])
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        issues = json.loads((self.base / "issues.json").read_text(encoding="utf-8"))
        sem = {x["semantic"]["candidate_key"]: x for x in issues if x.get("source") == "semantic"}
        self.assertEqual(sem[self.KEYS[3]]["detail"], "未说明人均面积是否含辅助用房")
        self.assertEqual(sem[self.KEYS[3]]["semantic"]["s5"]["source"], "arbitration")


    def test_s6_restatement_and_manual_override(self):
        # S6：通过并给出处 → 升 E3；更正后的陈述取代原陈述
        s6 = {"task_id": "S6-verify-b01", "verified": [
            {"candidate_key": self.KEYS[3], "ok": True, "evi": "E3", "source": "P0003“人均19m2”",
             "note": "节号写错，实质成立", "restated_detail": "3.2 节（P0003）人均面积取值依据不足"},
            {"candidate_key": self.KEYS[4], "ok": False, "evi": "E4", "source": "", "note": "计算依据不成立"}]}
        (self.base / "tasks" / "out" / "S6-verify-b01.json").write_text(json.dumps(s6, ensure_ascii=False), encoding="utf-8")
        p = run_py([ROOT / "scripts/issues/semantic_collect.py", "--run", self.base])
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        issues = json.loads((self.base / "issues.json").read_text(encoding="utf-8"))
        sem = {x["semantic"]["candidate_key"]: x for x in issues if x.get("source") == "semantic"}
        self.assertNotIn(self.KEYS[4], sem)                       # S6 不通过 → 不进问题单
        self.assertEqual(sem[self.KEYS[3]]["evi"], "E3")
        self.assertEqual(sem[self.KEYS[3]]["detail"], "3.2 节（P0003）人均面积取值依据不足")
        # 人工复核文件覆盖 S6 的否决（“查证不通过交回重议”后的主审结论）
        manual = {"task_id": "S6-manual-review", "verified": [
            {"candidate_key": self.KEYS[4], "ok": True, "evi": "E3", "source": "P0004“全长298.1m”",
             "note": "复核后计算依据成立"}]}
        (self.base / "tasks" / "out" / "S6-manual-review.json").write_text(json.dumps(manual, ensure_ascii=False), encoding="utf-8")
        p = run_py([ROOT / "scripts/issues/semantic_collect.py", "--run", self.base])
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        issues = json.loads((self.base / "issues.json").read_text(encoding="utf-8"))
        sem = {x["semantic"]["candidate_key"]: x for x in issues if x.get("source") == "semantic"}
        self.assertIn(self.KEYS[4], sem)
        self.assertTrue(sem[self.KEYS[4]]["semantic"]["s6"]["manual_override"])


class TableEvidenceWindowTests(unittest.TestCase):
    def test_quote_row_is_visible_in_long_table(self):
        from build_s5_packets import _quote_visible, _table_evidence
        grid = [["项目", "数值"]] + [[f"行{i}", str(i)] for i in range(1, 30)]
        grid[25] = ["施家湖一级站", "6.67"]
        doc = {"tables": [{"tid": "T000", "caption": "表X", "ncols": 2, "grid": grid}]}
        ev = _table_evidence(doc, "T000", "6.67")
        self.assertTrue(_quote_visible(ev, "6.67"))            # 旧版只截前 15 行，第 26 行的引文不可见
        self.assertIn(25, ev["row_idx"])
        self.assertIn(0, ev["row_idx"])                         # 表头始终保留
        self.assertLessEqual(len(ev["grid"]), 18)
        self.assertTrue(_table_evidence(doc, "T000", "不存在的值").get("quote_row_missing"))


class DedupeRuleTests(unittest.TestCase):
    """跨定位同源判重必须保守：误伤一条等于悄悄丢掉一条真问题（溪山实测首版规则把 128 条里的 25 条误判成重复）。"""

    def test_numbers_that_do_not_identify_a_finding_are_ignored(self):
        from semantic_collect import _distinctive_numbers
        n = _distinctive_numbers("5.1节（P0325）2008年加固，1000年一遇，桩号0+045.1，约61.5m，见表9.2.1")
        self.assertEqual(n, set())                      # 节号、年份、重现期、桩号、一位小数都不算
        self.assertEqual(_distinctive_numbers("征地补偿926.16万元对6060.94万元，总装机25200kW"),
                         {"926.16", "6060.94"})                   # 整千的概数不算
        self.assertEqual(_distinctive_numbers("工程总投资98175万元"), {"98175"})

    def test_same_table_rows_do_not_make_two_findings_the_same(self):
        from semantic_collect import _cross_loc_same_source
        invest = "表9.2.1第11行建安9.50万元+设备14.61万元=24.11万元，合计列24.10万元；合计链898.36与898.37差0.01万元"
        gates = "8.1节建议及P0030所述措施未列闸门启闭机改造；投资匡算表第三部分金属结构24.10万元（设备14.61万元）"
        self.assertEqual(_cross_loc_same_source(["P0031"], invest, {"loc": ["P0030"], "detail": gates}), "")
        same = "P0127列建设征地移民补偿926.16万元，与P0620的6060.94万元不一致"
        other = "P0620的6060.94万元与P0127的926.16万元不一致"
        self.assertIn("926.16", _cross_loc_same_source(["P0620"], other, {"loc": ["P0127"], "detail": same}))

    def test_reviewer_declared_duplicate_is_honoured(self):
        base = SELFTEST / "semantic_dup"
        if base.exists():
            shutil.rmtree(base)
        paras = [("P0000", "本工程建设征地移民补偿投资为926.16万元。"), ("P0001", "另一处无关的问题陈述。")]
        doc = {"paragraphs": [{"pid": pid, "ix": i, "kind": "body", "text": t, "section": ""} for i, (pid, t) in enumerate(paras)],
               "tables": []}
        (base / "extract").mkdir(parents=True)
        (base / "tasks" / "out").mkdir(parents=True)
        (base / "extract" / "doc.json").write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
        (base / "issues.json").write_text("[]", encoding="utf-8")
        (base / "findings.json").write_text("[]", encoding="utf-8")
        cand = lambda loc, quote, detail: {"pkg": "core", "req_name": "语义", "sev": "B", "evi": "E4", "loc": loc,
                                           "quote": quote, "detail": detail, "suggest": "核实", "fix": "comment",
                                           "confidence": 0.9}
        (base / "tasks" / "out" / "S4-test.json").write_text(json.dumps({"task_id": "S4-test", "candidates": [
            cand("P0000", "征地移民补偿投资为926.16万元", "d0"),
            cand("P0001", "另一处无关的问题陈述", "d1，与 d0 是同一问题的另一端")]}, ensure_ascii=False), encoding="utf-8")
        keep = lambda i: {"candidate_key": f"S4-test#{i}", "decision": "keep", "reason": "属实"}
        for name, pn in (("S5-pass1-b01.json", "pass1"), ("S5-pass2-b01.json", "pass2")):
            (base / "tasks" / "out" / name).write_text(json.dumps({"passes": {pn: [keep(0), keep(1)]}}), encoding="utf-8")
        manual = {"task_id": "S6-manual-review", "verified": [
            {"candidate_key": "S4-test#0", "ok": True, "evi": "E3", "source": "P0000"},
            {"candidate_key": "S4-test#1", "ok": True, "evi": "E4", "source": "", "duplicate_of": "S4-test#0",
             "note": "与 S4-test#0 是同一矛盾的另一端"}]}
        (base / "tasks" / "out" / "S6-manual-review.json").write_text(json.dumps(manual, ensure_ascii=False), encoding="utf-8")
        p = run_py([ROOT / "scripts/issues/semantic_collect.py", "--run", base])
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        issues = json.loads((base / "issues.json").read_text(encoding="utf-8"))
        self.assertEqual([x["semantic"]["candidate_key"] for x in issues], ["S4-test#0"])
        sug = json.loads((base / "suggestions.json").read_text(encoding="utf-8"))
        self.assertEqual(sug[0]["status"], "duplicate")
        self.assertEqual(sug[0]["duplicate_of"], "S4-test#0")


class TightHeadingTests(unittest.TestCase):
    """编号与标题紧连（“3.5溢洪道…”）且未加标题样式的节标题：溪山实测 23 个节未识别，
    其后 131 个段落的 section 停在上一节，候选引用的节号系统性出错。"""

    def test_shape_rules(self):
        from extract_docx import _number_continues, mixed_heading_level
        self.assertEqual(mixed_heading_level("3.5溢洪道工程地质条件及评价"), 2)
        self.assertEqual(mixed_heading_level("\t1.4.2水文气象情报站网及观测情况"), 3)
        self.assertIsNone(mixed_heading_level("2台机组运行正常"))          # 编号后是量词，不是标题
        self.assertIsNone(mixed_heading_level("1.5倍保证流量为45立方米每秒"))  # 同上
        self.assertIsNone(mixed_heading_level("3.5溢洪道地基为全风化岩体，抗冲能力差"))  # 带标点的是句子
        self.assertTrue(_number_continues("3.5溢洪道工程地质条件及评价", 2, {"3"}))
        self.assertTrue(_number_continues("3.5溢洪道工程地质条件及评价", 2, {"3", "3.4"}))
        self.assertFalse(_number_continues("3.5溢洪道工程地质条件及评价", 2, {"1", "2"}))  # 父级 3 未出现，不认

    def test_document_without_heading_styles_gets_tight_sections(self):
        from docx import Document
        base = SELFTEST / "tight_heading"
        if base.exists():
            shutil.rmtree(base)
        base.mkdir(parents=True)
        src = base / "src.docx"
        d = Document()
        d.add_paragraph("1  概况")
        d.add_paragraph("1.1 项目背景")
        d.add_paragraph("正文一段。")
        d.add_paragraph("\t1.1.1水文气象情况")
        d.add_paragraph("这一节属于 1.1.1 的正文。")
        d.save(str(src))
        p = run_py([ROOT / "scripts/extract/extract_docx.py", src, base])
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        doc = json.loads((base / "doc.json").read_text(encoding="utf-8"))
        kinds = [x["kind"] for x in doc["paragraphs"]]
        self.assertEqual(kinds, ["heading", "heading", "body", "heading", "body"])
        self.assertIn("1.1.1", doc["paragraphs"][4]["section"])


class PostapplyCommentsCountTests(unittest.TestCase):
    """产出 docx 没有 comments.xml 时批注数按 0 算（纯修订、无批注的产出本来就没有这个部件）；有引用却没有部件才是坏包。"""

    @classmethod
    def setUpClass(cls):
        import importlib.util
        sys.path.insert(0, str(ROOT / "scripts/writeback"))
        spec = importlib.util.spec_from_file_location("dr_postapply", ROOT / "scripts/writeback/postapply_check.py")
        cls.mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.mod)
        cls.tmp = SELFTEST / "postapply"
        shutil.rmtree(cls.tmp, ignore_errors=True)
        cls.tmp.mkdir(parents=True)

    def _docx(self, name, with_ref=False):
        from docx import Document
        from docx.oxml import OxmlElement
        from docx.oxml.ns import qn
        d = Document()
        p = d.add_paragraph("正文一段。")
        if with_ref:
            ref = OxmlElement("w:commentReference")
            ref.set(qn("w:id"), "0")
            p.add_run()._r.append(ref)
        path = self.tmp / name
        d.save(str(path))
        return path

    def test_missing_comments_part_counts_zero_only_without_refs(self):
        # 安徽 fast + polish 的回归曾被误判：期望 0 条批注，检查器把“没有批注部件”记成 -1
        sanity = self.mod.package_sanity
        self.assertEqual(sanity(self._docx("plain.docx"))["comments"], 0)
        self.assertEqual(sanity(self._docx("dangling.docx", with_ref=True))["comments"], -1)


class PostapplyPreExistingTests(unittest.TestCase):
    """源文件自带的修订与批注不是本次写的：终检要认出来，期望 = 计划 ∪ 自带、逐一对应；自带的那几处
    写回后原样不动，弄坏了照样判失败（2026-12-20 瓦埠湖/溪山全新目录 --polish yes 实测：
    自带的 2 段修订、31 条批注被当成"写了但期望没有"）。"""

    @classmethod
    def setUpClass(cls):
        import importlib.util
        sys.path.insert(0, str(ROOT / "scripts/writeback"))
        spec = importlib.util.spec_from_file_location("dr_postapply2", ROOT / "scripts/writeback/postapply_check.py")
        cls.mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.mod)
        cls.tmp = SELFTEST / "postapply_pre"
        shutil.rmtree(cls.tmp, ignore_errors=True)
        cls.tmp.mkdir(parents=True)
        cls.src, cls.out = cls.tmp / "src.docx", cls.tmp / "out.docx"
        plan = cls.tmp / "rewrites.json"
        cls._build_source()
        plan.write_text(json.dumps([{"id": "POL-1", "paraIndex": 0, "original": "正文一段。",
                                     "newText": "正文两段。", "flag": "润色：措辞"}], ensure_ascii=False),
                        encoding="utf-8")
        p = run_py([ROOT / "scripts/writeback/apply_track_changes.py", cls.src, plan, "polish", cls.out])
        if p.returncode != 0:
            raise AssertionError(p.stdout + p.stderr)
        cls.pristine = cls.out.read_bytes()

    def setUp(self):
        self.out.write_bytes(self.pristine)

    # ---- 造源文件 ----
    @staticmethod
    def _mark(pel, kind, rid, text):
        """在段落末尾补一处别人留下的修订标记（w:ins / w:del）。"""
        from docx.oxml import OxmlElement
        from docx.oxml.ns import qn
        el = OxmlElement(f"w:{kind}")
        for k, v in (("id", rid), ("author", "张三"), ("date", "2026-01-01T00:00:00Z")):
            el.set(qn(f"w:{k}"), str(v))
        r = OxmlElement("w:r")
        t = OxmlElement("w:delText" if kind == "del" else "w:t")
        t.text = text
        r.append(t)
        el.append(r)
        pel.append(el)

    @staticmethod
    def _anchor(pel, cid):
        """把一条批注锚到段落上（python-docx 只建批注内容，锚点要手写）。"""
        from docx.oxml import OxmlElement
        from docx.oxml.ns import qn
        ppr = pel.find(qn("w:pPr"))
        start = OxmlElement("w:commentRangeStart")
        start.set(qn("w:id"), str(cid))
        pel.insert(list(pel).index(ppr) + 1 if ppr is not None else 0, start)
        end = OxmlElement("w:commentRangeEnd")
        end.set(qn("w:id"), str(cid))
        ref = OxmlElement("w:r")
        cref = OxmlElement("w:commentReference")
        cref.set(qn("w:id"), str(cid))
        ref.append(cref)
        pel.append(end)
        pel.append(ref)

    @classmethod
    def _build_source(cls):
        """4 段：第 1 段待改；第 2 段带旧插入 + 一条旧批注；第 3 段干净；第 4 段带旧删除。"""
        from docx import Document
        d = Document()
        ps = [d.add_paragraph(t) for t in ("正文一段。", "作者旧稿。", "另一段不动。", "带删除的旧稿")]
        cls._mark(ps[1]._p, "ins", 900, "（已补一句）")
        cls._mark(ps[3]._p, "del", 901, "旧稿")
        cls._anchor(ps[1]._p, d.comments.add_comment("既有批注", author="张三", initials="ZS").comment_id)
        d.save(str(cls.src))

    # ---- 改坏产出 / 跑终检 ----
    def _resave(self, mutate):
        """把产出改坏一点再存回去（模拟写回工具把源文件自带的东西弄坏）。"""
        from docx import Document
        d = Document(str(self.out))
        mutate(d)
        d.save(str(self.out))

    def _check(self, src=True):
        argv, buf = sys.argv, io.StringIO()
        sys.argv = ["postapply_check.py", str(self.out), str(self.tmp / "rewrites.json"),
                    *(["--src", str(self.src)] if src else []), "-o", str(self.tmp / "check.json"), "--quiet"]
        try:
            with contextlib.redirect_stdout(buf):
                code = self.mod.main()
        except SystemExit as e:
            code = e.code
        finally:
            sys.argv = argv
        return code, json.loads((self.tmp / "check.json").read_text(encoding="utf-8")), buf.getvalue()

    def test_own_revisions_and_comments_are_not_counted_as_written(self):
        code, rep, _ = self._check()
        self.assertEqual(code, 0, rep["failures"])
        self.assertEqual(rep["pre_existing_revisions"], [1, 3])
        self.assertEqual(rep["pre_existing_comments"], 1)
        self.assertEqual((rep["expected_changed"], rep["actual_changed"], rep["comments"]), (1, 3, 2))
        self.assertTrue(all(c["ok"] for c in rep["checks"]), rep["checks"])

    def test_damaged_own_revision_fails(self):
        from docx.oxml.ns import qn
        pristine = self.out.read_bytes()

        def reject_old_insertion(d):        # 旧插入被"接受"：标记没了
            p = d.element.body.findall(qn("w:p"))[1]
            ins = p.find(qn("w:ins"))
            for r in list(ins):
                p.insert(list(p).index(ins), r)
            p.remove(ins)

        self._resave(reject_old_insertion)
        code, rep, _ = self._check()
        self.assertEqual(code, 1)
        self.assertTrue({"revision_count", "pre_existing_revisions"} <= set(rep["failures"]), rep["failures"])
        self.assertEqual(rep["changed_missing"], ["ix1"])

        def reword_old_insertion(d):       # 段数对得上，但旧插入的文字被改了
            d.element.body.findall(qn("w:p"))[1].find(qn("w:ins")).find(qn("w:r")).find(qn("w:t")).text = "（被人改过）"

        self.out.write_bytes(pristine)
        self._resave(reword_old_insertion)
        code, rep, _ = self._check()
        self.assertEqual(code, 1)
        self.assertEqual(rep["failures"], ["pre_existing_revisions"])
        self.assertEqual(rep["pre_existing_revisions_changed"], [1])

    def test_lost_or_reworded_own_comment_fails(self):
        from docx.oxml.ns import qn
        pristine = self.out.read_bytes()
        self._resave(lambda d: d.comments._comments_elm.remove(d.comments.get(0)._comment_elm))
        code, rep, _ = self._check()
        self.assertEqual(code, 1)
        self.assertIn("comments_count", rep["failures"])
        self.assertEqual(rep["pre_existing_comments_lost"], ["0"])

        def reword_old_comment(d):         # 条数对得上，但旧批注的内容被改了
            for t in d.comments.get(0)._comment_elm.iter(qn("w:t")):
                t.text = "被改写过的批注"

        self.out.write_bytes(pristine)
        self._resave(reword_old_comment)
        code, rep, _ = self._check()
        self.assertEqual(code, 1)
        self.assertEqual(rep["failures"], ["comments_count"])
        self.assertEqual(rep["pre_existing_comments_lost"], ["0"])

    def test_unplanned_revision_still_fails(self):
        from docx.oxml.ns import qn
        self._resave(lambda d: self._mark(d.element.body.findall(qn("w:p"))[2], "ins", 999, "计划外的改动"))
        code, rep, _ = self._check()
        self.assertEqual(code, 1)
        self.assertEqual(rep["failures"], ["revision_count"])
        self.assertEqual(rep["changed_extra"], ["ix2"])

    def test_without_src_own_revisions_still_fail(self):
        code, rep, out = self._check(src=False)       # 分不出哪些是自带的：照旧判失败，并提示补 --src
        self.assertEqual(code, 1)
        self.assertTrue({"revision_count", "comments_count"} <= set(rep["failures"]), rep["failures"])
        self.assertIn("--src", out)


class BuildRewritesProtectTests(unittest.TestCase):
    """润色并入修订计划时按保护清单过滤：写回不写保护段的修订，计划里留着只会让终检按“计划多、写入少”判失败
    （安徽全新目录 --polish yes 实测：计划 57、写入 44）。"""

    def test_protected_polish_entries_are_left_out_of_the_plan(self):
        run = SELFTEST / "rewrites-protect"
        shutil.rmtree(run, ignore_errors=True)
        texts = ["正常一段。", "排涝模数0.45 m3/s/km2。", "堤顶高程25.5~26.0m。"]
        paras = [{"pid": f"P{i:04d}", "ix": i, "kind": "body", "text": t} for i, t in enumerate(texts)]
        (run / "extract").mkdir(parents=True)
        (run / "extract/doc.json").write_text(json.dumps({"paragraphs": paras}, ensure_ascii=False), encoding="utf-8")
        (run / "extract/meta.json").write_text("{}", encoding="utf-8")
        (run / "issues.json").write_text("[]", encoding="utf-8")
        (run / "polish").mkdir()
        (run / "polish/polish_status.json").write_text(json.dumps({"status": "complete"}), encoding="utf-8")
        (run / "polish/final.json").write_text(json.dumps([
            {"id": 1, "paraIndex": 1, "original": texts[1], "newText": "排涝模数0.45m3/s/km2。"},
            {"id": 2, "paraIndex": 2, "original": texts[2], "newText": "堤顶高程25.5～26.0m。"}],
            ensure_ascii=False), encoding="utf-8")
        (run / "polish/protected_ids.json").write_text(
            json.dumps({"2": "含上下标格式的公式段"}, ensure_ascii=False), encoding="utf-8")
        r = run_py([ROOT / "scripts/writeback/build_rewrites.py", "--run", run])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        rewrites = json.loads((run / "writeback/rewrites.json").read_text(encoding="utf-8"))
        self.assertEqual([x["id"] for x in rewrites], ["POL-1"])          # 保护段的那处不进计划
        rep = json.loads((run / "writeback/build_rewrites_report.json").read_text(encoding="utf-8"))
        self.assertEqual((rep["polish"]["skipped"]["protected"], rep["polish"]["skipped_ids"]["protected"]),
                         (1, ["POL-2"]))                                   # 但留下记录


if __name__ == "__main__":
    unittest.main()
