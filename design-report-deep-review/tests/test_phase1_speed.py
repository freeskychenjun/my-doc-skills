# -*- coding: utf-8 -*-
"""test_phase1_speed.py — Phase 1 提速基础设施单测（E1 增量写盘+自动标 done / E2 doctools batch+懒加载 / E3 证据包去重预取+S4自包含）。

只使用 _run/_selftest/phase1_speed/ 临时目录，不依赖历史运行目录。
"""
from __future__ import annotations

import contextlib
import io
import json
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for _p in (str(ROOT / "scripts"), str(ROOT / "scripts" / "issues"), str(ROOT / "scripts" / "open")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import build_s5_arbitration as b5a  # noqa: E402
import build_s5_packets as b5  # noqa: E402
import build_s6_packets as b6  # noqa: E402
import build_taskbooks as bt  # noqa: E402
import doctools as dt  # noqa: E402
import out_writer as ow  # noqa: E402
import packet_helpers as ph  # noqa: E402
import squad  # noqa: E402
import validate_out as vo  # noqa: E402

BASE = ROOT / "_run" / "_selftest" / "phase1_speed"


def _write(p: Path, obj):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding="utf-8")


def _read(p: Path):
    return json.loads(p.read_text(encoding="utf-8-sig"))


def _make_run(d: Path) -> Path:
    shutil.rmtree(d, ignore_errors=True)
    (d / "extract").mkdir(parents=True)
    (d / "tasks" / "out").mkdir(parents=True)
    doc = {
        "source": "demo.docx",
        "paragraphs": [
            {"pid": "P0001", "ix": 0, "kind": "heading", "heading_level": 1, "section": "1 概述", "text": "1 概述"},
            {"pid": "P0002", "ix": 1, "kind": "body", "section": "1 概述",
             "text": "本工程总库容为366万m³，按 SL 252-2017 定为4级建筑物，汛限水位在正文中未说明。"},
            {"pid": "P0003", "ix": 2, "kind": "body", "section": "1 概述",
             "text": "详见表1.1（T001），多年平均流量为42.1m³/s，总库容在复核段写为383万m³。"},
            {"pid": "P0004", "ix": 3, "kind": "body", "section": "1 概述",
             "text": "下游灌溉面积为12.5万亩，按 GB 50288-2018 核算排涝标准。"},
        ],
        "tables": [
            {
                "tid": "T001", "para_idx_before": "P0003", "caption": "表1.1 工程特性表", "caption_num": "1.1",
                "nrows": 3, "ncols": 3,
                "grid": [
                    ["指标", "现状", "单位"],
                    ["总库容", "366", "万m³"],
                    ["多年平均流量", "41.2", "m³/s"],
                ],
            }
        ],
    }
    _write(d / "extract" / "doc.json", doc)
    _write(d / "extract" / "meta.json", {"file": "demo.docx", "paragraphs": 4, "tables": 1})
    _write(d / "extract" / "number_units.json", [])
    _write(d / "facts" / "facts.json", [
        {
            "key": "总库容", "unit": "万m³", "mode": "numeric", "layer": "水库特征参数",
            "status": "conflict_tie", "policy": "comment",
            "clusters": [
                {"raw": "366万m³", "value": 366, "count": 1, "locs": ["P0002"]},
                {"raw": "383万m³", "value": 383, "count": 1, "locs": ["P0003"]},
            ],
            "mentions": [
                {"loc": "P0002", "raw": "366万m³", "value": 366, "snippet": "本工程总库容为366万m³"},
                {"loc": "P0003", "raw": "383万m³", "value": 383, "snippet": "总库容在复核段写为383万m³"},
            ],
        }
    ])
    _write(d / "facts" / "fact_conflicts.json", [
        {
            "key": "总库容", "unit": "万m³", "status": "conflict_tie",
            "clusters": [
                {"value": 366, "count": 1, "locs": ["P0002"]},
                {"value": 383, "count": 1, "locs": ["P0003"]},
            ],
        }
    ])
    _write(d / "calc" / "calc_checks.json", [
        {
            "id": "C0001", "rule": "drainage_modulus", "status": "fail",
            "loc": ["P0004"], "stated": 0.88, "expected": 0.72, "diff": 0.16,
            "quote": "下游灌溉面积为12.5万亩", "detail": "复算与文中不符",
        }
    ])
    _write(d / "calc" / "pending_propositions.json", {"items": []})
    _write(d / "issues.json", [])
    _write(d / "run_config.json", {
        "mode": "deep", "strong_articles": True, "packages": ["core", "hydro"],
        "docx": "demo.docx", "open": True, "open_tier": "fast",
    })
    return d


