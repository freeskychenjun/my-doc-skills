# -*- coding: utf-8 -*-
"""完成情况（scripts/report/completion.py）：报告首页、汇总脚本与最终回复共用的“审完了吗”。

用合成运行目录模拟方案 §3.1 要求核对的情形：未生成任务、仅生成任务书、有效的零发现结果、已完成但未回收、
部分失败、全量完成；另查动态生成的 S5/S6 是否等上游交齐、没有派单板时不默认完成、N/A 保留与旧结论重放单列、
三种输出（HTML / Markdown / 控制台）是否同一结果。只用临时目录。
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for _d in ("scripts", "scripts/report"):
    sys.path.insert(0, str(ROOT / _d))
import completion  # noqa: E402
import squad  # noqa: E402

TMP = Path(tempfile.gettempdir()) / "drdr_completion_tests"


def put(path: Path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")


def gate_report(passed=True, na=("legacy_five", "deep_snapshot")):
    checks = [{"id": "quotes", "name": "引文核对", "status": "PASS"},
              {"id": "taskbooks", "name": "任务书已生成", "status": "PASS"}]
    checks += [{"id": i, "name": f"{i} 名称", "status": "N/A"} for i in na]
    if not passed:
        checks.append({"id": "artifacts", "name": "确定性产物回归", "status": "FAIL"})
    return {"passed": passed, "checks": checks}


def task(task_id, template="s4_deep_review"):
    return {"task_id": task_id, "template": template, "path": f"tasks/{task_id}.md",
            "output": f"tasks/out/{task_id}.json"}


def board(tasks, sem=None):
    """tasks：[(id, kind, state, output_rel)]。"""
    return {"schema": squad.SCHEMA, "run": "x", "created": "2026-12-24T00:00:00+00:00", "max_slots": 4,
            "tasks": {tid: {"id": tid, "kind": kind, "stage": kind[:2] if kind[:2] in ("S4", "S5", "S6", "S8") else "S4",
                            "taskbook": f"tasks/{tid}.md", "output": out, "state": st, "attempts": 1,
                            "last_note": note, **({"expect": exp} if exp else {})}
                      for tid, kind, st, out, note, exp in
                      [(t if len(t) == 6 else (*t, "", None)) for t in tasks]},
            "semantic": {"stage": "s4", **(sem or {})}}


def s4_out(n=1):
    return {"task_id": "x", "candidates": [{"candidate_key": f"x#{i}", "loc": "P0001", "quote": "原文", "confidence": 0.9}
                                           for i in range(n)]}


class Base(unittest.TestCase):
    def setUp(self):
        self.run = TMP / self.id().rsplit(".", 1)[-1]
        shutil.rmtree(self.run, ignore_errors=True)
        self.cfg = {"config_version": 2, "docx": "D:\\r\\报告.docx", "out": str(self.run), "packages": ["core", "hydro"],
                    "mode": "deep", "polish": False, "strong_articles": False, "open": False, "open_tier": "fast",
                    "open_writeback": False, "fact_area": "甲水库", "golden": "", "legacy_findings": "",
                    "status": "finished", "exit_code": 0,
                    "last_run": {"semantic_collect": True, "skip_gate": False, "no_writeback": False}}
        put(self.run / "run_config.json", self.cfg)
        put(self.run / "issues.json", [])
        put(self.run / "gate/gate_report.json", gate_report())
        (self.run / "甲水库报告-校审修订.docx").write_bytes(b"PK\x03\x04word")
        put(self.run / "writeback/verify_report.json",
            {"ok": True, "revisions_written": 0, "comments_written": 0})
        put(self.run / "writeback/attach_report.json", {"comment_issues": 0, "briefs_fallback": 0})

    def tearDown(self):
        shutil.rmtree(self.run, ignore_errors=True)

    def collect(self):
        return completion.collect(self.run)

    def stage(self, c, key):
        return next(s for s in c["stages"] if s["key"] == key)


class VerdictTests(Base):
    def test_gate_fail_blocks_delivery_and_lists_failed_checks(self):
        put(self.run / "gate/gate_report.json", gate_report(passed=False))
        c = self.collect()
        self.assertEqual(c["verdict"], completion.BLOCKED)
        self.assertEqual(c["verdict_label"], "阻止正式交付")
        self.assertEqual(self.stage(c, "gate")["state"], "failed")
        self.assertEqual(self.stage(c, "gate")["failing"], ["artifacts（确定性产物回归）"])
        self.assertIn("artifacts（确定性产物回归）", c["summary"])
        self.assertIn("不能正式交付", c["summary"])
        for text in (completion.render_markdown(c), completion.render_html(c), completion.render_console(c)):
            self.assertIn("阻止正式交付", text)
            self.assertIn("artifacts（确定性产物回归）", text)

    def test_gate_skipped_or_missing_blocks_delivery(self):
        for last, needle in (({"skip_gate": True}, "被跳过"), ({"skip_gate": False}, "没有运行")):
            with self.subTest(last=last):
                self.cfg["last_run"].update(last)
                put(self.run / "run_config.json", self.cfg)
                if not last["skip_gate"]:
                    (self.run / "gate/gate_report.json").unlink()
                c = self.collect()
                self.assertEqual(c["verdict"], completion.BLOCKED)
                self.assertIn(self.stage(c, "gate")["state"], ("skipped", "pending"))
                self.assertIn("没有运行", self.stage(c, "gate")["note"])
                self.assertIn(needle, c["summary"])

    def test_no_writeback_debug_run_is_not_deliverable(self):
        self.cfg["last_run"]["no_writeback"] = True
        put(self.run / "run_config.json", self.cfg)
        c = self.collect()
        self.assertEqual(c["verdict"], completion.BLOCKED)
        self.assertEqual(self.stage(c, "writeback")["state"], "skipped")
        self.assertIn("--no-writeback", "；".join(c["reasons"]))


class ScopeTests(Base):
    def test_no_taskbooks_generated(self):
        c = self.collect()
        self.assertEqual(self.stage(c, "s4")["state"], "pending")
        self.assertEqual(self.stage(c, "s4")["note"], "任务书尚未生成")
        self.assertEqual(self.stage(c, "collect")["state"], "pending")
        self.assertEqual(c["verdict"], completion.PARTIAL)          # 门禁通过也不能说审完了
        self.assertIn("整章审查任务书尚未生成", c["summary"])

    def test_taskbooks_only_lists_missing_ids(self):
        put(self.run / "tasks/index.json", {"tasks": [task("S4-deep-G01"), task("S4-deep-G02"), task("S4-deep-G03"),
                                                      task("S4-facts", "s4_fact_review"), task("S4-calc", "s4_calc_review"),
                                                      task("S5-cross-verify", "s5_cross_verify"), task("S6-verify", "s6_verify")]})
        c = self.collect()
        s4 = self.stage(c, "s4")
        self.assertEqual((s4["state"], s4["done"], s4["total"]), ("partial", 0, 3))
        self.assertEqual(s4["pending"], ["S4-deep-G01", "S4-deep-G02", "S4-deep-G03"])
        self.assertIn("squad.py", s4["action"])
        self.assertEqual(self.stage(c, "s4_facts")["done"], 0)
        self.assertEqual(self.stage(c, "s5")["state"], "pending")     # 静态模板 S5-cross-verify 没写产出不算待办，也不算完成
        self.assertEqual(self.stage(c, "s5")["total"], 0)
        self.assertEqual(self.stage(c, "s6")["state"], "pending")
        self.assertEqual(self.stage(c, "collect")["state"], "pending")
        self.assertEqual(c["verdict"], completion.PARTIAL)
        self.assertIn("整章审查已完成 0/3，另有 3 个任务待提交", c["summary"])
        md = completion.render_markdown(c)
        for tid in ("S4-deep-G01", "S4-deep-G02", "S4-deep-G03"):
            self.assertIn(tid, md)

    def test_valid_zero_finding_outputs_count_as_done(self):
        ids = [f"S4-deep-G0{i}" for i in (1, 2)]
        put(self.run / "tasks/index.json", {"tasks": [task(i) for i in ids]})
        for i in ids:
            put(self.run / f"tasks/out/{i}.json", {"task_id": i, "candidates": []})      # 查了、没发现问题
        squad.save_board(self.run, board([(i, "s4_deep_review", "complete", f"tasks/out/{i}.json") for i in ids],
                                         {"stage": "s6", "s5_flushed": True}))
        put(self.run / "semantic_report.json", {"counts": {"candidates": 0, "accepted": 0, "suggestions": 0, "supplements": 0}})
        c = self.collect()
        self.assertEqual(self.stage(c, "s4")["state"], "done")
        self.assertEqual(self.stage(c, "s5")["state"], "na")          # 零候选：没有下游任务，不算“没做”
        self.assertEqual(self.stage(c, "s6")["state"], "na")
        self.assertEqual(c["verdict"], completion.DELIVERABLE)
        self.assertEqual(c["verdict_label"], "可交付")
        self.assertIn("整章审查已全部完成（2 组）", c["summary"])
        self.assertIn("S5 两遍独立复核与仲裁：S4 零候选，无需两遍复核", c["scope"]["n_a"])

    def test_done_but_not_collected(self):
        ids = [f"S4-deep-G0{i}" for i in (1, 2)]
        rows = [(i, "s4_deep_review", "complete", f"tasks/out/{i}.json") for i in ids]
        rows += [("S5-pass1-b01", "S5-pass1", "complete", "tasks/out/S5-pass1-b01.json"),
                 ("S5-pass2-b01", "S5-pass2", "complete", "tasks/out/S5-pass2-b01.json"),
                 ("S6-verify-b01", "S6-verify", "complete", "tasks/out/S6-verify-b01.json")]
        put(self.run / "tasks/index.json", {"tasks": [task(i) for i in ids]})
        for i in ids:
            put(self.run / f"tasks/out/{i}.json", s4_out(1))
        for tid in ("S5-pass1-b01", "S5-pass2-b01"):
            put(self.run / f"tasks/out/{tid}.json", {"passes": {tid[3:8]: [{"candidate_key": "S4-deep-G01#0",
                                                                            "decision": "keep", "reason": "原文一致"}]}})
        put(self.run / "tasks/out/S6-verify-b01.json", {"verified": [{"candidate_key": "S4-deep-G01#0", "ok": True,
                                                                      "evi": "E3", "source": "P0002"}]})
        sem = {"stage": "s6", "s5_flushed": True, "arb_pending": 0, "s6_pending": 0}
        squad.save_board(self.run, board(rows, sem))
        c = self.collect()
        for k in ("s4", "s5", "s6"):
            self.assertEqual(self.stage(c, k)["state"], "done", k)
        col = self.stage(c, "collect")
        self.assertEqual(col["state"], "pending")                    # 都交卷了但没回收：仍是阶段性结果
        self.assertIn("尚未回收", col["note"])
        self.assertIn("--semantic-collect", col["action"])
        self.assertEqual(c["verdict"], completion.PARTIAL)
        self.assertIn("语义产出尚未回收", c["summary"])

    def test_collection_record_older_than_outputs_needs_recollect(self):
        put(self.run / "tasks/index.json", {"tasks": [task("S4-deep-G01")]})
        out = self.run / "tasks/out/S4-deep-G01.json"
        put(out, s4_out(1))
        put(self.run / "semantic_report.json", {"counts": {"candidates": 0, "accepted": 0, "suggestions": 0, "supplements": 0}})
        late = out.stat().st_mtime + 120                              # 回收之后又改过产出
        os.utime(out, (late, late))
        c = self.collect()
        self.assertEqual(self.stage(c, "collect")["state"], "pending")
        self.assertIn("又有新产出", self.stage(c, "collect")["note"])

    def test_partial_failure_lists_failed_and_pending(self):
        ids = [f"S4-deep-G0{i}" for i in (1, 2, 3, 4)]
        put(self.run / "tasks/index.json", {"tasks": [task(i) for i in ids]})
        put(self.run / "tasks/out/S4-deep-G01.json", s4_out(2))
        put(self.run / "tasks/out/S4-deep-G02.json", {"task_id": "S4-deep-G02", "candidates": []})
        rows = [("S4-deep-G01", "s4_deep_review", "complete", "tasks/out/S4-deep-G01.json"),
                ("S4-deep-G02", "s4_deep_review", "complete", "tasks/out/S4-deep-G02.json"),
                ("S4-deep-G03", "s4_deep_review", "failed", "tasks/out/S4-deep-G03.json", "lease_expired：25 分钟无进度", None),
                ("S4-deep-G04", "s4_deep_review", "pending", "tasks/out/S4-deep-G04.json")]
        squad.save_board(self.run, board(rows))
        c = self.collect()
        s4 = self.stage(c, "s4")
        self.assertEqual((s4["state"], s4["done"], s4["total"]), ("failed", 2, 4))
        self.assertEqual([f["id"] for f in s4["failed"]], ["S4-deep-G03"])
        self.assertIn("lease_expired", s4["failed"][0]["note"])
        self.assertEqual(s4["pending"], ["S4-deep-G04"])
        self.assertEqual(self.stage(c, "s5")["state"], "pending")
        self.assertEqual(self.stage(c, "s5")["note"], "S4 还没交齐，候选尚未打包复核")
        self.assertEqual(c["verdict"], completion.PARTIAL)
        md = completion.render_markdown(c)
        self.assertIn("失败 S4-deep-G03：lease_expired", md)
        self.assertIn("S4-deep-G04", md)

    def test_dynamic_s5_s6_wait_for_upstream(self):
        # S4 只交了一组：即使 S5/S6 现在一个任务都没有，也不能算完成
        put(self.run / "tasks/index.json", {"tasks": [task("S4-deep-G01"), task("S4-deep-G02")]})
        put(self.run / "tasks/out/S4-deep-G01.json", s4_out(3))
        squad.save_board(self.run, board([("S4-deep-G01", "s4_deep_review", "complete", "tasks/out/S4-deep-G01.json"),
                                          ("S4-deep-G02", "s4_deep_review", "running", "tasks/out/S4-deep-G02.json")],
                                         {"stage": "s4"}))
        c = self.collect()
        self.assertEqual(self.stage(c, "s4")["state"], "running")
        self.assertEqual(self.stage(c, "s5")["state"], "pending")
        self.assertEqual(self.stage(c, "s6")["state"], "pending")
        # S4 交齐、已派出的两遍复核都交了，但派单板还有候选没打包：S5 仍是未完成
        put(self.run / "tasks/out/S4-deep-G02.json", s4_out(3))
        rows = [("S4-deep-G01", "s4_deep_review", "complete", "tasks/out/S4-deep-G01.json"),
                ("S4-deep-G02", "s4_deep_review", "complete", "tasks/out/S4-deep-G02.json"),
                ("S5-pass1-b01", "S5-pass1", "complete", "tasks/out/S5-pass1-b01.json"),
                ("S5-pass2-b01", "S5-pass2", "complete", "tasks/out/S5-pass2-b01.json")]
        for tid in ("S5-pass1-b01", "S5-pass2-b01"):
            put(self.run / f"tasks/out/{tid}.json", {"passes": {tid[3:8]: [{"candidate_key": "S4-deep-G01#0", "decision": "keep",
                                                                            "reason": "原文一致"}]}})
        squad.save_board(self.run, board(rows, {"stage": "s5", "s5_flushed": False, "s5_pending": 2}))
        c = self.collect()
        self.assertEqual(self.stage(c, "s5")["state"], "pending")
        self.assertIn("还没把剩余候选打包", self.stage(c, "s5")["note"])
        self.assertEqual(self.stage(c, "s6")["state"], "pending")
        # 两遍都交齐并收口、仲裁片也都交了，S5 才算完成；此时 S6 还没生成 → 未完成
        squad.save_board(self.run, board(rows, {"stage": "s6", "s5_flushed": True, "arb_pending": 0, "s6_pending": 3}))
        c = self.collect()
        self.assertEqual(self.stage(c, "s5")["state"], "done")
        self.assertEqual(self.stage(c, "s6")["state"], "pending")
        self.assertIn("3 条没打包查证", self.stage(c, "s6")["note"])

    def test_manual_outputs_count_without_a_board(self):
        # 没有派单板：手工执行的任务书按有效产出计入；产出都交了、回收记录比产出新 → 回收完成
        put(self.run / "tasks/index.json", {"tasks": [task("S4-deep-G01"), task("S4-facts", "s4_fact_review")]})
        put(self.run / "tasks/out/S4-deep-G01.json", s4_out(1))
        put(self.run / "tasks/out/S4-facts.json", {"fields": [{"key": "总库容", "judgement": "口径不同",
                                                               "recommend_fix": "drop", "rationale": "原设计与本次复核两套成果",
                                                               "evidence_locs": ["P0003"]}]})
        put(self.run / "tasks/out/S5-cross-verify.json", {"passes": {"pass1": [{"candidate_key": "S4-deep-G01#0",
                                                                                "decision": "keep", "reason": "一致"}]}})
        put(self.run / "semantic_report.json", {"counts": {"candidates": 1, "accepted": 1, "suggestions": 0, "supplements": 0}})
        c = self.collect()
        self.assertFalse(c["board"])
        self.assertEqual(self.stage(c, "s4")["state"], "done")
        self.assertEqual(self.stage(c, "s4_facts")["state"], "done")
        self.assertEqual(self.stage(c, "s5")["state"], "done")
        self.assertEqual(self.stage(c, "s6")["state"], "pending")     # 没有查证产出，也没有依据说它不需要
        self.assertIn("没有派单板", "；".join(c["limits"]))
        # 产出是坏的 JSON：不算交卷
        (self.run / "tasks/out/S4-facts.json").write_text("{not json", encoding="utf-8")
        self.assertEqual(self.stage(self.collect(), "s4_facts")["state"], "partial")

    def test_invalid_output_does_not_count_even_if_board_says_complete(self):
        put(self.run / "tasks/index.json", {"tasks": [task("S4-deep-G01")]})
        put(self.run / "tasks/out/S4-deep-G01.json", {"task_id": "S4-deep-G01", "candidates": "not a list"})
        squad.save_board(self.run, board([("S4-deep-G01", "s4_deep_review", "complete", "tasks/out/S4-deep-G01.json")]))
        self.assertEqual(self.stage(self.collect(), "s4")["state"], "partial")

    def test_s5_expect_keys_are_enforced(self):
        # 派单板给了 key 覆盖要求：输出漏了本批的 candidate_key，不能算交卷
        put(self.run / "tasks/index.json", {"tasks": [task("S4-deep-G01")]})
        put(self.run / "tasks/out/S4-deep-G01.json", s4_out(2))
        put(self.run / "tasks/out/S5-pass1-b01.json", {"passes": {"pass1": [{"candidate_key": "S4-deep-G01#0",
                                                                            "decision": "keep", "reason": "一致"}]}})
        exp = {"kind": "s5", "pass": "pass1", "keys": ["S4-deep-G01#0", "S4-deep-G01#1"]}
        squad.save_board(self.run, board([("S4-deep-G01", "s4_deep_review", "complete", "tasks/out/S4-deep-G01.json"),
                                          ("S5-pass1-b01", "S5-pass1", "complete", "tasks/out/S5-pass1-b01.json", "", exp)],
                                         {"stage": "s5"}))
        s5 = self.stage(self.collect(), "s5")
        self.assertEqual(s5["state"], "partial")
        self.assertIn("S5-pass1-b01", s5["pending"])


class FullCompletionTests(Base):
    def full(self):
        self.cfg.update(polish=True, strong_articles=True, open=True, open_writeback=True, legacy_findings="tests/golden/anhui/findings_golden.json")
        put(self.run / "run_config.json", self.cfg)
        ids = [f"S4-deep-G0{i}" for i in (1, 2)]
        put(self.run / "tasks/index.json", {"tasks": [task(i) for i in ids] + [task("S4-strong-articles", "s4_strong_articles")]})
        rows = []
        for i in ids:
            put(self.run / f"tasks/out/{i}.json", s4_out(2))
            rows.append((i, "s4_deep_review", "complete", f"tasks/out/{i}.json"))
        put(self.run / "tasks/out/S4-strong-articles.json", {"results": [{"id": "mp_001", "verdict": "符合"}]})
        rows.append(("S4-strong-articles", "s4_strong_articles", "complete", "tasks/out/S4-strong-articles.json"))
        for tid in ("S5-pass1-b01", "S5-pass2-b01"):
            put(self.run / f"tasks/out/{tid}.json", {"passes": {tid[3:8]: [{"candidate_key": "S4-deep-G01#0", "decision": "keep",
                                                                            "reason": "一致"}]}})
            rows.append((tid, tid[:9], "complete", f"tasks/out/{tid}.json"))
        put(self.run / "tasks/out/S6-verify-b01.json", {"verified": [{"candidate_key": "S4-deep-G01#0", "ok": True, "evi": "E3",
                                                                      "source": "P0002"}]})
        rows.append(("S6-verify-b01", "S6-verify", "complete", "tasks/out/S6-verify-b01.json"))
        squad.save_board(self.run, board(rows, {"stage": "collected", "s5_flushed": True, "arb_pending": 0, "s6_pending": 0,
                                                "collected_at": "2026-12-24T00:30:00+00:00"}))
        put(self.run / "semantic_report.json", {"counts": {"candidates": 1, "accepted": 1, "suggestions": 0, "supplements": 0}})
        put(self.run / "issues.json", [{"id": "I0001", "source": "semantic", "evi": "E4"}, {"id": "I0002", "source": "semantic", "evi": "E3"},
                                       {"id": "I0003", "source": "open", "evi": "E4"}])
        put(self.run / "polish/polish_status.json", {"status": "complete", "changed": 5})
        put(self.run / "polish/polish_summary.json", {"pass_engine": "lint_auto_fix_deterministic"})
        put(self.run / "writeback/attach_report.json", {"comment_issues": 3, "briefs_fallback": 0})
        put(self.run / "writeback/comment_briefs.json", {"briefs": {"I0001": {"title": "t", "detail": "d", "advice": "a"}}})
        put(self.run / "open/summary.json", {"tier": "fast", "tier_label": "速审档", "units": {"total": 2, "launched": 2, "queued": 0,
                                                                                              "unfinished": 0}})
        put(self.run / "tasks/out/S8-line-L01.json", {"findings": []})
        put(self.run / "tasks/out/S8-line-L02.json", {"findings": [{"id": "O0001", "statement": "x", "loc": ["P0005"]}]})

    def test_full_completion_is_deliverable_with_scope_and_na(self):
        self.full()
        c = self.collect()
        self.assertEqual(c["verdict"], completion.DELIVERABLE, [(s["key"], s["state"]) for s in c["stages"]])
        self.assertEqual([s["key"] for s in c["stages"] if s["state"] not in ("done", "off", "na")], [])
        self.assertIn("S4 整章深度审查", c["scope"]["executed"])
        self.assertIn("S8 开放审查", c["scope"]["executed"])
        self.assertEqual(c["scope"]["not_enabled"], [])                    # 本例全部启用
        self.assertIn("开放审查 2 块都已读完", c["summary"])
        self.assertIn("Word 修订与批注已写回并通过终检", c["summary"])
        self.assertEqual(c["counts"]["delegated_tasks"], 8)              # 2 S4 + 强条 + 2 S5 + S6 + 2 S8
        self.assertEqual(c["counts"]["delivered"], 8)
        self.assertEqual(c["counts"]["semantic_tasks"], 6)

    def test_s8_off_partial_and_unlaunched(self):
        c = self.collect()                                                   # 默认 open=False
        self.assertEqual(self.stage(c, "s8")["state"], "off")
        self.assertIn("开放审查已关闭", c["summary"])
        self.cfg["open"] = True
        put(self.run / "run_config.json", self.cfg)
        c = self.collect()                                                   # 开了但还没发线
        self.assertEqual(self.stage(c, "s8")["state"], "pending")
        self.assertIn("开放审查尚未发线", c["summary"])
        put(self.run / "open/summary.json", {"tier": "fast", "units": {"total": 4, "launched": 3, "queued": 1, "unfinished": 1}})
        c = self.collect()
        s8 = self.stage(c, "s8")
        self.assertEqual((s8["state"], s8["done"], s8["total"]), ("partial", 2, 4))
        self.assertIn("已读 2/4 块", c["summary"])
        self.assertIn("squad.py", s8["action"])

    def test_s8_full_tier_waits_for_review_disposition_and_reconcile(self):
        self.cfg["open"] = True
        self.cfg["open_tier"] = "standard"
        put(self.run / "run_config.json", self.cfg)
        lines = {"total": 3, "launched": 3, "queued": 0, "detail": [{"line_id": "L01", "outcome": "finding"},
                                                                     {"line_id": "L02", "outcome": "finding"},
                                                                     {"line_id": "L03", "outcome": "unfinished"}]}
        put(self.run / "open/summary.json", {"tier": "standard", "lines": lines,
                                             "findings": {"unreviewed": 2, "by_disposition": {"undecided": 1}}})
        s8 = self.stage(self.collect(), "s8")
        self.assertEqual(s8["state"], "partial")
        for needle in ("未查完 1 条", "待复核 2 条", "未定论 1 条"):
            self.assertIn(needle, s8["note"], needle)
        lines["detail"][2]["outcome"] = "finding"
        put(self.run / "open/summary.json", {"tier": "standard", "lines": lines,
                                             "findings": {"unreviewed": 0, "by_disposition": {"undecided": 0}}})
        self.assertEqual(self.stage(self.collect(), "s8")["state"], "done")
        # 归并任务书已出但没交：仍不算完
        put(self.run / "tasks/S8-reconcile.md", {})
        self.assertEqual(self.stage(self.collect(), "s8")["state"], "partial")
        put(self.run / "tasks/out/S8-reconcile.json", {"n": 0})
        self.assertEqual(self.stage(self.collect(), "s8")["state"], "done")

    def test_polish_and_briefs_states(self):
        self.cfg["polish"] = True
        put(self.run / "run_config.json", self.cfg)
        self.assertEqual(self.stage(self.collect(), "polish")["state"], "pending")
        put(self.run / "polish/polish_status.json", {"status": "waiting_arb"})
        self.assertIn("waiting_arb", self.stage(self.collect(), "polish")["note"])
        put(self.run / "polish/polish_status.json", {"status": "complete", "changed": 7})
        self.assertEqual(self.stage(self.collect(), "polish")["state"], "done")
        # 批注提要：有批注却没有提要 → 部分完成，并给出续跑动作
        put(self.run / "writeback/attach_report.json", {"comment_issues": 12, "briefs_fallback": 5})
        b = self.stage(self.collect(), "briefs")
        self.assertEqual((b["state"], b["note"]), ("partial", "5/12 条批注没有提要，按字截断到半句"))
        self.assertIn("comment_briefs.py", b["action"])
        put(self.run / "writeback/attach_report.json", {"comment_issues": 12, "briefs_fallback": 0})
        b = self.stage(self.collect(), "briefs")
        self.assertEqual(b["state"], "partial")
        self.assertIn("没有 S7 批注提要", b["note"])
        put(self.run / "writeback/comment_briefs.json", {"briefs": {"I0001": {}}})
        self.assertEqual(self.stage(self.collect(), "briefs")["state"], "done")

    def test_strong_articles_off_pending_and_done(self):
        self.assertEqual(self.stage(self.collect(), "s4_strong")["state"], "off")
        self.assertIn("强条对照未启用", self.collect()["summary"])
        self.cfg["strong_articles"] = True
        put(self.run / "run_config.json", self.cfg)
        s = self.stage(self.collect(), "s4_strong")
        self.assertEqual((s["state"], s["total"]), ("pending", 0))
        self.assertIn("强条对照已启用，任务书未生成", self.collect()["summary"])
        put(self.run / "tasks/index.json", {"tasks": [task("S4-strong-articles", "s4_strong_articles")]})
        s = self.stage(self.collect(), "s4_strong")
        self.assertEqual((s["state"], s["total"]), ("partial", 1))
        self.assertIn("尚无逐条结论", self.collect()["summary"])

    def test_na_kept_and_legacy_replay_listed_separately(self):
        put(self.run / "gate/gate_report.json", gate_report(passed=True))
        c = self.collect()
        self.assertEqual(c["counts"]["n_a"], 2)
        self.assertIn("门禁 legacy_five（legacy_five 名称） 为 N/A，不算通过", c["limits"])
        self.assertIn("未提供旧 42 条结论", "；".join(c["limits"]))           # 没有金标准：如实说没有
        self.cfg["legacy_findings"] = "tests/golden/anhui/findings_golden.json"
        put(self.run / "run_config.json", self.cfg)
        lim = "；".join(self.collect()["limits"])
        self.assertIn("旧 42 条：本次是把金标准里的旧结论重放进来做回归，不是重新审查", lim)
        self.assertNotIn("未提供旧 42 条结论", lim)

    def test_semantic_evidence_and_supplements_are_stated(self):
        put(self.run / "issues.json", [{"id": "I0001", "source": "semantic", "evi": "E4"},
                                       {"id": "I0002", "source": "semantic", "evi": "E4"},
                                       {"id": "I0003", "source": "semantic", "evi": "E3"}])
        put(self.run / "supplements.json", [{"id": "S1", "s6": {"state": "not_run"}}, {"id": "S2", "s6": {"state": "ok"}}])
        lim = "；".join(self.collect()["limits"])
        self.assertIn("深度语义问题 3 条中 2 条是模型判断（E4），1 条经 S6 查证给出处", lim)
        self.assertIn("低置信补充建议 2 条只列不并、不写批注（其中 1 条未做 S6 查证）", lim)

    def test_uncomputable_calc_propositions_are_evidence_limited_not_incomplete(self):
        self.full()
        put(self.run / "calc_checks.json", [{
            "id": "C0001", "rule": "drainage_modulus", "rule_name": "排涝模数复核", "status": "skip",
            "loc": ["P0079"], "reason": "同一句出现 2 个排涝模数（保庄圩/农田区分别列值），无法唯一配对"}])
        c = self.collect()
        calc = self.stage(c, "s4_calc")
        self.assertEqual((calc["state"], calc["total"], calc["done"]), ("limited", 1, 0))
        self.assertEqual(calc["action"], "")                                  # 证据不足，不要求重跑
        self.assertIn("1 条计算命题均无法自动复算", calc["note"])
        self.assertEqual(calc["evidence"][0]["rule_name"], "排涝模数复核")
        self.assertEqual(c["verdict"], completion.DELIVERABLE)                # 其余全交齐即不降级
        self.assertIn("S4 计算命题复核", c["scope"]["evidence_limited"])
        self.assertNotIn("S4 计算命题复核", c["scope"]["executed"])
        self.assertIn("证据受限（不算未完成）", completion.render_markdown(c))
        self.assertIn("计算命题复核证据受限（1 条命题均无法自动复算", c["summary"])
        self.assertIn("计算命题复核证据受限：1 条", "；".join(c["limits"]))
        for text in (completion.render_markdown(c), completion.render_html(c), completion.render_console(c)):
            self.assertIn("证据受限", text)
        # 一旦有可算命题未完成（非 skip/na），就不能再归为“证据受限”
        put(self.run / "calc_checks.json", [{"id": "C0001", "rule": "drainage_modulus", "status": "skip",
                                             "reason": "无法唯一配对"},
                                            {"id": "C0002", "rule": "irrigation_balance", "status": "pending"}])
        c2 = self.collect()
        self.assertEqual(self.stage(c2, "s4_calc")["state"], "na")
        self.assertNotIn("计算命题复核证据受限", "；".join(c2["limits"]))


class RenderConsistencyTests(Base):
    def test_html_markdown_console_carry_the_same_result(self):
        put(self.run / "tasks/index.json", {"tasks": [task("S4-deep-G01"), task("S4-deep-G02")]})
        put(self.run / "tasks/out/S4-deep-G01.json", s4_out(1))
        c = self.collect()
        md, htm, con = completion.render_markdown(c), completion.render_html(c), completion.render_console(c)
        for text in (md, htm, con):
            self.assertIn(c["verdict_label"], text)
            self.assertIn(c["summary"], text)                               # 同一句摘要
        self.assertIn('id="completion"', htm)
        self.assertIn("S4-deep-G02", md)
        self.assertIn("S4-deep-G02", htm)
        self.assertIn("待交/失败：S4-deep-G02", con)

    def test_html_is_self_contained_and_has_no_unescaped_text(self):
        put(self.run / "tasks/index.json", {"tasks": [task("S4-deep-G01")]})       # 没有产出：按失败任务的备注展示
        squad.save_board(self.run, board([("S4-deep-G01", "s4_deep_review", "failed", "tasks/out/S4-deep-G01.json",
                                           "<script>alert(1)</script>", None)]))
        htm = completion.render_html(self.collect())
        self.assertNotIn("<script>alert(1)</script>", htm)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", htm)

    def test_build_report_puts_completion_on_the_first_page(self):
        put(self.run / "tasks/index.json", {"tasks": [task("S4-deep-G01")]})
        put(self.run / "extract/meta.json", {"file": "甲水库报告.docx", "paragraphs": 9, "tables": 1})
        p = subprocess.run([sys.executable, "-X", "utf8", str(ROOT / "scripts/report/build_report.py"), "--run", str(self.run)],
                           cwd=str(ROOT), stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", errors="replace")
        self.assertEqual(p.returncode, 0, p.stdout[-800:] + p.stderr[-800:])
        htm = (self.run / "校审报告.html").read_text(encoding="utf-8")
        md = (self.run / "校审报告.md").read_text(encoding="utf-8")
        saved = json.loads((self.run / "completion.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["verdict"], completion.PARTIAL)
        # 首页：完成情况排在“一、结论摘要”之前；标题行与目录带着判定
        self.assertLess(htm.index('id="completion"'), htm.index('id="summary"'))
        self.assertLess(md.index("审完了吗"), md.index("一、结论摘要"))
        self.assertIn("审完了吗：阶段性结果", htm)
        self.assertIn("**阶段性结果**", md)
        self.assertIn(saved["summary"], htm)
        self.assertIn(saved["summary"], md)
        self.assertIn("S4-deep-G01", htm)

    def test_assemble_report_shares_the_same_block(self):
        put(self.run / "tasks/index.json", {"tasks": [task("S4-deep-G01")]})
        put(self.run / "meta.json", {"file": "甲水库报告.docx", "paragraphs": 9, "tables": 1, "headings": []})
        put(self.run / "findings.json", [])
        shared = self.collect()["summary"]
        for fmt in ("html", "md"):
            with self.subTest(fmt=fmt):
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    subprocess.run([sys.executable, "-X", "utf8", str(ROOT / "scripts/report/assemble_report.py"),
                                    str(self.run), f"--format={fmt}"], cwd=str(ROOT), stdin=subprocess.DEVNULL,
                                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
                name = "甲水库报告_校审报告." + ("html" if fmt == "html" else "md")
                text = (self.run / name).read_text(encoding="utf-8")
                self.assertIn("审完了吗", text)
                self.assertIn("阶段性结果", text)
                self.assertIn(shared, text)                                # 与 build_report 同一句摘要
        # 不是深度校审的运行目录：没有 run_config.json 就不编造完成情况
        legacy = self.run / "legacy_only"
        put(legacy / "meta.json", {"file": "x.docx", "paragraphs": 1, "tables": 0, "headings": []})
        put(legacy / "findings.json", [])
        subprocess.run([sys.executable, "-X", "utf8", str(ROOT / "scripts/report/assemble_report.py"), str(legacy), "--format=both"],
                       cwd=str(ROOT), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        for name in ("x_校审报告.html", "x_校审报告.md"):
            self.assertNotIn("审完了吗", (legacy / name).read_text(encoding="utf-8"))

    def test_cli_exit_code_follows_verdict(self):
        put(self.run / "gate/gate_report.json", gate_report(passed=False))
        p = subprocess.run([sys.executable, "-X", "utf8", str(ROOT / "scripts/report/completion.py"), "--run", str(self.run)],
                           cwd=str(ROOT), stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", errors="replace")
        self.assertEqual(p.returncode, 1)
        self.assertIn("阻止正式交付", p.stdout)
        self.assertTrue((self.run / "completion.json").is_file())
        self.assertFalse((self.run / "completion.json.tmp").exists())
        put(self.run / "gate/gate_report.json", gate_report())
        p = subprocess.run([sys.executable, "-X", "utf8", str(ROOT / "scripts/report/completion.py"), "--run", str(self.run),
                            "--no-write"], cwd=str(ROOT), stdin=subprocess.DEVNULL, capture_output=True, text=True,
                           encoding="utf-8", errors="replace")
        self.assertEqual(p.returncode, 2)                                  # 阶段性结果（任务书未生成）


class ClassificationTests(unittest.TestCase):
    def test_classify_covers_task_ids_and_board_kinds(self):
        cases = {"S4-deep-G01": "s4", "S4-fast-groupA1": "s4", "S4-facts": "s4_facts", "S4-calc": "s4_calc",
                 "S4-strong-articles": "s4_strong", "S5-pass1-b01": "s5", "S5-pass2-b01": "s5", "S5-arb-b01": "s5",
                 "S5-arbitration": "s5", "S6-verify-b01": "s6", "S6-manual-01": "s6", "S8-line-L01": "s8",
                 "S8-reconcile": "s8", "S7-comment-brief": "briefs"}
        for tid, stage in cases.items():
            with self.subTest(task_id=tid):
                self.assertEqual(completion.classify(tid), stage)
        self.assertEqual(completion.classify("L01", "S8-line"), "s8")
        self.assertIsNone(completion.classify("README"))
        self.assertIsNone(completion.classify("whatever"))


if __name__ == "__main__":
    unittest.main()
