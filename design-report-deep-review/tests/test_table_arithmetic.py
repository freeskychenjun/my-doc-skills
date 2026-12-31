# -*- coding: utf-8 -*-
"""表内统计算术复算（确定性 E1）的回归测试：真实口径复算 + 语义优先补漏。"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from evidence.table_arithmetic import audit_table, audit_tables  # noqa: E402
from evidence.table_arith_merge import _num_re, _table_refs, merge_into  # noqa: E402


def table(tid, caption, caption_num, grid):
    return {"id": tid, "pid": f"T{tid:03d}", "caption": caption, "caption_num": caption_num,
            "nrows": len(grid), "ncols": max(len(r) for r in grid), "grid": grid,
            "header": list(grid[0])}


def monthly_table(avg_max="1481", avg_min="106"):
    """T001 式年-月表：月列 + 年平均列 + 表尾最大/最小/派生比例行。"""
    return table(1, "", "", [
        ["表3.4.1 测试站年、月径流成果表\n单位：m³/s", None, None, None, None],
        ["年份", "1月", "2月", "3月", "平均"],
        ["2019", "10", "20", "30", "15"],
        ["2020", "30", "40", "50", "35"],
        ["2021", "50", "60", "70", "55"],
        ["最大", "50", "60", "70", avg_max],
        ["最小", "10", "20", "30", avg_min],
        # 派生行的数值故意写成会污染均值的离谱值：它不参与原始数据行投票
        ["比例(%)", "99", "99", "99", "9999"],
    ])


def supply_table():
    """T012 式：父表头下分项 + 小计列，再加一个跨组“供水总量”列。"""
    return table(12, "测试流域供水量（亿m³）", "5.4.4", [
        ["年份", "地表水源供水量", None, None, None, "地下水源供水量", "其他水源供水量", "供水总量"],
        [None, "蓄水", "引水", "提水", "小计", None, None, None],
        ["2019", "6.73", "5.16", "6.01", "19.90", "0.36", "0.45", "20.71"],
        ["2020", "7.51", "4.95", "6.32", "18.78", "0.32", "0.48", "19.58"],
        ["2021", "7.66", "5.25", "6.83", "19.74", "0.23", "0.53", "20.50"],
        ["2022", "8.79", "5.73", "7.98", "22.50", "0.28", "0.58", "23.36"],
        ["2023", "7.62", "4.57", "6.92", "19.10", "0.05", "0.68", "19.83"],
        ["平均值", "7.66", "5.13", "6.81", "20.00", "0.25", "0.54", "20.79"],
    ])


def irrigation_table():
    """T017 式灌溉制度表：日期起/迄子表头、阶段天数与阶段合计。"""
    return table(17, "测试灌区晚稻灌溉制度设计表", "", [
        ["生长阶段", "日期(月.日)", None, "天数(d)", "灌水上下限(mm)"],
        [None, "起", "迄", None, None],
        ["一、播种育秧期", "6.5", "6.18", "14", ""],
        ["秧田泡田", "6.5", "6.8", "4", "60"],
        ["秧田沤田", "6.9", "6.18", "10", "10～20"],
        ["二、拔节孕穗期", None, None, None, ""],
        ["拔节期", "8.30", "9.16", "6", "20～50"],
        ["孕穗期", "9.17", "9.26", "10", "20～50"],
    ])


class TableArithmeticTests(unittest.TestCase):
    def test_monthly_max_min_uses_annual_mean_column(self):
        an = audit_table(monthly_table())
        kinds = sorted(a["kind"] for a in an)
        self.assertEqual(kinds, ["最大值行", "最小值行"])
        by = {a["kind"]: a for a in an}
        self.assertEqual(by["最大值行"]["stated"], 1481)
        self.assertEqual(by["最大值行"]["computed"], 55)
        self.assertEqual(by["最大值行"]["stated_raw"], "1481")
        self.assertEqual(by["最小值行"]["computed"], 15)
        self.assertIn("按3个数据行复算应为55", by["最大值行"]["text"])
        # 正常表（最大/最小就是年平均极值）不报
        ok = monthly_table(avg_max="55", avg_min="15")
        self.assertEqual(audit_table(ok), [])

    def test_supply_subtotal_and_total(self):
        an = audit_table(supply_table())
        got = sorted((a["kind"], a["loc"], a["stated"], a["computed"]) for a in an)
        self.assertEqual(got, [
            ("合计列", "R3C8", 20.71, 18.71),
            ("合计列", "R8C8", 20.79, 20.39),
            ("小计列", "R3C5", 19.90, 17.9),
            ("小计列", "R8C5", 20.0, 19.6),
        ])
        txt = [a["text"] for a in an]
        self.assertTrue(any("2019年" in t and "6.73＋5.16＋6.01＋0.36＋0.45=18.71" in t for t in txt))
        self.assertTrue(any("平均值行" in t for t in txt))

    def test_irrigation_days_and_group_sum(self):
        # 组本身不列天数时只看子阶段：拔节期 8.30—9.16 含首尾 18d，表列 6d
        an = audit_table(irrigation_table())
        self.assertEqual([(a["kind"], a["loc"]) for a in an], [("阶段天数", "R7")])
        self.assertEqual((an[0]["stated"], an[0]["computed"]), (6, 18))
        self.assertIn("含首尾18d", an[0]["text"])
        # 组行也列天数且与子阶段之和不符 → 追加“阶段合计”
        tb = irrigation_table()
        tb["grid"][5] = ["二、拔节孕穗期", "8.30", "9.26", "28", ""]   # 子阶段 6+10=16 ≠ 28
        tb["grid"][6][3] = "18"                                      # 先把子阶段改对
        an2 = audit_table(tb)
        # 18+10=28：阶段合计与日期跨度均一致，不应报
        self.assertEqual(an2, [])
        # 再让孕穗期少 2 天：组合计 28 vs 子阶段 18+8=26
        tb["grid"][7][3] = "8"
        an3 = audit_table(tb)
        self.assertEqual(sorted(a["kind"] for a in an3), ["阶段合计", "阶段天数"])
        g = next(a for a in an3 if a["kind"] == "阶段合计")
        self.assertEqual((g["stated"], g["computed"]), (28, 26))

    def test_audit_tables_summary(self):
        rep = audit_tables([monthly_table(), table(2, "正常表", "1.1", [
            ["项目", "数值"], ["甲", "1"], ["乙", "2"], ["合计", "3"]])])
        self.assertEqual(rep["summary"]["tables_scanned"], 2)
        self.assertEqual(rep["summary"]["tables_with_error"], 1)
        self.assertEqual(rep["tables"][0]["tid"], "T001")

    def test_table_title_and_refs_fallback_to_grid_title(self):
        tid, refs = _table_refs(monthly_table())
        self.assertEqual(tid, "T001")
        self.assertTrue({"T001", "3.4.1", "表3.4.1"} <= refs)
        self.assertTrue(any("焦石" in r or "测试站" in r for r in refs))
        _, refs12 = _table_refs(supply_table())
        self.assertTrue({"T012", "5.4.4", "表5.4.4"} <= refs12)

    def test_number_pattern_respects_decimals(self):
        self.assertIsNotNone(_num_re("1481").search("表T001均值为1481，应为878"))
        self.assertIsNone(_num_re("1481").search("T001 14810"))
        self.assertIsNotNone(_num_re("19.90").search("T012小计19.9"))
        self.assertIsNotNone(_num_re("19.90").search("T012小计19.90"))
        self.assertIsNotNone(_num_re("20.00").search("T012平均值20"))
        self.assertIsNotNone(_num_re("20.00").search("T012平均值20.00"))
        # 原值 20.00/6 不得命中 20.71/6.73 的小数前缀
        self.assertIsNone(_num_re("20.00").search("T012供水总量20.71"))
        self.assertIsNone(_num_re("6").search("T017表列6.73d"))
        self.assertIsNotNone(_num_re("6").search("T017表列6d"))


class MergeTests(unittest.TestCase):
    def _run(self, issues, tables):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        run = Path(tmp.name)
        (run / "extract").mkdir(parents=True)
        (run / "extract" / "tables.json").write_text(json.dumps(tables, ensure_ascii=False), encoding="utf-8")
        (run / "issues.json").write_text(json.dumps(issues, ensure_ascii=False), encoding="utf-8")
        rep = merge_into(run, issues)
        return run, rep

    def test_covered_anomalies_are_not_duplicated(self):
        issues = [{"id": "I0009", "source": "semantic", "sev": "A", "detail":
                   "表3.4.1（T001）表尾“最大/最小”行按年平均列应为878/153，表列1481与106有误。"},
                  {"id": "I0065", "source": "semantic", "sev": "B", "detail":
                   "T012表5.4.4：小计19.9应为17.9、20.00应为19.60；"
                   "供水总量20.71应为18.71、20.79应为20.39。"}]
        run, rep = self._run(issues, [monthly_table(), table(2, "正常表", "1.10", [
            ["项目", "数值"], ["甲", "1"], ["乙", "2"], ["合计", "3"]])])
        self.assertEqual(rep["summary"]["added"], 0)
        self.assertEqual(len(issues), 2)
        self.assertEqual({t["tid"]: t["status"] for t in rep["tables"]}, {"T001": "covered"})
        # T001 最大/最小均被 I0009 覆盖
        sts = [r for r in rep["tables"] if r["tid"] == "T001"]
        self.assertTrue(all("I0009" in r["covered_by"] for r in sts))
        self.assertEqual(json.loads((run / "issues.json").read_text(encoding="utf-8")), issues)
        self.assertTrue((run / "table_arithmetic.json").exists())

    def test_uncovered_added_then_idempotent(self):
        issues = [{"id": "I0009", "source": "semantic", "sev": "A", "detail":
                   "T001表3.4.1“最大”行年平均列1481应为878。"},
                  {"id": "I0066", "source": "open", "sev": "B", "detail":
                   "T017表5.5.4拔节期表列6d与日期跨度不符。"}]
        run, rep = self._run(issues, [monthly_table(), supply_table(), irrigation_table()])
        # T001 只补未覆盖的“最小”异常；T012 补一条含4个异常的条目；T017 已被 I0066 覆盖
        self.assertEqual(rep["summary"]["added"], 2)
        self.assertEqual(rep["summary"]["anomalies"], 7)
        self.assertEqual(rep["summary"]["covered"], 2)
        added = [it for it in issues if it.get("source") == "table_arith"]
        self.assertEqual([it["id"] for it in added], ["I0067", "I0068"])
        t1, t12 = added
        self.assertEqual((t1["req"], t1["req_name"], t1["sev"], t1["evi"], t1["fix"], t1["loc"]),
                         ("tbl_001", "统计值检查", "B", "E1", "comment", ["T001"]))
        self.assertEqual(t1["quote"], "106")
        self.assertIn("“最小”行“平均”列示106", t1["detail"])
        self.assertIn("应为15", t1["detail"])
        self.assertNotIn("1481", t1["detail"])
        self.assertIn("表3.4.1", t1["detail"])
        self.assertIn("最大/最小", t1["suggest"])
        self.assertEqual(len(t12["table_arithmetic"]["anomalies"]), 4)
        self.assertEqual(t12["loc"], ["T012"])
        self.assertIn("19.9", t12["detail"])
        self.assertTrue(any(r["tid"] == "T017" and r["status"] == "covered"
                            and "I0066" in r["covered_by"] for r in rep["tables"]))
        state_first = json.dumps(issues, ensure_ascii=False, sort_keys=True)
        # 第二轮：旧 table_arith 先被剥离再重判，不产生重复编号或重复条目
        rep2 = merge_into(run, issues)
        self.assertEqual(rep2["summary"]["added"], 2)
        self.assertEqual(json.dumps(issues, ensure_ascii=False, sort_keys=True), state_first)
        self.assertEqual(len([it for it in issues if it["source"] == "table_arith"]), 2)

    def test_no_tables_clears_stale_machine_items(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        run = Path(tmp.name)
        issues = [{"id": "I0001", "source": "semantic", "detail": "语义"},
                  {"id": "I0002", "source": "table_arith", "detail": "上一轮机器补漏"}]
        rep = merge_into(run, issues)
        self.assertEqual(rep["summary"]["added"], 0)
        self.assertEqual([it["id"] for it in issues], ["I0001"])
        self.assertFalse((run / "table_arithmetic.json").exists())


if __name__ == "__main__":
    unittest.main()