class OutWriterAndMarkDoneTests(unittest.TestCase):
    """E1：增量写盘自动刷心跳 + validate_out --mark-done + S4-facts/calc/strong 校验。"""

    def setUp(self):
        self.run = _make_run(BASE / "e1")

    def test_out_writer_init_append_upsert_and_heartbeat(self):
        # 预填 board expect，测试 total 自动推断
        board = squad.load_board(self.run)
        board["tasks"]["S5-pass1-b01"] = {
            "id": "S5-pass1-b01", "kind": "S5-pass1", "stage": "S5",
            "taskbook": "tasks/x.md", "output": "tasks/out/S5-pass1-b01.json",
            "state": "running", "expect": {"kind": "s5", "pass": "pass1", "keys": ["K1", "K2"]},
        }
        squad.save_board(self.run, board)

        r0 = ow.init_file(self.run, "tasks/out/S5-pass1-b01.json", task_id="S5-pass1-b01")
        self.assertTrue(r0["ok"])
        self.assertFalse(r0["existed"])
        self.assertEqual(r0["done"], 0)
        self.assertEqual(r0["total"], 2)

        r1 = ow.append_file(self.run, "tasks/out/S5-pass1-b01.json", [
            {"candidate_key": "K1", "decision": "keep", "reason": "原文明确"},
        ], task_id="S5-pass1-b01")
        self.assertEqual((r1["added"], r1["updated"], r1["done"]), (1, 0, 1))
        prog = _read(squad.progress_path(self.run, "S5-pass1-b01"))
        self.assertEqual((prog["done"], prog["total"]), (1, 2))

        # 再次 init 不覆盖已有内容
        r_keep = ow.init_file(self.run, "tasks/out/S5-pass1-b01.json", task_id="S5-pass1-b01")
        self.assertTrue(r_keep["existed"])
        self.assertEqual(r_keep["done"], 1)

        # upsert K1 + 新增 K2
        r2 = ow.append_file(self.run, "tasks/out/S5-pass1-b01.json", [
            {"candidate_key": "K1", "decision": "downgrade", "reason": "修正", "restated_detail": "较轻陈述"},
            {"candidate_key": "K2", "decision": "keep", "reason": "属实"},
        ], task_id="S5-pass1-b01")
        self.assertEqual((r2["added"], r2["updated"], r2["done"]), (1, 1, 2))
        saved = _read(self.run / "tasks/out/S5-pass1-b01.json")
        self.assertEqual([x["candidate_key"] for x in saved["passes"]["pass1"]], ["K1", "K2"])
        self.assertEqual(saved["passes"]["pass1"][0]["decision"], "downgrade")

    def test_validate_out_mark_done_only_on_pass(self):
        out_f = self.run / "tasks/out/S4-deep-G01.json"
        # 无效候选（quote 回扫不到）→ 绝不写 done
        _write(out_f, {"task_id": "S4-deep-G01", "candidates": [{
            "candidate_key": "S4-deep-G01#0", "pkg": "hydro", "sev": "B", "evi": "E3",
            "loc": "P0002", "quote": "不存在的原文", "detail": "x", "suggest": "y",
            "fix": "comment", "confidence": 0.9,
        }]})
        with contextlib.redirect_stdout(io.StringIO()):
            rc = vo.main(["--run", str(self.run), "tasks/out/S4-deep-G01.json", "--task", "S4-deep-G01", "--mark-done"])
        self.assertEqual(rc, 1)
        self.assertFalse(squad.done_path(self.run, "S4-deep-G01").exists())

        # 修正后通过 → 自动写 done
        ow.append_file(self.run, "tasks/out/S4-deep-G01.json", {
            "candidate_key": "S4-deep-G01#0", "pkg": "hydro", "sev": "B", "evi": "E3",
            "loc": "P0002", "quote": "总库容为366万m³", "detail": "与P0003不一致",
            "suggest": "核实统一", "fix": "comment", "confidence": 0.9,
        }, task_id="S4-deep-G01")
        with contextlib.redirect_stdout(io.StringIO()):
            rc = vo.main(["--run", str(self.run), "tasks/out/S4-deep-G01.json", "--task", "S4-deep-G01", "--mark-done"])
        self.assertEqual(rc, 0)
        dp = squad.done_path(self.run, "S4-deep-G01")
        self.assertTrue(dp.is_file())
        self.assertEqual(_read(dp), {"task_id": "S4-deep-G01", "status": "done"})

    def test_validate_out_s4_facts_calc_strong(self):
        # S4-facts：合法过，非法拒
        ow.append_file(self.run, "tasks/out/S4-facts.json", {
            "key": "总库容", "judgement": "口径不同", "recommend_fix": "drop",
            "rationale": "P0002 为现状值，P0003 为改造复核值，口径不同", "evidence_locs": ["P0002", "P0003"],
        }, task_id="S4-facts")
        res = vo.check(self.run, self.run / "tasks/out/S4-facts.json", "S4-facts")
        self.assertEqual(res["kind"], "s4_facts")
        self.assertEqual(res["problems"], [], res["problems"])

        # S4-calc
        ow.append_file(self.run, "tasks/out/S4-calc.json", {
            "rows": [{"id": "C0001", "verdict": "口径问题", "recalc": "0.72", "suggest_fix": "comment", "note": "面积口径不同"}],
            "propositions": [], "unresolved": [],
        }, task_id="S4-calc")
        res_c = vo.check(self.run, self.run / "tasks/out/S4-calc.json", "S4-calc")
        self.assertEqual(res_c["kind"], "s4_calc")
        self.assertEqual(res_c["problems"], [], res_c["problems"])

        # S4-strong
        ow.append_file(self.run, "tasks/out/S4-strong-articles.json", [
            {"id": "mp_001", "verdict": "部分符合", "loc": "P0002", "quote": "总库容为366万m³",
             "conclusion": "缺部分复核过程", "suggest": "补充过程"},
        ], task_id="S4-strong-articles")
        res_s = vo.check(self.run, self.run / "tasks/out/S4-strong-articles.json", "S4-strong-articles")
        self.assertEqual(res_s["kind"], "s4_strong")
        self.assertEqual(res_s["problems"], [], res_s["problems"])

    def test_out_writer_s8line(self):
        ow.init_file(self.run, "tasks/out/S8-line-L01.json", task_id="L01")
        r = ow.append_file(self.run, "tasks/out/S8-line-L01.json", {
            "outcome": "finding", "read_until": "P0004",
            "findings": [{"kind": "原文错误", "consequence": "中", "confidence": "强",
                          "statement": "库容前后不一", "loc": ["P0002"],
                          "quotes": [{"loc": "P0002", "text": "总库容为366万m³"}]}],
            "checked": ["P0002", "P0003"],
        }, task_id="L01")
        self.assertEqual(r["done"], 1)
        data = _read(self.run / "tasks/out/S8-line-L01.json")
        self.assertEqual(data["outcome"], "finding")
        self.assertEqual(len(data["findings"]), 1)


