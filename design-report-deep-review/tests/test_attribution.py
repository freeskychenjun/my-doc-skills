# -*- coding: utf-8 -*-
"""事实归属（scripts/facts/facts.py 的 object_bind，优化方案 §3.2）：先判断取值属于谁，再比较数值。

用合成报告做对照组，只用内存与临时目录，不依赖任何真实报告或历史运行目录：
  · 甲库 100 m、乙库 105 m，正文与表格交叉出现 → 跨库冲突为零；
  · 甲库同一工况写 100 m 和 105 m → 保留冲突及两处定位，不自动选多数值；
  · 表格并列两库且表头明确 → 按列归属；移除表头和上下文 → 转待核实，不能静默丢弃；
  · 对象名拼错 → 提示未命中、列出实际候选与受影响字段数，不整篇混合比较；仅在表头出现 → 给出表头证据。
另有：句中的对象名、水文站的集水面积、“新X水库≠X水库”、多对象并列、待核实不进数字修订、
模型候选同样过归属、各出口（fact_attribution.json / facts.md / 命令行 / run.py 日志 / 校审报告）的呈现。
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for _d in ("scripts/facts", "scripts/evidence", "scripts/issues", "scripts/calc", "tests"):
    sys.path.insert(0, str(ROOT / _d))
import facts as fm  # noqa: E402

TMP = Path(tempfile.gettempdir()) / "drdr_attribution_tests"


def P(i, text, section="", kind="body"):
    return {"pid": f"P{i:04d}", "ix": i, "kind": kind, "text": text, "section": section}


def T(tid, grid, caption=""):
    return {"tid": tid, "caption": caption, "grid": grid}


def doc(paras=(), tables=()):
    return {"paragraphs": list(paras), "tables": list(tables)}


def run(d, area, pkg="reservoir"):
    spec = fm.load_spec(pkg)
    spec["_area"] = area
    m = fm.extract_mentions(d, spec)
    facts, conflicts = fm.build_facts(m, spec)
    return m, {x["key"]: x for x in facts}, conflicts, spec.get("_attribution"), spec


def where(m, key):
    """[(位置, 值)]：一眼看出哪些取值进了卡。"""
    return [(x["loc"], x["nvalue"]) for x in m[key]]


TWO_RES = doc(
    [P(0, "甲水库正常蓄水位100m，总库容1200万m3。"), P(1, "乙水库正常蓄水位105m，总库容800万m3。")],
    [T("T001", [["项目", "甲水库", "乙水库"], ["正常蓄水位", "100m", "105m"], ["总库容", "1200万m3", "800万m3"]], "表1 特性表")])


class CrossObjectTests(unittest.TestCase):
    def test_two_reservoirs_in_text_and_table_give_zero_cross_conflict(self):
        m, by, conflicts, att, _ = run(TWO_RES, "甲水库")
        self.assertEqual(conflicts, [])
        self.assertEqual(where(m, "正常蓄水位"), [("P0000", 100.0), ("T001", 100.0)])     # 正文与表格各一处，都是甲的
        self.assertEqual(where(m, "总库容"), [("P0000", 1200.0), ("T001", 1200.0)])
        self.assertEqual(by["正常蓄水位"]["status"], "consistent")
        self.assertEqual(att["excluded_other_object"], 4)                                # 乙的四处都没进来
        bases = {(x["loc"], x["object_basis"]) for x in m["正常蓄水位"]}
        self.assertEqual(bases, {("P0000", "分句点名"), ("T001", "表头列")})
        # 换成审乙水库：只拿乙的
        m2, _, c2, _, _ = run(TWO_RES, "乙水库")
        self.assertEqual(where(m2, "正常蓄水位"), [("P0001", 105.0), ("T001", 105.0)])
        self.assertEqual(c2, [])

    def test_same_object_two_values_keeps_conflict_with_both_locations(self):
        d = doc([P(0, "甲水库正常蓄水位100m（黄海高程）。"), P(1, "甲水库正常蓄水位105m（黄海高程）。")])
        m, by, conflicts, att, _ = run(d, "甲水库")
        self.assertEqual(len(conflicts), 1)
        c = conflicts[0]
        self.assertEqual(c["status"], "conflict_tie")
        self.assertEqual([x["locs"] for x in c["clusters"]], [["P0000"], ["P0001"]])      # 两处定位都保留
        self.assertIsNone(c["majority_value"])                                            # 不自动选多数值
        self.assertFalse(by["正常蓄水位"]["adopted"])
        self.assertEqual(att["pending"], [])

    def test_object_named_mid_sentence_is_recognised(self):
        # 真实报告的写法：上游几座水库写在一段里，对象名前面有“其中”
        d = doc([P(0, "流域内已建中型水库4座。其中枫林水库位于渌水支流上游，控制流域面积18km2，总库容1088万m3；"
                     "青龙水库控制流域面积12.5km2，总库容1200万m3。")])
        m, _, conflicts, att, _ = run(d, "青龙水库")
        self.assertEqual(where(m, "集雨面积"), [("P0000", 12.5)])
        self.assertEqual(where(m, "总库容"), [("P0000", 1200.0)])
        self.assertEqual(conflicts, [])
        self.assertEqual(att["excluded_other_object"], 2)

    def test_station_catchment_area_is_not_the_objects(self):
        d = doc([P(0, "青龙水库控制流域面积12.5km2。"),
                 P(1, "芦溪水文站位于东经114°02′，北纬27°38′，控制流域面积331km2。"),
                 P(2, "依据茅洲站（控制流域面积3110km2）实测泥沙资料统计。")])
        m, _, conflicts, att, _ = run(d, "青龙水库")
        self.assertEqual(where(m, "集雨面积"), [("P0000", 12.5)])
        self.assertEqual(conflicts, [])
        self.assertEqual(att["basis_counts"].get("站点集水面积", 0), 0)                   # 排除数记在总数里
        self.assertEqual(att["excluded_other_object"], 2)

    def test_new_x_is_not_x(self):
        d = doc([P(0, "新青龙水库正常蓄水位150m。"), P(1, "青龙水库正常蓄水位100m。")])
        m, _, conflicts, att, _ = run(d, "青龙水库")
        self.assertEqual(where(m, "正常蓄水位"), [("P0001", 100.0)])
        self.assertEqual(conflicts, [])
        self.assertEqual(att["excluded_other_object"], 1)

    def test_section_path_only_supplements(self):
        d = doc([P(0, "洪水入库后，当库水位高于正常蓄水位 339.50m 时开始泄洪：", "水库调度规程 / 青龙水库 / 防洪调度"),
                 P(1, "洪水入库后，当库水位高于正常蓄水位 105.00m 时开始泄洪：", "水库调度规程 / 黄龙水库 / 防洪调度")])
        m, _, conflicts, _, _ = run(d, "青龙水库")
        self.assertEqual(where(m, "正常蓄水位"), [("P0000", 339.5)])
        self.assertEqual([x["object_basis"] for x in m["正常蓄水位"]], ["章节路径"])
        self.assertEqual(conflicts, [])

    def test_record_keeps_location_object_basis_condition_unit_value(self):
        d = doc([P(0, "青龙水库按下游十年一遇设计洪水位28.16m复核。")])
        m, _, _, _, _ = run(d, "青龙水库")
        x = m["设计洪水位"][0]
        self.assertEqual((x["loc"], x["object"], x["object_basis"], x["unit"], x["nvalue"]), ("P0000", "青龙水库", "分句点名", "m", 28.16))
        self.assertEqual(x["condition"], "青龙水库按下游十年一遇")
        facts, conflicts = fm.build_facts(m, {"fields": [{"key": "设计洪水位", "unit": "m", "policy": "comment_on_conflict",
                                                           "mode": "numeric", "object_bind": True}]})
        self.assertNotIn("_text", x)                                                      # 整段原文不进事实卡


class TableTests(unittest.TestCase):
    def test_side_by_side_table_binds_by_header(self):
        d = doc([P(0, "工程特性见表1。")], [T("T001", [["项目", "甲水库", "乙水库"], ["正常蓄水位", "100m", "105m"]])])
        m, _, conflicts, _, _ = run(d, "甲水库")
        self.assertEqual([(x["loc"], x["nvalue"], x["object_basis"], x["object"]) for x in m["正常蓄水位"]],
                         [("T001", 100.0, "表头列", "甲水库")])
        self.assertEqual(conflicts, [])

    def test_without_header_and_context_goes_pending_not_dropped(self):
        d = doc([], [T("T001", [["项目", "数值", "数值"], ["正常蓄水位", "100m", "105m"]])])
        m, by, conflicts, att, _ = run(d, "甲水库")
        self.assertEqual(m["正常蓄水位"], [])
        self.assertEqual(conflicts, [])
        self.assertEqual([(x["loc"], x["raw"]) for x in att["pending"]], [("T001", "100m"), ("T001", "105m")])
        self.assertIn("表格归属不明", att["pending"][0]["reason"])                         # 表头、行名都没有对象名
        self.assertIn("未参与比对", att["pending"][0]["reason"])
        self.assertEqual(by["正常蓄水位"]["pending_count"], 2)                           # 卡上标出有待核实

    def test_object_only_in_table_header_still_gives_header_evidence(self):
        d = doc([P(0, "本水库正常蓄水位100m，总库容1200万m3。")],
                [T("T001", [["项目", "甲水库", "乙水库"], ["正常蓄水位", "100m", "105m"]])])
        m, _, conflicts, att, _ = run(d, "甲水库")
        self.assertTrue(att["area_hit"])
        self.assertEqual(att["mode"], "bound")
        self.assertEqual([(x["loc"], x["nvalue"], x["object_basis"]) for x in m["正常蓄水位"]],
                         [("P0000", 100.0, "未点名"), ("T001", 100.0, "表头列")])
        self.assertEqual(att["excluded_other_object"], 1)                                # 乙水库那一列
        self.assertEqual(conflicts, [])

    def test_header_contradicting_row_label_goes_pending(self):
        d = doc([], [T("T001", [["项目", "青龙水库"], ["黄龙水库正常蓄水位", "105m"]])])
        m, _, _, att, _ = run(d, "青龙水库")
        self.assertEqual(m["正常蓄水位"], [])
        self.assertIn("证据矛盾", att["pending"][0]["reason"])
        self.assertIn("青龙水库", att["pending"][0]["reason"])
        self.assertIn("黄龙水库", att["pending"][0]["reason"])

    def test_feature_table_with_stage_columns_is_listed_not_compared(self):
        grid = [["青龙水库工程特性表", None, None, None], ["序号及名称", "单位", "除险加固设计", "本次改造后"],
                ["一、水文", "", "", ""], ["1.正常蓄水位", "m", "100.00", "100.00"],
                ["2.正常蓄水位以下库容", "万m3", "300", "300"], ["3.总库容", "万m3", "1200", "1260"],
                ["4.设计洪水位时最大下泄流量", "m3/s", "45", "48"]]
        d = doc([P(0, "青龙水库总库容1200万m3。")], [T("T017", grid, "工程投资匡算汇总表")])
        m, _, conflicts, att, _ = run(d, "青龙水库")
        self.assertEqual(where(m, "总库容"), [("P0000", 1200.0)])                          # 表里的 1260 不自动比
        self.assertEqual(conflicts, [])
        cells = {(x["field"], x["raw"], x["condition"]) for x in att["pending"]}
        self.assertEqual(cells, {("正常蓄水位", "100.00", "除险加固设计"), ("正常蓄水位", "100.00", "本次改造后"),
                                 ("总库容", "1200", "除险加固设计"), ("总库容", "1260", "本次改造后")})

    def test_station_and_result_tables_are_not_touched(self):
        d = doc([], [T("T004", [["站名", "所在河流", "控制流域面积（km2）"], ["铁路坪", "杨村水", "311"], ["岭底", "十五都港", ""]]),
                     T("T008", [["序号", "设计工况", "正常蓄水位（m）", "最高调洪水位（m）"], ["1", "P=3.3%", "100.00", "101.20"]])])
        _, _, _, att, _ = run(d, "青龙水库")
        self.assertEqual(att["pending"], [])

    def test_object_rows_table_binds_by_row_name(self):
        d = doc([], [T("T001", [["项目", "数值"], ["青龙水库正常蓄水位", "100m"], ["黄龙水库正常蓄水位", "105m"]])])
        m, _, conflicts, att, _ = run(d, "青龙水库")
        # 表头只是“数值”，行名点了对象：按行名归属——青龙的一行计入，黄龙的一行排除
        self.assertEqual([(x["loc"], x["nvalue"], x["object_basis"], x["object"]) for x in m["正常蓄水位"]],
                         [("T001", 100.0, "行名", "青龙水库")])
        self.assertEqual(att["excluded_other_object"], 1)
        self.assertEqual(att["pending"], [])
        self.assertEqual(conflicts, [])
        # 行名点了对象、表头却是工况：对象清楚但列的口径不明，仍转待核实，不自动比对
        d = doc([], [T("T001", [["项目", "除险加固设计", "本次改造后"], ["青龙水库正常蓄水位", "100.00", "100.00"]])])
        m, _, conflicts, att, _ = run(d, "青龙水库")
        self.assertEqual(m["正常蓄水位"], [])
        self.assertEqual(sorted(x["reason"][:6] for x in att["pending"]), ["表格列为工况", "表格列为工况"])


class PendingTests(unittest.TestCase):
    def test_coordinated_objects_in_one_clause_go_pending(self):
        d = doc([P(0, "青龙水库和黄龙水库正常蓄水位为100m。")])
        m, _, conflicts, att, _ = run(d, "青龙水库")
        self.assertEqual(m["正常蓄水位"], [])
        self.assertEqual(conflicts, [])
        self.assertIn("多对象并列", att["pending"][0]["reason"])

    def test_multi_object_sentence_without_naming_in_this_clause_goes_pending(self):
        # 七星报告实测：同一句里先点了两座水库，后面“铁路坪水文站控制流域面积311km2”没点名
        d = doc([P(0, "军潭水库坝址控制流域面积350km2，青龙水库控制流域面积219km2，区间面积131km2，"
                     "铁路坪水文站控制流域面积为311km2。")])
        m, by, conflicts, att, _ = run(d, "青龙水库")
        self.assertEqual(where(m, "集雨面积"), [("P0000", 219.0)])                          # 自家的 219 不再被整段排除
        self.assertEqual(conflicts, [])
        self.assertEqual(att["excluded_other_object"], 2)                                # 军潭的 350、水文站的 311 都不进来
        self.assertEqual(att["pending"], [])
        # 每个取值所在分句都点了名：各归各的，没有待核实
        d["paragraphs"][0]["text"] = ("军潭水库坝址控制流域面积350km2，青龙水库控制流域面积219km2，"
                                      "黄龙水库控制流域面积285km2，区间面积131km2。")
        m, by, conflicts, att, _ = run(d, "青龙水库")
        self.assertEqual(where(m, "集雨面积"), [("P0000", 219.0)])
        self.assertEqual(att["pending"], [])
        # 这一分句没点名、前面的分句点了本对象和别的对象：判断不了属于谁 → 待核实
        d["paragraphs"][0]["text"] = "军潭水库控制流域面积350km2，青龙水库控制流域面积219km2，集水面积285km2。"
        m, by, conflicts, att, _ = run(d, "青龙水库")
        self.assertEqual([(x["raw"], x["reason"][:5]) for x in att["pending"]], [("285km2", "多对象同句")])
        self.assertEqual(conflicts, [])
        self.assertEqual(by["集雨面积"]["pending_count"], 1)

    def test_pending_values_take_no_part_in_numeric_revision(self):
        import numeric_guard
        d = doc([P(0, "青龙水库正常蓄水位为100m。"), P(1, "青龙水库正常蓄水位为105m。"), P(2, "黄龙水库正常蓄水位为88m。")])
        spec = fm.load_spec("reservoir")
        spec["_area"] = "甲水厍"                                                        # 对象名拼错：整篇转待核实
        fs, cs = numeric_guard._fact_snapshot(d, spec)
        self.assertEqual(cs, [])                                                         # 待核实的取值不构成冲突，也就没有“事实多数派”修订依据
        self.assertEqual(len(spec["_attribution"]["pending"]), 3)

    def test_model_candidates_go_through_attribution_too(self):
        d = doc([P(0, "青龙水库正常蓄水位100m。"), P(1, "黄龙水库正常蓄水位105m。")])
        base = TMP / self.id().rsplit(".", 1)[-1]
        shutil.rmtree(base, ignore_errors=True)
        base.mkdir(parents=True)
        # 确定性正则抽不到“汛限水位”写法的死水位，模型候选补上：本对象的采纳，别家对象的拒绝
        cands = [{"field": "死水位", "loc": "P0000", "quote": "汛限水位99m", "value": "99", "unit": "m"},
                 {"field": "死水位", "loc": "P0001", "quote": "汛限水位104m", "value": "104", "unit": "m"}]
        d["paragraphs"][0]["text"] += "汛限水位99m。"
        d["paragraphs"][1]["text"] += "汛限水位104m。"
        (base / "pass1.json").write_text(json.dumps({"candidates": cands}, ensure_ascii=False), encoding="utf-8")
        spec = fm.load_spec("reservoir")
        spec["_area"] = "青龙水库"
        m = fm.extract_mentions(d, spec)
        self.assertEqual(m["死水位"], [])                                                  # 确定性抽取没有命中
        log = fm.add_candidates(d, spec, m, base / "pass1.json")
        self.assertEqual([(x["accepted"], x["reason"]) for x in log], [(True, "confirmed_by_rescan"), (False, "other_object")])
        kept = [x for x in m["死水位"] if x.get("source") == "model_candidate_confirmed"]
        self.assertEqual([(x["loc"], x["nvalue"], x["object"], x["object_basis"]) for x in kept],
                         [("P0000", 99.0, "青龙水库", "段落点名")])
        self.assertEqual(spec["_attribution"]["excluded_other_object"], 2)              # 正常蓄水位 105 + 候选 104
        facts, conflicts = fm.build_facts(m, spec)
        self.assertEqual(conflicts, [])

    def test_outputs_list_pending_and_notice(self):
        base = TMP / self.id().rsplit(".", 1)[-1]
        shutil.rmtree(base, ignore_errors=True)
        (base / "extract").mkdir(parents=True)
        (base / "extract/doc.json").write_text(json.dumps(TWO_RES, ensure_ascii=False), encoding="utf-8")
        p = subprocess.run([sys.executable, "-X", "utf8", str(ROOT / "scripts/facts/facts.py"), "--extract", str(base / "extract"),
                            "--pkg", "reservoir", "--area", "甲水库", "--out", str(base / "facts")],
                           cwd=str(ROOT), stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", errors="replace")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        att = json.loads((base / "facts/fact_attribution.json").read_text(encoding="utf-8"))
        self.assertEqual((att["area"], att["mode"], att["area_hit"]), ("甲水库", "bound", True))
        self.assertIn("归属依据", p.stdout)
        self.assertIn("表头列 2 条", p.stdout)


class ObjectNotHitTests(unittest.TestCase):
    def test_misspelled_area_in_multi_object_report_does_not_pool(self):
        d = doc([P(0, "甲水库位于甲县，正常蓄水位100m，总库容1200万m3。"), P(1, "乙水库位于乙县，正常蓄水位105m，总库容800万m3。")])
        m, by, conflicts, att, _ = run(d, "甲水厍")
        self.assertEqual(att["mode"], "unbound")
        self.assertFalse(att["area_hit"])
        self.assertEqual(conflicts, [])                                                   # 不再把两座水库混在一起比较
        self.assertEqual(m["正常蓄水位"], [])
        self.assertEqual(sorted(att["other_objects"]), ["乙水库", "甲水库"])
        self.assertEqual(len(att["pending"]), 4)
        self.assertEqual(sorted(att["affected_fields"]), ["总库容", "正常蓄水位"])
        self.assertIn("甲水厍", att["notice"])
        self.assertIn("甲水库", att["notice"])
        self.assertEqual(by["正常蓄水位"]["pending_count"], 2)

    def test_misspelled_suffix_still_binds_by_base_name_but_says_so(self):
        # 只错在后缀（“青龙水厍”）：主体名能对上“青龙水库”，归属照常做，但必须提示名字没有逐字出现
        d = doc([P(0, "青龙水库位于甲县，正常蓄水位100m。"), P(1, "黄龙水库正常蓄水位105m。"),
                 P(2, "青龙水库正常蓄水位100m，总库容1200万m3。")])
        m, _, conflicts, att, _ = run(d, "青龙水厍")
        self.assertEqual((att["mode"], att["area_hit"], att["literal_hit"]), ("bound", True, False))
        self.assertEqual([(x["loc"], x["object"]) for x in m["正常蓄水位"]], [("P0000", "青龙水库"), ("P0002", "青龙水库")])
        self.assertEqual(conflicts, [])
        self.assertIn("青龙水厍", att["notice"])
        self.assertIn("逐字出现", att["notice"])
        self.assertIn("青龙水库", att["notice"])

    def test_dominant_object_wins_over_a_passing_mention(self):
        # 溪山报告实测：77 处是溪山水库，只在一处顺带提到庆丰水库——按溪山水库归属，不因为提到别的库就整篇转待核实
        paras = [P(0, "溪山水库位于临川区，正常蓄水位61.0m，总库容366万m3。")]
        paras += [P(i, "溪山水库按正常蓄水位61.00m调洪，总库容366万m3复核。") for i in range(1, 8)]
        paras.append(P(8, "庆丰水库正常蓄水位45.0m，总库容900万m3，与本工程无直接水力联系。"))
        d = doc(paras)
        m, _, conflicts, att, _ = run(d, "两湖")
        self.assertEqual(att["mode"], "single_object")
        self.assertEqual(len(m["正常蓄水位"]), 8)                                       # P0000～P0007 八处都是溪山的
        self.assertEqual({x["object"] for x in m["正常蓄水位"]}, {"溪山水库"})             # 记的是报告里实际的写法
        self.assertEqual(att["excluded_other_object"], 2)                                # 庆丰的值排除
        self.assertEqual(conflicts, [])
        self.assertEqual(att["pending"], [])
        self.assertIn("溪山水库", att["notice"])
        self.assertIn("庆丰水库", att["notice"])

    def test_hydro_only_spec_is_untouched(self):
        # 不带水库包的规格不建归属器：安徽金标准快照用的 hydro 事实卡逐字节不变
        d = doc([P(0, "两湖耕地面积127万亩。"), P(1, "两湖耕地面积100万亩。")])
        m, _, conflicts, att, spec = run(d, "两湖", pkg="hydro")
        self.assertIsNone(att)
        self.assertNotIn("_attribution", spec)
        self.assertEqual(len(conflicts), 1)


class PipelineOutputTests(unittest.TestCase):
    """run.py 的日志与校审报告里要能看到归属提示和待核实清单（用合成小报告真跑一遍）。"""

    @classmethod
    def setUpClass(cls):
        import synth_report
        cls.tmp = tempfile.TemporaryDirectory()
        base = Path(cls.tmp.name)
        paras = [("h1", "1 工程概况"), ("h2", "1.1 基本情况"),
                 ("body", "青龙水库正常蓄水位100m，总库容1200万m3。"), ("body", "黄龙水库正常蓄水位105m，总库容800万m3。"),
                 ("body", "青龙水库正常蓄水位103m。"), ("h1", "2 结论"), ("body", "结论。")]
        tables = [("表1 工程特性表", ["序号及名称", "单位", "除险加固设计", "本次改造后"],
                   [["1.正常蓄水位", "m", "100.00", "100.00"], ["2.总库容", "万m3", "1200", "1260"]])]
        cls.src = synth_report.make_docx(base / "src/青龙水库报告.docx", paras, tables)
        cls.out = base / "out"
        p = subprocess.run([sys.executable, "-X", "utf8", str(ROOT / "scripts/run.py"), str(cls.src), "--out", str(cls.out),
                            "--yes", "--packages", "core,hydro,reservoir", "--mode", "fast", "--polish", "no", "--open", "no",
                            "--area", "青龙水厍"],                                         # 对象名拼错
                           cwd=str(ROOT), stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", errors="replace")
        if p.returncode not in (0, 1):
            raise AssertionError(p.stdout[-1500:])
        cls.log = (cls.out / "run.log").read_text(encoding="utf-8")

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_run_log_names_the_misspelled_object_and_the_pending_values(self):
        self.assertIn("[事实归属] 指定对象“青龙水厍”没有在报告里逐字出现", self.log)
        self.assertIn("未参与冲突判定与数字修订", self.log)

    def test_report_shows_notice_and_pending_table(self):
        md = (self.out / "校审报告.md").read_text(encoding="utf-8")
        html = (self.out / "校审报告.html").read_text(encoding="utf-8")
        for needle in ("对象归属提示", "青龙水厍", "待核实的取值"):
            self.assertIn(needle, md, needle)
            self.assertIn(needle, html, needle)
        self.assertIn("fact_attribution.json", html)
        att = json.loads((self.out / "facts/fact_attribution.json").read_text(encoding="utf-8"))
        self.assertEqual((att["mode"], att["literal_hit"]), ("bound", False))
        facts_md = (self.out / "facts/facts.md").read_text(encoding="utf-8")
        self.assertIn("待核实的取值", facts_md)
        self.assertIn("表格列为工况", facts_md)
        issues = json.loads((self.out / "issues.json").read_text(encoding="utf-8"))
        self.assertFalse([i for i in issues if i.get("source") == "facts" and "黄龙" in json.dumps(i, ensure_ascii=False)])


class HelperTests(unittest.TestCase):
    def test_same_object_rules(self):
        self.assertTrue(fm._same_object("七星水电站", "七星水库"))
        self.assertTrue(fm._same_object("乐平电站", "乐平水利枢纽"))
        self.assertFalse(fm._same_object("新七星水库", "七星水库"))
        self.assertFalse(fm._same_object("甲水库", "甲水厍"))
        self.assertFalse(fm._same_object("", "七星水库"))

    def test_canonical_base_strips_only_function_words(self):
        self.assertEqual(fm._canonical_base("其中枫林"), "枫林")
        self.assertEqual(fm._canonical_base("月七星"), "七星")
        self.assertEqual(fm._canonical_base("新七星"), "新七星")
        self.assertEqual(fm._canonical_base("枫林"), "枫林")

    def test_condition_hint(self):
        t1 = "按下游十年一遇设计洪水位28.16m复核"
        self.assertEqual(fm._condition(t1, t1.index("设计洪水位")), "按下游十年一遇")
        t2 = "施工期挡水，下游十年一遇设计洪水位28.16m"
        self.assertEqual(fm._condition(t2, t2.index("设计洪水位")), "下游十年一遇")


class P2MultiObjectAndSubDamTests(unittest.TestCase):
    """2026大纲实测 P2 回归：多对象非水库设施排除、同类泛词不误拆分、同级他对象章节排除、主副坝分体不报假冲突、换算单位展示。"""

    def test_same_area_repeated_with_verb_prefix_does_not_go_pending(self):
        # 2026大纲 P1214：同段先后出现“柘林水库”与“批复柘林水库”以及“土坝水库/河川水库”泛词
        d = doc([
            P(0, "柘林水库是一座大型水电工程。1999年国家批复柘林水库扩建工程。"
                 "水库正常蓄水位65.0m，设计洪水位70.13m，校核洪水位73.01m，是目前国内已建成的土坝水库，为多年调节河川水库。",
              "编制区域概况 / 柘林水库"),
            P(1, "本报告同时介绍东港水库与郭家滩水电站。", "编制区域概况 / 综述"),
        ])
        m, by, conflicts, att, _ = run(d, "柘林水库")
        self.assertEqual(att["pending"], [])
        self.assertEqual(where(m, "正常蓄水位"), [("P0000", 65.0)])
        self.assertEqual(where(m, "设计洪水位"), [("P0000", 70.13)])
        self.assertEqual(where(m, "校核洪水位"), [("P0000", 73.01)])
        self.assertEqual(conflicts, [])

    def test_non_reservoir_facilities_regional_agg_and_sibling_sections_excluded(self):
        d = doc([
            P(0, "柘林水库坝址以上集水面积9340km²，设计洪水位70.13m。", "编制区域概况 / 柘林水库"),
            P(1, "信江双港航运枢纽工程位于下游3km，坝址控制流域面积21841km²。工程正常蓄水位12.0m，设计洪水位21.48m，总库容10.639亿m³。",
              "编制区域概况 / 鄱阳县"),
            P(2, "已建水库249座，总库容3.76亿m³。", "编制区域概况 / 乐平市"),
            P(3, "新建文博排涝站，集雨面积0.6km²。", "编制区域概况 / 婺源县"),
            P(4, "电站总库容2620万m³，正常蓄水位107.50m，设计洪水位110.28m。", "编制区域概况 / 北岸水"),
            P(5, "另有清华水库、段莘水库、郭家滩水电站。", "编制区域概况 / 综述"),
        ])
        m, by, conflicts, att, _ = run(d, "柘林水库")
        self.assertEqual(conflicts, [])
        self.assertEqual(where(m, "集雨面积"), [("P0000", 9340.0)])
        self.assertEqual(where(m, "设计洪水位"), [("P0000", 70.13)])
        self.assertEqual(where(m, "总库容"), [])
        self.assertGreaterEqual(att["excluded_other_object"], 6)

    def test_sub_dam_structures_disjoint_no_conflict_but_same_dam_conflicts(self):
        # 主坝与Ⅰ/Ⅱ/Ⅲ副坝分体取值不报冲突
        d = doc([
            P(0, "主坝坝顶高程73.5m，最大坝高63.5m。", "编制区域概况 / 柘林水库"),
            P(1, "Ⅰ副坝坝顶高程73.4m，最大坝高20.7m。", "编制区域概况 / 柘林水库"),
            P(2, "Ⅱ副坝坝顶高程74.8m，最大坝高3m。", "编制区域概况 / 柘林水库"),
            P(3, "Ⅲ副坝坝顶高程73.4m，最大坝高18.4m。", "编制区域概况 / 柘林水库"),
        ])
        _, by, conflicts, _, _ = run(d, "柘林水库")
        self.assertEqual(conflicts, [])
        self.assertEqual(by["坝顶高程"]["status"], "sub_object_multi")
        self.assertEqual(by["最大坝高"]["status"], "sub_object_multi")

        # 若同一座主坝出现两个不同高程，必须照常报冲突！
        d2 = doc([
            P(0, "主坝坝顶高程73.5m。", "编制区域概况 / 柘林水库"),
            P(1, "主坝坝顶高程74.2m。", "编制区域概况 / 柘林水库"),
        ])
        _, by2, conflicts2, _, _ = run(d2, "柘林水库")
        self.assertEqual(len(conflicts2), 1)
        self.assertEqual(conflicts2[0]["key"], "坝顶高程")

    def test_scaled_unit_conflict_summary_displays_original_and_converted_unit(self):
        d = doc([
            P(0, "甲水库总库容10.639亿m³。"),
            P(1, "甲水库总库容2620万m³。"),
        ])
        _, _, conflicts, _, _ = run(d, "甲水库")
        self.assertEqual(len(conflicts), 1)
        s = conflicts[0]["summary"]
        self.assertIn("10.639亿m³（折合106390万m3）", s)
        self.assertNotIn("10.639万m3", s)
        self.assertIn("2620万m3", s)


if __name__ == "__main__":
    unittest.main()
