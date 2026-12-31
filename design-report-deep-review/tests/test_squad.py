# -*- coding: utf-8 -*-
"""统一派单板 squad.py 的合成回归：全局 4 槽、终态标记、格式校验、阶段推进、S8 适配。"""
from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / "_run" / "_selftest" / "squad"
for _d in ("tests", "scripts", "scripts/issues", "scripts/open"):
    sys.path.insert(0, str(ROOT / _d))

import squad  # noqa: E402
from test_open import make_run  # noqa: E402


def write(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")


def read(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def task_entry(tid: str, template: str | None = None) -> dict:
    return {"task_id": tid, "path": f"tasks/{tid}.md", "template": template or tid,
            "output": f"tasks/out/{tid}.json"}


def candidate() -> dict:
    return {"pkg": "core", "req_name": "语义", "sev": "B", "evi": "E4", "loc": "P0002",
            "quote": "水库总库容366万m³", "detail": "总库容口径冲突，P0002 说 366 万m³",
            "suggest": "核实", "fix": "comment", "confidence": 0.9}


class SquadSlotTests(unittest.TestCase):
    def setUp(self):
        shutil.rmtree(BASE, ignore_errors=True)
        (BASE / "slots").mkdir(parents=True)
        (BASE / "flow").mkdir(parents=True)

    def test_global_four_slot_cap_shared_with_s8_and_wait(self):
        run = make_run(BASE / "slots" / "run", mode="fast", writeback=False, tier="fast")
        cfg = read(run / "run_config.json")
        cfg["open"] = True                 # 通用 make_run 默认不带；打开 S8 适配器
        write(run / "run_config.json", cfg)
        tasks = [task_entry(f"S4-w{i}") for i in range(4)]
        tasks += [task_entry("S5-cross-verify"), task_entry("S6-verify")]   # 通用模板必须排除
        write(run / "tasks/index.json", {"schema": "dr-dr/taskbooks@1", "tasks": tasks})

        r = squad.next_step(run, scope="all")
        self.assertEqual(r["counts"]["running"], 4)
        self.assertEqual({a["task_id"] for a in r["assignments"]}, {f"S4-w{i}" for i in range(4)})
        board = read(squad.board_path(run))
        self.assertNotIn("S5-cross-verify", board["tasks"])
        self.assertNotIn("S6-verify", board["tasks"])
        # S8 自己发现的任务也在同一本账上排队：S4 占满 4 槽后它不能第五个开跑
        s8_ids = [tid for tid, t in board["tasks"].items() if t["stage"] == "S8"]
        self.assertEqual(len(s8_ids), 1)
        self.assertEqual(board["tasks"][s8_ids[0]]["state"], "pending")

        t0 = time.monotonic()
        w = squad.wait(run, scope="all", timeout=0.2, interval=0.05)
        self.assertTrue(w.get("timed_out"))
        self.assertGreaterEqual(time.monotonic() - t0, 0.2)
        self.assertEqual(w["counts"]["running"], 4)

        # 一个 S4 交卷（done 标记）→ 空出的槽立刻由排队的 S8 任务补上
        write(run / "tasks/out/S4-w0.json", {"task_id": "S4-w0"})
        write(squad.done_path(run, "S4-w0"), {"task_id": "S4-w0", "status": "done"})
        w = squad.wait(run, scope="all", timeout=2.0, interval=0.05)
        self.assertFalse(w.get("timed_out"))
        self.assertEqual([a["task_id"] for a in w["assignments"]], s8_ids)
        self.assertEqual(w["assignments"][0]["stage"], "S8")
        self.assertEqual(w["counts"]["running"], 4)            # 不超发
        self.assertEqual(w["counts"]["complete"], 1)

    def test_wait_returns_no_work_instead_of_sleeping_full_timeout(self):
        run = make_run(BASE / "slots" / "empty", mode="fast", writeback=False)
        t0 = time.monotonic()
        w = squad.wait(run, scope="all", timeout=30.0, interval=0.5)
        self.assertTrue(w.get("no_work"))
        self.assertLess(time.monotonic() - t0, 2.0)


class SquadFlowTests(unittest.TestCase):
    def setUp(self):
        shutil.rmtree(BASE, ignore_errors=True)
        (BASE / "flow").mkdir(parents=True)

    def test_s4_s5_arb_s6_collect_end_to_end(self):
        run = make_run(BASE / "flow" / "run", mode="fast", writeback=False)
        write(run / "tasks/index.json", {"schema": "dr-dr/taskbooks@1", "tasks": [
            task_entry("S4-alpha"), task_entry("S5-cross-verify"), task_entry("S6-verify")]})

        r = squad.next_step(run, scope="semantic")
        self.assertEqual(r["semantic_phase"], "s4")
        self.assertEqual([a["task_id"] for a in r["assignments"]], ["S4-alpha"])
        self.assertFalse(any(t.get("stage") == "S8" for t in read(squad.board_path(run))["tasks"].values()))

        # 只写输出不写 done 不收；S4 任务没有 schema 断言，但 JSON 顶层必须是对象
        write(run / "tasks/out/S4-alpha.json", {"task_id": "S4-alpha", "candidates": [candidate()]})
        r = squad.next_step(run, scope="semantic", claim_more=False)
        self.assertEqual(r["counts"]["running"], 1)
        self.assertEqual(r["semantic_phase"], "s4")

        write(squad.done_path(run, "S4-alpha"), {"task_id": "S4-alpha", "status": "done"})
        r = squad.next_step(run, scope="semantic")
        self.assertEqual(r["semantic_phase"], "s5")
        self.assertEqual([a["task_id"] for a in r["assignments"]],
                         ["S5-pass1-b01", "S5-pass2-b01"])
        prompts = {a["task_id"]: Path(a["taskbook"]).read_text(encoding="utf-8")
                   for a in r["assignments"]}
        self.assertIn('"pass1": [', prompts["S5-pass1-b01"])
        self.assertNotIn('"pass2": [', prompts["S5-pass1-b01"])
        self.assertIn('"pass2": [', prompts["S5-pass2-b01"])
        self.assertNotIn('"pass1": [', prompts["S5-pass2-b01"])
        for a in r["assignments"]:
            self.assertTrue(Path(a["taskbook"]).is_file())
            self.assertEqual(Path(a["done"]).parent, run / "tasks/squad/done")

        # 空壳 + done 标记：不收，并指出缺哪个 pass；槽位仍被占着
        write(run / "tasks/out/S5-pass1-b01.json", {})
        write(squad.done_path(run, "S5-pass1-b01"), {"task_id": "S5-pass1-b01", "status": "done"})
        r = squad.next_step(run, scope="semantic", claim_more=False)
        self.assertTrue(any("缺少 passes.pass1 数组" in n for n in r["notes"]), r["notes"])
        self.assertEqual(read(squad.board_path(run))["tasks"]["S5-pass1-b01"]["state"], "running")
        self.assertEqual(r["counts"]["running"], 2)

        # 两遍独立意见不一致 → 生成并认领仲裁包；漏项/多 key 同样拒收
        key = "S4-alpha#0"
        write(run / "tasks/out/S5-pass1-b01.json", {"task_id": "S5-pass1-b01",
              "passes": {"pass1": [{"candidate_key": key, "decision": "keep", "reason": "数值冲突属实"}]}})
        write(run / "tasks/out/S5-pass2-b01.json", {"task_id": "S5-pass2-b01",
              "passes": {"pass2": [{"candidate_key": key, "decision": "drop", "reason": "可能口径不同"}]}})
        write(squad.done_path(run, "S5-pass2-b01"), {"task_id": "S5-pass2-b01", "status": "done"})
        r = squad.next_step(run, scope="semantic")
        self.assertEqual(r["semantic_phase"], "s5_arb")
        self.assertEqual([a["task_id"] for a in r["assignments"]], ["S5-arb-b01"])
        inp = read(run / "tasks/squad/inputs/S5-arb-b01.json")
        self.assertEqual([c["candidate_key"] for c in inp["conflicts"]], [key])

        write(run / "tasks/out/S5-arb-b01.json", {"arbitration": []})
        write(squad.done_path(run, "S5-arb-b01"), {"task_id": "S5-arb-b01", "status": "done"})
        r = squad.next_step(run, scope="semantic", claim_more=False)
        self.assertTrue(any("漏 1 个 candidate_key" in n for n in r["notes"]), r["notes"])
        self.assertEqual(read(squad.board_path(run))["tasks"]["S5-arb-b01"]["state"], "running")

        write(run / "tasks/out/S5-arb-b01.json", {"task_id": "S5-arb-b01", "arbitration": [
            {"candidate_key": key, "decision": "keep", "reason": "P0002 原文属实", "new_sev": "B"}]})
        r = squad.next_step(run, scope="semantic")
        self.assertEqual(r["semantic_phase"], "s6")
        self.assertEqual([a["task_id"] for a in r["assignments"]], ["S6-verify-b01"])

        write(run / "tasks/out/S6-verify-b01.json", {"verified": []})
        write(squad.done_path(run, "S6-verify-b01"), {"task_id": "S6-verify-b01", "status": "done"})
        r = squad.next_step(run, scope="semantic", claim_more=False)
        self.assertTrue(any("缺少 verified 数组" in n or "漏 1 个 candidate_key" in n
                            for n in r["notes"]), r["notes"])
        self.assertEqual(read(squad.board_path(run))["tasks"]["S6-verify-b01"]["state"], "running")

        # 运行时完成通知路径：输出合法即可 complete（不要求 done 标记）
        write(run / "tasks/out/S6-verify-b01.json", {"task_id": "S6-verify-b01", "verified": [
            {"candidate_key": key, "ok": True, "evi": "E3", "source": "P0002 原文", "note": "核实成立"}]})
        comp = squad.complete(run, ["S6-verify-b01"])
        self.assertTrue(comp["ok"], comp)
        self.assertEqual(comp["completed"], ["S6-verify-b01"])

        r = squad.next_step(run, scope="semantic", claim_more=False)
        self.assertEqual(r["semantic_phase"], "collected")
        self.assertEqual(r["counts"]["running"], 0)
        self.assertEqual(r["counts"]["complete"], 5)
        self.assertEqual(r["semantic_error"], "")
        self.assertTrue(any("[semantic_collect]" in ln for ln in r["logs"]), r["logs"])
        issues = read(run / "issues.json")
        sem = [x for x in issues if x.get("source") == "semantic"]
        self.assertEqual([x["semantic"]["candidate_key"] for x in sem], [key])

    def test_fail_frees_slot_retry_reclaims_and_adoption_checks_schema(self):
        run = make_run(BASE / "flow" / "retry", mode="fast", writeback=False)
        write(run / "tasks/index.json", {"schema": "dr-dr/taskbooks@1",
              "tasks": [task_entry("S4-alpha")]})
        r = squad.next_step(run, scope="semantic")
        self.assertEqual([a["task_id"] for a in r["assignments"]], ["S4-alpha"])
        f = squad.fail(run, "S4-alpha", "worker 崩了")
        self.assertTrue(f["ok"])
        self.assertEqual(f["board"]["counts"]["running"], 0)
        self.assertEqual(f["board"]["counts"]["failed"], 1)
        # failed 不会被自动重派；显式 retry 才回到 pending 并可再次认领
        r = squad.next_step(run, scope="semantic")
        self.assertEqual(r["assignments"], [])
        self.assertEqual(r["counts"]["failed"], 1)
        self.assertTrue(squad.retry(run, "S4-alpha")["ok"])
        r = squad.next_step(run, scope="semantic")
        self.assertEqual([a["task_id"] for a in r["assignments"]], ["S4-alpha"])
        self.assertEqual(read(squad.board_path(run))["tasks"]["S4-alpha"]["attempts"], 2)

        # 首见任务时若磁盘上已有生成型输出，必须先过 key/schema 校验，不能白捡成完成
        run2 = make_run(BASE / "flow" / "adopt", mode="fast", writeback=False)
        write(run2 / "tasks/out/S5-pass1-b01.json", {})
        board = squad.load_board(run2)
        notes: list[str] = []
        spec = {"id": "S5-pass1-b01", "kind": "S5-pass1", "stage": "S5",
                "taskbook": "tasks/S5-pass1-b01.md", "output": "tasks/out/S5-pass1-b01.json",
                "expect": {"kind": "s5", "pass": "pass1", "keys": ["S4-alpha#0"]}}
        squad._merge_specs(run2, board, [spec], notes)
        self.assertEqual(board["tasks"]["S5-pass1-b01"]["state"], "pending")
        self.assertFalse(board["tasks"]["S5-pass1-b01"]["adopted"])
        self.assertTrue(any("已有输出但缺少 passes.pass1 数组" in n for n in notes), notes)
        # 合法且确实存在的旧输出可被采纳（续跑已有进度的语义）
        write(run2 / "tasks/out/S5-pass1-b01.json", {"passes": {"pass1": [
            {"candidate_key": "S4-alpha#0", "decision": "keep", "reason": "旧结果"}]}})
        board2 = squad.load_board(run2)
        notes2: list[str] = []
        squad._merge_specs(run2, board2, [spec], notes2)
        self.assertEqual(board2["tasks"]["S5-pass1-b01"]["state"], "complete")
        self.assertTrue(board2["tasks"]["S5-pass1-b01"]["adopted"])


QUOTES = [("P0002", "水库总库容366万m³"), ("P0003", "设计洪水位61.66m"),
          ("P0004", "工程等别为Ⅳ等"), ("P0006", "溢洪道堰顶高程61.00m"), ("P0007", "泵站设6台机组")]


def cand(i, conf=0.9):
    """第 i 条合成候选：定位与引文在五段原文里轮换（同一处的多条在回收时会被判重，轮换开才互不影响）。"""
    loc, q = QUOTES[i % len(QUOTES)]
    return {"pkg": "core", "req_name": "语义", "sev": "B", "evi": "E4", "loc": loc, "quote": q,
            "detail": f"第{i}条：{q} 与别处不一致", "suggest": "核实", "fix": "comment", "confidence": conf}


def finish(run: Path, tid: str, decisions=None) -> None:
    """替 worker 交卷，内容按账本里登记的 expect 来：S4 写候选，S5 两遍写 decision，仲裁写 keep，S6 写 ok。"""
    ex = read(squad.board_path(run))["tasks"][tid].get("expect") or {}
    keys = list(ex.get("keys") or [])
    if ex.get("kind") == "s5":
        out = {"task_id": tid, "passes": {ex["pass"]: [
            {"candidate_key": k, "decision": (decisions or {}).get(k, "keep"), "reason": "核实"} for k in keys]}}
    elif ex.get("kind") == "s5_arb":
        out = {"task_id": tid, "arbitration": [
            {"candidate_key": k, "decision": "keep", "reason": "原文属实", "new_sev": "B"} for k in keys]}
    elif ex.get("kind") == "s6":
        out = {"task_id": tid, "verified": [
            {"candidate_key": k, "ok": True, "evi": "E4", "source": "", "note": "核实成立"} for k in keys]}
    else:
        out = {"task_id": tid, "candidates": list(decisions or [])}
    write(run / "tasks/out" / f"{tid}.json", out)
    write(squad.done_path(run, tid), {"task_id": tid, "status": "done"})


class SquadPipelineTests(unittest.TestCase):
    """2026-12-23 流水化：链上每一步按批推进，不等上一步全部交齐；置信度低的候选不进 S6。"""

    def setUp(self):
        shutil.rmtree(BASE / "pipe", ignore_errors=True)
        (BASE / "pipe").mkdir(parents=True)

    def test_s5_starts_on_a_full_batch_while_s4_is_still_running(self):
        run = make_run(BASE / "pipe" / "s5", mode="fast", writeback=False)
        write(run / "tasks/index.json", {"schema": "dr-dr/taskbooks@1", "tasks": [
            task_entry("S4-alpha"), task_entry("S4-beta"), task_entry("S4-gamma")]})
        r = squad.next_step(run, scope="semantic")
        self.assertEqual([a["task_id"] for a in r["assignments"]], ["S4-alpha", "S4-beta", "S4-gamma"])
        finish(run, "S4-alpha", [cand(i) for i in range(40)])     # 另外两组还在跑：攒够一批就发
        r = squad.next_step(run, scope="semantic")
        self.assertEqual({a["task_id"] for a in r["assignments"]}, {"S5-pass1-b01", "S5-pass2-b01"})
        self.assertEqual(r["semantic_phase"], "s4")               # 标签报的是链上最早没收口的那步
        board = read(squad.board_path(run))
        self.assertEqual(len(board["tasks"]["S5-pass1-b01"]["expect"]["keys"]), 32)
        self.assertGreater(board["tasks"]["S5-pass1-b01"]["weight"], 0)      # 权重＝证据包字节数，认领排序用
        self.assertEqual(board["semantic"]["s5_held"], 8)         # 不到半批的零头留给后面的候选凑一批
        self.assertEqual([b["count"] for b in read(run / "tasks/s5_packets/index.json")["batches"]], [32])
        book = (run / board["tasks"]["S5-pass1-b01"]["taskbook"]).read_text(encoding="utf-8")
        self.assertIn("validate_out.py", book)                    # 校验命令与查证命令随任务书
        self.assertIn("--line S5-pass1-b01", book)
        self.assertIn("doctools.py", book)
        finish(run, "S4-beta", [cand(i) for i in range(40)])
        squad.next_step(run, scope="semantic", claim_more=False)
        idx = read(run / "tasks/s5_packets/index.json")
        self.assertEqual([b["count"] for b in idx["batches"]], [32, 32, 16])   # 增量追加，已发的批不重排
        finish(run, "S4-gamma", [cand(i) for i in range(5)])
        squad.next_step(run, scope="semantic", claim_more=False)
        idx = read(run / "tasks/s5_packets/index.json")
        self.assertEqual([b["count"] for b in idx["batches"]], [32, 32, 16, 5])   # S4 交齐：零头也发出去
        board = read(squad.board_path(run))
        self.assertTrue(board["semantic"]["s5_flushed"])
        self.assertEqual(board["semantic"]["stage"], "s5")

    def test_arbitration_and_s6_flush_per_batch_and_low_confidence_skips_s6(self):
        run = make_run(BASE / "pipe" / "chain", mode="fast", writeback=False)
        write(run / "tasks/index.json", {"schema": "dr-dr/taskbooks@1", "tasks": [
            task_entry("S4-alpha"), task_entry("S4-beta")]})
        squad.next_step(run, scope="semantic")
        keys = [f"S4-alpha#{i}" for i in range(32)]
        low = dict(cand(0, conf=0.5), loc="P0001", quote="工程概况")      # 两遍一致，但置信度不到阈值
        finish(run, "S4-alpha", [cand(i) for i in range(24)] + [low] + [cand(i) for i in range(7)])   # 32 条正好一批
        r = squad.next_step(run, scope="semantic")
        self.assertEqual({a["task_id"] for a in r["assignments"]}, {"S5-pass1-b01", "S5-pass2-b01"})
        finish(run, "S5-pass1-b01")                                   # 第一遍全 keep
        finish(run, "S5-pass2-b01", {k: "drop" for k in keys[25:]})   # 第二遍对后 7 条 drop
        r = squad.next_step(run, scope="semantic")
        # 某一批两遍交齐：7 条冲突够 ARB_MIN 就出仲裁片，24 条定了的够 S6_BATCH 就进 S6——都不等 S4-beta
        self.assertEqual([a["task_id"] for a in r["assignments"]], ["S5-arb-b01", "S6-verify-b01"])
        self.assertEqual(r["semantic_phase"], "s4")
        s5 = read(run / "tasks/s5_packets/index.json")
        self.assertEqual(s5["skipped_low_confidence"], [keys[24]])     # 低置信：入口直接跳过 S5 和 S6，回收时进补充建议
        s6 = read(run / "tasks/s6_packets/index.json")
        self.assertEqual(s6["batches"][0]["keys"], keys[:24])
        self.assertEqual(s6["skipped_low_confidence"], [])
        self.assertEqual(s6["min_confidence"], squad.MIN_CONFIDENCE)
        self.assertEqual(read(run / "tasks/squad/inputs/S5-arb-b01.json")["conflicts"][0]["candidate_key"], keys[25])
        book = (run / "tasks/squad/prompts/S6-verify-b01.md").read_text(encoding="utf-8")
        self.assertIn("--line S6-verify-b01", book)
        finish(run, "S5-arb-b01")
        finish(run, "S6-verify-b01")
        finish(run, "S4-beta", [cand(i) for i in range(3)])
        r = squad.next_step(run, scope="semantic")
        self.assertEqual([a["task_id"] for a in r["assignments"]], ["S5-pass1-b02", "S5-pass2-b02"])
        finish(run, "S5-pass1-b02")
        finish(run, "S5-pass2-b02")
        r = squad.next_step(run, scope="semantic")
        self.assertEqual([a["task_id"] for a in r["assignments"]], ["S6-verify-b02"])   # 仲裁定了的 7 条这时才进 S6
        self.assertEqual(r["semantic_phase"], "s6")
        # 收口那一批：仲裁定的 7 条 + S4-beta 两遍一致的 3 条（beta 的零头成了一批 S5，交齐后一并定了）
        self.assertEqual(read(run / "tasks/s6_packets/index.json")["batches"][1]["keys"],
                         keys[25:] + [f"S4-beta#{i}" for i in range(3)])
        finish(run, "S6-verify-b02")
        r = squad.next_step(run, scope="semantic", claim_more=False)
        self.assertEqual(r["semantic_phase"], "collected")
        self.assertEqual(r["counts"]["complete"], 9)                # 2 组 S4 + 4 遍 S5 + 1 片仲裁 + 2 批 S6
        sup = {x["candidate_key"]: x for x in read(run / "supplements.json")}
        self.assertEqual(sup[keys[24]]["s5"]["decision"], "skipped_low_conf")
        self.assertEqual(sup[keys[24]]["s6"]["state"], "not_run")
        self.assertLess(sup[keys[24]]["confidence"], squad.MIN_CONFIDENCE)
        self.assertTrue((run / "tasks/s5_packets/arbitration.json").exists())      # 两遍对照的完整记录（审计用）

    def test_changed_s4_partition_stops_instead_of_mixing_two_layouts(self):
        run = make_run(BASE / "pipe" / "stale", mode="fast", writeback=False)
        write(run / "tasks/index.json", {"schema": "dr-dr/taskbooks@1", "tasks": [task_entry("S4-alpha")]})
        squad.next_step(run, scope="semantic")
        finish(run, "S4-alpha", [cand(0)])
        # 任务重新并组后索引换了任务 id：账本里的旧任务对不上，新旧两套产出混在一起回收会把同一个问题算两遍
        write(run / "tasks/index.json", {"schema": "dr-dr/taskbooks@1", "tasks": [task_entry("S4-deep-G01")]})
        r = squad.next_step(run, scope="semantic")
        self.assertTrue(any("对不上" in n for n in r["notes"]), r["notes"])
        self.assertIn("对不上", r["semantic_error"])
        board = read(squad.board_path(run))["tasks"]
        self.assertNotIn("S5-pass1-b01", board)
        self.assertNotIn("S4-deep-G01", board)
        self.assertEqual(r["assignments"], [])

    def test_claim_order_puts_the_chain_first_and_long_packets_first(self):
        run = make_run(BASE / "pipe" / "order", mode="fast", writeback=False)
        board = squad.load_board(run)
        specs = []
        for tid, kind, stage, weight in [("L01", "S8-line", "S8", 50), ("S6-verify-b01", "S6-verify", "S6", 30),
                                         ("S5-arb-b01", "S5-arb", "S5", 1), ("S5-pass2-b01", "S5-pass2", "S5", 5),
                                         ("S5-pass1-b01", "S5-pass1", "S5", 9), ("S4-deep-G02", "s4_deep_review", "S4", 4),
                                         ("S4-deep-G01", "s4_deep_review", "S4", 20)]:
            specs.append({"id": tid, "kind": kind, "stage": stage, "weight": weight, "taskbook": "tasks/x.md",
                          "output": f"tasks/out/{tid}.json"})
        squad._merge_specs(run, board, specs, [])
        self.assertEqual([t["id"] for t in squad.claim(run, board, "all", 4)],
                         ["S4-deep-G01", "S4-deep-G02", "S5-pass1-b01", "S5-pass2-b01"])
        for t in board["tasks"].values():
            if t["state"] == "running":
                t["state"] = "complete"                       # 腾出槽位再看下一轮的顺序
        self.assertEqual([t["id"] for t in squad.claim(run, board, "all")],
                         ["S5-arb-b01", "S6-verify-b01", "L01"])     # S8 最长也只填空槽

    def test_lean_mode_points_the_prompt_at_one_file_with_contract_and_taskbook(self):
        run = make_run(BASE / "pipe" / "lean", mode="fast", writeback=False)
        write(run / "tasks/index.json", {"schema": "dr-dr/taskbooks@1", "tasks": [task_entry("S4-alpha")]})
        (run / "tasks/S4-alpha.md").write_text("# S4 任务书\n\n正文标记：只在任务书里的一句话。\n", encoding="utf-8")
        r = squad.next_step(run, scope="semantic", lean=True)
        a = r["assignments"][0]
        self.assertEqual(set(a), {"task_id", "kind", "stage", "attempts", "prompt_file", "prompt", "output"})
        text = Path(a["prompt_file"]).read_text(encoding="utf-8")
        self.assertIn("完成标记", text)                          # 契约
        self.assertIn("只在任务书里的一句话", text)               # 任务书全文
        self.assertIn(a["prompt_file"], a["prompt"])
        self.assertLess(len(a["prompt"]), 400)
        self.assertNotIn("lease_min", squad._lean(r))
        self.assertLessEqual(len(squad._lean(r)["logs"]), 6)

    def test_watch_bind_records_run_id_before_waiting(self):
        run = make_run(BASE / "pipe" / "bind", mode="fast", writeback=False)
        write(run / "tasks/index.json", {"schema": "dr-dr/taskbooks@1", "tasks": [task_entry("S4-alpha")]})
        squad.next_step(run, scope="semantic")
        r = squad.watch(run, scope="semantic", timeout=0.15, interval=0.05, binds=["S4-alpha=run-7", "没有等号的"])
        self.assertEqual(r["bound"], {"S4-alpha": "run-7"})
        self.assertTrue(r["timed_out"])
        self.assertEqual(read(squad.board_path(run))["tasks"]["S4-alpha"]["runtime_run_id"], "run-7")

    def test_fast_readers_in_deep_mode_wait_for_s4_and_get_s4_candidates(self):
        run = make_run(BASE / "pipe" / "deep", mode="deep", writeback=False, tier="fast")
        cfg = read(run / "run_config.json")
        cfg["open"] = True
        write(run / "run_config.json", cfg)
        write(run / "tasks/index.json", {"schema": "dr-dr/taskbooks@1", "tasks": [task_entry("S4-alpha")]})
        r = squad.next_step(run, scope="all")
        self.assertEqual([a["task_id"] for a in r["assignments"]], ["S4-alpha"])     # 读者先不发：S4 还没交卷
        self.assertTrue(r["s8_held"])
        self.assertFalse((run / "open/lines_wave1.json").exists())
        finish(run, "S4-alpha", [dict(cand(0), detail="S4 已报：库容口径不一致")])
        t0 = datetime.now()
        r = squad.next_step(run, scope="all")
        a = {x["task_id"]: x for x in r["assignments"]}
        self.assertEqual(list(a), ["S5-pass1-b01", "S5-pass2-b01", "L01"])
        book = Path(a["L01"]["taskbook"]).read_text(encoding="utf-8")
        self.assertIn("深度审查在这一块已报的", book)
        self.assertIn("- B P0002（S4-alpha#0）：S4 已报：库容口径不一致", book)
        dl = read(run / "open/deadline.json")["L01"]
        self.assertGreaterEqual(datetime.fromisoformat(dl), t0.replace(microsecond=0))   # 截止时刻从认领那一刻起算
        self.assertEqual(r["s8_deadline"], {"L01": dl})
        self.assertIn(f"到 {dl[11:16]} 为止", book)

    def test_cli_lean_json_is_compact(self):
        run = make_run(BASE / "pipe" / "cli", mode="fast", writeback=False)
        write(run / "tasks/index.json", {"schema": "dr-dr/taskbooks@1", "tasks": [task_entry("S4-alpha")]})
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = squad.main(["--run", str(run), "--scope", "semantic", "--lean", "--json", "next"])
        self.assertEqual(rc, 0, buf.getvalue())
        r = json.loads(buf.getvalue())
        self.assertNotIn("\n  ", buf.getvalue())                 # 不缩进
        self.assertIn("prompt_file", r["assignments"][0])
        self.assertNotIn("taskbook", r["assignments"][0])

    def test_cli_slots_can_be_raised_within_cap(self):
        """--slots 默认仍 4，但 2026-12-23 压测后允许调高（上限 MAX_SLOTS），不再只能调低。"""
        run = make_run(BASE / "pipe" / "cli_slots", mode="fast", writeback=False)
        write(run / "tasks/index.json", {"schema": "dr-dr/taskbooks@1", "tasks": [task_entry("S4-alpha")]})
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = squad.main(["--run", str(run), "--slots", "8", "--scope", "semantic", "--lean", "--json", "next"])
        self.assertEqual(rc, 0, buf.getvalue())
        self.assertEqual(json.loads(buf.getvalue())["max_slots"], 8)
        with contextlib.redirect_stdout(io.StringIO()):
            rc = squad.main(["--run", str(run), "--slots", "999", "--scope", "semantic", "--lean", "--json", "next"])
        self.assertEqual(rc, 0)
        self.assertEqual(read(squad.board_path(run))["max_slots"], squad.MAX_SLOTS)


class PacketAndTaskGroupTests(unittest.TestCase):
    """证据包按字节切批、零头留待凑批；小章并成任务组。"""

    def setUp(self):
        shutil.rmtree(BASE / "pack", ignore_errors=True)
        (BASE / "pack").mkdir(parents=True)

    def test_chunk_closes_a_batch_on_bytes_too(self):
        import build_s5_packets as b5
        items = [{"candidate_key": f"k{i}", "pad": "字" * 400} for i in range(20)]     # 每条约 1.3KB
        chunks = b5._chunk(items, 32, 6000)                 # 条数上限远没到，第 5 条会超 6KB：已有 8 条才收批
        self.assertEqual([len(c) for c in chunks], [8, 8, 4])
        chunks = b5._chunk(items, 32, 60000)
        self.assertEqual([len(c) for c in chunks], [20])    # 字节没超：仍按条数走

    def test_build_holds_a_small_tail_until_told_to_flush(self):
        import build_s5_packets as b5
        run = make_run(BASE / "pack" / "s5", mode="fast", writeback=False)
        write(run / "tasks/out/S4-alpha.json", {"task_id": "S4-alpha", "candidates": [cand(i) for i in range(40)]})

        def build(**kw):
            with contextlib.redirect_stdout(io.StringIO()):
                return b5.build(run, batch_size=32, incremental=True, **kw)

        def keys(idx):
            return [k for b in idx["batches"] for k in b["keys"]]

        idx = build(keep_tail=False)
        self.assertEqual([b["count"] for b in idx["batches"]], [32])
        self.assertEqual(idx["held_tail"], 8)
        write(run / "tasks/out/S4-beta.json", {"task_id": "S4-beta", "candidates": [cand(i) for i in range(30)]})
        idx = build(keep_tail=False)
        self.assertEqual([b["count"] for b in idx["batches"]], [32, 32])     # 零头 8 + beta 的 30 → 38：32 成批，6 条仍留着
        self.assertEqual(idx["held_tail"], 6)
        idx = build()                                                       # S4 交齐后的那一次：零头也发
        self.assertEqual([b["count"] for b in idx["batches"]], [32, 32, 6])
        self.assertEqual(idx["held_tail"], 0)
        self.assertEqual(len(set(keys(idx))), 70)                           # 没有 key 重复、没有丢

    def test_small_chapters_merge_into_groups_without_reordering(self):
        import build_taskbooks as bt
        sizes = [1000, 1000, 1000, 9000, 500, 2000, 500, 4000, 300]
        blocks = [{"chapter_id": f"CH{i:02d}", "json_bytes": s} for i, s in enumerate(sizes)]
        groups = bt.group_blocks(blocks)
        self.assertEqual([[b["chapter_id"] for b in g] for g in groups],
                         [["CH00", "CH01", "CH02", "CH03"], ["CH04", "CH05", "CH06", "CH07", "CH08"]])
        self.assertEqual([b["chapter_id"] for g in groups for b in g], [b["chapter_id"] for b in blocks])
        for g in groups:
            self.assertGreaterEqual(sum(b["json_bytes"] for b in g), bt.MIN_TASK_BYTES)
        one = bt.group_blocks([{"chapter_id": "CH00", "json_bytes": 500}])
        self.assertEqual([[b["chapter_id"] for b in g] for g in one], [["CH00"]])   # 整份文档就这么大：单独成组


class SquadLeaseTests(unittest.TestCase):
    """2026-12-22 崩溃加固：租约回收、心跳续租、部分输出续写提示、run_id 对回。"""

    def setUp(self):
        shutil.rmtree(BASE / "lease", ignore_errors=True)
        (BASE / "lease").mkdir(parents=True)

    def _age(self, run: Path, tid: str, minutes: float) -> None:
        board = squad.load_board(run)
        old = datetime.now(timezone.utc) - timedelta(minutes=minutes)
        board["tasks"][tid]["claimed_at"] = old.isoformat(timespec="seconds")
        squad.save_board(run, board)

    def test_lease_timeout_auto_retries_then_dead(self):
        run = make_run(BASE / "lease" / "reap", mode="fast", writeback=False)
        write(run / "tasks/index.json", {"schema": "dr-dr/taskbooks@1",
              "tasks": [task_entry("S4-alpha")]})
        r = squad.next_step(run, scope="semantic")
        self.assertEqual([a["task_id"] for a in r["assignments"]], ["S4-alpha"])
        self.assertEqual(read(squad.board_path(run))["tasks"]["S4-alpha"]["attempts"], 1)

        # 无输出、claimed_at 超 25 分钟 → 自动 pending 并在同一个 next 里重新认领（attempts=2）
        self._age(run, "S4-alpha", 30)
        r = squad.next_step(run, scope="semantic", lease_min=25, max_attempts=3)
        self.assertTrue(any("租约超时" in n and "自动重派" in n for n in r["notes"]), r["notes"])
        self.assertEqual([a["task_id"] for a in r["assignments"]], ["S4-alpha"])
        board = read(squad.board_path(run))
        self.assertEqual(board["tasks"]["S4-alpha"]["attempts"], 2)

        # 再超时一次 → 第三次（attempts=3），仍可自动重派
        self._age(run, "S4-alpha", 30)
        r = squad.next_step(run, scope="semantic", lease_min=25, max_attempts=3)
        self.assertEqual(read(squad.board_path(run))["tasks"]["S4-alpha"]["attempts"], 3)

        # 到上限后再超时 → dead，不再自动重派
        self._age(run, "S4-alpha", 30)
        r = squad.next_step(run, scope="semantic", lease_min=25, max_attempts=3)
        self.assertTrue(any("已达重试上限" in n for n in r["notes"]), r["notes"])
        self.assertEqual(r["assignments"], [])
        board = read(squad.board_path(run))
        self.assertEqual(board["tasks"]["S4-alpha"]["state"], "dead")
        self.assertEqual(squad.counts(board)["dead"], 1)
        self.assertEqual(len(r["dead"]), 1)
        # dead 后人工 --force retry 可重新派
        self.assertTrue(squad.retry(run, "S4-alpha")["ok"])
        r = squad.next_step(run, scope="semantic")
        self.assertEqual([a["task_id"] for a in r["assignments"]], ["S4-alpha"])

    def test_progress_heartbeat_keeps_lease_alive(self):
        run = make_run(BASE / "lease" / "hb", mode="fast", writeback=False)
        write(run / "tasks/index.json", {"schema": "dr-dr/taskbooks@1",
              "tasks": [task_entry("S4-alpha")]})
        squad.next_step(run, scope="semantic")
        self._age(run, "S4-alpha", 40)
        # 进度心跳文件新鲜 → 不判超时
        write(squad.progress_path(run, "S4-alpha"), {"task_id": "S4-alpha", "done": 2, "total": 9})
        r = squad.next_step(run, scope="semantic", claim_more=False, lease_min=25)
        self.assertFalse(any("租约超时" in n for n in r["notes"]), r["notes"])
        board = read(squad.board_path(run))
        self.assertEqual(board["tasks"]["S4-alpha"]["state"], "running")
        # 心跳过期后仍会被回收
        old = (datetime.now(timezone.utc) - timedelta(minutes=40)).timestamp()
        os.utime(squad.progress_path(run, "S4-alpha"), (old, old))
        r = squad.next_step(run, scope="semantic", claim_more=False, lease_min=25)
        self.assertTrue(any("租约超时" in n for n in r["notes"]), r["notes"])
        self.assertEqual(read(squad.board_path(run))["tasks"]["S4-alpha"]["state"], "pending")

    def test_partial_output_resume_hint_in_prompt_and_kept(self):
        run = make_run(BASE / "lease" / "partial", mode="fast", writeback=False)
        board = squad.load_board(run)
        notes: list[str] = []
        spec = {"id": "S5-pass1-b01", "kind": "S5-pass1", "stage": "S5",
                "taskbook": "tasks/S5-pass1-b01.md", "output": "tasks/out/S5-pass1-b01.json",
                "expect": {"kind": "s5", "pass": "pass1", "keys": ["K1", "K2", "K3"]}}
        squad._merge_specs(run, board, [spec], notes)
        part_path = run / "tasks/out/S5-pass1-b01.json"
        write(part_path, {"task_id": "S5-pass1-b01", "passes": {"pass1": [
            {"candidate_key": "K1", "decision": "keep", "reason": "旧结果"}]}})
        board["tasks"]["S5-pass1-b01"]["state"] = "pending"
        squad.save_board(run, board)

        r = squad.next_step(run, scope="semantic")
        a = next(x for x in r["assignments"] if x["task_id"] == "S5-pass1-b01")
        prompt = a["prompt"]
        self.assertIn("开工第一件事", prompt)
        self.assertIn("out_writer.py", prompt)
        self.assertIn("进度心跳文件", prompt)
        self.assertIn("--mark-done", prompt)
        self.assertIn("已覆盖 1/3 个 key", prompt)
        self.assertIn("K2", prompt)
        self.assertIn("保留已有条目", prompt)
        self.assertEqual(a["progress"], squad.progress_path(run, "S5-pass1-b01").as_posix())
        # 认领不改写/不删除已有部分输出
        kept = read(part_path)
        self.assertEqual([x["candidate_key"] for x in kept["passes"]["pass1"]], ["K1"])
        # 未覆盖全部 key 前仍不合法完成
        self.assertFalse(squad._valid_output(run, board["tasks"]["S5-pass1-b01"])[0])

    def test_bind_and_reconcile_failed_run(self):
        run = make_run(BASE / "lease" / "bind", mode="fast", writeback=False)
        write(run / "tasks/index.json", {"schema": "dr-dr/taskbooks@1",
              "tasks": [task_entry("S4-alpha")]})
        squad.next_step(run, scope="semantic")
        b = squad.bind(run, "S4-alpha", "run-123")
        self.assertTrue(b["ok"])
        self.assertEqual(read(squad.board_path(run))["tasks"]["S4-alpha"]["runtime_run_id"], "run-123")

        rec = squad.reconcile(run, failed_run="run-123", max_attempts=3)
        self.assertEqual(rec["reconciled"], ["S4-alpha"])
        self.assertEqual(read(squad.board_path(run))["tasks"]["S4-alpha"]["state"], "pending")
        r = squad.next_step(run, scope="semantic")
        self.assertEqual([a["task_id"] for a in r["assignments"]], ["S4-alpha"])
        board = read(squad.board_path(run))
        self.assertEqual(board["tasks"]["S4-alpha"]["attempts"], 2)
        # 重派是新尝试：旧 run_id 已 retire，迟到的旧通知不得把新 worker 打回 pending
        self.assertNotIn("runtime_run_id", board["tasks"]["S4-alpha"])
        self.assertEqual(board["tasks"]["S4-alpha"]["previous_runtime_run_ids"], ["run-123"])
        stale = squad.reconcile(run, failed_run="run-123", max_attempts=3)
        self.assertEqual(stale["reconciled"], [])
        self.assertEqual(read(squad.board_path(run))["tasks"]["S4-alpha"]["state"], "running")

        # 新尝试要绑定新的 runtime_run_id；再失败两次（attempts 2→3→dead）
        squad.bind(run, "S4-alpha", "run-456")
        rec = squad.reconcile(run, failed_run="run-456", max_attempts=3)
        squad.next_step(run, scope="semantic")
        squad.bind(run, "S4-alpha", "run-789")
        rec = squad.reconcile(run, failed_run="run-789", max_attempts=3)
        self.assertEqual(read(squad.board_path(run))["tasks"]["S4-alpha"]["state"], "dead")
        # 未知 run_id：不报错，给提示
        rec = squad.reconcile(run, failed_run="run-unknown")
        self.assertEqual(rec["reconciled"], [])
        self.assertTrue(any("没有任务绑定过 runtime_run_id" in n for n in rec["notes"]), rec["notes"])

    def test_retry_force_from_running_and_cli_flags(self):
        run = make_run(BASE / "lease" / "force", mode="fast", writeback=False)
        write(run / "tasks/index.json", {"schema": "dr-dr/taskbooks@1",
              "tasks": [task_entry("S4-alpha")]})
        squad.next_step(run, scope="semantic")
        bad = squad.retry(run, "S4-alpha")
        self.assertFalse(bad["ok"])
        ok = squad.retry(run, "S4-alpha", force=True)
        self.assertTrue(ok["ok"])
        r = squad.next_step(run, scope="semantic")
        self.assertEqual([a["task_id"] for a in r["assignments"]], ["S4-alpha"])

        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = squad.main(["--run", str(run), "--lease-min", "10",
                             "--max-attempts", "2", "--json", "status"])
        self.assertEqual(rc, 0)
        data = json.loads(buf.getvalue())
        self.assertEqual(data["lease_min"], 10.0)
        self.assertEqual(data["max_attempts"], 2)
        self.assertEqual(data["running"][0]["id"], "S4-alpha")
        self.assertIn("idle_min", data["running"][0])


class SquadWatchTests(unittest.TestCase):
    """watch 只读观察：卡住/有 done 标记就唤醒；绝不认领、收卷或自动重派。"""

    def setUp(self):
        shutil.rmtree(BASE / "watch", ignore_errors=True)
        (BASE / "watch").mkdir(parents=True)

    def _claimed(self, name: str) -> Path:
        run = make_run(BASE / "watch" / name, mode="fast", writeback=False)
        write(run / "tasks/index.json", {"schema": "dr-dr/taskbooks@1",
              "tasks": [task_entry("S4-alpha")]})
        r = squad.next_step(run, scope="semantic")
        self.assertEqual([a["task_id"] for a in r["assignments"]], ["S4-alpha"])
        return run

    def _age_claim(self, run: Path, minutes: float) -> None:
        board = squad.load_board(run)
        old = datetime.now(timezone.utc) - timedelta(minutes=minutes)
        board["tasks"]["S4-alpha"]["claimed_at"] = old.isoformat(timespec="seconds")
        squad.save_board(run, board)

    def test_watch_alerts_stalled_without_mutating_board_and_heartbeat_keeps_quiet(self):
        run = self._claimed("stall")
        self._age_claim(run, 10)
        before = squad.board_path(run).read_bytes()
        r = squad.watch(run, scope="semantic", timeout=1.0, interval=0.05, stall_min=5)
        self.assertTrue(r["wake"])
        self.assertEqual(r["reason"], "stalled")
        ev = r["events"][0]
        self.assertEqual(ev["event"], "stalled")
        self.assertEqual(ev["id"], "S4-alpha")
        self.assertGreaterEqual(ev["idle_min"], 9.0)
        self.assertIn("steer", ev["advice"])
        self.assertEqual(squad.board_path(run).read_bytes(), before)
        board = read(squad.board_path(run))
        self.assertEqual(board["tasks"]["S4-alpha"]["state"], "running")
        self.assertEqual(board["tasks"]["S4-alpha"]["attempts"], 1)
        self.assertEqual(read(squad.watch_path(run))["reason"], "stalled")

        # 新心跳续活：同一个旧 claimed_at 不再报 stalled，只等满本次 timeout
        write(squad.progress_path(run, "S4-alpha"), {"done": 1, "total": 3})
        r = squad.watch(run, scope="semantic", timeout=0.18, interval=0.05, stall_min=5)
        self.assertFalse(r["wake"])
        self.assertTrue(r["timed_out"])
        self.assertEqual(r["events"], [])

    def test_watch_default_grace_covers_observed_worker_time_and_scales_by_stage(self):
        # 实测 S4 worker 正常思考 7–13 分钟无落盘；默认阈值不能再在 5 分钟误报
        self.assertEqual(squad._stall_minutes({"stage": "S4"}), 15.0)
        self.assertEqual(squad._stall_minutes({"stage": "S8"}), 20.0)
        self.assertEqual(squad._stall_minutes({"stage": "S8"}, 5), 5.0)       # 显式 --stall-min 仍可覆盖
        run = self._claimed("grace")
        self._age_claim(run, 13)
        r = squad.watch(run, scope="semantic", timeout=0.18, interval=0.05)
        self.assertFalse(r["wake"])
        self.assertTrue(r["timed_out"])
        self.assertEqual(r["events"], [])
        self.assertEqual(r["stall_min_by_stage"]["S8"], 20.0)
        self._age_claim(run, 16)
        r = squad.watch(run, scope="semantic", timeout=1.0, interval=0.05)
        self.assertTrue(r["wake"])
        self.assertEqual(r["reason"], "stalled")
        self.assertEqual(r["events"][0]["stall_min"], 15.0)

    def test_watch_wakes_on_done_marker_but_lets_next_collect(self):
        run = self._claimed("done")
        write(run / "tasks/out/S4-alpha.json", {"candidates": []})
        write(squad.done_path(run, "S4-alpha"), {"task_id": "S4-alpha", "status": "done"})
        before = squad.board_path(run).read_bytes()
        r = squad.watch(run, scope="semantic", timeout=1.0, interval=0.05)
        self.assertTrue(r["wake"])
        self.assertEqual(r["reason"], "done_marker")
        self.assertEqual(r["events"][0]["event"], "done_marker")
        self.assertEqual(squad.board_path(run).read_bytes(), before)
        self.assertEqual(read(squad.board_path(run))["tasks"]["S4-alpha"]["state"], "running")
        r = squad.next_step(run, scope="semantic", claim_more=False)
        self.assertEqual(read(squad.board_path(run))["tasks"]["S4-alpha"]["state"], "complete")

    def test_watch_cli_returns_json_and_does_not_claim_pending(self):
        run = self._claimed("cli")
        # 再加一个待派任务：watch 返回时它必须仍是 pending，证明 watch 不补槽
        board = squad.load_board(run)
        notes: list[str] = []
        spec = {"id": "S5-pass1-b01", "kind": "S5-pass1", "stage": "S5",
                "taskbook": "tasks/S5-pass1-b01.md", "output": "tasks/out/S5-pass1-b01.json"}
        squad._merge_specs(run, board, [spec], notes)
        board["tasks"]["S4-alpha"]["claimed_at"] = (
            datetime.now(timezone.utc) - timedelta(minutes=10)).isoformat(timespec="seconds")
        squad.save_board(run, board)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = squad.main(["--run", str(run), "--scope", "semantic", "--stall-min", "5",
                             "--json", "watch", "--timeout", "1", "--interval", "0.05"])
        self.assertEqual(rc, 0, buf.getvalue())
        r = json.loads(buf.getvalue())
        self.assertEqual(r["reason"], "stalled")
        self.assertEqual(read(squad.board_path(run))["tasks"]["S5-pass1-b01"]["state"], "pending")


class SquadRuntimeSyncTests(unittest.TestCase):
    """通知没送达也能发现：用完整存活快照对账；未绑定的任务只提醒、不猜。"""

    def setUp(self):
        shutil.rmtree(BASE / "runtime", ignore_errors=True)
        (BASE / "runtime").mkdir(parents=True)

    def test_runtime_sync_only_requeues_absent_bound_and_dead_at_limit(self):
        run = make_run(BASE / "runtime" / "sync", mode="fast", writeback=False)
        write(run / "tasks/index.json", {"schema": "dr-dr/taskbooks@1",
              "tasks": [task_entry("S4-alpha"), task_entry("S4-beta"), task_entry("S4-gamma")]})
        r = squad.next_step(run, scope="semantic")
        self.assertEqual({a["task_id"] for a in r["assignments"]},
                         {"S4-alpha", "S4-beta", "S4-gamma"})
        squad.bind(run, "S4-alpha", "run-a")
        squad.bind(run, "S4-beta", "run-b")       # gamma 故意不绑定

        r = squad.runtime_sync(run, ["run-a"], scope="semantic", max_attempts=2)
        self.assertEqual(r["reconciled"], ["S4-beta"])
        self.assertEqual(r["absent_run_ids"], ["run-b"])
        self.assertEqual(r["unverified"], ["S4-gamma"])
        self.assertTrue(any("未绑定" in n for n in r["notes"]), r["notes"])
        board = read(squad.board_path(run))
        self.assertEqual(board["tasks"]["S4-alpha"]["state"], "running")
        self.assertEqual(board["tasks"]["S4-gamma"]["state"], "running")
        bt = board["tasks"]["S4-beta"]
        self.assertEqual(bt["state"], "pending")
        self.assertEqual(bt["failure_kind"], "runtime_missing")
        self.assertEqual(bt["previous_runtime_run_ids"], ["run-b"])
        self.assertNotIn("runtime_run_id", bt)
        self.assertNotIn("run-b", board["run_ids"])

        # 重派后的新尝试还没 bind：再次用旧快照对账不得把刚认领的新 worker 又打回 pending
        r = squad.next_step(run, scope="semantic")
        self.assertEqual([a["task_id"] for a in r["assignments"]], ["S4-beta"])
        self.assertEqual(read(squad.board_path(run))["tasks"]["S4-beta"]["attempts"], 2)
        r = squad.runtime_sync(run, ["run-a"], scope="semantic", max_attempts=2)
        self.assertEqual(r["reconciled"], [])
        self.assertIn("S4-beta", r["unverified"])
        self.assertEqual(read(squad.board_path(run))["tasks"]["S4-beta"]["state"], "running")

        # 新尝试绑定新 id 后再从完整快照中消失 → 已达上限，dead
        squad.bind(run, "S4-beta", "run-b2")
        r = squad.runtime_sync(run, ["run-a"], scope="semantic", max_attempts=2)
        self.assertEqual(r["reconciled"], ["S4-beta"])
        board = read(squad.board_path(run))
        self.assertEqual(board["tasks"]["S4-beta"]["state"], "dead")
        self.assertEqual(board["tasks"]["S4-beta"]["attempts"], 2)

    def test_runtime_sync_scans_valid_done_before_requeue(self):
        run = make_run(BASE / "runtime" / "done_first", mode="fast", writeback=False)
        write(run / "tasks/index.json", {"schema": "dr-dr/taskbooks@1",
              "tasks": [task_entry("S4-alpha")]})
        squad.next_step(run, scope="semantic")
        squad.bind(run, "S4-alpha", "run-a")
        write(run / "tasks/out/S4-alpha.json", {"candidates": []})
        write(squad.done_path(run, "S4-alpha"), {"task_id": "S4-alpha", "status": "done"})
        r = squad.runtime_sync(run, [], scope="semantic")
        self.assertEqual(r["reconciled"], [])
        self.assertEqual(read(squad.board_path(run))["tasks"]["S4-alpha"]["state"], "complete")

    def test_runtime_sync_cli_reads_empty_snapshot_file(self):
        run = make_run(BASE / "runtime" / "cli", mode="fast", writeback=False)
        write(run / "tasks/index.json", {"schema": "dr-dr/taskbooks@1",
              "tasks": [task_entry("S4-alpha")]})
        squad.next_step(run, scope="semantic")
        squad.bind(run, "S4-alpha", "run-a")
        snap = BASE / "runtime" / "active.json"
        write(snap, {"active_run_ids": []})
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = squad.main(["--run", str(run), "--scope", "semantic", "--max-attempts", "2",
                             "--json", "runtime-sync", "--active-file", str(snap)])
        self.assertEqual(rc, 0, buf.getvalue())
        r = json.loads(buf.getvalue())
        self.assertEqual(r["reconciled"], ["S4-alpha"])
        self.assertEqual(read(squad.board_path(run))["tasks"]["S4-alpha"]["state"], "pending")
        # 既无文件也无一字 --active：拒绝空输入，避免“空集”误伤
        with self.assertRaises(ValueError):
            squad._active_snapshot("", [])


class SquadCLITests(unittest.TestCase):
    def test_cli_next_json_returns_prompt_and_status_reads_same_board(self):
        import os
        import subprocess
        run = make_run(BASE / "cli" / "run", mode="fast", writeback=False)
        write(run / "tasks/index.json", {"schema": "dr-dr/taskbooks@1",
              "tasks": [task_entry("S4-alpha")]})
        env = dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
        p = subprocess.run([sys.executable, "-X", "utf8", str(ROOT / "scripts/squad.py"),
                            "--run", str(run), "--scope", "semantic", "--json", "next"],
                           capture_output=True, text=True, encoding="utf-8", errors="replace", env=env)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        r = json.loads(p.stdout)
        self.assertEqual([a["task_id"] for a in r["assignments"]], ["S4-alpha"])
        self.assertIn("完成标记", r["assignments"][0]["prompt"])
        p = subprocess.run([sys.executable, "-X", "utf8", str(ROOT / "scripts/squad.py"),
                            "--run", str(run), "--scope", "semantic", "--json", "status"],
                           capture_output=True, text=True, encoding="utf-8", errors="replace", env=env)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        s = json.loads(p.stdout)
        self.assertEqual(s["counts"]["running"], 1)
        self.assertEqual(s["running"][0]["id"], "S4-alpha")
        self.assertEqual(s["assignments"] if "assignments" in s else [], [])


class WorkerJsonBomTests(unittest.TestCase):
    """worker 用带 BOM 的 UTF-8 写产出（进贤 v2 实测 S5-pass1-b01.json 带 BOM，validate_out 过了但语义回收整份读不进来：
    86 条候选里 30 条被判 pending_s5）。issues 下的三个读入点统一接受 utf-8-sig。"""

    def test_issue_readers_accept_bom(self):
        import build_s5_arbitration as arb
        import build_s6_packets as s6
        import semantic_collect as sc
        d = BASE / "bom" / "tasks" / "out"
        d.mkdir(parents=True, exist_ok=True)
        obj = {"task_id": "S5-pass1-b01", "passes": {"pass1": [{"candidate_key": "x#0", "decision": "keep"}]}}
        p = d / "S5-pass1-b01.json"
        p.write_text("\ufeff" + json.dumps(obj, ensure_ascii=False), encoding="utf-8")
        self.assertTrue(p.read_bytes().startswith(b"\xef\xbb\xbf"))
        val, failed = sc.load_tracked(p)
        self.assertFalse(failed)
        self.assertEqual(val, obj)
        self.assertEqual(sc.load(p, None), obj)
        self.assertEqual(arb.load(p), obj)
        self.assertEqual(s6.load(p), obj)


if __name__ == "__main__":
    unittest.main()
