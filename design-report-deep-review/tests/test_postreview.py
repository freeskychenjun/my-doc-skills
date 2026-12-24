# -*- coding: utf-8 -*-
"""两份真实报告实测后四项决定的回归测试（2026-12-19）。

补充建议 / 事实卡作用域与约数 / 待复核计算命题 / 容差计入输入取整 / 水库检查包。
每条测试都对应实测里真实出过的问题，不是为了覆盖率写的。
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SELFTEST = ROOT / "_run" / "_selftest"
for _p in ("facts", "calc", "evidence", "issues"):
    if str(ROOT / "scripts" / _p) not in sys.path:
        sys.path.insert(0, str(ROOT / "scripts" / _p))
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

import facts as facts_mod  # noqa: E402
import formula_lib  # noqa: E402
import numeric_guard  # noqa: E402
import pending_props as pp  # noqa: E402


def run_py(args):
    r = subprocess.run([sys.executable, "-X", "utf8", *[str(a) for a in args]],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    return r.returncode, (r.stdout or "") + (r.stderr or "")


def write(path: Path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")


def load(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def mini_doc(paras):
    return {"paragraphs": [{"pid": f"P{i:04d}", "ix": i, "kind": "body", "text": t, "section": ""}
                           for i, t in enumerate(paras)], "tables": []}


class SupplementTests(unittest.TestCase):
    """低置信但两遍复核一致且查证通过的候选是“补充建议”，不进问题单；补充建议不能吸收主清单候选。"""

    def setUp(self):
        base = SELFTEST / "supplements"
        shutil.rmtree(base, ignore_errors=True)
        paras = [
            "水库设计规模（死水位、正常蓄水位等）未发生重大变化。第8章给出正常蓄水位61.00m、死水位50.40m。",
            "调度方案未明确汛限水位数值。",
            "溢洪道全长298.1m。",
            "报告未附洪水风险图。",
            "管理用房人均面积取值依据不足。",
        ]
        write(base / "extract" / "doc.json", mini_doc(paras))
        write(base / "issues.json", [])
        write(base / "findings.json", [])

        def cand(i, loc, quote, detail, conf):
            return {"pkg": "core", "req_name": "语义", "sev": "B", "evi": "E4", "loc": loc, "quote": quote,
                    "detail": detail, "suggest": "核实", "fix": "comment", "confidence": conf}

        cands = [
            # 低置信，陈述里引用了 P0001 并带了 50.40、61.00 两个特征数
            cand(0, "P0001", "未明确汛限水位", "调度方案未明确汛限水位，而 P0000 列出正常蓄水位61.00m、死水位50.40m", 0.62),
            # 高置信，与 #0 同源（引用 P0001，同样带 61.00/50.40 两个特征数）：应由它进主清单
            cand(1, "P0000", "水库设计规模（死水位、正常蓄水位等）未发生重大变化",
                 "该句只有原因分句缺少结果主句；另第8章给出正常蓄水位61.00m、死水位50.40m，而汛限水位全篇未给数值（P0001）", 0.85),
            # 低置信、复核一致：补充建议
            cand(2, "P0002", "全长298.1m", "分段长度未列出，298.1m 无法核对", 0.65),
            # 低置信、两遍不一致：保留 pass_conflict，不再记 low_confidence
            cand(3, "P0003", "未附洪水风险图", "未附洪水风险图", 0.65),
            # 低置信、S6 未通过：rejected_by_s6
            cand(4, "P0004", "人均面积取值依据不足", "人均面积依据不足", 0.65),
        ]
        write(base / "tasks" / "out" / "S4-test.json", {"task_id": "S4-test", "candidates": cands})
        keys = [f"S4-test#{i}" for i in range(5)]

        def passes(decisions):
            return [{"candidate_key": k, "decision": d, "reason": "一致"} for k, d in zip(keys, decisions)]

        write(base / "tasks" / "out" / "S5-pass1-b01.json",
              {"task_id": "S5-pass1-b01", "passes": {"pass1": passes(["keep", "keep", "keep", "keep", "keep"])}})
        write(base / "tasks" / "out" / "S5-pass2-b01.json",
              {"task_id": "S5-pass2-b01", "passes": {"pass2": passes(["keep", "keep", "keep", "drop", "keep"])}})
        write(base / "tasks" / "out" / "S6-verify-b01.json", {"task_id": "S6-verify-b01", "verified": [
            {"candidate_key": k, "ok": ok, "evi": "E3", "source": "P0000 原文", "note": ""}
            for k, ok in zip(keys, [True, True, True, True, False])]})
        self.base = base
        self.code, self.out = run_py([ROOT / "scripts/issues/semantic_collect.py", "--run", base, "--min-confidence", "0.7"])

    def test_main_list_and_supplements_split(self):
        self.assertEqual(self.code, 0, self.out)
        issues = [i for i in load(self.base / "issues.json") if i.get("source") == "semantic"]
        sups = load(self.base / "supplements.json")
        # 主清单只收够得上阈值的 #1；被它顶替的 #0 让了位
        self.assertEqual([i["semantic"]["candidate_key"] for i in issues], ["S4-test#1"])
        self.assertEqual([s["candidate_key"] for s in sups], ["S4-test#2"])
        self.assertEqual(sups[0]["id"], "SP0001")
        self.assertEqual(sups[0]["s6"]["state"], "ok")
        sug = {s["candidate_key"]: s for s in load(self.base / "suggestions.json")}
        self.assertEqual(sug["S4-test#0"]["status"], "duplicate")
        self.assertEqual(sug["S4-test#0"]["duplicate_of"], "S4-test#1")
        # 没人复核一致的低置信候选保留真实状态，不再笼统记 low_confidence
        self.assertEqual(sug["S4-test#3"]["status"], "pass_conflict")
        self.assertEqual(sug["S4-test#4"]["status"], "rejected_by_s6")
        self.assertNotIn("low_confidence", {s["status"] for s in sug.values()})
        rep = load(self.base / "semantic_report.json")
        self.assertEqual(rep["counts"]["supplements"], 1)
        self.assertEqual(rep["by_status"]["supplement"], 1)
        stats = load(self.base / "issues_stats.json")
        self.assertEqual(stats["semantic"]["supplements"], 1)
        self.assertEqual(stats["total"], 1)

    def test_lower_threshold_puts_them_in_main_list(self):
        code, out = run_py([ROOT / "scripts/issues/semantic_collect.py", "--run", self.base, "--min-confidence", "0.6"])
        self.assertEqual(code, 0, out)
        issues = [i for i in load(self.base / "issues.json") if i.get("source") == "semantic"]
        # 阈值降到 0.6 后 #0 自己够得上主清单，先到先得；#1 与它同源，只留一条
        self.assertEqual({i["semantic"]["candidate_key"] for i in issues}, {"S4-test#0", "S4-test#2"})
        self.assertEqual(load(self.base / "supplements.json"), [])


class FactScopeTests(unittest.TestCase):
    """事实卡绑定具名对象；约数只当证据；子口径不计入；“万km²”不并入。"""

    PARAS = [
        "瓦埠湖涝区是安徽省沿淮商品粮生产基地之一，耕地面积近60万亩，水土资源良好。",
        "瓦埠湖涝区为瓦埠湖沿湖低易涝区域，涝区面积567.5km2，保护耕地57万亩，涉及2市5县。",
        "由表6.3.2可知，瓦埠湖蓄滞洪区25.0m高程以下的耕地面积总计66.1万亩。圩堤保护范围之外，25.0m以下耕地面积为48.7万亩，其中20.0m以下分布耕地3.1万亩。",
        "按上述原则，确定瓦埠湖排涝站工程治理面积182.6km2。",
        "涝区治理范围：规划2035年前重点治理淮南两湖区等17个二级涝区，治理面积6万km2，其中已治理达标区域原则上不列入。",
    ]

    def mentions(self, key, area):
        spec = facts_mod.load_spec("hydro")
        spec["_area"] = area
        return facts_mod.extract_mentions(mini_doc(self.PARAS), spec)[key]

    def test_named_object_scope_resolves_area(self):
        ms = self.mentions("耕地面积", "瓦埠湖")
        self.assertEqual([m["loc"] for m in ms], ["P0000"])
        self.assertTrue(ms[0].get("approx"))
        self.assertEqual(ms[0]["nvalue"], 60.0)
        # 保护耕地是另一个量；高程带内的耕地是分项——都不该进这张卡
        self.assertNotIn("P0001", {m["loc"] for m in ms})
        self.assertNotIn("P0002", {m["loc"] for m in ms})
        # 默认对象名仍是安徽样例的“两湖”，瓦埠湖的句子抽不到
        self.assertEqual(self.mentions("耕地面积", "两湖"), [])

    def test_approx_only_card_is_marked(self):
        spec = facts_mod.load_spec("hydro")
        spec["_area"] = "瓦埠湖"
        doc = mini_doc(self.PARAS + [self.PARAS[0].replace("近60", "约60")])
        all_m = facts_mod.extract_mentions(doc, spec)
        fs, conflicts = facts_mod.build_facts(all_m, spec)
        card = next(f for f in fs if f["key"] == "耕地面积")
        self.assertTrue(card["approx_only"])
        self.assertEqual(card["clusters"][0]["approx"], 2)
        self.assertEqual(conflicts, [])

    def test_breakdown_and_planning_scale_are_excluded(self):
        gm = self.mentions("治理面积", "两湖")
        # “××工程治理面积”是同口径的别处写法；“治理面积6万km2”是规划尺度，不并入
        self.assertEqual([(m["loc"], m["nvalue"]) for m in gm], [("P0003", 182.6)])

    def test_approx_majority_cannot_justify_revision(self):
        issue = {"id": "I1", "loc": ["P0001"], "quote": "保护耕地57万亩", "fix": "revise",
                 "revision": {"before": "57", "after": "60", "basis": {
                     "type": "fact_majority", "fact": "耕地面积", "majority": 60.0, "majority_count": 3,
                     "total": 4, "support_locs": ["P0000", "P0002", "P0004"],
                     "clusters": [{"value": 60.0, "count": 3, "locs": ["P0000", "P0002", "P0004"]},
                                  {"value": 57.0, "count": 1, "locs": ["P0001"]}],
                     "majority_approx_only": True}}}
        res = numeric_guard._check_unique_fact(issue, mini_doc([]), issue["revision"]["basis"])
        self.assertFalse(res["passed"])
        self.assertIn("约数", res["reason"])


class PendingPropsTests(unittest.TestCase):
    """待复核命题：已有量只在引文里找；并列值全给；同段共现的候选排在近处无关的“15台”前面。"""

    DOC = mini_doc([
        "瓦埠湖排涝站为新建工程。泵站设计流量为295m3/s，总装机25200kW。",
        "为管理需要购置计算机15台、传真机1台及打印机2台。",
        "排涝站设计排涝流量295m3/s，设6台立式轴流泵，单机装机功率4200kW，泵站总装机25200kW。",
        "瓦埠湖涝区城南防洪圈圩保庄圩、东津圩排涝模数分别为3.2m3/s/km2和4.4m3/s/km2，抽排能力为20年一遇。",
    ])
    CALC = [
        {"id": "C0011", "rule": "installed_capacity_uniform", "status": "skip", "loc": ["P0000"],
         "quote": "泵站设计流量为295m3/s，总装机25200kW", "reason": "句中未同时给出 台数/单机功率/总装机"},
        {"id": "C0002", "rule": "drainage_modulus", "status": "skip", "loc": ["P0003"],
         "quote": "城南防洪圈圩保庄圩、东津圩排涝模数分别为3.2m3/s/km2和4.4m3/s/km2", "reason": "并列模数"},
    ]

    def test_have_missing_and_candidate_ranking(self):
        items = pp.build_pending(self.DOC, self.CALC)
        self.assertEqual(len(items), 2)
        cap, mod = items
        self.assertEqual(cap["have"]["T"]["value"], 25200)
        self.assertEqual(cap["missing"], ["N", "P"])
        self.assertEqual(cap["candidates"]["N"][0]["loc"], "P0002")       # 同段还有单机功率、总装机
        self.assertNotIn("P0001", {c["loc"] for c in cap["candidates"]["N"]})   # 计算机不是机组
        self.assertEqual(cap["candidates"]["P"][0]["value"], 4200)
        self.assertEqual(cap["proposition_template"]["inputs"]["N"]["value"], None)
        self.assertEqual(mod["have"]["q"]["values"], [3.2, 4.4])
        self.assertTrue(mod["ranged"])
        self.assertEqual(mod["missing"], ["Q", "F"])
        self.assertTrue(mod["subject"].endswith("保庄圩"))

    def test_parallel_values_are_all_captured(self):
        text = "靠山圩、邱家沟圩、姚家湖圩3个圩口现状排涝模数分别为0.45、0.83和0.33m3/s/km2"
        hits = pp._find_all(text, r"(?:排涝模数|模数)", pp.U_MOD)
        self.assertEqual(hits[0]["values"], [0.45, 0.83, 0.33])
        self.assertEqual(pp._subject_of("洛河洼片现状仅有幸福排涝站排涝模数约为0.71"), "幸福排涝站")
        self.assertEqual(pp._subject_of("现状泵站5台机组，总装机550kW"), "")     # “泵站”太泛，不如不给

    def test_merge_and_processed(self):
        run = SELFTEST / "pending"
        shutil.rmtree(run, ignore_errors=True)
        prop = {"pending_id": "PP0001", "formula": "N*P", "inputs": {"N": 6, "P": 4200}, "stated": 25200}
        write(run / "tasks" / "out" / "S4-calc.json",
              {"task_id": "S4-calc", "rows": [], "propositions": [prop, {"formula": "N*P", "inputs": {}}],
               "unresolved": [{"pending_id": "PP0002", "reason": "全文未给出"}]})
        info = pp.merge_propositions(run, [])
        self.assertEqual((info["propositions"], info["unresolved"]), (1, 1))   # 空 inputs 的不算命题
        self.assertEqual(pp.processed_ids(run), {"PP0001": "proposition", "PP0002": "unresolved"})
        # 没有任务输出时不碰已有文件
        (run / "tasks" / "out" / "S4-calc.json").unlink()
        before = (run / "calc_propositions.json").read_text(encoding="utf-8")
        self.assertTrue(pp.merge_propositions(run, []).get("skipped"))
        self.assertEqual((run / "calc_propositions.json").read_text(encoding="utf-8"), before)


class ToleranceTests(unittest.TestCase):
    """命题容差计入输入取整：3.2×17.8=56.96 对 57.7 是取整，不是错；整数输入不放宽；真错仍然不通过。"""

    def ev(self, **kw):
        return formula_lib.evaluate_proposition({"loc": "P0001", "quote": "x", **kw})

    def test_rounded_input_passes_with_reason(self):
        r = self.ev(formula="drainage_discharge", stated=57.7,
                    inputs={"q": {"value": 3.2, "unit": "m3/s/km2"}, "F": {"value": 17.8, "unit": "km2"}})
        self.assertEqual(r["status"], "pass")
        self.assertEqual(r["tolerance_source"], "输入取整")
        self.assertAlmostEqual(r["tolerance"], 1.05)           # 0.05×17.8 + 0.05×3.2

    def test_real_error_still_fails(self):
        r = self.ev(formula="drainage_discharge", stated=60.7,
                    inputs={"q": {"value": 3.2, "unit": "m3/s/km2"}, "F": {"value": 17.8, "unit": "km2"}})
        self.assertEqual(r["status"], "fail")

    def test_integer_inputs_are_not_relaxed(self):
        r = self.ev(formula="N*P", stated=2510, inputs={"N": 6, "P": 4200})
        self.assertEqual(r["status"], "fail")
        self.assertEqual(r["tolerance_source"], "末位±1")

    def test_explicit_tolerance_wins(self):
        r = self.ev(formula="drainage_discharge", stated=57.7, tolerance=0.1,
                    inputs={"q": {"value": 3.2, "unit": "m3/s/km2"}, "F": {"value": 17.8, "unit": "km2"}})
        self.assertEqual((r["status"], r["tolerance_source"]), ("fail", "命题指定"))


class ReservoirPackageTests(unittest.TestCase):
    """水库包：多包字段合并；历史阶段值与要求值不计入；洪峰只罗列。"""

    DOC = mini_doc([
        "水库原设计洪水标准为30年一遇，设计洪水位61.62m，原校核洪水标准为300年一遇，校核洪水位61.89m。",
        "按本次设计洪水位61.66m复核，设计所需坝顶高程63.38m，坝顶超高不满足要求；"
        "非常运用（校核洪水位62.09m）工况下，设计所需坝顶高程63.12m，较现状坝顶高程63.00m高0.12m。",
        "大坝为均质土坝，坝顶高程63.00m，坝顶长175.0m，最大坝高16.2m。",
        "溪山水库坝址30年一遇设计洪峰流量为45.2m³/s，300年一遇校核洪峰流量为70.3m³/s。",
    ])

    def test_specs_merge(self):
        spec = facts_mod.load_spec("hydro,reservoir")
        self.assertEqual(spec["package"], "hydro,reservoir")
        self.assertEqual(len(spec["fields"]), 39)
        self.assertIsNone(facts_mod.load_spec("no-such-package"))

    def test_historical_and_required_values_are_excluded(self):
        spec = facts_mod.load_spec("reservoir")
        m = facts_mod.extract_mentions(self.DOC, spec)
        self.assertEqual([x["loc"] for x in m["设计洪水位"]], ["P0001"])      # 原设计的 61.62 不算
        self.assertEqual([x["loc"] for x in m["校核洪水位"]], ["P0001"])      # 原校核的 61.89 不算
        self.assertEqual(sorted(x["loc"] for x in m["坝顶高程"]), ["P0001", "P0002"])   # 所需 63.38/63.12 不算，现状 63.00 保留
        fs, conflicts = facts_mod.build_facts(m, spec)
        by = {f["key"]: f for f in fs}
        self.assertEqual(by["设计洪水位"]["value"], 61.66)
        self.assertEqual(by["坝顶高程"]["status"], "consistent")
        self.assertEqual(conflicts, [])
        peak = by["设计洪峰流量"]
        self.assertEqual(peak["policy"], "info")
        self.assertEqual(len(peak["clusters"]), 1)

    def test_package_recommendation(self):
        import run
        self.assertIn("reservoir", run.recommend_packages(Path("某水库改造提升报告.docx")))
        self.assertIn("reservoir", run.recommend_packages(Path("某大坝安全评价.docx")))
        self.assertNotIn("reservoir", run.recommend_packages(Path("某排涝站工程规划报告.docx")))


class ReservoirObjectScopeTests(unittest.TestCase):
    """水库包按对象名绑定（object_bind）：多水库报告不把各水库的特征值池成假冲突；集雨面积覆盖多种写法。"""

    def doc(self, paras):
        # paras: [(text, section)]；section 用来验证段落没点名时的归属回退
        return {"paragraphs": [
            {"pid": f"P{i:04d}", "ix": i, "kind": "body", "text": t, "section": sec}
            for i, (t, sec) in enumerate(paras)
        ], "tables": []}

    PARAS = [
        ("七星水库位于信江支流丰溪河十五都港上游，是一座中型水库，坝址控制流域面积219km2。"
         "水库死水位310m，相应库容1962万m3；正常蓄水位339.50m，相应库容9528万m3；设计洪水位（P=1%）339.8m。"
         "总库容9993万m3。", "梯级电站工程简介 / 梯级电站基本情况"),
        ("条铺水库位于上饶市广丰区铜钹山镇条铺林场，坝址以上流域面积285.6km2。"
         "水库正常蓄水位为242.5m，死水位为234.5m，校核洪水位242.95m，相应总库容429万m3。",
         "梯级电站工程简介 / 梯级电站基本情况"),
        ("军潭水库为年调节中型水库，坝址以上控制流域面积350km2，水库正常蓄水位218.15m，"
         "死水位188.15m，总库容4627万m3。军潭水库将承接七星水库的调节流量。",
         "梯级电站工程简介 / 梯级电站基本情况"),
        ("洪水入库后，库水位将逐渐上升；当库水位高于正常蓄水位 339.50m 时，水库开始泄洪：",
         "梯级电站工程简介 / 水库调度规程 / 七星水库 / 防洪调度"),
        ("洪水入库后，库水位将逐渐上升；当库水位高于正常蓄水位 218.15m 时，水库开始泄洪：",
         "梯级电站工程简介 / 水库调度规程 / 军潭水库 / 防洪调度"),
        ("十五都港流域面积376km2，其中省外部分面积为120.8km2。",
         "梯级电站工程简介 / 流域概况"),
    ]

    def mentions(self, key, area, paras=None):
        spec = facts_mod.load_spec("reservoir")
        spec["_area"] = area
        return facts_mod.extract_mentions(self.doc(paras or self.PARAS), spec)[key]

    def test_multi_reservoir_not_pooled_into_false_conflicts(self):
        spec = facts_mod.load_spec("reservoir")
        spec["_area"] = "七星水库"
        m = facts_mod.extract_mentions(self.doc(self.PARAS), spec)
        # 总库容/死水位/集雨面积只取七星水库自己的值（条铺、军潭的句子不进来）
        self.assertEqual([(x["loc"], x["nvalue"]) for x in m["总库容"]], [("P0000", 9993.0)])
        self.assertEqual([(x["loc"], x["nvalue"]) for x in m["死水位"]], [("P0000", 310.0)])
        self.assertEqual([(x["loc"], x["nvalue"]) for x in m["集雨面积"]], [("P0000", 219.0)])
        # 正常蓄水位：P0000 点名七星 + P0003 靠 section 归到七星；军潭的 218.15 与条铺的 242.5 不进
        self.assertEqual(sorted((x["loc"], x["nvalue"]) for x in m["正常蓄水位"]),
                         [("P0000", 339.5), ("P0003", 339.5)])
        # 设计洪水位允许“设计洪水位（P=1%）339.8m”写法
        self.assertEqual([(x["loc"], x["nvalue"]) for x in m["设计洪水位"]], [("P0000", 339.8)])
        facts, conflicts = facts_mod.build_facts(m, spec)
        self.assertEqual(conflicts, [])
        by = {f["key"]: f for f in facts}
        self.assertEqual(by["总库容"]["status"], "single")
        self.assertEqual(by["正常蓄水位"]["status"], "consistent")

    def test_switch_area_follows_the_object(self):
        m = self.mentions("总库容", "军潭水库")
        self.assertEqual([(x["loc"], x["nvalue"]) for x in m], [("P0002", 4627.0)])
        m2 = self.mentions("正常蓄水位", "军潭水库")
        # P0004 靠 section 归军潭；P0003 归七星、P0001 属条铺，均被排除
        self.assertEqual(sorted(x["loc"] for x in m2), ["P0002", "P0004"])
        self.assertNotIn(339.5, [x["nvalue"] for x in m2])

    def test_area_absent_in_multi_object_report_does_not_pool(self):
        # 2026-12-24 起口径变了（优化方案 §3.2）：--area 没命中、报告里又有多个对象时，不再放宽过滤——
        # 旧口径是把三座水库的总库容全池进同一张卡、造出假冲突。现在全部转待核实、不进事实卡，并提示实际候选对象。
        spec = facts_mod.load_spec("reservoir")
        spec["_area"] = "两湖"
        m = facts_mod.extract_mentions(self.doc(self.PARAS), spec)
        self.assertEqual(m["总库容"], [])
        facts, conflicts = facts_mod.build_facts(m, spec)
        self.assertEqual(conflicts, [])
        att = spec["_attribution"]
        self.assertEqual(att["mode"], "unbound")
        self.assertIn("总库容", att["affected_fields"])
        self.assertTrue({"七星水库", "条铺水库", "军潭水库"} <= set(att["other_objects"]), att["other_objects"])
        self.assertIn("两湖", att["notice"])
        self.assertEqual({f["key"]: f for f in facts}["总库容"]["pending_count"], 3)

    def test_area_absent_in_single_object_report_keeps_legacy_behaviour(self):
        # 默认“两湖”在单水库报告里没出现：按报告里唯一的那个对象归属，旧单水库口径不变（并提示改用 --area）
        paras = [("溪山水库位于临川区，总库容366万m3，正常蓄水位61.0m。", ""),
                 ("按总库容366万m3复核，正常蓄水位61.00m。", "")]
        m = self.mentions("总库容", "两湖", paras)
        self.assertEqual([x["nvalue"] for x in m], [366.0, 366.0])
        spec = facts_mod.load_spec("reservoir")
        spec["_area"] = "两湖"
        facts_mod.extract_mentions(self.doc(paras), spec)
        att = spec["_attribution"]
        self.assertEqual(att["mode"], "single_object")
        self.assertIn("溪山水库", att["notice"])
        self.assertEqual(att["pending"], [])

    def test_catchment_area_aliases(self):
        paras = [
            ("溪山水库位于临川区，坝址以上控制集水面积4.0km2。", ""),
            ("按集水面积4.0km2复核。", ""),
            ("某流域面积376km2，省境流域面积120.8km2。", ""),
        ]
        m = self.mentions("集雨面积", "溪山水库", paras)
        self.assertEqual([x["nvalue"] for x in m], [4.0, 4.0])


if __name__ == "__main__":
    unittest.main()