class DocToolsBatchAndLazyTests(unittest.TestCase):
    """E2：doctools 懒加载 + 单次 batch 批量查证 + S8 预算守卫。"""

    def setUp(self):
        self.run = _make_run(BASE / "e2")

    def test_run_lazy_properties_and_standalone_refs_without_doc(self):
        R = dt.Run(self.run)
        self.assertIsNone(R._facts)
        self.assertIsNone(R._calc)
        self.assertIsNone(R._issues)
        self.assertIsNone(R._units)
        self.assertEqual(len(R.facts), 1)
        self.assertIsNotNone(R._facts)

        # 空目录（无 extract/doc.json）照样能跑 refs 与 calc
        empty = BASE / "e2_empty"
        shutil.rmtree(empty, ignore_errors=True)
        empty.mkdir(parents=True)
        cp = subprocess.run(
            [sys.executable, "-X", "utf8", str(ROOT / "scripts/open/doctools.py"),
             "--run", str(empty), "--line", "S6-verify-b01", "--compact", "refs", "SL", "252"],
            capture_output=True, text=True, encoding="utf-8",
        )
        self.assertEqual(cp.returncode, 0, cp.stderr)
        res = json.loads(cp.stdout)
        self.assertGreaterEqual(res["n"], 1)

    def test_batch_executes_multiple_tools_and_enforces_budget(self):
        _write(self.run / "open" / "budget.json", {"max_steps": 2, "subline_depth": 1})
        ops = [
            {"tool": "search", "terms": ["总库容"]},
            {"tool": "table", "tid": "1.1"},
            {"tool": "refs", "terms": ["SL", "252"]},   # 第 3 步：应被 max_steps=2 拦住
        ]
        res = dt.tool_batch(self.run, "L01", ops)
        self.assertTrue(res.get("stopped_by_guard"))
        self.assertEqual(res["executed"], 3)
        self.assertIn("result", res["results"][0])
        self.assertIn("result", res["results"][1])
        self.assertEqual(res["results"][2]["error"]["error"], "budget_exhausted")
        self.assertEqual(dt.steps_used(self.run, "L01"), 2)

        # S4 任务 id 不受 S8 预算限制，3 条全部执行
        res_s4 = dt.tool_batch(self.run, "S4-deep-G01", [
            {"tool": "read", "from": "P0002", "to": "P0003"},
            {"tool": "calc", "formula": "Q/F", "inputs": {"Q": 82.05, "F": 104.04}, "stated": 0.79},
            {"tool": "refs", "terms": ["SL", "252"]},
        ])
        self.assertFalse(res_s4.get("stopped_by_guard"))
        self.assertEqual(res_s4["executed"], 3)
        self.assertEqual(res_s4["results"][1]["result"]["status"], "pass")


