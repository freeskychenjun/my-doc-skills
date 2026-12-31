# -*- coding: utf-8 -*-
"""单位/数量级确定性检查的回归测试：同值异单位 + 句内分量超总量 + 语义优先补漏。"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from evidence.numeric_units import collect  # noqa: E402
from evidence.unit_consistency import audit, merge_into  # noqa: E402


def doc_of(*texts):
    return {"paragraphs": [{"pid": f"P{i:04d}", "text": t} for i, t in enumerate(texts, 1)],
            "tables": []}


class UnitAuditTests(unittest.TestCase):
    def test_real_style_volume_mismatch_and_part_over_whole(self):
        doc = doc_of(
            "灌区用水总量控制在23.7843万m³，灌溉保证率达到85%以上。",
            "年取水许可证取水总量23.7843亿m³/a，未超过用水总量控制指标。",
            "年取水许可证的取水总量23.7843亿m³，其中农业灌溉用水量为86489亿m³。",
        )
        res = audit(doc)
        got = sorted((a["kind"], a["loc"], a["raw_num"]) for a in res["anomalies"])
        self.assertEqual(got, [("分量超总量", "P0003", "86489"), ("同值异单位", "P0001", "23.7843")])
        g = next(a for a in res["anomalies"] if a["kind"] == "同值异单位")
        self.assertEqual(g["source_unit"], "万m³")
        self.assertEqual(g["majority_unit"], "亿m³")
        self.assertEqual(g["majority_locs"], ["P0002", "P0003"])
        self.assertAlmostEqual(g["ratio"], 10000.0)
        self.assertAlmostEqual(g["expected_normalized"], 2.37843e9)
        self.assertAlmostEqual(g["actual_normalized"], 237843.0)
        p = next(a for a in res["anomalies"] if a["kind"] == "分量超总量")
        self.assertEqual((p["source_unit"], p["whole_unit"]), ("亿m³", "亿m³"))
        self.assertGreater(p["ratio"], 1)
        self.assertIn("分项不可能大于整体", p["text"])

    def test_no_false_positive_for_low_precision_or_different_dimensions(self):
        doc = doc_of(
            "一处长100m，另一处管径100mm。",
            "灌溉面积1.5万亩，另有1.5亩试验田。",
            "缺测1日，另有1h降雨。",
            "左岸堤防长1500m，右岸堤防长1500km为误写的对照示例。",
            "全国用水总量控制在7000亿m³以内，本灌区7000亿m³为误写示例的对照。",
        )
        self.assertEqual(audit(doc)["anomalies"], [])

    def test_part_whole_requires_same_sentence_same_base_and_exceed(self):
        doc = doc_of(
            "取水总量100亿m³，其中农业用水60亿m³。",           # 正常不报
            "取水总量100亿m³。其中农业用水120亿m³。",           # 跨句，不报
            "取水总量100万m³，其中农业用水60亿m³。",             # 60亿 > 100万且同量纲，报
            "取水总量100亿m³，其中用水户120万人。",              # 不同量纲，不报
        )
        ans = audit(doc)["anomalies"]
        self.assertEqual([(a["kind"], a["loc"], a["raw_num"]) for a in ans],
                         [("分量超总量", "P0003", "60")])

    def test_items_can_be_supplied_directly_and_tie_marks_both(self):
        items = [
            {"raw_num": "12345", "unit": "万m³", "loc": "P0001", "quote": "q1"},
            {"raw_num": "12345", "unit": "亿m³", "loc": "P0002", "quote": "q2"},
        ]
        ans = audit({}, items)["anomalies"]
        self.assertEqual([a["loc"] for a in ans], ["P0001", "P0002"])
        self.assertTrue(all("并列" in a["kind"] for a in ans))
        # 并列时每条都应与对立桶比，不能自己跟自己比出 ratio=1
        self.assertTrue(all(a["ratio"] == 10000.0 for a in ans))
        self.assertEqual(ans[0]["majority_locs"], ["P0002"])
        self.assertEqual(ans[1]["majority_locs"], ["P0001"])

    def test_length_subdomains_do_not_cross_collide(self):
        # 2026大纲实测回归：洪峰水位/设计洪水位(m) 与 省道/乡村道路长度(km) 同值纯属巧合，不得误报；
        # 即使同句前文出现“暴雨/雨量”或“国省道”，也应以紧邻数值的指标词（洪峰水位/设计洪水位）为准。
        doc = doc_of(
            "2019年暴雨，流域平均雨量183mm，香屯站13日洪峰水位41.79m，形成第2号洪水。",
            "上述国省道路基高程多在66～72m之间，低于水库设计洪水位70.13m，部分路段低于68.82m。",
            "杭口水研究区各类交通设施累计总长138.66km，其中乡村道路最长，达70.13km。",
            "流域最大24h降雨量123.4mm，而下游坝顶高程123.4m。",
        )
        items = collect(doc) + [
            {"raw_num": "41.79", "unit": "km", "loc": ["T038", 1, 2], "source": "table",
             "quote": "41.79", "context": "船滩水 / 省道（km）", "row_label": "船滩水", "col_header": "省道（km）"},
            {"raw_num": "70.13", "unit": "km", "loc": ["T031", 1, 5], "source": "table",
             "quote": "70.13", "context": "杭口水 / 乡村道路(km)", "row_label": "杭口水", "col_header": "乡村道路(km)"},
        ]
        self.assertEqual(audit(doc, items)["anomalies"], [])

    def test_length_same_subdomain_still_detected(self):
        # 同一物理子域（同为水位或同为道路长度）出现同值异单位时仍必须报出。
        doc = doc_of(
            "水库设计洪水位70.13m，校核洪水位73.01m。",
            "复核后设计洪水位70.13m，满足防洪要求。",
            "附表摘要中误记设计洪水位70.13km。",
            "杭口水乡村道路总长70.13km，省道28.19km。",
        )
        ans = audit(doc)["anomalies"]
        self.assertEqual([(a["loc"], a["raw_num"], a["source_unit"]) for a in ans],
                         [("P0003", "70.13", "km")])

    def test_table_cell_loc_normalized_to_table_id(self):
        # numeric_units 给表格单元格的定位是 [表号, 行, 列]；异常定位应归一为表号，
        # 不能把列表原样写进文字/问题 loc，否则会出现嵌套列表且覆盖判断匹配不上。
        doc = doc_of("灌区年取水总量按 12345万m³ 计，成果见表。")
        items = [
            {"raw_num": "12345", "unit": "万m³", "loc": "P0001", "quote": "q1"},
            {"raw_num": "12345", "unit": "亿m³", "loc": ["T003", 5, 2], "quote": "q2"},
            {"raw_num": "12345", "unit": "万m³", "loc": "P0007", "quote": "q3"},
        ]
        ans = audit(doc, items)["anomalies"]
        self.assertEqual([a["loc"] for a in ans], ["T003"])
        self.assertIn("T003", ans[0]["text"])
        self.assertNotIn("[", ans[0]["text"])


class UnitMergeTests(unittest.TestCase):
    def _run(self, issues, doc, items=None):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        run = Path(tmp.name)
        (run / "extract").mkdir(parents=True)
        (run / "extract" / "doc.json").write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
        if items is None:
            items = collect(doc)
        (run / "extract" / "number_units.json").write_text(json.dumps(items, ensure_ascii=False),
                                                            encoding="utf-8")
        (run / "issues.json").write_text(json.dumps(issues, ensure_ascii=False), encoding="utf-8")
        rep = merge_into(run, issues)
        return run, rep

    DOC = doc_of(
        "灌区用水总量控制在23.7843万m³。",
        "取水许可证取水总量23.7843亿m³。",
        "取水许可证的取水总量23.7843亿m³，其中农业灌溉用水量为86489亿m³。",
    )

    def test_covered_anomalies_not_duplicated(self):
        issues = [
            {"id": "I0009", "source": "semantic", "sev": "A", "loc": ["P0001"],
             "detail": "P0001的23.7843万m³应为亿m³。"},
            {"id": "I0010", "source": "semantic", "sev": "B", "loc": ["P0003"],
             "detail": "P0003农业灌溉用水量86489亿m³应为万m³。"},
        ]
        run, rep = self._run(issues, self.DOC)
        self.assertEqual(rep["summary"]["anomalies"], 2)
        self.assertEqual(rep["summary"]["covered"], 2)
        self.assertEqual(rep["summary"]["added"], 0)
        self.assertEqual(len(issues), 2)
        self.assertTrue(all(a["status"] == "covered" for a in rep["anomalies"]))
        self.assertEqual(json.loads((run / "issues.json").read_text(encoding="utf-8")), issues)
        on_disk = json.loads((run / "unit_consistency.json").read_text(encoding="utf-8"))
        self.assertEqual(on_disk["summary"]["covered"], 2)

    def test_uncovered_added_with_evidence_then_idempotent(self):
        issues = [{"id": "I0009", "source": "semantic", "sev": "A", "loc": ["P0001"],
                   "detail": "P0001的23.7843万m³应为亿m³。"}]
        run, rep = self._run(issues, self.DOC)
        self.assertEqual(rep["summary"]["covered"], 1)
        self.assertEqual(rep["summary"]["added"], 1)
        added = [it for it in issues if it.get("source") == "unit_consistency"]
        self.assertEqual([it["id"] for it in added], ["I0010"])
        it = added[0]
        self.assertEqual((it["req"], it["req_name"], it["sev"], it["evi"], it["fix"], it["loc"]),
                         ("unit_001", "单位一致性检查", "B", "E1", "comment", ["P0003"]))
        self.assertIn("86489", it["detail"])
        self.assertIn("分项不可能大于整体", it["detail"])
        self.assertEqual(it["unit_consistency"]["anomalies"][0]["kind"], "分量超总量")
        state = json.dumps(issues, ensure_ascii=False, sort_keys=True)
        rep2 = merge_into(run, issues)
        self.assertEqual(rep2["summary"], rep["summary"])
        self.assertEqual(json.dumps(issues, ensure_ascii=False, sort_keys=True), state)
        self.assertEqual(len([x for x in issues if x["source"] == "unit_consistency"]), 1)

    def test_no_items_clears_stale_machine_entry_and_report(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        run = Path(tmp.name)
        (run / "extract").mkdir(parents=True)
        (run / "unit_consistency.json").write_text("{}", encoding="utf-8")
        issues = [{"id": "I0001", "source": "semantic", "detail": "语义"},
                  {"id": "I0002", "source": "unit_consistency", "detail": "上一轮机器补漏"}]
        rep = merge_into(run, issues)
        self.assertEqual(rep["summary"]["added"], 0)
        self.assertEqual([it["id"] for it in issues], ["I0001"])
        self.assertFalse((run / "unit_consistency.json").exists())

    def test_uncovered_table_anomaly_added_with_string_table_loc(self):
        doc = doc_of("灌区年取水总量按 12345万m³ 计，成果见表。")
        items = [
            {"raw_num": "12345", "unit": "万m³", "loc": "P0001", "quote": "q1"},
            {"raw_num": "12345", "unit": "亿m³", "loc": ["T003", 5, 2], "quote": "q2"},
            {"raw_num": "12345", "unit": "万m³", "loc": "P0007", "quote": "q3"},
        ]
        issues = []
        run, rep = self._run(issues, doc, items)
        self.assertEqual((rep["summary"]["covered"], rep["summary"]["added"]), (0, 1))
        self.assertEqual(rep["anomalies"][0]["status"], "added")
        added = [it for it in issues if it.get("source") == "unit_consistency"]
        self.assertEqual(len(added), 1)
        self.assertEqual(added[0]["loc"], ["T003"])
        self.assertIn("T003", added[0]["detail"])
        self.assertNotIn("[", added[0]["detail"])

    def test_table_anomaly_covered_by_same_table_semantic_issue(self):
        doc = doc_of("灌区年取水总量按 12345万m³ 计，成果见表。")
        items = [
            {"raw_num": "12345", "unit": "万m³", "loc": "P0001", "quote": "q1"},
            {"raw_num": "12345", "unit": "亿m³", "loc": ["T003", 5, 2], "quote": "q2"},
            {"raw_num": "12345", "unit": "万m³", "loc": "P0007", "quote": "q3"},
        ]
        issues = [{"id": "I0008", "source": "semantic", "sev": "B", "loc": ["T003"],
                   "detail": "T003 表内年取水总量 12345 亿m³ 应为万m³。"}]
        run, rep = self._run(issues, doc, items)
        self.assertEqual((rep["summary"]["covered"], rep["summary"]["added"]), (1, 0))
        self.assertEqual(rep["anomalies"][0]["loc"], "T003")
        self.assertEqual(rep["anomalies"][0]["status"], "covered")
        self.assertEqual(len(issues), 1)


if __name__ == "__main__":
    unittest.main()
