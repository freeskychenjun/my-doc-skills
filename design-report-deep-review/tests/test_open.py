# -*- coding: utf-8 -*-
"""开放审查层（S8）的回归测试：工具、发线、引文核对、三态复核、两轴定级、入单隔离与预算。"""
from __future__ import annotations

import contextlib
import io
import json
import shutil
import subprocess
import sys
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / "_run" / "_selftest" / "open"
sys.path.insert(0, str(ROOT / "scripts" / "open"))

import doctools as dt  # noqa: E402
import s8_host  # noqa: E402

PARAS = [
    ("heading", "1 概况"), ("heading", "1.1 工程概况"),
    ("body", "水库总库容366万m³，正常蓄水位61.00m。"),
    ("body", "设计洪水位61.66m，校核洪水位62.09m。"),
    ("body", "工程等别为Ⅳ等。"),
    ("heading", "2 设计"),
    ("body", "溢洪道堰顶高程61.00m，净宽13m。"),
    ("body", "泵站设6台机组。"),
    ("body", "表2.1 特性表"),
    ("body", "结语。"),
]


def write(path: Path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")


def load(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def make_run(path: Path, mode="fast", writeback=False, paras=None, texts=None, tier=None):
    """paras：自定义的 (kind, text) 列表（标题一律当一级章，不带表）；texts：{段落号: 文本} 覆盖个别段落；
    tier：run_config 里的 open_tier（不给就是旧运行目录的口径，按 mode 算）。"""
    custom = paras is not None
    paras = PARAS if paras is None else paras
    texts = texts or {}
    shutil.rmtree(path, ignore_errors=True)
    doc = {"paragraphs": [{"pid": f"P{i:04d}", "ix": i, "kind": k, "text": texts.get(f"P{i:04d}", t),
                           "section": "", "heading_level": 1 if k == "heading" else 0} for i, (k, t) in enumerate(paras)],
           "tables": [] if custom else [
               {"tid": "T001", "caption": "特性表", "caption_num": "2.1", "para_idx_before": "P0008",
                "section": "2 设计", "nrows": 3, "ncols": 2, "header": ["项目", "数值"],
                "grid": [["项目", "数值"], ["总库容", "366万m³"], ["坝高", "16.2m"]]}]}
    write(path / "extract" / "doc.json", doc)
    heads = ([{"level": 1, "text": t, "para_idx": f"P{i:04d}"} for i, (k, t) in enumerate(paras) if k == "heading"]
             if custom else [
                 {"level": 1, "text": "1 概况", "para_idx": "P0000"}, {"level": 2, "text": "1.1 工程概况", "para_idx": "P0001"},
                 {"level": 1, "text": "2 设计", "para_idx": "P0005"}])
    write(path / "extract" / "meta.json", {"file": "某水库报告.docx", "headings": heads})
    write(path / "extract" / "number_units.json", [])
    write(path / "facts" / "facts.json", [])
    write(path / "calc" / "calc_checks.json", [])
    write(path / "issues.json", [{"id": "I0001", "source": "semantic", "sev": "B", "loc": ["P0002"], "detail": "一期已查出的问题"}])
    cfg = {"mode": mode, "packages": ["core", "hydro"], "open_writeback": writeback}
    if tier:
        cfg["open_tier"] = tier
    write(path / "run_config.json", cfg)
    return path


def host(path: Path):
    h = s8_host.Host(path)
    return h.auto()


class DocToolsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rundir = make_run(BASE / "tools")
        cls.R = dt.Run(cls.rundir)

    def test_search_covers_tables(self):
        res = dt.tool_search(self.R, ["坝高", "不存在的词"])
        self.assertEqual(res[0]["n"], 1)
        self.assertEqual(res[0]["hits"][0]["loc"], "T001")
        self.assertEqual(res[1]["n"], 0)

    def test_read_brings_tables_in_range(self):
        res = dt.tool_read(self.R, "P0006", "P0008")
        kinds = [x.get("table") or x.get("loc") for x in res["items"]]
        self.assertEqual(kinds, ["P0006", "P0007", "P0008", "T001"])
        self.assertEqual(res["to"], "P0008")

    def test_calc_and_evidence(self):
        self.assertEqual(dt.tool_calc("N*P", '{"N":6,"P":4200}', 25200)["status"], "pass")
        ev = dt.tool_evidence(self.R, ["P0002"])[0]
        self.assertEqual(ev["issues"][0]["id"], "I0001")

    def test_read_with_table_logs_trace_without_error(self):
        # 溪山试点：区间里夹着表时，记轨迹的代码把 None 混进定位集合，read 直接抛 TypeError
        (self.rundir / "open" / "trace.jsonl").unlink(missing_ok=True)
        cmd = [sys.executable, "-X", "utf8", str(ROOT / "scripts/open/doctools.py"), "--run", str(self.rundir),
               "--line", "L01", "read", "P0006", "P0008"]
        out = json.loads(subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8").stdout)
        self.assertNotIn("error", out)
        self.assertEqual(dt.read_trace(self.rundir)[-1]["hit"], ["P0006", "P0007", "P0008", "T001"])

    def test_budget_and_trace(self):
        write(self.rundir / "open" / "budget.json", {"max_steps": 2})
        (self.rundir / "open" / "trace.jsonl").unlink(missing_ok=True)
        cmd = [sys.executable, "-X", "utf8", str(ROOT / "scripts/open/doctools.py"), "--run", str(self.rundir), "--line", "L01", "search", "库容"]
        outs = [json.loads(subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8").stdout) for _ in range(3)]
        self.assertNotIn("error", outs[0])
        self.assertEqual(outs[2]["error"], "budget_exhausted")
        trace = dt.read_trace(self.rundir)
        self.assertEqual(sum(1 for e in trace if e.get("tool")), 2)
        self.assertTrue(any(e.get("event") == "stop" and e["outcome"] == "unfinished" for e in trace))
        self.assertEqual(dt.steps_used(self.rundir, "L01.1"), 2)        # 子线占父线预算

    def test_dispose_packets_have_their_own_budget(self):
        write(self.rundir / "open/budget.json", {"dispose_steps": 1, "max_steps": 2})

        def run(line):
            cmd = [sys.executable, "-X", "utf8", str(ROOT / "scripts/open/doctools.py"), "--run", str(self.rundir),
                   "--line", line, "search", "库容"]
            return json.loads(subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8").stdout)

        self.assertNotIn("error", run("DISP01"))       # 定论包按包计预算，与调查线分开
        self.assertEqual(run("DISP01")["error"], "budget_exhausted")
        self.assertNotIn("error", run("DISP02"))
        write(self.rundir / "open/budget.json", {"max_steps": 2})   # 还原，后面的用例还用 L01

    def test_each_wave_planner_has_own_budget(self):
        # 第二波规划者原来沿用 PLAN：30 步已被第一波用掉 23 步，一上来就只剩 7 步
        write(self.rundir / "open/budget.json", {"plan_steps": 1, "max_steps": 1})

        def run(line):
            cmd = [sys.executable, "-X", "utf8", str(ROOT / "scripts/open/doctools.py"), "--run", str(self.rundir),
                   "--line", line, "search", "库容"]
            return json.loads(subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8").stdout)

        self.assertNotIn("error", run("PLAN"))      # 第一波规划者用掉唯一一步
        self.assertIn("error", run("PLAN"))         # 预算用尽
        self.assertNotIn("error", run("PLAN2"))     # 第二波规划者有自己的预算
        self.assertIn("error", run("PLAN2"))
        write(self.rundir / "open/budget.json", {"max_steps": 2})   # 还原，后面的用例还用 L01

    def test_table_row_window(self):
        # 瓦埠湖定论：要看 112 行台账的第 55 行，没有行偏移只能整表重打
        res = dt.tool_table(self.R, "T001", 1, 1)
        self.assertEqual((res["rows"], res["more_from"], len(res["grid"])), ("1–1", 2, 1))
        self.assertEqual(dt.tool_table(self.R, "T001", 60)["grid"], [["项目", "数值"], ["总库容", "366万m³"], ["坝高", "16.2m"]])

    def test_task_ids_are_not_lines_no_budget_no_deadline(self):
        # S4/S5/S6 的 worker 拿任务 id 当 line：只记轨迹，不占速审读者的步数预算，也不受截止时刻约束
        write(self.rundir / "open/budget.json", {"max_steps": 1})
        (self.rundir / "open/trace.jsonl").unlink(missing_ok=True)
        cmd = [sys.executable, "-X", "utf8", str(ROOT / "scripts/open/doctools.py"), "--run", str(self.rundir)]

        def tool(*args):
            return json.loads(subprocess.run(cmd + list(args), capture_output=True, text=True, encoding="utf-8").stdout)

        outs = [tool("--line", "S4-deep-G01", "read", "P0002", "P0002") for _ in range(3)]
        self.assertTrue(all("error" not in o for o in outs), outs)
        self.assertEqual(dt.read_trace(self.rundir)[-1]["hit"], ["P0002"])
        past = (datetime.now() - timedelta(minutes=5)).isoformat(timespec="seconds")
        write(self.rundir / "open/deadline.json", {"S6-verify-b02": past, "L01": past})
        self.assertNotIn("error", tool("--line", "S6-verify-b02", "search", "库容"))
        self.assertEqual(tool("--line", "L01", "search", "库容")["error"], "time_up")     # 读者照旧受限

    def test_table_by_number_refs_and_compact_output(self):
        res = dt.tool_table_by_num(self.R, "2.1")
        self.assertEqual([t["loc"] for t in res["tables"]], ["T001"])
        self.assertIn("error", dt.tool_table_by_num(self.R, "9.9"))                      # 没有这张表：报错，不猜
        res = dt.tool_refs(["防洪", "标准"])
        self.assertGreater(res["n"], 0)
        self.assertTrue(all(r["code"] and r["name"] for r in res["hits"]))
        self.assertEqual(res["hits"], sorted(res["hits"], key=lambda x: (x["kind"], x["code"])))
        cmd = [sys.executable, "-X", "utf8", str(ROOT / "scripts/open/doctools.py"), "--run", str(self.rundir),
               "--line", "S6-verify-b01", "--compact"]

        def run(*args):
            return subprocess.run(cmd + list(args), capture_output=True, text=True, encoding="utf-8").stdout

        out = run("table", "2.1")
        self.assertNotIn("\n  ", out)                                                      # 一行 JSON
        self.assertEqual(json.loads(out)["tables"][0]["loc"], "T001")
        refs = json.loads(run("refs", "GB", "防洪"))
        self.assertGreater(refs["n"], 0)
        self.assertTrue(all(r["code"].startswith("GB") for r in refs["hits"]))
        self.assertEqual(dt.read_trace(self.rundir)[-1]["hit"], [h["code"] for h in refs["hits"]][:12])   # 命中记编号

    def test_caption_inside_the_table_is_used_for_labels_and_lookup_by_number(self):
        # 表题写在表格首行时抽取会挂错题名：任务书里的表标签、table 命令、按表号找表都以首行为准
        rundir = make_run(BASE / "tools_caption")
        doc = load(rundir / "extract" / "doc.json")
        doc["tables"][0].update({"caption": "上一张表的题名", "caption_num": "3.7.3",
                                 "grid": [["表2.1 特性表", ""], ["项目", "数值"], ["总库容", "366万m³"]]})
        write(rundir / "extract" / "doc.json", doc)
        R = dt.Run(rundir)
        self.assertEqual((R.by_tid["T001"]["caption_num"], R.by_tid["T001"]["caption"]), ("2.1", "表2.1 特性表"))
        self.assertEqual([t["loc"] for t in dt.tool_table_by_num(R, "2.1")["tables"]], ["T001"])
        self.assertIn("[T001 表2.1 特性表]", dt.render_block(R, ["P0006", "P0007", "P0008"]))

    def test_coverage_units_give_each_paragraph_one_reader(self):
        # 瓦埠湖实测：按“每章一条线”，父章和子章各读一遍同一段落，89 个章会派出近 90 条线
        paras = [("heading", "1 概况"), ("body", "引言一。"), ("body", "引言二。"), ("heading", "1.1 甲")] + \
                [("body", f"甲第{i}段。") for i in range(8)] + [("heading", "1.2 乙"), ("body", "乙一。"), ("body", "乙二。")] + \
                [("heading", "2 设计")] + [("body", f"设计第{i}段。") for i in range(7)]
        run = BASE / "units"
        write(run / "extract/doc.json", {
            "paragraphs": [{"pid": f"P{i:04d}", "ix": i, "kind": k, "text": t, "section": "",
                            "heading_level": 1 if k == "heading" else 0} for i, (k, t) in enumerate(paras)],
            "tables": [{"tid": "T001", "caption": "乙表", "para_idx_before": "P0014", "grid": [["a"]]}]})
        write(run / "extract/meta.json", {"file": "某报告.docx", "headings": [
            {"level": 1, "text": "1 概况", "para_idx": "P0000"}, {"level": 2, "text": "1.1 甲", "para_idx": "P0003"},
            {"level": 2, "text": "1.2 乙", "para_idx": "P0012"}, {"level": 1, "text": "2 设计", "para_idx": "P0015"}]})
        write(run / "extract/number_units.json", [])
        R = dt.Run(run)
        units = R.coverage_units()
        # 父章自己只有 3 段：并进第一个子章；1.2 只有 3 段但有一张表，单独成单元；每一段只归一个单元
        self.assertEqual([[c["title"] for c in u] for u in units], [["1概况", "1.1甲"], ["1.2乙"], ["2设计"]])
        seen = sorted(p for u in units for ch in u for p in R.own_pids(ch))
        self.assertEqual(len(seen), len(set(seen)))
        self.assertEqual(len(seen), len(paras))
        self.assertEqual(R.own_pids(R.chapters()[0]), ["P0000", "P0001", "P0002"])   # 父章名下只有自己的三段，不含子章的
        self.assertEqual([c["title"] for c in R.chapters_within(R.chapters()[0])], ["1.1甲", "1.2乙"])


class HostFlowTests(unittest.TestCase):
    def setUp(self):
        self.rundir = make_run(BASE / "flow")
        self.assertEqual(host(self.rundir), 0)

    def test_prepare_then_launch(self):
        self.assertEqual(len(load(self.rundir / "open/map.json")["chapters"]), 3)
        self.assertTrue((self.rundir / "tasks/S8-plan.md").exists())
        write(self.rundir / "tasks/out/S8-plan.json", {"doc_scope": {"report_type": "水库"}, "lines": [
            {"title": "追线", "source": "一期追深", "rationale": "r", "seeds": ["P0002", "P9999"], "chapters": ["1.1"]},
            {"title": "", "rationale": "缺标题"}]})
        host(self.rundir)
        lw = load(self.rundir / "open/lines_wave1.json")
        # 规划线一条 + 一个兜底单元：1.1 被规划线点到，不算；1概况、2设计两个小章并成一条；缺标题的被跳过。
        # 标准档没有第二波，一次发完（深度档只发 60%，见 test_wave2_book…）
        self.assertEqual([(x["line_id"], x["source"]) for x in lw["lines"]], [("L01", "一期追深"), ("L02", "章节覆盖")])
        self.assertEqual((lw["lines"][1]["title"], lw["lines"][1]["chapters"]), ("章节覆盖：1概况（含1个小节）", ["1概况", "2设计"]))
        self.assertEqual(lw["lines"][1]["range_pids"], ["P0000"] + [f"P{i:04d}" for i in range(5, 10)])
        self.assertIn("P0000", (self.rundir / "tasks/S8-line-L02.md").read_text(encoding="utf-8"))   # 任务书给的阅读范围是单元自己的段落
        self.assertEqual(lw["lines"][0]["seeds_invalid"], ["P9999"])
        self.assertEqual(len(lw["skipped"]), 1)
        self.assertIn("--line L01", (self.rundir / "tasks/S8-line-L01.md").read_text(encoding="utf-8"))
        self.assertEqual(s8_host.Host(self.rundir).summarize()[0]["lines"]["by_outcome"], {"not_started": 2})

    def test_collect_rejects_unverifiable_and_finalizes_three_states(self):
        self.test_prepare_then_launch()
        write(self.rundir / "tasks/out/S8-line-L01.json", {"line_id": "L01", "outcome": "finding", "reason": "证据足以陈述", "findings": [
            {"kind": "原文错误", "consequence": "高", "confidence": "强", "statement": "P0003 与 P0006 的水位不一致，请核实",
             "loc": ["P0003", "P0002"], "quotes": [{"loc": "P0003", "text": "设计洪水位61.66m"}]},
            {"kind": "原文错误", "consequence": "中", "confidence": "中", "statement": "编造的引文", "loc": ["P0003"],
             "quotes": [{"loc": "P0003", "text": "这句原文里没有"}]},
            {"kind": "缺失", "consequence": "中", "confidence": "弱", "statement": "未说明调洪起调水位，请补充",
             "loc": [], "search_terms": ["起调水位"], "nearest": ["P0006"]},
            {"kind": "缺失", "consequence": "低", "confidence": "弱", "statement": "没有检索轨迹的缺失", "loc": ["P0004"]},
            {"kind": "原文错误", "consequence": "低", "confidence": "弱", "statement": "", "loc": ["P0004"]}]})
        host(self.rundir)
        fw = load(self.rundir / "open/findings_wave1.json")
        self.assertEqual([f["id"] for f in fw["findings"]], ["O0001", "O0003"])
        self.assertEqual(len(fw["rejected"]), 2)                      # 编造引文、无陈述各一条；没交卷的 L02、L03 不算被剔除
        self.assertEqual(len(fw["doubts"]), 1)
        self.assertEqual(fw["findings"][0]["related_phase1"][0]["id"], "I0001")   # 与一期 P0002 定位重叠
        packet = (self.rundir / "tasks/S8-review-W1-b01.md").read_text(encoding="utf-8")
        # 溪山试点：模板里忘了放 {{FINDINGS}}，复核任务书只有规则没有发现清单
        self.assertIn("**O0001**", packet)
        self.assertIn("设计洪水位61.66m", packet)                   # 引文随发现一起给出
        write(self.rundir / "tasks/out/S8-review-W1-b01.json", {"packet": "S8-review-W1-b01", "reviews": [
            {"id": "O0001", "verdict": "推翻", "reason": "没给反证的推翻"},
            {"id": "O0003", "verdict": "overturned", "reason": "P0007 已说明",
             "rebuttal": [{"loc": "P0007", "text": "设6台机组"}]}]})
        host(self.rundir)                                            # 复核结论要经 finalize 才生效
        summary, findings, kept = s8_host.Host(self.rundir).summarize()
        by = {f["id"]: f for f in findings}
        self.assertEqual(by["O0001"]["verdict"], "upheld")            # 没有反证的推翻不成立
        self.assertIn("反证", by["O0001"]["review_note"])
        self.assertEqual((by["O0001"]["sev"], by["O0001"]["status"], by["O0001"]["evi"]), ("A", "未推翻", "E4"))
        self.assertEqual(by["O0001"]["dup_of_phase1"], ["I0001"])     # 复核者未判，按定位重叠兜底
        self.assertEqual(by["O0003"]["verdict"], "overturned")
        self.assertEqual(len(by["O0003"]["rebuttal"]), 1)
        self.assertEqual((summary["findings"]["kept"], summary["findings"]["overturned"]), (1, 1))
        self.assertEqual(summary["findings"]["dup_rate_phase1"], 1.0)

    def test_same_finding_from_two_lines_is_merged(self):
        self.test_collect_rejects_unverifiable_and_finalizes_three_states()
        write(self.rundir / "tasks/out/S8-review-W1-b01.json", {"reviews": [
            {"id": "O0001", "verdict": "upheld", "reason": "r", "dup_of_phase1": []},
            {"id": "O0003", "verdict": "upheld", "reason": "与 O0001 是同一个问题", "dup_of_phase1": [], "dup_of_open": ["O0001", "O9999"]}]})
        host(self.rundir)
        summary, findings, kept = s8_host.Host(self.rundir).summarize()
        by = {f["id"]: f for f in findings}
        self.assertEqual(by["O0003"]["dup_of_open"], ["O0001"])        # 不存在的编号被丢弃
        self.assertIn("并入 O0001", by["O0003"]["status"])
        self.assertEqual((len(kept), summary["findings"]["merged"]), (1, 1))

    def test_writeback_isolated_and_idempotent(self):
        self.test_collect_rejects_unverifiable_and_finalizes_three_states()
        write(self.rundir / "run_config.json", {"mode": "fast", "open_writeback": True})
        write(self.rundir / "issues_stats.json", {"total": 1})
        host(self.rundir)
        issues = load(self.rundir / "issues.json")
        opn = [it for it in issues if it["source"] == "open"]
        # O0001 与一期 I0001 定位重叠：挂作补充，不新开条目
        self.assertEqual(opn, [])
        self.assertEqual(issues[0]["open_supplements"][0]["open_id"], "O0001")
        write(self.rundir / "tasks/out/S8-review-W1-b01.json", {"reviews": [
            {"id": "O0001", "verdict": "weakened", "restated": "P0003 的水位请核实", "dup_of_phase1": [], "reason": "说重了"},
            {"id": "O0003", "verdict": "overturned", "reason": "x", "rebuttal": [{"loc": "P0007", "text": "设6台机组"}]}]})
        host(self.rundir)
        host(self.rundir)
        issues = load(self.rundir / "issues.json")
        opn = [it for it in issues if it["source"] == "open"]
        self.assertEqual(len(opn), 1)
        self.assertEqual((opn[0]["id"], opn[0]["fix"], opn[0]["evi"], opn[0]["req"], opn[0]["sev"], opn[0]["detail"]),
                         ("I0002", "comment", "E4", "", "B", "P0003 的水位请核实"))
        self.assertNotIn("open_supplements", issues[0])
        self.assertEqual(load(self.rundir / "issues_stats.json")["by_source"], {"semantic": 1, "open": 1})

    def test_wave2_book_waits_for_closeout_and_names_its_own_output(self):
        rundir = make_run(BASE / "wave2", mode="deep")
        self.assertEqual(host(rundir), 0)
        book = rundir / "tasks/S8-plan-wave2.md"
        self.assertIn("tasks/out/S8-plan.json`", (rundir / "tasks/S8-plan.md").read_text(encoding="utf-8"))
        write(rundir / "tasks/out/S8-plan.json", {"doc_scope": {}, "lines": [
            {"title": "追线", "source": "一期追深", "rationale": "r", "seeds": ["P0002"], "chapters": ["1.1"]}]})
        host(rundir)
        write(rundir / "tasks/out/S8-line-L01.json", {"line_id": "L01", "outcome": "finding", "findings": [
            {"kind": "原文错误", "consequence": "高", "confidence": "强", "statement": "水位不一致，请核实",
             "loc": ["P0003", "P0002"], "quotes": [{"loc": "P0003", "text": "设计洪水位61.66m"}]}]})
        host(rundir)
        # 溪山试点：第一波还没复核就出了第二波任务书，种子写着“没有保留的发现”，之后也不再重生成
        self.assertFalse(book.exists())
        write(rundir / "tasks/out/S8-review-W1-b01.json", {"reviews": [
            {"id": "O0001", "verdict": "upheld", "reason": "r", "dup_of_phase1": []}]})
        host(rundir)
        self.assertFalse(book.exists())                          # 兜底线 L02 还没跑，第一波没收口
        write(rundir / "tasks/out/S8-line-L02.json", {"line_id": "L02", "outcome": "none", "reason": "没查出问题"})
        host(rundir)
        text = book.read_text(encoding="utf-8")
        self.assertIn("tasks/out/S8-plan-wave2.json`", text)       # 照第一波的文件名写会覆盖第一波规划
        self.assertIn("O0001", text)
        self.assertTrue((rundir / "tasks/out/S8-plan.json").exists())

    def test_repeat_line_measures_two_pass_overlap(self):
        self.test_collect_rejects_unverifiable_and_finalizes_three_states()
        H = s8_host.Host(self.rundir)
        new = H.repeat("L01")                                     # 原样再发：新线号、独立调查员、独立预算
        self.assertEqual(new, "L03")
        self.assertEqual(H.repeat("L01"), "L03")                  # 幂等
        md = (self.rundir / "tasks/S8-line-L03.md").read_text(encoding="utf-8")
        self.assertIn("--line L03", md)
        self.assertIn("P0002", md)                                # 种子照抄
        write(self.rundir / "tasks/out/S8-line-L03.json", {"line_id": "L03", "outcome": "finding", "findings": [
            {"kind": "原文错误", "consequence": "高", "confidence": "强", "statement": "第二遍：水位不一致",
             "loc": ["P0003"], "quotes": [{"loc": "P0003", "text": "设计洪水位61.66m"}]},
            {"kind": "原文错误", "consequence": "中", "confidence": "中", "statement": "第二遍的新发现",
             "loc": ["P0007"], "quotes": [{"loc": "P0007", "text": "设6台机组"}]},
            {"kind": "原文错误", "consequence": "中", "confidence": "中", "statement": "编造引文的不计",
             "loc": ["P0004"], "quotes": [{"loc": "P0004", "text": "原文没有这句"}]}]})
        res = H.two_pass("L01")
        # 第一遍 O0001（P0003、P0002）与 O0003（最近相关 P0006）；第二遍 P0003 重合、P0007 是新的
        self.assertEqual((res["a"], res["b"], res["a_matched"], res["b_matched"], res["overlap_rate"]), (2, 2, 1, 1, 0.5))
        summary = H.summarize()[0]
        self.assertEqual(summary["lines"]["launched"], 3)
        self.assertEqual(summary["two_pass"][0]["repeat_line"], "L03")

    def test_second_reviewer_weakened_applies_once(self):
        rundir = make_run(BASE / "second", mode="deep")
        self.assertEqual(host(rundir), 0)
        write(rundir / "tasks/out/S8-plan.json", {"doc_scope": {}, "lines": [
            {"title": "追线", "source": "一期追深", "rationale": "r", "seeds": ["P0002"], "chapters": ["1.1"]}]})
        host(rundir)
        write(rundir / "tasks/out/S8-line-L01.json", {"line_id": "L01", "outcome": "finding", "findings": [
            {"kind": "原文错误", "consequence": "高", "confidence": "强", "statement": "水位不一致，请核实",
             "loc": ["P0003", "P0002"], "quotes": [{"loc": "P0003", "text": "设计洪水位61.66m"}]},
            {"kind": "原文错误", "consequence": "高", "confidence": "强", "statement": "库容不一致，请核实",
             "loc": ["P0002"], "quotes": [{"loc": "P0002", "text": "总库容366万m³"}]}]})
        host(rundir)
        write(rundir / "tasks/out/S8-review-W1-b01.json", {"reviews": [
            {"id": "O0001", "verdict": "upheld", "reason": "r", "dup_of_phase1": []},
            {"id": "O0002", "verdict": "weakened", "reason": "说重了", "restated": "P0002 的库容请核实", "dup_of_phase1": []}]})
        host(rundir)
        self.assertTrue((rundir / "tasks/S8-second-W1-b01.md").exists())
        self.assertFalse((rundir / "tasks/S8-dispose-b01.md").exists())     # 第二票还没投，高后果发现不提前定论
        write(rundir / "tasks/out/S8-second-W1-b01.json", {"reviews": [
            {"id": "O0001", "verdict": "weakened", "reason": "第二票也说重了", "restated": "P0003 的设计洪水位请核实"},
            {"id": "O0002", "verdict": "weakened", "reason": "同意第一票的更正", "restated": "不该采用的更正"}]})
        host(rundir)
        self.assertTrue((rundir / "tasks/S8-dispose-b01.md").exists())      # 第二票收口后才出定论包
        by = {f["id"]: f for f in s8_host.Host(rundir).summarize()[1]}
        # 溪山试点：第二票说削弱而第一票没削，原来被当成“支持”丢掉（O0002 仍是 A 级原陈述）
        self.assertEqual((by["O0001"]["verdict"], by["O0001"]["sev"], by["O0001"]["confidence_final"]), ("weakened", "B", "中"))
        self.assertEqual(by["O0001"]["final_statement"], "P0003 的设计洪水位请核实")
        # 两票削的是同一句原陈述：只用第一票的更正，不重复降级
        self.assertEqual((by["O0002"]["sev"], by["O0002"]["confidence_final"], by["O0002"]["final_statement"]), ("B", "中", "P0002 的库容请核实"))

    def test_launch_queued_runs_the_backlog_as_next_wave(self):
        rundir = make_run(BASE / "queued", mode="deep")
        self.assertEqual(host(rundir), 0)
        write(rundir / "tasks/out/S8-plan.json", {"doc_scope": {"report_type": "水库"}, "lines": [
            {"title": "追线一", "source": "一期追深", "rationale": "r", "chapters": ["1.1"]},
            {"title": "追线二", "source": "全局重点", "rationale": "r", "chapters": ["1.1"]}]})
        host(rundir)
        lw1 = load(rundir / "open/lines_wave1.json")
        self.assertEqual((len(lw1["lines"]), len(lw1["queued"])), (2, 1))     # 深度档只发 60%：兜底单元排队
        for i in (1, 2):
            write(rundir / f"tasks/out/S8-line-L0{i}.json", {"line_id": f"L0{i}", "outcome": "none"})
        host(rundir)                                                        # 收口 → 第二波任务书已出，波次 2 留给规划者
        self.assertTrue((rundir / "tasks/S8-plan-wave2.md").exists())
        H = s8_host.Host(rundir)
        self.assertEqual(H.launch_queued(1), 3)
        lw3 = load(rundir / "open/lines_wave3.json")
        self.assertEqual([(x["line_id"], x["source"], x["title"]) for x in lw3["lines"]],
                         [("L03", "章节覆盖", "章节覆盖：1概况（含1个小节）")])
        self.assertEqual(lw3["queued"], [])                                 # 前一波读过的章节不再兜底
        self.assertTrue((rundir / "tasks/S8-line-L03.md").exists())
        self.assertIsNone(H.launch_queued(1))                               # 排过的不重发
        host(rundir)
        self.assertEqual(load(rundir / "open/summary.json")["lines"]["queued"], 0)

    def test_launch_queued_leaves_a_trace_for_lines_it_does_not_send(self):
        rundir = make_run(BASE / "retired", mode="deep")
        self.assertEqual(host(rundir), 0)
        write(rundir / "tasks/out/S8-plan.json", {"doc_scope": {}, "lines": [
            {"title": f"线{i}", "source": "全局重点", "rationale": "r", "chapters": ["1.1"]} for i in range(1, 5)]})
        host(rundir)                                     # 深度档发 60%：3 条规划线发完，线4 和兜底单元排队
        lw1p = rundir / "open/lines_wave1.json"
        lw1 = load(lw1p)
        self.assertEqual([q["title"] for q in lw1["queued"]], ["线4", "章节覆盖：1概况（含1个小节）"])
        lw1["queued"].append({"title": "旧线：措施与投资口径", "source": "全局重点", "chapters": ["1.1"]})
        write(lw1p, lw1)                                 # 第一波没排上的主审查人线
        for i in range(1, 4):
            write(rundir / f"tasks/out/S8-line-L0{i}.json", {"line_id": f"L0{i}", "outcome": "none"})
        host(rundir)                                     # 收口后第二波任务书已出，波次 2 留给规划者
        H = s8_host.Host(rundir)
        self.assertEqual(H.launch_queued(1, ("旧线",), "第二波规划者已用更细的线重新提出"), 3)
        by = {q["title"]: q.get("_launched") for q in load(lw1p)["queued"]}
        self.assertEqual(by["旧线：措施与投资口径"], "retired: 第二波规划者已用更细的线重新提出")
        self.assertEqual([x["title"] for x in load(rundir / "open/lines_wave3.json")["lines"]],
                         ["线4", "章节覆盖：1概况（含1个小节）"])
        for i in (4, 5):
            write(rundir / f"tasks/out/S8-line-L0{i}.json", {"line_id": f"L0{i}", "outcome": "none"})
        lw3p = rundir / "open/lines_wave3.json"
        lw3 = load(lw3p)
        lw3["queued"].append({"title": "章节覆盖：1.1工程概况", "source": "章节覆盖", "chapters": ["1.1工程概况"]})
        write(lw3p, lw3)                                 # 章节已被第一波的线读过：不再兜底
        self.assertIsNone(H.launch_queued(3))
        self.assertEqual(load(lw3p)["queued"][-1]["_launched"], "chapter_read")

    def test_overlap_metric(self):
        a, b = BASE / "a.json", BASE / "b.json"
        write(a, [{"loc": ["P0001", "P0002"]}, {"loc": ["P0009"]}])
        write(b, [{"loc": ["P0002"]}, {"loc": ["P0005"]}])
        res = s8_host.overlap(a, b)
        self.assertEqual((res["a_matched"], res["b_matched"], res["overlap_rate"]), (1, 1, 0.5))

DISP_TEXT = {"P0004": "工程等别为Ⅳ别。", "P0009": "大坝最大坝高16.5m，见特性表。"}   # 比通用夹具多两处可改的原文
DISP_FINDINGS = [
    {"kind": "原文错误", "consequence": "低", "confidence": "强", "statement": "P0004 把“Ⅳ等”写成了“Ⅳ别”",
     "loc": ["P0004"], "quotes": [{"loc": "P0004", "text": "工程等别为Ⅳ别"}]},                        # O0001 文字改法
    {"kind": "原文错误", "consequence": "中", "confidence": "强", "statement": "P0009 的坝高 16.5m 与特性表 16.2m 不一致",
     "loc": ["P0009"], "quotes": [{"loc": "P0009", "text": "最大坝高16.5m"}]},                      # O0002 数值改法，有同值
    {"kind": "原文错误", "consequence": "中", "confidence": "中", "statement": "坝高与特性表对不上",
     "loc": ["P0009", "T001"], "quotes": [{"loc": "P0009", "text": "见特性表"}]},                  # O0003 与 O0002 同题
    {"kind": "原文错误", "consequence": "中", "confidence": "中", "statement": "机组台数疑有误",
     "loc": ["P0007"], "quotes": [{"loc": "P0007", "text": "泵站设6台机组"}]},                    # O0004 数值改法，无同值
    {"kind": "缺失", "consequence": "中", "confidence": "中", "statement": "未说明调洪起调水位",
     "loc": [], "search_terms": ["起调水位"], "nearest": ["P0006"]},                             # O0005 缺内容
    {"kind": "原文错误", "consequence": "低", "confidence": "弱", "statement": "P0003 的设计洪水位取值依据不明",
     "loc": ["P0003"], "quotes": [{"loc": "P0003", "text": "设计洪水位61.66m"}]},                # O0006 需核实
    {"kind": "原文错误", "consequence": "低", "confidence": "弱", "statement": "库容数值有误",
     "loc": ["P0002"], "quotes": [{"loc": "P0002", "text": "总库容366万m³"}]},                  # O0007 定论者认定不成立
]
DISP_VALID = {"packet": "S8-dispose-b01", "items": [
    {"id": "O0001", "same_as": None, "disposition": "fix", "problem": "P0004 把“Ⅳ等”写成了“Ⅳ别”",
     "basis": "工程等别的量词是“等”，别处都写“Ⅳ等”", "edits": [{"loc": "P0004", "before": "Ⅳ别", "after": "Ⅳ等"}]},
    {"id": "O0002", "same_as": None, "disposition": "fix", "problem": "P0009 的坝高 16.5m 与特性表的 16.2m 不一致",
     "basis": "特性表 T001 坝高行为 16.2m", "edits": [{"loc": "P0009", "before": "16.5m", "after": "16.2m"}]},
    {"id": "O0003", "same_as": "O0002", "addendum": "提要也沿用了 16.5m"},
    {"id": "O0004", "same_as": None, "disposition": "fix", "problem": "机组台数与特征表不符",
     "basis": "按特征表应为 8 台", "edits": [{"loc": "P0007", "before": "6台", "after": "8台"}]},
    {"id": "O0005", "same_as": None, "disposition": "supply", "problem": "没有说明调洪起调水位的取值依据",
     "need": "调洪起调水位的取值依据", "where": "第 2 章"},
    {"id": "O0006", "same_as": None, "disposition": "verify", "problem": "P0003 记设计洪水位 61.66m",
     "what": "该值来自哪次调洪演算", "where": "调洪演算成果", "why": "报告里没有列出演算过程", "then": "补出演算过程"},
    {"id": "O0007", "same_as": None, "disposition": "reject", "problem": "库容 366 万m³ 与特性表一致，不是错误",
     "rebuttal": [{"loc": "T001", "text": "366万m³"}]},
]}


def reviewed_run(path: Path):
    """一条调查线交了 7 条发现、复核全部未推翻的运行目录；再跑一次主持脚本就会出定论任务书。"""
    rundir = make_run(path)
    doc = load(rundir / "extract/doc.json")
    for p in doc["paragraphs"]:
        if p["pid"] in DISP_TEXT:
            p["text"] = DISP_TEXT[p["pid"]]
    write(rundir / "extract/doc.json", doc)
    assert host(rundir) == 0
    write(rundir / "tasks/out/S8-plan.json", {"doc_scope": {}, "lines": [
        {"title": "追线", "source": "一期追深", "rationale": "r", "seeds": ["P0002"], "chapters": ["1.1"]}]})
    host(rundir)
    write(rundir / "tasks/out/S8-line-L01.json", {"line_id": "L01", "outcome": "finding", "findings": DISP_FINDINGS})
    write(rundir / "tasks/out/S8-line-L02.json", {"line_id": "L02", "outcome": "none", "reason": "没查出值得报的问题"})
    host(rundir)
    write(rundir / "tasks/out/S8-review-W1-b01.json", {"reviews": [
        {"id": f"O000{i}", "verdict": "upheld", "reason": "r", "dup_of_phase1": []} for i in range(1, 8)]})
    return rundir


class DisposeTests(unittest.TestCase):
    """定论环节：没推翻的发现逐条落到 直接改 / 需补充 / 需核实 / 并入同一问题 / 认定不成立，不再整批“待人工判断”。"""

    def setUp(self):
        self.rundir = reviewed_run(BASE / "dispose")
        host(self.rundir)
        self.out = self.rundir / "tasks/out/S8-dispose-b01.json"

    def test_books_wait_for_adjudicator_and_bad_output_is_refused(self):
        book = (self.rundir / "tasks/S8-dispose-b01.md").read_text(encoding="utf-8")
        self.assertIn("--line DISP01", book)                              # 定论包按包计预算
        for i in range(1, 8):
            self.assertIn(f"**O000{i}**", book)
        self.assertIn("本包里同位置的条目", book)                          # O0002、O0003 都在 P0009：提示可能同一个问题
        disp = load(self.rundir / "open/dispositions.json")
        self.assertEqual((disp["results"], disp["failed"]), ({}, {}))
        self.assertEqual(s8_host.Host(self.rundir).summarize()[0]["findings"]["by_disposition"]["undecided"], 7)
        write(self.out, {"packet": "S8-dispose-b01", "items": [          # 不合约：fix 没有 edits、verify 缺 why、5 条没给
            {"id": "O0001", "disposition": "fix", "problem": "错字"},
            {"id": "O0002", "disposition": "verify", "problem": "x", "what": "核对坝高"}]})
        host(self.rundir)
        disp = load(self.rundir / "open/dispositions.json")
        self.assertEqual(disp["results"], {})                            # 整包不入库，等重交
        self.assertEqual(len(disp["failed"]["S8-dispose-b01"]), 7)

    def test_valid_output_is_checked_then_applied(self):
        write(self.out, DISP_VALID)
        host(self.rundir)
        disp = load(self.rundir / "open/dispositions.json")
        res = disp["results"]
        self.assertEqual(disp["failed"], {})
        self.assertEqual(res["O0001"]["disposition"], "fix")
        self.assertEqual(res["O0002"]["edits"][0]["corroboration"], "unit")     # 16.2m 在特性表里有带单位的同值
        self.assertEqual(res["O0003"]["disposition"], "merged")
        self.assertEqual((res["O0004"]["disposition"], res["O0004"]["downgraded"]), ("verify", "fix"))   # 8 台没有同值
        self.assertIn("没有同值", res["O0004"]["why"])
        self.assertEqual(res["O0007"]["disposition"], "reject")
        # 归并任务书在收齐定论包的同一次运行里就出，列的是收卷之后的全部主条（瓦埠湖放量实测：拿收卷前的名单出，只列了 89/146 条）
        task = (self.rundir / "tasks/S8-reconcile.md").read_text(encoding="utf-8")
        self.assertIn("已定论的主条（5 条）", task)
        self.assertEqual(task.count("\n- **O0"), 5)
        self.assertIn("动作：P0004「Ⅳ别」→「Ⅳ等」", task)
        summary, findings, kept = s8_host.Host(self.rundir).summarize()
        by = {f["id"]: f for f in findings}
        self.assertEqual(summary["findings"]["by_disposition"], {"fix": 2, "supply": 1, "verify": 2, "undecided": 0})
        self.assertEqual((len(kept), summary["findings"]["rejected_by_disposer"], summary["findings"]["merged"]), (5, 1, 1))
        self.assertEqual((by["O0003"]["dup_of_open"], by["O0002"]["merged_in"]), (["O0002"], ["O0003"]))
        self.assertEqual(by["O0007"]["rejected_by"], "disposer")
        snap = json.dumps(res, ensure_ascii=False, sort_keys=True)
        host(self.rundir)                                                      # 幂等：交过的卷不重复收
        self.assertEqual(json.dumps(load(self.rundir / "open/dispositions.json")["results"], ensure_ascii=False,
                                    sort_keys=True), snap)

    def test_hedged_fix_is_not_a_conclusion(self):
        H = s8_host.Host(self.rundir)
        rec, why = H._check_disposition({"id": "O0009", "disposition": "fix", "problem": "P0006 的净宽疑似漏了小数位",
                                         "basis": "可能应为十三米", "edits": [{"loc": "P0006", "before": "净宽 13m", "after": "净宽十三米"}]},
                                        {"O0001"})
        self.assertEqual(why, "")
        self.assertEqual((rec["disposition"], rec["downgraded"]), ("verify", "fix"))   # “疑似/可能”不算定论
        self.assertEqual(rec["edits"][0]["before"], "净宽13m")                        # 空白不同，也落回原文的逐字写法
        self.assertEqual(s8_host.locate("净宽 13m，净宽 13m。", "净宽13m"), (0, "净宽13m"))   # 忽略空白后出现两次：不能改
        rec, why = H._check_disposition({"id": "O0009", "disposition": "reject", "problem": "不成立"}, {"O0001"})
        self.assertEqual((rec["disposition"], rec["downgraded"]), ("verify", "reject"))  # 没带可核对的反证

    def test_new_value_without_corroboration_needs_a_stated_reason(self):
        # 瓦埠湖试跑：表号重号后依次顺延，最后一个新号在报告里必然还没有同值——写明来由的保留并标出，没写的仍摘掉
        H = s8_host.Host(self.rundir)
        base = {"id": "O0009", "disposition": "fix", "problem": "P0009 坝高与特性表不符", "basis": "特性表为 16.2m",
                "need": "改完后补一列各方案对比"}
        rec, _ = H._check_disposition({**base, "edits": [{"loc": "P0009", "before": "16.5m", "after": "16.8m", "why_new": "表号依次顺延出来的新号"}]}, {"O0001"})
        self.assertEqual((rec["disposition"], rec["edits"][0]["why_new"]), ("fix", "表号依次顺延出来的新号"))
        self.assertNotIn("corroboration", rec["edits"][0])
        self.assertIn("报告内没有同值", s8_host.disposition_internal_text(rec)[1])
        public = s8_host.disposition_text(rec)[1]
        self.assertEqual(public, "改为：P0009「16.5m」→「16.8m」；另需处理：改完后补一列各方案对比")
        self.assertNotIn("依据", public)
        self.assertNotIn("同值", public)
        self.assertNotIn("定论者", public)
        self.assertTrue(s8_host.disposition_text(rec)[1].endswith("；另需处理：改完后补一列各方案对比"))
        rec, _ = H._check_disposition({**base, "edits": [{"loc": "P0009", "before": "16.5m", "after": "16.8m"}]}, {"O0001"})
        self.assertEqual(rec["disposition"], "verify")
        # 瓦埠湖放量：A 级发现把征地费 926.16 改成 6060.94、连带总投资要重算——牵动头条数字又带连锁的数字改法不进“直接改”
        rec, _ = H._check_disposition({**base, "edits": [{"loc": "P0009", "before": "16.5m", "after": "16.2m"}]}, {"O0001"}, sev="A")
        self.assertEqual((rec["disposition"], rec["downgraded"]), ("verify", "fix_cascade"))
        self.assertTrue(rec["what"].startswith("建议改法：P0009「16.5m」→「16.2m」"))
        self.assertEqual(rec["edits"][0]["numeric"], True)
        # 瓦埠湖试跑：原文“尽可能使瓦埠湖水位降至18.0m”里有“可能”两个字——逐字引的原文不算不肯定
        self.assertFalse(s8_host.hedged("P0990 的“尽可能使瓦埠湖水位降至18.0m”应改为按 17.9m 控制"))
        self.assertTrue(s8_host.hedged("P0990 的 18.0m 可能是笔误"))
        # 溪山实测：顺延出来的“表4.1.1”被章节号“4.1.1 河流水系”当成了同值——表号要连“表”字一起找
        H._flat_texts()["P0100"] = s8_host.norm("4.1.1 河流水系；成果见表2.1。")
        self.assertEqual(H._new_numbers("见表2.1", "见表4.1.1", "P0009"), "")
        self.assertEqual(H._new_numbers("见表4.1.1", "见表2.1", "P0009"), "value")
        self.assertEqual(H._new_numbers("坝高16.5m", "坝高16.2m", "P0009"), "unit")
        # 不同包的两条改法盖住同一处：互相标出来
        # 整套改法有一处没过核对就不进直接改：瓦埠湖放量实测，表号顺延 5 处里新号没同值的那一处被摘掉，剩下 4 处照用造成新的重号
        rec, _ = H._check_disposition({**base, "need": "", "edits": [
            {"loc": "P0009", "before": "16.5m", "after": "16.2m"}, {"loc": "P0009", "before": "见特性表", "after": "见表9.9"}]}, {"O0001"})
        self.assertEqual((rec["disposition"], rec["downgraded"]), ("verify", "fix"))
        self.assertTrue(rec["what"].startswith("建议改法（整套）：P0009「16.5m」→「16.2m」；P0009「见特性表」→「见表9.9」。其中 1 处没过脚本的核对"))
        self.assertNotIn("edits", rec)
        # 只动空白的改法（标题去掉制表符、编号后补空格）不算“改动为空”；原样不动的才算
        rec, _ = H._check_disposition({**base, "need": "", "edits": [{"loc": "P0009", "before": "见特性表", "after": "见 特性表"}]}, {"O0001"})
        self.assertEqual((rec["disposition"], rec["edits"][0].get("whitespace")), ("fix", True))
        rec, _ = H._check_disposition({**base, "need": "", "edits": [{"loc": "P0009", "before": "见特性表", "after": "见特性表"}]}, {"O0001"})
        self.assertEqual((rec["disposition"], rec["downgraded"]), ("verify", "fix"))
        fs = [{"id": "O0001", "disposition": {"disposition": "fix", "edits": [{"loc": "P0009", "before": "坝高16.5m", "after": "坝高16.2m"}]}},
              {"id": "O0002", "disposition": {"disposition": "fix", "edits": [{"loc": "P0009", "before": "最大坝高16.5m，见", "after": "最大坝高16.2m，见"}]}},
              {"id": "O0003", "disposition": {"disposition": "fix", "edits": [{"loc": "P0009", "before": "特性表", "after": "表2.1"}]}}]
        H._mark_edit_overlaps(fs)
        self.assertEqual((fs[0]["edit_overlap"], fs[1]["edit_overlap"], fs[2].get("edit_overlap")), (["O0002"], ["O0001"], None))

    def test_mutual_same_as_keeps_the_smaller_id(self):
        fs = [{"id": "O0002", "loc": [], "verdict": "upheld", "disposition": {"disposition": "merged", "same_as": "O0005"}},
              {"id": "O0005", "loc": [], "verdict": "upheld", "disposition": {"disposition": "merged", "same_as": "O0002"}}]
        s8_host.Host(self.rundir)._apply_dispositions(fs)
        self.assertEqual((fs[0].get("dup_of_open"), fs[1].get("dup_of_open")), (None, ["O0002"]))
        # 瓦埠湖试跑：B 级并进了 C 级主条——主条按并入各条的最高等级显示
        fs = [{"id": "O0003", "loc": [], "verdict": "upheld", "sev": "C", "disposition": {"disposition": "fix"}},
              {"id": "O0004", "loc": [], "verdict": "upheld", "sev": "B", "disposition": {"disposition": "merged", "same_as": "O0003"}}]
        s8_host.Host(self.rundir)._apply_dispositions(fs)
        self.assertEqual((fs[0]["sev"], fs[0]["sev_note"]), ("B", "等级取并入各条的最高（O0004）"))

    def test_reconcile_merges_cross_packet_duplicates(self):
        # 瓦埠湖放量：年运行费、征地费口径都被两个包各定了一遍——全部包收齐后由归并者并成一条，原定论留在 prev 里
        self.test_valid_output_is_checked_then_applied()
        write(self.rundir / "tasks/out/S8-reconcile.json", {"merges": []})      # 只写了骨架就断掉的，不能当成“确实没有重复”
        host(self.rundir)
        self.assertIn("S8-reconcile", load(self.rundir / "open/dispositions.json")["failed"])
        write(self.rundir / "tasks/out/S8-reconcile.json", {"n": 5, "merges": [{"id": "O0006", "same_as": "O0009"}]})   # 9 不在主条里
        host(self.rundir)
        self.assertIn("S8-reconcile", load(self.rundir / "open/dispositions.json")["failed"])
        write(self.rundir / "tasks/out/S8-reconcile.json", {"n": 5, "merges": [
            {"id": "O0006", "same_as": "O0005"},                        # 需核实并进需补充：处置不同，各自成条
            {"id": "O0004", "same_as": "O0006", "addendum": "P0003 的演算来历也要交代"}]})
        host(self.rundir)
        disp = load(self.rundir / "open/dispositions.json")
        self.assertTrue(disp["reconciled"])
        self.assertEqual((disp["results"]["O0004"]["disposition"], disp["results"]["O0004"]["same_as"]), ("merged", "O0006"))
        self.assertEqual(disp["results"]["O0004"]["prev"]["disposition"], "verify")
        self.assertEqual((disp["results"]["O0006"]["disposition"], len(disp["reconcile_skipped"])), ("verify", 1))
        self.assertIn(["O0005", "O0006"], disp["related"])               # 处置不同的：不并，报告里互相指一下
        summary, findings, kept = s8_host.Host(self.rundir).summarize()
        self.assertEqual({f["id"]: f for f in findings}["O0004"]["dup_of_open"], ["O0006"])
        self.assertEqual(({f["id"]: f["related"] for f in kept if f.get("related")}), {"O0005": ["O0006"], "O0006": ["O0005"]})
        self.assertEqual(summary["findings"]["by_disposition"], {"fix": 2, "supply": 1, "verify": 1, "undecided": 0})

    def test_partial_disposition_and_dispatch_fill_slots_without_waiting_for_batch(self):
        # 2026-12-21 调度提速：复核过一条就先出这一条的定论包，不等整批；dispatch 列出可派任务
        rundir = make_run(BASE / "flow_pipeline", paras=synth(60, 30), tier="standard")
        self.assertEqual(host(rundir), 0)
        write(rundir / "tasks/out/S8-plan.json", {"doc_scope": {}, "lines": [
            {"title": "线1", "source": "全局重点", "rationale": "r", "chapters": ["1第1章"]},
            {"title": "线2", "source": "全局重点", "rationale": "r", "chapters": ["2第2章"]}]})
        self.assertEqual(host(rundir), 0)
        H = s8_host.Host(rundir)
        self.assertEqual([(t["kind"], t["id"]) for t in H.ready_tasks()], [("line", "L01"), ("line", "L02")])
        self.assertEqual(H.ready_tasks()[0]["taskbook"], "tasks/S8-line-L01.md")
        # L01 交卷 -> 出复核包；其余线还没交，不等整批
        write(rundir / "tasks/out/S8-line-L01.json", {"line_id": "L01", "outcome": "finding", "findings": [
            {"kind": "原文错误", "consequence": "高", "confidence": "强", "statement": "P0001 的坝高取值待核",
             "loc": ["P0001"], "quotes": [{"loc": "P0001", "text": "坝高16.2m"}]}]})
        host(rundir)
        self.assertEqual([(t["kind"], t["id"]) for t in H.ready_tasks()],
                         [("line", "L02"), ("review", "S8-review-W1-b01")])
        # 复核 L01 收口 -> 先出它的定论包（L02 还没交，也不等）；但终审归并要等所有线/复核收口，先不出
        write(rundir / "tasks/out/S8-review-W1-b01.json", {"reviews": [
            {"id": "O0001", "verdict": "upheld", "reason": "r", "dup_of_phase1": []}]})
        host(rundir)
        self.assertTrue((rundir / "tasks/S8-dispose-b01.md").exists())
        self.assertFalse((rundir / "tasks/S8-reconcile.md").exists())
        self.assertEqual([(t["kind"], t["id"]) for t in H.ready_tasks()],
                         [("line", "L02"), ("dispose", "S8-dispose-b01")])
        # 先交 b01 的定论：L02 还没交，归并不能出；随后 L02 交卷并复核出 b02，b02 没交之前也不能出归并
        write(rundir / "tasks/out/S8-dispose-b01.json", {"packet": "S8-dispose-b01", "items": [
            {"id": "O0001", "same_as": None, "disposition": "verify",
             "problem": "P0001 的坝高取值为 16.2m", "what": "核实坝高的采用值", "where": "设计计算书",
             "why": "报告内只有一处写到坝高，无法对照核实", "then": "按计算书更正"}]})
        host(rundir)
        self.assertEqual([(t["kind"], t["id"]) for t in H.ready_tasks()], [("line", "L02")])
        self.assertFalse((rundir / "tasks/S8-reconcile.md").exists())
        write(rundir / "tasks/out/S8-line-L02.json", {"line_id": "L02", "outcome": "finding", "findings": [
            {"kind": "原文错误", "consequence": "中", "confidence": "中", "statement": "P0031 的坝高取值待核",
             "loc": ["P0031"], "quotes": [{"loc": "P0031", "text": "坝高16.2m"}]}]})
        host(rundir)
        self.assertIn(("review", "S8-review-W1-b02"), [(t["kind"], t["id"]) for t in H.ready_tasks()])
        write(rundir / "tasks/out/S8-review-W1-b02.json", {"reviews": [
            {"id": "O0002", "verdict": "upheld", "reason": "r", "dup_of_phase1": []}]})
        host(rundir)
        self.assertTrue((rundir / "tasks/S8-dispose-b02.md").exists())
        self.assertFalse((rundir / "tasks/S8-reconcile.md").exists())       # 新出的 b02 还没交：不能拿旧名单先归并
        self.assertNotIn("reconcile", [t["kind"] for t in H.ready_tasks()])
        write(rundir / "tasks/out/S8-dispose-b02.json", {"packet": "S8-dispose-b02", "items": [
            {"id": "O0002", "same_as": None, "disposition": "verify",
             "problem": "P0031 的坝高取值为 16.2m", "what": "核实坝高的采用值", "where": "设计计算书",
             "why": "报告内只有一处写到坝高，无法对照核实", "then": "按计算书更正"}]})
        host(rundir)
        self.assertTrue((rundir / "tasks/S8-reconcile.md").exists())
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            tasks = H.dispatch()
        self.assertEqual([(t["kind"], t["id"]) for t in tasks], [("reconcile", "S8-reconcile")])
        self.assertIn("[归并] S8-reconcile", buf.getvalue())
        self.assertIn("不要等整批交完再派", buf.getvalue())

    def test_audit_override_survives_recollect(self):
        # 溪山实测：“转弯角为62.30。”被定成补“°”，终审抽查回原文发现也可能是 62°30′——改判并留痕，重收之后仍是改判的
        self.test_valid_output_is_checked_then_applied()
        H = s8_host.Host(self.rundir)
        ok, msg = H.audit("O0001", {"disposition": "verify", "what": "核实转弯角是 62.30° 还是 62°30′", "why": "原文缺角度符号，文内分不出",
                                    "audit_reason": "62.30 末位为 0，像度分写法"})
        self.assertTrue(ok, msg)
        rec = load(self.rundir / "open/dispositions.json")["results"]["O0001"]
        self.assertEqual((rec["disposition"], rec["downgraded"], rec["prev"]["disposition"]), ("verify", "audit", "fix"))
        ok, msg = H.audit("O0002", {"disposition": "verify", "what": "核", "why": "短"})
        self.assertFalse(ok)                                   # 改判后的记录同样要过脚本的核对
        ok, msg = H.audit("O0009", {"disposition": "verify", "what": "不在已定论的主条里", "why": "编号不存在"})
        self.assertFalse(ok)
        p = self.rundir / "open/dispositions.json"
        d = load(p)
        d.update(results={}, checked={})
        write(p, d)
        host(self.rundir)                                      # 重收：改判不能被原产出冲掉
        rec = load(p)["results"]["O0001"]
        self.assertEqual((rec["disposition"], rec["downgraded"]), ("verify", "audit"))

    def test_writeback_and_report_use_dispositions(self):
        self.test_valid_output_is_checked_then_applied()
        write(self.rundir / "run_config.json", {"mode": "fast", "open_writeback": True})
        write(self.rundir / "issues_stats.json", {"total": 1})
        host(self.rundir)
        opn = {it["open"]["id"]: it for it in load(self.rundir / "issues.json") if it["source"] == "open"}
        self.assertEqual(sorted(opn), ["O0001", "O0002", "O0004", "O0005", "O0006"])   # 并入的、认定不成立的不入单
        self.assertEqual({it["fix"] for it in opn.values()}, {"comment"})             # 数字也只批注，不自动改
        self.assertTrue(opn["O0001"]["suggest"].startswith("改为：P0004「Ⅳ别」→「Ⅳ等」"))
        self.assertEqual(opn["O0002"]["suggest"], "改为：P0009「16.5m」→「16.2m」")
        self.assertNotIn("带单位的同值", opn["O0002"]["suggest"])       # 依据留在后台定论，不进公开建议
        self.assertNotIn("依据", opn["O0002"]["suggest"])
        self.assertTrue(opn["O0004"]["suggest"].startswith("需进一步核实：改法的新数值在报告别处找不到同值"))
        self.assertTrue(opn["O0005"]["suggest"].startswith("需补充：调洪起调水位的取值依据"))
        self.assertEqual(opn["O0006"]["suggest"], "需进一步核实：该值来自哪次调洪演算；核实后：补出演算过程")
        for internal in ("去哪核实", "报告内定不了", "调洪演算成果"):
            self.assertNotIn(internal, opn["O0006"]["suggest"])
        subprocess.run([sys.executable, "-X", "utf8", str(ROOT / "scripts/report/build_report.py"), "--run", str(self.rundir)],
                       capture_output=True, text=True, encoding="utf-8")
        md = (self.rundir / "校审报告.md").read_text(encoding="utf-8")
        self.assertIn("### 直接改（2 条）", md)
        self.assertIn("### 需补充（1 条）", md)
        self.assertIn("### 需核实（2 条）", md)
        self.assertIn("同一问题另见 O0003", md)
        self.assertIn("定论者认定不成立", md)
        self.assertNotIn("待人工判断", md)


def synth(n, every, texts=None):
    """n 段的合成文档，每 every 段一个一级标题；texts：{序号: 文本} 覆盖个别段落。"""
    texts = texts or {}
    return [("heading", f"{i // every + 1} 第{i // every + 1}章") if i % every == 0
            else ("body", texts.get(i, f"第{i}段：坝高16.2m，正常蓄水位61.00m。")) for i in range(n)]


# 速审档：读者在每条发现里直接写处置（字段同定论者的产出，平铺在发现里）
FAST_FINDINGS = [
    {"kind": "原文错误", "consequence": "低", "confidence": "强", "statement": "P0004 把“Ⅳ等”写成了“Ⅳ别”", "loc": ["P0004"],
     "quotes": [{"loc": "P0004", "text": "工程等别为Ⅳ别"}], "disposition": "fix",
     "problem": "P0004 把“Ⅳ等”写成了“Ⅳ别”", "basis": "工程等别的量词是“等”，别处都写“Ⅳ等”",
     "edits": [{"loc": "P0004", "before": "Ⅳ别", "after": "Ⅳ等"}]},                         # O0001 文字改法
    {"kind": "原文错误", "consequence": "中", "confidence": "强", "statement": "P0009 的坝高与特性表不一致",
     "loc": ["P0009", "T001"], "quotes": [{"loc": "P0009", "text": "最大坝高16.5m"}], "disposition": "fix",
     "problem": "P0009 的坝高 16.5m 与特性表的 16.2m 不一致", "basis": "特性表 T001 坝高行为 16.2m",
     "edits": [{"loc": "P0009", "before": "16.5m", "after": "16.2m"}]},                      # O0002 数值改法，有同值
    {"kind": "原文错误", "consequence": "中", "confidence": "强", "statement": "机组台数与特征表不符", "loc": ["P0007"],
     "quotes": [{"loc": "P0007", "text": "泵站设6台机组"}], "disposition": "fix",
     "problem": "机组台数与特征表不符", "basis": "按特征表应为 8 台",
     "edits": [{"loc": "P0007", "before": "6台", "after": "8台"}]},                         # O0003 新值没有同值
    {"kind": "缺失", "consequence": "中", "confidence": "中", "statement": "未说明调洪起调水位", "loc": [],
     "search_terms": ["起调水位"], "nearest": ["P0006"], "disposition": "supply",
     "problem": "没有说明调洪起调水位的取值依据", "need": "调洪起调水位的取值依据", "where": "第 2 章"},   # O0004 需补充
    {"kind": "原文错误", "consequence": "低", "confidence": "弱", "statement": "P0003 的设计洪水位取值依据不明",
     "loc": ["P0003"], "quotes": [{"loc": "P0003", "text": "设计洪水位61.66m"}], "disposition": "verify",
     "problem": "P0003 记设计洪水位 61.66m", "what": "该值来自哪次调洪演算"},               # O0005 缺 where、why：不合约
    {"kind": "原文错误", "consequence": "低", "confidence": "中", "statement": "表题的写法与别处不统一",
     "loc": ["P0008"], "quotes": [{"loc": "P0008", "text": "表2.1 特性表"}]},              # O0006 没给处置
    {"kind": "原文错误", "consequence": "中", "confidence": "强", "statement": "P0006 的净宽写法不统一", "loc": ["P0006"],
     "quotes": [{"loc": "P0006", "text": "净宽13m"}], "disposition": "fix",
     "problem": "P0006 的净宽疑似漏了小数位", "basis": "可能应为十三米",
     "edits": [{"loc": "P0006", "before": "净宽 13m", "after": "净宽十三米"}]},             # O0007 “疑似”不算定论
]


class FastTierTests(unittest.TestCase):
    """速审档（§15.18）：一拨读者各读一块、直接写处置，脚本核对、合并、出报告，按“100 页 1 小时”设计。
    没有规划者、独立复核、定论包、归并者。"""

    def test_read_units_put_boundaries_on_chapter_starts_and_cover_everything(self):
        run = BASE / "fast_units"
        paras, k = [], 0
        for c, m in enumerate((12, 13, 11, 12), 1):             # 四章 12、13、11、12 段：章的起点离理想分界点都不到一块的 10%
            paras.append(("heading", f"{c} 第{c}章"))
            paras += [("body", f"第{j:02d}段。") for j in range(m - 1)]       # 各段等长：块的大小只看段数
            k += m - 1
        make_run(run, paras=paras)
        units = dt.Run(run).read_units()
        self.assertEqual([(u["pids"][0], u["pids"][-1]) for u in units],
                         [("P0000", "P0011"), ("P0012", "P0024"), ("P0025", "P0035"), ("P0036", "P0047")])
        self.assertEqual([u["chapters"] for u in units], [["1第1章"], ["2第2章"], ["3第3章"], ["4第4章"]])
        paras = []
        for c, m in enumerate((16, 3, 15, 9, 6), 1):             # 章的起点离理想分界点都太远：按段落硬分
            paras.append(("heading", f"{c} 第{c}章"))
            paras += [("body", f"第{j:02d}段。") for j in range(m - 1)]
        make_run(run, paras=paras)
        units = dt.Run(run).read_units()
        self.assertEqual([len(u["pids"]) for u in units], [13, 12, 12, 12])            # 每一段仍然只归一块
        self.assertEqual([p for u in units for p in u["pids"]], [f"P{i:04d}" for i in range(49)])

    def test_more_blocks_when_one_would_be_too_big(self):
        run = BASE / "fast_units_big"
        make_run(run, paras=[("body", "段。")] * 1300)             # 段数超了：1300 / 300 → 5 块
        self.assertEqual([len(u["pids"]) for u in dt.Run(run).read_units()], [260] * 5)
        make_run(run, paras=[("body", "段" * 600)] * 300)          # 段数够 4 块，字符数 18 万超了 → 5 块
        self.assertEqual(len(dt.Run(run).read_units()), 5)
        make_run(run, paras=synth(10, 3))                         # 十几段的小文档：一个读者从头读到尾
        self.assertEqual(len(dt.Run(run).read_units()), 1)

    def test_launch_writes_books_with_the_full_text_and_no_planner(self):
        rundir = make_run(BASE / "fast_launch", tier="fast")
        write(rundir / "facts/facts.json", [
            {"key": "总库容", "mode": "numeric", "unit": "万m3", "status": "consistent", "conflicts": [],
             "mentions": [{"loc": "P0002", "raw": "366万m³"}],
             "clusters": [{"raw": "366万m³", "count": 2, "locs": ["P0002", "T001"]}]},
            {"key": "位置", "mode": "text", "status": "identity", "mentions": [{"loc": "P0002", "raw": "某地"}], "clusters": []}])
        self.assertEqual(host(rundir), 0)
        lw = load(rundir / "open/lines_wave1.json")
        self.assertTrue(lw["fast"])
        self.assertEqual([(x["line_id"], x["unit"], x["n_units"], x["source"]) for x in lw["lines"]],
                         [("L01", 1, 1, "章节通读")])
        self.assertEqual(lw["lines"][0]["range_pids"], [f"P{i:04d}" for i in range(10)])
        self.assertFalse((rundir / "tasks/S8-plan.md").exists())            # 没有规划者
        self.assertEqual(load(rundir / "open/budget.json")["tier"], "fast")
        self.assertEqual(load(rundir / "open/budget.json")["minutes"], 60)        # 整层预算默认 1 小时
        book = (rundir / "tasks/S8-line-L01.md").read_text(encoding="utf-8")
        self.assertIn("[P0002] 水库总库容366万m³", book)                     # 这一块的全文直接附上，读者不用再 read
        self.assertIn("[T001 2.1 特性表]（共 3 行）", book)
        self.assertIn("| 总库容 | 366万m³ |", book)
        self.assertIn("- I0001（B）P0002：一期已查出的问题", book)           # 一期已查出的
        self.assertIn("**总库容**（万m3，一期判定：consistent）：366万m³×2（P0002、T001）", book)   # 经过这一块的数值事实卡
        self.assertNotIn("**位置**", book)                                  # 项目身份类的卡不当链
        self.assertIn("--line L01", book)
        self.assertIn(str(rundir.resolve()), book)
        self.assertIn('--run "_run/_selftest/open/fast_launch"', book)     # 工具命令用带引号的相对路径：项目路径里有空格，绝对路径照抄就报错
        self.assertIn("步数上限 25", book)
        self.assertIn("最多报 12 条", book)
        dl = load(rundir / "open/deadline.json")["L01"]
        self.assertLess(abs((datetime.fromisoformat(dl) - datetime.now()).total_seconds() - 22 * 60), 120)
        summary = s8_host.Host(rundir).summarize()[0]
        self.assertEqual((summary["tier"], summary["tier_label"], summary["units"]["total"], summary["units"]["queued"]),
                         ("fast", "速审档", 1, 0))
        self.assertEqual(summary["units"]["minutes"], 60)
        self.assertEqual(summary["coverage"],
                         [{"chapter": c["title"], "lines": ["L01"]} for c in load(rundir / "open/map.json")["chapters"]])

    def test_past_the_deadline_tools_refuse_but_stop_still_registers(self):
        rundir = make_run(BASE / "fast_deadline", tier="fast")

        def tool(*args):
            cmd = [sys.executable, "-X", "utf8", str(ROOT / "scripts/open/doctools.py"), "--run", str(rundir), *args]
            return json.loads(subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8").stdout)

        write(rundir / "open/deadline.json", {"L01": (datetime.now() - timedelta(minutes=1)).isoformat(timespec="seconds")})
        self.assertEqual(tool("--line", "L01", "search", "库容")["error"], "time_up")       # 到点收工
        self.assertEqual(tool("--line", "L01.1", "search", "库容")["error"], "time_up")     # 子线沿用父线的截止时刻
        trace = dt.read_trace(rundir)
        self.assertEqual([e for e in trace if e.get("tool")], [])
        self.assertEqual(sum(1 for e in trace if e.get("reason") == "时间到"), 1)           # 只登记一次
        self.assertTrue(tool("--line", "L01", "stop", "--outcome", "unfinished", "--reason", "时间到")["ok"])
        write(rundir / "open/deadline.json", {"L01": (datetime.now() + timedelta(minutes=5)).isoformat(timespec="seconds")})
        self.assertNotIn("error", tool("--line", "L01", "search", "库容"))

    def test_deadline_starts_when_the_reader_is_claimed_not_when_the_book_is_written(self):
        # 读者经派单板派发时任务书早就写好了，排队可以很久（深度档要排在 S4 后面）。截止时刻从发线起算的话，
        # 轮到读者开工时多半已经过期，工具一步都执行不了
        rundir = make_run(BASE / "fast_arm", tier="fast")
        H = s8_host.Host(rundir)
        H.prepare()
        lines = H.launch_fast(1)
        stale = (datetime.now() - timedelta(minutes=40)).isoformat(timespec="seconds")
        lw = load(rundir / "open/lines_wave1.json")
        for ln in lw["lines"]:
            ln["deadline"] = stale
        write(rundir / "open/lines_wave1.json", lw)
        write(rundir / "open/deadline.json", {ln["line_id"]: stale for ln in lines})
        (rundir / "tasks/S8-line-L01.md").write_text("时间：到 00:00 为止。", encoding="utf-8")
        t0 = datetime.now()
        out = H.arm_deadline(["L01"])
        self.assertEqual(list(out), ["L01"])
        self.assertLess(abs((datetime.fromisoformat(out["L01"]) - t0).total_seconds() - 22 * 60), 5)
        self.assertEqual(load(rundir / "open/deadline.json")["L01"], out["L01"])
        self.assertEqual(load(rundir / "open/lines_wave1.json")["lines"][0]["deadline"], out["L01"])
        book = (rundir / "tasks/S8-line-L01.md").read_text(encoding="utf-8")
        self.assertIn(f"到 {out['L01'][11:16]} 为止", book)
        self.assertNotIn("00:00", book)
        self.assertEqual(sum(1 for e in dt.read_trace(rundir) if e.get("event") == "start"), 1)   # 不重复登记开工
        write(rundir / "tasks/out/S8-line-L01.json", {"line_id": "L01", "outcome": "none", "findings": []})
        self.assertEqual(H.arm_deadline(["L01"]), {})                            # 已交卷的线不动

    def test_s4_candidates_go_into_reader_books_and_resolve_as_duplicates(self):
        # 深度档的速审读者发线晚于 S4：S4 已报的候选列给读者（进贤实测不列的话重复率 0.857）；
        # 读者仍报了的挂到回收后的条目上作补充，不新开条目
        rundir = make_run(BASE / "fast_s4", tier="fast", mode="deep", writeback=True)
        write(rundir / "tasks/out/S4-alpha.json", {"task_id": "S4-alpha", "candidates": [
            {"candidate_key": "S4-alpha#0", "sev": "B", "loc": "P0002, P0003", "quote": "水库总库容366万m³",
             "detail": "库容与特性表口径不一致", "confidence": 0.9},
            {"candidate_key": "S4-alpha#1", "sev": "C", "loc": "P0009", "quote": "结语", "detail": "别处的候选", "confidence": 0.9}]})
        write(rundir / "tasks/squad/board.json", {"schema": "dr-dr/squad-board@1", "tasks": {
            "S4-alpha": {"id": "S4-alpha", "stage": "S4", "state": "complete", "output": "tasks/out/S4-alpha.json"},
            "S4-beta": {"id": "S4-beta", "stage": "S4", "state": "running", "output": "tasks/out/S4-beta.json"}}})
        H = s8_host.Host(rundir)
        H.prepare()
        H.launch_fast(1)
        book = (rundir / "tasks/S8-line-L01.md").read_text(encoding="utf-8")
        self.assertIn("- B P0002,P0003（S4-alpha#0）：库容与特性表口径不一致", book)
        self.assertIn("- C P0009（S4-alpha#1）：别处的候选", book)
        self.assertNotIn("{{S4_SECTION}}", book)
        finding = {"kind": "原文错误", "consequence": "中", "confidence": "强", "statement": "库容口径不一致",
                   "loc": ["P0002"], "quotes": [{"loc": "P0002", "text": "水库总库容366万m³"}], "disposition": "verify",
                   "problem": "P0002 的总库容与特性表口径不一致", "what": "核实以哪个口径为准",
                   "where": "对照特性表 T001", "why": "两处口径不同", "then": "统一后注明口径"}
        write(rundir / "tasks/out/S8-line-L01.json", {"line_id": "L01", "outcome": "finding", "findings": [finding]})
        self.assertEqual(H.auto_fast(), 0)
        _summary, findings, kept = H.summarize()
        # 只与内容重合的 S4-alpha#0 判重；同段上语义无关的占位条目 I0001 不应误吞
        self.assertEqual(findings[0]["dup_of_phase1"], ["S4-alpha#0"])
        issues = load(rundir / "issues.json")
        self.assertFalse(any(it.get("source") == "open" for it in issues))
        self.assertEqual([it["id"] for it in issues if it.get("open_supplements")], [])
        issues.append({"id": "I0002", "pkg": "core", "sev": "B", "evi": "E4", "loc": ["P0002", "P0003"],
                       "quote": "水库总库容366万m³", "detail": "库容与特性表口径不一致", "suggest": "核实",
                       "fix": "comment", "source": "semantic", "semantic": {"candidate_key": "S4-alpha#0"}})
        write(rundir / "issues.json", issues)
        H.writeback(kept)                                   # 候选回收之后再写回：按 candidate_key 对回，挂作补充
        self.assertEqual([it["id"] for it in load(rundir / "issues.json") if it.get("open_supplements")],
                         ["I0002"])
        sup = [it for it in load(rundir / "issues.json") if it["id"] == "I0002"][0]["open_supplements"][0]["statement"]
        self.assertEqual(sup, "P0002 的总库容与特性表口径不一致 需进一步核实：核实以哪个口径为准；核实后：统一后注明口径")
        for internal in ("去哪核实", "对照特性表", "报告内定不了", "两处口径不同"):
            self.assertNotIn(internal, sup)

    def test_fast_dup_does_not_swallow_distinct_or_rejected_s4(self):
        # 2026大纲实测回归：速审档不再纯靠 loc 交集判重——
        # (1) 同段 C 级排版问题不能吞掉 A 级重大缺陷；
        # (2) 语义回收完成后，未进入 issues.json 的落选/低置信 S4 候选不能抑制 S8 发现；
        # (3) 语义与引文真正重合的同题仍正常归并并挂作 open_supplements。
        rundir = make_run(BASE / "fast_dup_guard", tier="fast", mode="deep", writeback=True)
        write(rundir / "issues.json", [
            {"id": "I0001", "source": "semantic", "sev": "C", "loc": ["P0002"],
             "quote": "水库总库容366万m³", "detail": "P0002 末句“如图所示”未标明图号，应补图号。"},
            {"id": "I0002", "source": "semantic", "sev": "B", "loc": ["P0006"],
             "quote": "溢洪道堰顶高程61.00m", "detail": "P0006 溢洪道堰顶高程61.00m与下游泄流表所列堰顶高程不一致。"},
        ])
        write(rundir / "semantic_report.json", {"schema": "dr-dr/semantic-report@2", "counts": {"accepted": 2}})
        write(rundir / "tasks/out/S4-rejected.json", {"task_id": "S4-rejected", "candidates": [
            {"candidate_key": "S4-rejected#0", "sev": "B", "loc": "P0003", "quote": "设计洪水位61.66m",
             "detail": "P0003 设计洪水位61.66m与校核洪水位62.09m口径存疑", "confidence": 0.65}]})
        H = s8_host.Host(rundir)
        H.prepare()
        H.launch_fast(1)
        write(rundir / "tasks/out/S8-line-L01.json", {"line_id": "L01", "outcome": "finding", "findings": [
            # 同段 P0002 但与“缺图号”完全无关的 A 级重大缺陷：必须独立入单
            {"kind": "原文错误", "consequence": "高", "confidence": "强",
             "statement": "P0002 乐平市溃口位置遗漏主城区乐北联圩，未说明不设溃口理由",
             "loc": ["P0002"], "quotes": [{"loc": "P0002", "text": "水库总库容366万m³"}],
             "disposition": "supply", "problem": "溃口方案遗漏2022年出现漫顶塌方险情的乐北联圩",
             "need": "补充乐北联圩溃口方案或不设溃口理由", "where": "第6章溃口设定"},
            # P0003 上仅有已落选/低置信的 S4 候选：语义回收后不能抑制 S8
            {"kind": "原文错误", "consequence": "高", "confidence": "强",
             "statement": "P0003 设计洪水位61.66m与分项面积合计少1053.9km²矛盾",
             "loc": ["P0003"], "quotes": [{"loc": "P0003", "text": "设计洪水位61.66m"}],
             "disposition": "verify", "problem": "P0003 设计洪水位61.66m与校核洪水位62.09m口径存疑",
             "what": "核实特征水位来源", "where": "特征水位表", "why": "文内未给依据", "then": "统一水位"},
            # P0006 与 I0002 真正同题：应判重并挂到 I0002
            {"kind": "原文错误", "consequence": "中", "confidence": "强",
             "statement": "P0006 溢洪道堰顶高程61.00m与泄流表不一致",
             "loc": ["P0006"], "quotes": [{"loc": "P0006", "text": "溢洪道堰顶高程61.00m"}],
             "disposition": "verify", "problem": "P0006 溢洪道堰顶高程61.00m与下游泄流表所列堰顶高程不一致",
             "what": "核实溢洪道堰顶高程", "where": "泄流表", "why": "两处不一致", "then": "统一取值"},
        ]})
        self.assertEqual(H.auto_fast(), 0)
        summary, findings, _kept = H.summarize()
        by = {f["id"]: f for f in findings}
        self.assertEqual(by["O0001"]["dup_of_phase1"], [])
        self.assertEqual(by["O0002"]["dup_of_phase1"], [])
        self.assertEqual(by["O0003"]["dup_of_phase1"], ["I0002"])
        self.assertAlmostEqual(summary["findings"]["dup_rate_phase1"], 0.333, places=2)
        issues = load(rundir / "issues.json")
        open_iss = [it for it in issues if it.get("source") == "open"]
        self.assertEqual([it["open"]["id"] for it in open_iss], ["O0001", "O0002"])
        self.assertEqual([it["sev"] for it in open_iss], ["A", "A"])
        i2 = next(it for it in issues if it["id"] == "I0002")
        self.assertEqual([s["open_id"] for s in i2.get("open_supplements") or []], ["O0003"])

    def test_stage_prepare_does_not_launch_readers(self):
        rundir = make_run(BASE / "fast_prepare", tier="fast")
        buf = io.StringIO()
        with mock.patch("sys.argv", ["s8_host.py", "--run", str(rundir), "--stage", "prepare"]), \
                contextlib.redirect_stdout(buf):
            rc = s8_host.main()
        self.assertEqual(rc, 0, buf.getvalue())
        self.assertTrue((rundir / "open/scope.json").exists())
        self.assertFalse((rundir / "open/lines_wave1.json").exists())
        self.assertEqual(list((rundir / "tasks").glob("S8-line-*")), [])

    def test_reader_dispositions_pass_the_same_guards(self):
        rundir = make_run(BASE / "fast_dispose", texts=DISP_TEXT, tier="fast")
        self.assertEqual(host(rundir), 0)
        write(rundir / "tasks/out/S8-line-L01.json", {"line_id": "L01", "outcome": "finding", "read_until": "P0009",
                                                     "findings": FAST_FINDINGS})
        host(rundir)
        res = load(rundir / "open/dispositions.json")["results"]
        self.assertEqual(res["O0001"]["disposition"], "fix")
        self.assertEqual(res["O0002"]["edits"][0]["corroboration"], "unit")           # 16.2m 在特性表里有带单位的同值
        self.assertEqual((res["O0003"]["disposition"], res["O0003"]["downgraded"]), ("verify", "fix"))   # 8 台没有同值
        self.assertEqual(res["O0004"]["disposition"], "supply")
        self.assertEqual((res["O0005"]["disposition"], res["O0005"]["downgraded"]), ("verify", "verify"))    # 缺 where、why
        self.assertIn("不合约", res["O0005"]["why"])
        self.assertEqual(res["O0006"]["why"], "读者没有给处置")                        # 没写处置的按原陈述退为需核实
        self.assertEqual((res["O0007"]["disposition"], res["O0007"]["downgraded"]), ("verify", "fix"))    # “疑似”不算定论
        for name in ("open/review_packets.json", "open/dispose_packets.json", "tasks/S8-reconcile.md"):
            self.assertFalse((rundir / name).exists(), name)                          # 没有复核包、定论包、归并任务书
        self.assertEqual(list((rundir / "tasks").glob("S8-review-*")), [])
        summary, findings, kept = s8_host.Host(rundir).summarize()
        self.assertEqual(summary["findings"]["by_disposition"], {"fix": 2, "supply": 1, "verify": 4, "undecided": 0})
        self.assertEqual((summary["findings"]["unreviewed"], summary["findings"]["overturned"]), (0, 0))
        self.assertTrue(all(f["status"] == "未经独立复核" for f in findings))
        subprocess.run([sys.executable, "-X", "utf8", str(ROOT / "scripts/report/build_report.py"), "--run", str(rundir)],
                       capture_output=True, text=True, encoding="utf-8")
        md = (rundir / "校审报告.md").read_text(encoding="utf-8")
        self.assertIn("开放审查（S8·速审档）", md)
        self.assertIn("没有独立复核", md)
        self.assertIn("### 直接改（2 条）", md)
        self.assertIn("### 需核实（4 条）", md)
        snap = json.dumps(res, ensure_ascii=False, sort_keys=True)
        host(rundir)                                                                  # 幂等：重收不改变定论
        self.assertEqual(json.dumps(load(rundir / "open/dispositions.json")["results"], ensure_ascii=False,
                                    sort_keys=True), snap)
        ok, msg = s8_host.Host(rundir).audit("O0001", {"disposition": "verify", "what": "核实工程等别的量词",
                                                      "why": "别处只有一处这么写，文内分不出", "audit_reason": "抽查：依据不足"})
        self.assertTrue(ok, msg)
        host(rundir)                                                                  # 抽查改判过的，重收后仍是改判的
        rec = load(rundir / "open/dispositions.json")["results"]["O0001"]
        self.assertEqual((rec["disposition"], rec["downgraded"]), ("verify", "audit"))

    def test_spotcheck_page_lays_out_the_edits_with_their_source(self):
        # 抽查页：没有独立复核，主会话回原文看“直接改”和 A 级条目是唯一的把关——瓦埠湖速审实测，一页看下来 14 条里挑出 1 条改大了的
        rundir = make_run(BASE / "fast_spot", texts=DISP_TEXT, tier="fast")
        self.assertEqual(host(rundir), 0)
        write(rundir / "tasks/out/S8-line-L01.json", {"line_id": "L01", "outcome": "finding", "findings": FAST_FINDINGS})
        host(rundir)
        H = s8_host.Host(rundir)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            n = H.spotcheck()
        page = buf.getvalue()
        self.assertEqual(n, 2)                                                  # 只列直接改和 A 级：退成需核实的、没给处置的不列
        self.assertIn("O0002｜B 级｜直接改｜读者 L01", page)                    # 等级高的在前
        self.assertLess(page.index("O0002｜"), page.index("O0001｜"))
        self.assertIn("改法：P0009「16.5m」→「16.2m」", page)
        self.assertIn("原文 P0004：工程等别为Ⅳ别。", page)                       # 改法落在哪：整段原文
        self.assertIn("共 2 条", page)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.assertEqual(H.spotcheck("O0005"), 1)
        self.assertIn("O0005｜D 级｜需核实", buf.getvalue())
        self.assertIn("不合约", buf.getvalue())

    def test_same_problem_from_two_readers_is_merged_by_script(self):
        paras = [("heading", "1 概况")] + [("body", f"第{i}段：坝高16.2m。") for i in range(1, 15)] + \
                [("heading", "2 设计")] + [("body", f"第{i}段：坝高16.2m。") for i in range(15, 30)]
        rundir = make_run(BASE / "fast_merge", paras=paras, texts=DISP_TEXT, tier="fast")
        write(rundir / "open/budget.json", {"units": 2})
        self.assertEqual(host(rundir), 0)
        self.assertEqual([(x["line_id"], x["range_pids"][0], x["range_pids"][-1])
                          for x in load(rundir / "open/lines_wave1.json")["lines"]],
                         [("L01", "P0000", "P0014"), ("L02", "P0015", "P0030")])
        write(rundir / "tasks/out/S8-line-L01.json", {"line_id": "L01", "outcome": "finding", "findings": [
            {"kind": "原文错误", "consequence": "低", "confidence": "强", "statement": "P0004 把“Ⅳ等”写成了“Ⅳ别”", "loc": ["P0004"],
             "quotes": [{"loc": "P0004", "text": "工程等别为Ⅳ别"}], "disposition": "fix",
             "problem": "P0004 把“Ⅳ等”写成了“Ⅳ别”", "basis": "量词是“等”",
             "edits": [{"loc": "P0004", "before": "Ⅳ别", "after": "Ⅳ等"}]},
            {"kind": "原文错误", "consequence": "中", "confidence": "强", "statement": "P0009 的坝高与别处不一致",
             "loc": ["P0009"], "quotes": [{"loc": "P0009", "text": "最大坝高16.5m"}], "disposition": "fix",
             "problem": "P0009 的坝高 16.5m 与第 2 章的 16.2m 不一致", "basis": "第 2 章各段都写 16.2m",
             "edits": [{"loc": "P0009", "before": "16.5m", "after": "16.2m"}]}]})
        write(rundir / "tasks/out/S8-line-L02.json", {"line_id": "L02", "outcome": "finding", "findings": [
            {"kind": "原文错误", "consequence": "中", "confidence": "强", "statement": "第 1 章的坝高与本章不一致",
             "loc": ["P0015", "P0009"], "quotes": [{"loc": "P0009", "text": "最大坝高16.5m"}], "disposition": "fix",
             "problem": "P0009 记坝高 16.5m，本章各段为 16.2m", "basis": "第 2 章多处一致",
             "edits": [{"loc": "P0009", "before": "16.5m", "after": "16.2m"}]},         # O0003 追到第 1 块：与 O0002 同一个问题
            {"kind": "原文错误", "consequence": "低", "confidence": "强", "statement": "工程等别写成了Ⅳ别",
             "loc": ["P0004", "P0006"], "quotes": [{"loc": "P0004", "text": "工程等别为Ⅳ别"}], "disposition": "verify",
             "problem": "P0004 把“Ⅳ等”写成了“Ⅳ别”", "what": "工程等别是哪一等",
             "where": "等别划分依据", "why": "报告里只有这一处写到等别", "then": "按等别划分依据改"},   # O0004 同一处、处置不同
            {"kind": "原文错误", "consequence": "低", "confidence": "强", "statement": "“见特性表”没写表号", "loc": ["P0009"],
             "quotes": [{"loc": "P0009", "text": "见特性表"}], "disposition": "supply",
             "problem": "P0009 的“见特性表”没有写表号", "need": "写成“见表 x.x”", "where": "P0009"}]})   # O0005
        host(rundir)
        disp = load(rundir / "open/dispositions.json")
        res = disp["results"]
        self.assertEqual((res["O0003"]["disposition"], res["O0003"]["same_as"], res["O0003"]["merged_by"]),
                         ("merged", "O0002", "script"))
        self.assertEqual({i: res[i]["disposition"] for i in ("O0001", "O0002", "O0004", "O0005")},
                         {"O0001": "fix", "O0002": "fix", "O0004": "verify", "O0005": "supply"})   # 处置不同的不并
        self.assertEqual(disp["related"], [["O0001", "O0004"], ["O0002", "O0005"], ["O0003", "O0005"]])
        self.assertEqual(len(disp["reconcile_skipped"]), 3)
        summary, findings, kept = s8_host.Host(rundir).summarize()
        by = {f["id"]: f for f in findings}
        self.assertEqual((by["O0003"]["dup_of_open"], by["O0002"]["merged_in"]), (["O0002"], ["O0003"]))
        self.assertEqual((by["O0002"]["related"], by["O0001"]["related"]), (["O0005"], ["O0004"]))   # 并进来的那条的对照记到主条头上
        self.assertEqual(summary["findings"]["by_disposition"], {"fix": 2, "supply": 1, "verify": 1, "undecided": 0})

    def test_later_waves_launch_only_after_closeout_and_within_the_time_budget(self):
        rundir = make_run(BASE / "fast_waves", paras=synth(100, 25), tier="fast")
        write(rundir / "open/budget.json", {"units": 6, "minutes": 20})
        self.assertEqual(host(rundir), 0)
        lw = load(rundir / "open/lines_wave1.json")
        self.assertEqual(([x["unit"] for x in lw["lines"]], [q["unit"] for q in lw["queued"]]), ([1, 2, 3, 4], [5, 6]))
        self.assertEqual(len(list((rundir / "tasks").glob("S8-line-L*.md"))), 4)        # 一拨只出并发数那么多份任务书
        H = s8_host.Host(rundir)
        summary = H.summarize()[0]
        self.assertEqual((summary["units"]["total"], summary["units"]["queued"]), (6, 2))
        self.assertIn("等 4 个读者产出", H._status_fast(summary))
        for i in range(1, 5):                                                   # 骨架不算交卷：读者写出 unfinished 之后还在干活
            write(rundir / f"tasks/out/S8-line-L0{i}.json", {"line_id": f"L0{i}", "outcome": "unfinished", "findings": []})
        host(rundir)
        self.assertFalse((rundir / "open/lines_wave2.json").exists())            # 上一拨没收口不派下一拨（并发上限 4）
        for i in range(1, 5):
            write(rundir / f"tasks/out/S8-line-L0{i}.json", {"line_id": f"L0{i}", "outcome": "none", "reason": "没查出值得报的问题"})
        host(rundir)                                                            # 收口了，预算 20 分钟放得下 14 分钟的一拨：接着派
        lw2 = load(rundir / "open/lines_wave2.json")
        self.assertEqual([x["unit"] for x in lw2["lines"]], [5, 6])
        self.assertGreaterEqual(lw2["deadline"], lw["deadline"])                 # 截止时刻从这一拨派出时算
        self.assertEqual(load(rundir / "open/lines_wave1.json")["queued"][0]["_launched"], 2)   # 原处留去向
        H = s8_host.Host(rundir)
        self.assertIn("等 2 个读者产出", H._status_fast(H.summarize()[0]))
        for i in (5, 6):
            write(rundir / f"tasks/out/S8-line-L0{i}.json", {"line_id": f"L0{i}", "outcome": "none"})
        host(rundir)
        self.assertEqual(load(rundir / "open/summary.json")["units"]["queued"], 0)
        self.assertEqual(s8_host.Host(rundir)._status_fast(s8_host.Host(rundir).summarize()[0]), "这一拨已收口")
        # 预算放不下一拨的：排队的块留着，等显式续派
        rundir = make_run(BASE / "fast_waves", paras=synth(100, 25), tier="fast")
        write(rundir / "open/budget.json", {"units": 6, "minutes": 10})
        host(rundir)
        for i in range(1, 5):
            write(rundir / f"tasks/out/S8-line-L0{i}.json", {"line_id": f"L0{i}", "outcome": "none"})
        host(rundir)
        self.assertFalse((rundir / "open/lines_wave2.json").exists())
        H = s8_host.Host(rundir)
        self.assertIn("这一拨已收口；还有 2 块没排进时间预算", H._status_fast(H.summarize()[0]))
        self.assertEqual(H.launch_queued(1), 2)
        self.assertIsNone(s8_host.Host(rundir).launch_queued(2))                 # 没有排队的了
        write(rundir / "open/deadline.json", {f"L0{i}": (datetime.now() - timedelta(minutes=1)).isoformat(timespec="seconds")
                                              for i in range(1, 7)})
        self.assertIn("已过截止时间：没交卷的 2 块记为未查完", H._status_fast(H.summarize()[0]))

    def test_default_budget_is_one_hour(self):
        # 2026-12-21 用户把开放审查时间从 30 分钟放宽到 1 小时：一拨读完 20 分钟后再放得下下一拨
        rundir = make_run(BASE / "fast_hour", paras=synth(100, 25), tier="fast")
        write(rundir / "open/budget.json", {"units": 6})
        self.assertEqual(host(rundir), 0)
        self.assertEqual(load(rundir / "open/budget.json")["minutes"], 60)
        lw = load(rundir / "open/lines_wave1.json")
        lw["generated_at"] = (datetime.now() - timedelta(minutes=20)).isoformat(timespec="seconds")
        write(rundir / "open/lines_wave1.json", lw)
        for i in range(1, 5):
            write(rundir / f"tasks/out/S8-line-L0{i}.json", {"line_id": f"L0{i}", "outcome": "none"})
        self.assertEqual(host(rundir), 0)          # 20+14>30（旧预算不派），20+14<=60（新预算派）
        self.assertEqual([x["unit"] for x in load(rundir / "open/lines_wave2.json")["lines"]], [5, 6])
        self.assertEqual(s8_host.Host(rundir).summarize()[0]["units"]["minutes"], 60)


def open_args(**kw):
    import types
    return types.SimpleNamespace(**{"open": "auto", "mode": "deep", "open_tier": "auto",
                                    "open_writeback": "auto", **kw})


class OpenDefaultTests(unittest.TestCase):
    """2026-12-22 起 S8 默认开并在启动时选档，开放发现默认写回 Word 批注；显式 no 可关。"""

    @classmethod
    def setUpClass(cls):
        import importlib.util
        spec = importlib.util.spec_from_file_location("dr_run_cli", ROOT / "scripts" / "run.py")
        cls.cli = importlib.util.module_from_spec(spec)      # 别叫 run：会盖掉 TestCase.run
        spec.loader.exec_module(cls.cli)

    def test_on_by_default_in_both_modes_unless_asked(self):
        run = self.cli
        self.assertTrue(run.resolve_open(open_args(), interactive=False))                  # 深度模式也默认开
        self.assertTrue(run.resolve_open(open_args(mode="fast"), interactive=False))
        self.assertTrue(run.resolve_open(open_args(open="yes"), interactive=False))        # 显式开
        self.assertFalse(run.resolve_open(open_args(open="no", mode="deep"), interactive=False))
        # 开放发现默认写入 Word；--open no 时永不写；显式开关照旧生效
        self.assertTrue(run.resolve_open_writeback(open_args(), open_on=True, interactive=False))
        self.assertFalse(run.resolve_open_writeback(open_args(), open_on=False, interactive=False))
        self.assertFalse(run.resolve_open_writeback(open_args(open_writeback="no"), open_on=True, interactive=False))
        self.assertTrue(run.resolve_open_writeback(open_args(open_writeback="yes"), open_on=True, interactive=False))
        self.assertFalse(run.resolve_open_writeback(open_args(open_writeback="yes"), open_on=False, interactive=False))

    def test_tier_chosen_at_startup_and_explicit_flag_wins(self):
        # 开放审查默认开，但档位在交互启动时必须由用户选；非交互 / --yes 未指定时回退速审档
        run = self.cli
        self.assertEqual(run.resolve_open_tier(open_args()), "fast")
        self.assertEqual(run.resolve_open_tier(open_args(open_tier="full", mode="deep")), "standard")    # full 即原来的标准档
        self.assertEqual(run.resolve_open_tier(open_args(open_tier="standard", mode="deep")), "standard")
        self.assertEqual(run.resolve_open_tier(open_args(open_tier="deep", mode="fast")), "deep")
        self.assertEqual(run.resolve_open_tier(open_args(open_tier="fast", mode="deep")), "fast")
        self.assertIn("1 小时", run.OPEN_TIER_ASK)
        self.assertIn("未经独立复核", run.OPEN_TIER_ASK)            # 选档时把代价写清
        self.assertIn("约 8 小时", run.OPEN_TIER_ASK)
        self.assertIn("约 12 小时", run.OPEN_TIER_ASK)
        with mock.patch("builtins.input", side_effect=["2"]) as inp:
            self.assertEqual(run.resolve_open_tier(open_args(), interactive=True), "standard")
        self.assertEqual(inp.call_args.args[0], run.OPEN_TIER_ASK)
        out = io.StringIO()
        with mock.patch("builtins.input", side_effect=["x", "3"]):
            with contextlib.redirect_stdout(out):
                self.assertEqual(run.ask_open_tier(), "deep")
        self.assertIn("请输入 1、2 或 3", out.getvalue())
        with mock.patch("builtins.input", return_value=""):
            self.assertEqual(run.ask_open_tier(), "fast")
        with mock.patch("builtins.input", side_effect=EOFError):
            self.assertEqual(run.ask_open_tier(), "fast")
        with mock.patch("builtins.input", side_effect=AssertionError("显式档位不应再问")):
            self.assertEqual(run.resolve_open_tier(open_args(open_tier="deep"), interactive=True), "deep")
        self.assertIn("约 8 小时", run.OPEN_TIER_NOTE["standard"])                        # 选的那一刻就说清代价

    def test_interactive_question_states_the_cost(self):
        seen = []
        orig_ask = self.cli.ask

        def fake_ask(prompt, default):
            seen.append((prompt, default))
            return default

        self.cli.ask = fake_ask
        try:
            self.assertTrue(self.cli.resolve_open(open_args(), interactive=True))
            self.assertTrue(self.cli.resolve_open_writeback(open_args(), open_on=True, interactive=True))
        finally:
            self.cli.ask = orig_ask
        self.assertEqual(len(seen), 1)       # 写回批注不询问，只有开放审查这一问
        self.assertIn("下一步选档位", seen[0][0])
        self.assertIn("1 小时", self.cli.OPEN_TIER_ASK)
        self.assertIn("未经独立复核", self.cli.OPEN_TIER_ASK)
        self.assertTrue(seen[0][1])          # 开放审查：交互默认是


def startup_args(**kw):
    import types
    return types.SimpleNamespace(**{"polish": "auto", "strong_articles": "auto", **kw})


class PolishStartupDefaultTests(unittest.TestCase):
    """2026-12-23：逐段润色默认开（--polish no 可关）；强条默认否，交互时必须询问。"""

    @classmethod
    def setUpClass(cls):
        import importlib.util
        spec = importlib.util.spec_from_file_location("dr_run_cli_polish", ROOT / "scripts" / "run.py")
        cls.cli = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.cli)

    def test_polish_is_on_by_default(self):
        run = self.cli
        self.assertTrue(run.resolve_polish(startup_args(), interactive=False))             # 非交互 / --yes 默认开
        self.assertTrue(run.resolve_polish(startup_args(polish="yes"), interactive=False))
        self.assertFalse(run.resolve_polish(startup_args(polish="no"), interactive=False))  # 显式关
        with mock.patch("builtins.input", return_value="") as inp:                          # 交互确认默认是
            self.assertTrue(run.resolve_polish(startup_args(), interactive=True))
        self.assertEqual(inp.call_args.args[0], "1. 是否启用逐段润色（两遍改写+仲裁+查证）？ [Y/n] ：")
        with mock.patch("builtins.input", return_value="n"):
            self.assertFalse(run.resolve_polish(startup_args(), interactive=True))
        with mock.patch("builtins.input", side_effect=AssertionError("显式开关不应再问")):
            self.assertFalse(run.resolve_polish(startup_args(polish="no"), interactive=True))

    def test_strong_articles_still_asked_and_off_by_default(self):
        run = self.cli
        self.assertFalse(run.resolve_strong(startup_args(), interactive=False))             # 非交互 / --yes 默认否
        self.assertFalse(run.resolve_strong(startup_args(strong_articles="no"), interactive=False))
        self.assertTrue(run.resolve_strong(startup_args(strong_articles="yes"), interactive=False))
        with mock.patch("builtins.input", return_value="") as inp:                          # 交互必问，回车默认否
            self.assertFalse(run.resolve_strong(startup_args(), interactive=True))
        self.assertEqual(inp.call_args.args[0], "2. 是否启用强制性条文逐条对照（工作量大）？ [y/N] ：")
        with mock.patch("builtins.input", return_value="y"):
            self.assertTrue(run.resolve_strong(startup_args(), interactive=True))
        with mock.patch("builtins.input", side_effect=AssertionError("显式开关不应再问")):
            self.assertTrue(run.resolve_strong(startup_args(strong_articles="yes"), interactive=True))


class ValidateOutS8Tests(unittest.TestCase):
    """validate_out 要认 S8 读者产出（findings）：端到端实测里读者照着提示跑了校验，只得到“缺 candidates 数组”。"""

    @classmethod
    def setUpClass(cls):
        cls.rundir = make_run(BASE / "validate_s8")
        sys.path.insert(0, str(ROOT / "scripts" / "issues"))
        import validate_out
        cls.vo = validate_out
        cls.out = cls.rundir / "tasks" / "out" / "S8-line-L01.json"

    def _doc(self, text="水库总库容366万m³"):
        return {"line_id": "L01", "outcome": "finding", "findings": [
            {"kind": "原文错误", "consequence": "中", "confidence": "强", "statement": "库容与后文不符",
             "loc": ["P0002"], "quotes": [{"loc": "P0002", "text": text}]}]}

    def test_good_s8_findings_pass(self):
        write(self.out, self._doc())
        res = self.vo.check(self.rundir, self.out)
        self.assertEqual(res["kind"], "s8line")
        self.assertEqual(res["problems"], [])
        self.assertEqual(res["n"], 1)

    def test_bad_quote_and_missing_type_fail(self):
        write(self.out, self._doc("原文里没有这句话"))
        res = self.vo.check(self.rundir, self.out)
        self.assertTrue(any("回扫" in x for x in res["problems"]))
        d = self._doc()
        d["findings"][0]["kind"] = "缺失"
        d["findings"][0].pop("search_terms", None)
        write(self.out, d)
        res = self.vo.check(self.rundir, self.out)
        self.assertTrue(any("search_terms" in x for x in res["problems"]))


class S8StageOnRerunTests(unittest.TestCase):
    """重跑 run.py 不能把上一轮 S8 并进去的开放发现冲掉：发过线之后 S8 要走 auto 收卷并单。

    进贤 v2 端到端实测踩到：run.py 收尾重跑把 issues 从 49 条重建回 44 条，4 条 source=open 全丢。"""

    @classmethod
    def setUpClass(cls):
        import importlib.util
        spec = importlib.util.spec_from_file_location("dr_run_s8stage", ROOT / "scripts" / "run.py")
        cls.cli = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.cli)

    def test_fast_first_pass_prepares_only(self):
        d = BASE / "stage_for" / "fresh"
        shutil.rmtree(d, ignore_errors=True)
        d.mkdir(parents=True)
        self.assertEqual(self.cli.s8_stage_for("fast", d), "prepare")

    def test_rerun_after_lines_launched_collects(self):
        d = BASE / "stage_for" / "launched"
        write(d / "open/lines_wave1.json", {"lines": []})
        self.assertEqual(self.cli.s8_stage_for("fast", d), "auto")

    def test_other_tiers_always_auto(self):
        d = BASE / "stage_for" / "fresh"
        self.assertEqual(self.cli.s8_stage_for("deep", d), "auto")
        self.assertEqual(self.cli.s8_stage_for("standard", d), "auto")


if __name__ == "__main__":
    unittest.main()
