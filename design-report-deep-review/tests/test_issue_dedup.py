# -*- coding: utf-8 -*-
"""问题级同根因归并（issue_dedup）的回归测试。"""
from __future__ import annotations

import copy
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from issues.issue_dedup import dedupe_issues  # noqa: E402
from report.build_report import dedup_accounting  # noqa: E402


def item(iid, loc, detail, suggest="", sev="C", evi="E3", req="统计值检查", fix="comment", source="semantic"):
    return {"id": iid, "loc": [loc] if isinstance(loc, str) else list(loc), "quote": "原文", "sev": sev,
            "evi": evi, "req": req, "req_name": req, "detail": detail, "suggest": suggest, "fix": fix,
            "source": source}


class TestIssueDedup(unittest.TestCase):
    def test_report_accounting_separates_appended_issues(self):
        # 真实回归：参与归并 78 条、并 7 条留 71 条，之后 S8 追加 4 条，最终问题单 75 条。
        a = dedup_accounting({"raw_issues": 78, "merged_issues": 7, "groups": [{}] * 7}, 75)
        self.assertEqual((a["raw"], a["merged"], a["kept"], a["extra"], a["total"], a["groups"]),
                         (78, 7, 71, 4, 75, 7))
        # 追加条目已经在归并范围内的运行：不再重复计追加。
        b = dedup_accounting({"raw_issues": 82, "merged_issues": 7, "groups": [{}] * 7}, 75)
        self.assertEqual((b["kept"], b["extra"], b["total"]), (75, 0, 75))
        self.assertEqual(dedup_accounting({}, 75), {})

    def test_exact_cross_location_merges_and_archives_original(self):
        a = item("I0007", "P0064", "表5.4.1与表5.4.2表号重复，应另编唯一表号。", "将第二张表改为表5.4.3并核对引用。")
        b = item("I0009", "P0088", "表5.4.1与表5.4.2表号重复，应另编唯一表号。", "将第二张表改为表5.4.3并核对引用。")
        original = copy.deepcopy([a, b])
        kept, rep = dedupe_issues([a, b])
        self.assertEqual(len(kept), 1)
        self.assertEqual(kept[0]["id"], "I0007")
        self.assertEqual([d["id"] for d in kept[0]["merged_duplicates"]], ["I0009"])
        self.assertEqual(kept[0]["merged_duplicates"][0]["loc"], ["P0088"])
        self.assertEqual(kept[0]["related_locs"], ["P0088"])
        self.assertEqual((rep["raw_issues"], rep["independent_issues"], rep["merged_issues"]), (2, 1, 1))
        self.assertEqual(rep["groups"][0]["rules"], ["near_exact:sim>=0.9,num>=0.5"])
        self.assertEqual([a, b], original)  # 入参不被改写

    def test_same_generic_sentence_with_different_numeric_fixes_not_merged(self):
        # 原42条“流量数值保留规范”同句模板、不同数值：不能因骨架相同并掉。
        a = item("I0001", "P0037", "有效数字（原 42 条检查「流量数值保留规范」）", "1351 → 1351", evi="E1", source="legacy42")
        b = item("I0002", "P0143", "有效数字（原 42 条检查「流量数值保留规范」）", "17.28 → 17.3", evi="E1", source="legacy42")
        c = item("I0003", "P0143", "有效数字（原 42 条检查「流量数值保留规范」）", "15.07 → 15.1", evi="E1", source="legacy42")
        kept, rep = dedupe_issues([a, b, c])
        self.assertEqual(len(kept), 3)
        self.assertEqual(rep["merged_groups"], 0)

    def test_same_requirement_anchor_and_numbers_merge_with_richer_primary(self):
        bad = item("I0085", "P0037",
                   "P0037本次实测均值为480m³/s、Q50=1351m³/s，近期成果均值为540m³/s、Q50=1520m³/s，未说明540与1520的推求过程。",
                   "补充540m³/s与1520m³/s的系列组成和计算过程。", sev="C", evi="E4")
        good = item("I0151", ["P0037", "T003"],
                    "P0037与T003本次实测均值480m³/s、Q50=1351m³/s，近期成果均值540m³/s、Q50=1520m³/s，未说明540增至依据及1520推求过程，边山也未给单位线参数。",
                    "补充吴石站540m³/s、1520m³/s论证；补充边山瞬时单位线参数与率定，做独立成果对比。", sev="B", evi="E3")
        kept, rep = dedupe_issues([bad, good])
        self.assertEqual([x["id"] for x in kept], ["I0151"])
        self.assertEqual(kept[0]["merged_duplicates"][0]["id"], "I0085")
        self.assertTrue(rep["groups"][0]["rules"][0].startswith("same_req_anchor_"))

    def test_cross_requirement_paraphrase_with_shared_anchor_merges(self):
        a = item("I0089", ["P0028", "P0141"],
                 "P0028写柴埠口进水闸位于焦石坝上游4.5km，P0141写4.2km，同一距离前后不一致0.3km。",
                 "核对枢纽布置，统一P0028、P0141四处距离。", req="前后说法一致性")
        b = item("I0118", "P0141",
                 "P0141称柴埠口进水闸在焦石坝上游4.2km，而P0028、P0275、P0443均写4.5km，同一工程位置前后相差0.3km。",
                 "核实柴埠口距焦石坝的距离，统一四处表述。", sev="B", req="正文数据一致性")
        kept, rep = dedupe_issues([a, b])
        self.assertEqual([x["id"] for x in kept], ["I0118"])
        self.assertIn("P0141", kept[0]["loc"])
        self.assertEqual(kept[0]["merged_duplicates"][0]["loc"], ["P0028", "P0141"])
        self.assertEqual(kept[0]["related_locs"], ["P0028"])
        self.assertTrue(rep["groups"][0]["rules"][0].startswith("cross_req_anchor_paraphrase"))

    def test_different_issue_same_location_not_merged_when_numbers_differ(self):
        a = item("I0101", "P0123", "2019年蓄水量6.73亿m³与分项合计17.90不符，表中列19.90。", "更正小计为17.90。", sev="B")
        b = item("I0102", "P0123", "2019年引水量5.16亿m³疑与2020年4.95互换，系列不合趋势。", "核对原始引水量台账。", sev="C")
        kept, rep = dedupe_issues([a, b])
        self.assertEqual(len(kept), 2)
        self.assertEqual(rep["merged_groups"], 0)

    def test_identical_no_numeric_limitations_merge(self):
        a = item("I0007", "T009", "表头单位缺失，无法判断量级。", "按数值量级补全表头单位。")
        b = item("I0010", "T010", "表头单位缺失，无法判断量级。", "按数值量级补全表头单位。")
        kept, rep = dedupe_issues([a, b])
        self.assertEqual(len(kept), 1)
        self.assertEqual(rep["merged_groups"], 1)

    def test_short_placeholder_skeleton_not_merged(self):
        # 夹具/占位文本归一化后只有一两个字符时，相似度没有判别力，不能误并。
        a = item("I0002", "P0002", "d1", "s1", sev="A")
        b = item("I0003", "P0003", "d6", "s6", sev="A")
        kept, rep = dedupe_issues([a, b])
        self.assertEqual(len(kept), 2)
        self.assertEqual(rep["merged_groups"], 0)

    def test_revise_automatic_fix_never_merged(self):
        a = item("I0007", "P0010", "有效数字 17.28 应为 17.3。", "", fix="revise")
        b = item("I0008", "P0010", "有效数字 17.28 应为 17.3。", "", fix="revise")
        kept, rep = dedupe_issues([a, b])
        self.assertEqual(len(kept), 2)
        self.assertEqual(rep["merged_groups"], 0)

    def test_transitive_chain_keeps_one_primary_and_all_originals(self):
        a = item("I0001", "P0010", "表头单位漏亿，数值为亿m³量级。", "表头单位改为亿m³。", sev="C")
        b = item("I0006", "P0010", "表5.4.1（T010）表头单位漏亿，数值明显为亿m³量级。", "将表头单位改为亿m³。", sev="B")
        c = item("I0009", "T010", "表5.4.1（T010）表头单位漏亿，数值明显为亿m³量级。", "将表头单位改为亿m³。", sev="B", evi="E2")
        kept, rep = dedupe_issues([a, b, c])
        self.assertEqual(len(kept), 1)
        self.assertEqual(kept[0]["id"], "I0009")  # B 且证据等级更高
        self.assertEqual([d["id"] for d in kept[0]["merged_duplicates"]], ["I0001", "I0006"])
        self.assertEqual(rep["merged_issues"], 2)
        self.assertEqual(rep["groups"][0]["all_ids"], ["I0009", "I0001", "I0006"])

    def test_idempotent_on_already_deduped_list(self):
        a = item("I0007", "P0064", "表5.4.1与表5.4.2表号重复，应另编唯一表号。", "将第二张表改为表5.4.3。", sev="B")
        b = item("I0009", "P0088", "表5.4.1与表5.4.2表号重复，应另编唯一表号。", "将第二张表改为表5.4.3。")
        first, _ = dedupe_issues([a, b])
        second, rep2 = dedupe_issues(first)
        self.assertEqual(len(second), 1)
        self.assertEqual(rep2["merged_issues"], 0)
        self.assertEqual([d["id"] for d in second[0]["merged_duplicates"]], ["I0009"])


if __name__ == "__main__":
    unittest.main()
