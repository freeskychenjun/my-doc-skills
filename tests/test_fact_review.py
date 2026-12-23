# -*- coding: utf-8 -*-
"""S4 事实卡复核闭环 + 表格引文单一索引（unittest，无额外依赖）。

    python -X utf8 tests/test_fact_review.py -v
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "scripts" / "issues"))

from build_issues import fact_issues
from doc_text import doc_hay, norm_frag, table_caption, table_hay
from fact_review import audit_coverage, load_fact_notes, review_conflicts
from quality_gate import check_quotes
import semantic_collect as sc


DOC = {
    "paragraphs": [
        {"pid": "P0001", "text": "正常蓄水位为180.00m。"},
        {"pid": "P0002", "text": "正常蓄水位为175.00m。"},
        {"pid": "P0003", "text": "其他说明。"},
    ],
    "tables": [
        {"tid": "T000", "caption": "表1 特性表",
         "grid": [["项目", "正常蓄水位"], ["数值", "180.00m"]]},
    ],
}
CONFLICT = {
    "key": "正常蓄水位", "unit": "m", "status": "conflict_tie", "policy": "comment",
    "majority_value": None, "majority_count": 1, "total": 2,
    "summary": "事实卡「正常蓄水位」出现 2 种取值：180（1 处）；175（1 处）",
    "clusters": [{"value": 180, "count": 1, "locs": ["P0001", "T000"]},
                 {"value": 175, "count": 1, "locs": ["P0002"]}],
}
FACTS = [{"key": "正常蓄水位", "value": 180, "mentions": [
    {"loc": "P0001", "value": 180, "text": "正常蓄水位为180.00m", "raw": "180.00m"},
    {"loc": "P0002", "value": 175, "text": "正常蓄水位为175.00m", "raw": "175.00m"},
]}]


def note(fields, task_id="S4-facts"):
    return [{"task_id": task_id, "file": "S4-facts.json", "fields": fields}]


def field(**kw):
    base = {"key": "正常蓄水位", "judgement": "口径不同", "recommend_fix": "comment",
            "rationale": "两个数值分别对应规划水平年与现状水平年，口径不同。",
            "evidence_locs": ["P0001", "P0002"]}
    base.update(kw)
    return base


class DocTextTests(unittest.TestCase):
    def test_table_hay_uses_pipe_between_cells(self):
        hay = table_hay(DOC["tables"][0])
        self.assertIn("项目|正常蓄水位", hay)
        self.assertIn("数值|180.00m", hay)
        self.assertNotIn("项目正常蓄水位", hay)
        self.assertEqual(hay, norm_frag("表1 特性表\n项目 | 正常蓄水位\n数值 | 180.00m"))
        self.assertIn("正常蓄水位为180.00m", doc_hay(DOC))

    def test_same_multi_cell_quote_passes_collector_and_gate(self):
        quote = "项目 | 正常蓄水位"
        cand = {"pkg": "core", "sev": "B", "evi": "E4", "loc": "T000", "quote": quote,
                "detail": "测试", "suggest": "测试", "fix": "comment", "confidence": 0.9}
        reasons, locs, q = sc.validate_candidate(cand, 0, sc.doc_index(DOC))
        self.assertEqual(reasons, [])
        self.assertEqual(locs, ["T000"])
        with tempfile.TemporaryDirectory() as td:
            run = Path(td)
            (run / "issues.json").write_text(json.dumps(
                [{"id": "I0001", "loc": ["T000"], "quote": "项目 | 正常蓄水位"}],
                ensure_ascii=False), encoding="utf-8")
            got = check_quotes(run, DOC, "")
        self.assertEqual(got["missing"], [])
        self.assertEqual(got["by_scope"], {"table": 1})

    def test_cross_cell_concatenation_is_not_a_valid_quote(self):
        cand = {"pkg": "core", "sev": "B", "evi": "E4", "loc": "T000", "quote": "项目正常蓄水位",
                "detail": "测试", "suggest": "测试", "fix": "comment", "confidence": 0.9}
        reasons, _, _ = sc.validate_candidate(cand, 0, sc.doc_index(DOC))
        self.assertTrue(any("回扫不到" in r for r in reasons))
        # 同一段跨单元格拼接文本在门禁同样不通过
        self.assertNotIn(norm_frag("项目正常蓄水位"), table_hay(DOC["tables"][0]))

    def test_caption_written_inside_the_table_overrides_the_attached_one(self):
        # 进贤实测：表题写在表格首行（跨列合并的单元格）时，抽取把上一张表的题名挂了上来——19 张表里 4 张如此。
        # 正文“见表5.5.1”按表号找不到表，读的人可能据此报“引用的表不存在”
        t = {"tid": "T011", "caption": "三阳站和瑞洪站4~7月排涝设计水位成果表", "caption_num": "3.7.3",
             "grid": [["表5.5.1  各站设计灌溉流量成果表", None, None], ["序号", "乡镇", "流量"], ["1", "三里乡", "0.190"]]}
        self.assertEqual(table_caption(t), ("表5.5.1  各站设计灌溉流量成果表", "5.5.1"))
        self.assertEqual(table_caption(DOC["tables"][0]), ("表1 特性表", ""))       # 题注在表外：照旧
        two = {"tid": "T001", "caption": "特性表", "caption_num": "2.1",
               "grid": [["项目", "数值"], ["总库容", "366万m³"]]}
        self.assertEqual(table_caption(two), ("特性表", "2.1"))                    # 首行有多个格：不是表题
        plain = {"tid": "T002", "caption": "成果表", "caption_num": "2.2", "grid": [["合计"], ["1"]]}
        self.assertEqual(table_caption(plain), ("成果表", "2.2"))                  # 只有一格但不是“表x.y”


class FactReviewTests(unittest.TestCase):
    def test_legacy_clear_removes_all_fact_issues_and_is_auditable(self):
        base, dropped, _ = fact_issues(FACTS, [CONFLICT], DOC)
        self.assertEqual(len(base), 1)
        self.assertTrue(any(it.get("source") == "facts" for it in base))

        review = review_conflicts(note([field()]), [CONFLICT], DOC)
        self.assertEqual(review["counts"]["clear"], 1)
        self.assertEqual(review["counts"]["invalid"], 0)
        self.assertEqual(review["clearances"][0]["recommend_fix"], "drop")
        self.assertEqual(review["clearances"][0]["recommend_fix_input"], "comment")
        out, dropped, cleared = fact_issues(FACTS, [CONFLICT], DOC, review=review)
        self.assertEqual(out, [])
        self.assertEqual(dropped, [])
        self.assertEqual(len(cleared), 1)
        self.assertEqual(cleared[0]["removed_count"], 1)
        self.assertEqual(cleared[0]["removed_issues"][0]["loc"], ["P0001", "T000", "P0002"])
        cov = audit_coverage([CONFLICT], out, review)
        self.assertEqual(cov["missing"], [])
        self.assertEqual(cov["inconsistent"], [])

    def test_annotate_keeps_issue_and_appends_model_rationale(self):
        review = review_conflicts(note([field(judgement="同口径不同值", recommend_fix="comment")]),
                                  [CONFLICT], DOC)
        self.assertEqual(review["counts"]["annotate"], 1)
        self.assertEqual(review["counts"]["invalid"], 0)
        out, _, cleared = fact_issues(FACTS, [CONFLICT], DOC, review=review)
        self.assertEqual(cleared, [])
        self.assertEqual(len(out), 1)
        self.assertIn("S4 事实卡复核（同口径不同值）", out[0]["detail"])
        self.assertIn("现状水平年", out[0]["detail"])
        self.assertEqual(out[0]["fact_review"]["evidence_locs"], ["P0001", "P0002"])
        cov = audit_coverage([CONFLICT], out, review)
        self.assertEqual(cov["missing"], [])
        self.assertEqual(cov["inconsistent"], [])

    def test_annotate_judgement_cannot_drop(self):
        review = review_conflicts(note([field(judgement="证据不足", recommend_fix="drop")]),
                                  [CONFLICT], DOC)
        self.assertEqual(review["decisions"], {})
        self.assertEqual(review["counts"]["invalid"], 1)
        self.assertIn("不能撤单", review["invalid"][0]["errors"][0])
        out, _, _ = fact_issues(FACTS, [CONFLICT], DOC, review=review)
        self.assertEqual(len(out), 1)  # 无效备注不生效，冲突保留

    def test_missing_loc_outside_conflict_or_short_rationale_invalid(self):
        bad = [
            field(evidence_locs=["P9999"]),
            field(evidence_locs=["P0003"]),  # 真实段落但不在该冲突定位内
            field(rationale="短"),
            field(judgement="胡判"),
        ]
        review = review_conflicts(note(bad), [CONFLICT], DOC)
        self.assertEqual(review["decisions"], {})
        self.assertEqual(review["counts"]["invalid"], 4)
        out, _, _ = fact_issues(FACTS, [CONFLICT], DOC, review=review)
        self.assertEqual(len(out), 1)

    def test_extra_valid_evidence_outside_conflict_allowed_with_overlap(self):
        review = review_conflicts(note([field(evidence_locs=["P0001", "P0003"])]), [CONFLICT], DOC)
        self.assertEqual(review["counts"]["clear"], 1)
        self.assertEqual(review["clearances"][0]["evidence_locs"], ["P0001", "P0003"])

    def test_contradictory_or_partially_invalid_notes_do_not_clear(self):
        mixed = [field(), field(judgement="同口径不同值", recommend_fix="comment")]
        review = review_conflicts(note(mixed), [CONFLICT], DOC)
        self.assertEqual(review["decisions"], {})
        self.assertTrue(any("矛盾" in e for e in review["invalid"][0]["errors"]))
        out, _, _ = fact_issues(FACTS, [CONFLICT], DOC, review=review)
        self.assertEqual(len(out), 1)

        some_invalid = [field(), field(evidence_locs=["P9999"])]
        review2 = review_conflicts(note(some_invalid), [CONFLICT], DOC)
        self.assertEqual(review2["decisions"], {})  # 有非法备注的 key 保守不采用
        self.assertEqual(review2["counts"]["invalid"], 1)

    def test_audit_fails_if_notes_removed_or_clear_but_fact_issue_remains(self):
        base, _, _ = fact_issues(FACTS, [CONFLICT], DOC)
        no_notes = review_conflicts([], [CONFLICT], DOC)
        cov = audit_coverage([CONFLICT], [], no_notes)  # 问题被删但无合法撤单 → missing
        self.assertEqual([x["key"] for x in cov["missing"]], ["正常蓄水位"])
        clear = review_conflicts(note([field()]), [CONFLICT], DOC)
        cov2 = audit_coverage([CONFLICT], base, clear)  # 说撤了但问题还在
        self.assertEqual([x["key"] for x in cov2["inconsistent"]], ["正常蓄水位"])

    def test_load_notes_skips_s5_s6_and_reads_fields(self):
        with tempfile.TemporaryDirectory() as td:
            out = Path(td)
            (out / "S4-facts.json").write_text(json.dumps(
                {"task_id": "S4-facts", "fields": []}, ensure_ascii=False), encoding="utf-8")
            (out / "S5-verify.json").write_text(json.dumps({"fields": [1]}), encoding="utf-8")
            (out / "S6-verify.json").write_text(json.dumps({"fields": [1]}), encoding="utf-8")
            notes = load_fact_notes(out)
            self.assertEqual([x["task_id"] for x in notes], ["S4-facts"])
            self.assertEqual(notes[0]["file"], "S4-facts.json")


if __name__ == "__main__":
    unittest.main()