class PacketDedupPrefetchAndTaskbooksTests(unittest.TestCase):
    """E3：S5/S6 证据包去重 shared_refs、预取 cited/refs_hits/search_preview、删 evidence_text、S4 三模板自包含。"""

    def setUp(self):
        self.run = _make_run(BASE / "e3")

    def test_s5_s6_prefetch_shared_refs_and_no_evidence_text(self):
        # 两条候选都引用 T001，第二条还带缺失描述和标准号
        _write(self.run / "tasks/out/S4-deep-G01.json", {
            "task_id": "S4-deep-G01",
            "candidates": [
                {
                    "candidate_key": "S4-deep-G01#0", "pkg": "hydro", "sev": "B", "evi": "E3",
                    "loc": "P0002", "quote": "总库容为366万m³",
                    "detail": "P0002 写366万m³，按 SL 252-2017 应与表1.1（T001）及 P0003 核对",
                    "suggest": "核实统一", "fix": "comment", "confidence": 0.9,
                },
                {
                    "candidate_key": "S4-deep-G01#1", "pkg": "hydro", "sev": "B", "evi": "E3",
                    "loc": "P0003", "quote": "多年平均流量为42.1m³/s",
                    "detail": "P0003 与表1.1（T001）41.2 不一致，且未给出“汛限水位”数值，另涉及 GB 50288-2018",
                    "suggest": "核实表1.1并补充汛限水位", "fix": "comment", "confidence": 0.85,
                },
            ],
        })
        with contextlib.redirect_stdout(io.StringIO()):
            b5.build(self.run, batch_size=32)
        s5_batch = _read(self.run / "tasks/s5_packets/batch01.json")
        # P0003 与 T001 在批内均出现 ≥2 次 → 抽入 shared_refs
        self.assertIn("shared_refs", s5_batch)
        self.assertIn("T001", s5_batch["shared_refs"])
        self.assertIn("P0003", s5_batch["shared_refs"])
        c0, c1 = s5_batch["candidates"]
        # S5 已预取 cited / refs_hits / search_preview
        self.assertTrue(c0.get("cited"))
        self.assertTrue(c0.get("refs_hits"))
        self.assertTrue(any("SL" in h["query"] for h in c0["refs_hits"]))
        self.assertTrue(c1.get("search_preview"))
        self.assertEqual(c1["search_preview"][0]["term"], "汛限水位")

        # expand_batch_refs 可完整还原
        exp = ph.expand_batch_refs(s5_batch)
        self.assertIn("grid", next(x for x in exp[0]["cited"] if x.get("tid") == "T001"))

        # 仲裁与 S6 透明读取压缩后的 S5 批次
        _write(self.run / "tasks/out/S5-pass1-b01.json", {"task_id": "S5-pass1-b01", "passes": {"pass1": [
            {"candidate_key": "S4-deep-G01#0", "decision": "keep", "reason": "属实"},
            {"candidate_key": "S4-deep-G01#1", "decision": "keep", "reason": "属实"},
        ]}})
        _write(self.run / "tasks/out/S5-pass2-b01.json", {"task_id": "S5-pass2-b01", "passes": {"pass2": [
            {"candidate_key": "S4-deep-G01#0", "decision": "keep", "reason": "属实"},
            {"candidate_key": "S4-deep-G01#1", "decision": "drop", "reason": "分歧"},
        ]}})
        confs = b5a.conflicts(self.run)
        self.assertEqual(len(confs), 1)
        self.assertEqual(confs[0]["candidate_key"], "S4-deep-G01#1")
        self.assertIn("text", confs[0]["evidence"])   # 已还原 P0003 正文
        self.assertTrue(confs[0].get("cited"))

        # 仲裁通过后跑 S6：确认不再包含冗余 evidence_text
        _write(self.run / "tasks/out/S5-arb-b01.json", {"task_id": "S5-arb-b01", "arbitration": [
            {"candidate_key": "S4-deep-G01#1", "decision": "keep", "reason": "表内确实不同"},
        ]})
        with contextlib.redirect_stdout(io.StringIO()):
            b6.build(self.run, batch_size=24, min_confidence=0.7)
        s6_batch = _read(self.run / "tasks/s6_packets/batch01.json")
        self.assertIn("shared_refs", s6_batch)
        for item in s6_batch["candidates"]:
            self.assertNotIn("evidence_text", item)
            self.assertIn("evidence", item)
        self.assertTrue(s6_batch["candidates"][0].get("refs_hits"))
        self.assertTrue(s6_batch["candidates"][1].get("search_preview"))

    def test_s4_facts_calc_strong_taskbooks_are_self_contained(self):
        cp = subprocess.run(
            [sys.executable, "-X", "utf8", str(ROOT / "scripts/issues/build_taskbooks.py"), "--run", str(self.run)],
            capture_output=True, text=True, encoding="utf-8",
        )
        self.assertEqual(cp.returncode, 0, cp.stdout + cp.stderr)

        tf = (self.run / "tasks/S4-facts.md").read_text(encoding="utf-8")
        self.assertIn("本工程总库容为366万m³", tf)       # 内嵌冲突原文
        self.assertIn("doctools.py", tf)
        self.assertIn("out_writer.py", tf)
        self.assertIn("--mark-done", tf)

        tc = (self.run / "tasks/S4-calc.md").read_text(encoding="utf-8")
        self.assertIn("下游灌溉面积为12.5万亩", tc)       # 内嵌 fail 原文
        self.assertIn("可用公式库速查", tc)
        self.assertIn("doctools.py", tc)
        self.assertIn("--mark-done", tc)

        ts = (self.run / "tasks/S4-strong-articles.md").read_text(encoding="utf-8")
        self.assertIn("11 条强制性条文原文", ts)          # 内嵌 11 条强条原文
        self.assertIn("文档章节地图", ts)
        self.assertIn("doctools.py", ts)
        self.assertIn("--mark-done", ts)


if __name__ == "__main__":
    unittest.main()
