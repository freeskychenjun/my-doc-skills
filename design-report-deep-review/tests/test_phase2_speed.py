# -*- coding: utf-8 -*-
"""test_phase2_speed.py — Phase 2 提速单测（E4 S4 均衡并组 / E5 空槽 Flush+S8 按块解锁+S7 入派单板+watch 告警 / E6 run.py 增量复用）。

只使用 _run/_selftest/phase2_speed/ 临时目录，不依赖历史运行目录。
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for _p in (str(ROOT / "scripts"), str(ROOT / "scripts" / "issues"),
           str(ROOT / "scripts" / "open"), str(ROOT / "scripts" / "writeback"), str(ROOT / "tests")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import build_taskbooks as bt  # noqa: E402
import comment_briefs as cb  # noqa: E402
import s8_host  # noqa: E402
import squad  # noqa: E402
import synth_report  # noqa: E402
import validate_out as vo  # noqa: E402

BASE = ROOT / "_run" / "_selftest" / "phase2_speed"


def _write(p: Path, obj):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding="utf-8")


def _read(p: Path):
    return json.loads(p.read_text(encoding="utf-8-sig"))


def _cand(i: int, loc: str = "P0002", quote: str = "测试正文", conf: float = 0.9):
    return {
        "pkg": "core", "req": "", "req_name": "测试", "sev": "B", "evi": "E3",
        "loc": loc, "quote": quote, "detail": f"候选说明 {i}", "suggest": "修改建议",
        "fix": "comment", "confidence": conf,
    }


def _make_base_run(d: Path, n_paras: int = 40, mode: str = "deep") -> Path:
    shutil.rmtree(d, ignore_errors=True)
    (d / "extract").mkdir(parents=True)
    (d / "tasks" / "out").mkdir(parents=True)
    paras = []
    for i in range(n_paras):
        pid = f"P{i + 1:04d}"
        sec = "1 第一章" if i < n_paras // 2 else "2 第二章"
        kind = "heading" if i in (0, n_paras // 2) else "body"
        lvl = 1 if kind == "heading" else None
        text = sec if kind == "heading" else f"第{i + 1}段测试正文内容，设计流量与特征参数说明。"
        p = {"pid": pid, "ix": i, "kind": kind, "section": sec, "text": text}
        if lvl:
            p["heading_level"] = lvl
        paras.append(p)
    _write(d / "extract" / "doc.json", {"source": "demo.docx", "paragraphs": paras, "tables": []})
    _write(d / "extract" / "meta.json", {"file": "demo.docx", "paragraphs": n_paras, "tables": 0})
    _write(d / "extract" / "number_units.json", [])
    _write(d / "facts" / "facts.json", [])
    _write(d / "calc" / "calc_checks.json", [])
    _write(d / "issues.json", [])
    _write(d / "findings.json", [])
    _write(d / "run_config.json", {
        "mode": mode, "open": True, "open_tier": "fast", "open_writeback": False,
        "packages": ["core", "hydro"], "docx": "demo.docx",
    })
    return d


class BalancedGroupingTests(unittest.TestCase):
    """E4：S4 均衡并组与槽位波次对齐。"""

    def test_jinxian_scale_25_blocks_pack_into_8_balanced_groups(self):
        # 模拟进贤 54 页规模：25 个章节块，总计 ~125KB、~360 段
        sizes = [4500, 6200, 3800, 5100, 4900, 7200, 3500, 5800, 4200, 6100,
                 5000, 4400, 6700, 3900, 5500, 4800, 6300, 3600, 5200, 4700,
                 5900, 4100, 6400, 3700, 4900]
        blocks = [
            {"chapter_id": f"CH{i + 1:02d}", "json_bytes": s, "paragraph_count": 14,
             "heading_path": [f"第{(i // 5) + 1}章", f"节{i + 1}"]}
            for i, s in enumerate(sizes)
        ]
        groups = bt.group_blocks(blocks, slots=4)
        # 126KB / 18KB = 7 → 槽位对齐扩为 8 组（2 满波、零孤立尾波）
        self.assertEqual(len(groups), 8)
        self.assertEqual([b["chapter_id"] for g in groups for b in g], [b["chapter_id"] for b in blocks])
        for g in groups:
            self.assertLessEqual(sum(b["json_bytes"] for b in g), bt.MAX_TASK_BYTES)
            self.assertLessEqual(sum(b["paragraph_count"] for b in g), bt.MAX_TASK_PARAS)
        gsizes = [sum(b["json_bytes"] for b in g) for g in groups]
        self.assertLess(max(gsizes) / min(gsizes), 2.0)

    def test_straggler_9_snaps_down_to_8_and_single_oversize_stays_intact(self):
        # 总计 ~160KB (160/18 ≈ 8.9 → 9 组孤立尾波) → 应向 4 槽对齐收拢到 8 组
        blocks = [{"chapter_id": f"CH{i + 1:02d}", "json_bytes": 10000, "paragraph_count": 20} for i in range(16)]
        groups = bt.group_blocks(blocks, slots=4)
        self.assertEqual(len(groups), 8)

        # 单块本身超过 MAX_TASK_BYTES 时独立成组不报错
        big = [{"chapter_id": "CH01", "json_bytes": 50000, "paragraph_count": 150},
               {"chapter_id": "CH02", "json_bytes": 8000, "paragraph_count": 20}]
        g2 = bt.group_blocks(big, slots=4)
        self.assertEqual([[b["chapter_id"] for b in g] for g in g2], [["CH01"], ["CH02"]])


class SchedulerE5Tests(unittest.TestCase):
    """E5：空槽驱动 Flush、S8 按块解锁、S7 并入派单板、watch 2s / next --complete / 漏派告警。"""

    def setUp(self):
        shutil.rmtree(BASE / "e5", ignore_errors=True)
        (BASE / "e5").mkdir(parents=True)

    def test_early_flush_fills_idle_slots_before_full_batch(self):
        run = _make_base_run(BASE / "e5" / "flush", n_paras=10, mode="fast")
        _write(run / "tasks/index.json", {"schema": "dr-dr/taskbooks@1", "tasks": [
            {"task_id": "S4-alpha", "path": "tasks/S4-alpha.md", "output": "tasks/out/S4-alpha.json", "template": "s4_deep_review"},
            {"task_id": "S4-beta", "path": "tasks/S4-beta.md", "output": "tasks/out/S4-beta.json", "template": "s4_deep_review"},
        ]})
        for tid in ("S4-alpha", "S4-beta"):
            (run / f"tasks/{tid}.md").write_text(f"# {tid}\n", encoding="utf-8")

        squad.next_step(run, scope="semantic", max_slots=4)
        # S4-alpha 产出 14 条（< 32 但 >= S5_EARLY_MIN=12），S4-beta 还在跑（空出 3 槽）→ 立刻冲刷 S5！
        _write(run / "tasks/out/S4-alpha.json", {"task_id": "S4-alpha", "candidates": [_cand(i) for i in range(14)]})
        _write(squad.done_path(run, "S4-alpha"), {"task_id": "S4-alpha", "status": "done"})
        r = squad.next_step(run, scope="semantic", max_slots=4)
        self.assertEqual({a["task_id"] for a in r["assignments"]}, {"S5-pass1-b01", "S5-pass2-b01"})

    def test_s8_per_unit_unlock_releases_ready_unit_while_other_s4_still_running(self):
        run = _make_base_run(BASE / "e5" / "s8_unlock", n_paras=40, mode="deep")
        # 配置速审分为 2 块（前 20 段、后 20 段）
        _write(run / "open/budget.json", {"units": 2, "unit_max_paras": 30, "unit_max_chars": 40000,
                                          "deadline_min": 22, "max_steps": 25, "max_findings": 12, "concurrency": 4})
        p_all = _read(run / "extract/doc.json")["paragraphs"]
        _write(run / "tasks/chapters/CH01.json", {"chapter_id": "CH01", "paragraphs": p_all[:20], "tables": []})
        _write(run / "tasks/chapters/CH02.json", {"chapter_id": "CH02", "paragraphs": p_all[20:], "tables": []})
        _write(run / "tasks/index.json", {"schema": "dr-dr/taskbooks@1", "tasks": [
            {"task_id": "S4-deep-G01", "path": "tasks/S4-deep-G01.md", "output": "tasks/out/S4-deep-G01.json",
             "template": "s4_deep_review", "chapters": ["CH01"]},
            {"task_id": "S4-deep-G02", "path": "tasks/S4-deep-G02.md", "output": "tasks/out/S4-deep-G02.json",
             "template": "s4_deep_review", "chapters": ["CH02"]},
        ]})
        for tid in ("S4-deep-G01", "S4-deep-G02"):
            (run / f"tasks/{tid}.md").write_text(f"# {tid}\n", encoding="utf-8")

        # 两个 S4 都在跑 → S8 全暂缓
        r1 = squad.next_step(run, scope="all", max_slots=4)
        self.assertEqual({a["task_id"] for a in r1["assignments"]}, {"S4-deep-G01", "S4-deep-G02"})
        self.assertTrue(r1["s8_held"])
        self.assertFalse((run / "open/lines_wave1.json").exists())

        # S4-deep-G01 交卷（S4-deep-G02 仍在跑）→ 仅第 1 块 L01 解锁并带入 G01 候选！
        _write(run / "tasks/out/S4-deep-G01.json", {
            "task_id": "S4-deep-G01",
            "candidates": [_cand(0, loc="P0002", quote="第2段测试正文内容")],
        })
        _write(squad.done_path(run, "S4-deep-G01"), {"task_id": "S4-deep-G01", "status": "done"})
        r2 = squad.next_step(run, scope="all", max_slots=4)
        self.assertEqual([a["task_id"] for a in r2["assignments"]], ["L01"])
        book1 = (run / "tasks/S8-line-L01.md").read_text(encoding="utf-8")
        self.assertIn("S4-deep-G01#0", book1)
        self.assertFalse((run / "tasks/S8-line-L02.md").exists())

        # S4-deep-G02 也交卷 → 第 2 块 L02 随后解锁
        _write(run / "tasks/out/S4-deep-G02.json", {"task_id": "S4-deep-G02", "candidates": []})
        _write(squad.done_path(run, "S4-deep-G02"), {"task_id": "S4-deep-G02", "status": "done"})
        r3 = squad.next_step(run, scope="all", max_slots=4)
        self.assertIn("L02", {a["task_id"] for a in r3["assignments"]})

    def test_s7_auto_split_squad_dispatch_validate_and_merge_collect(self):
        run = _make_base_run(BASE / "e5" / "s7", n_paras=6, mode="fast")
        # 构造 30 条 comment 问题（>24 → 自动拆 2 片：15+15）
        issues = [
            {"id": f"I{i + 1:04d}", "sev": "B", "req_name": "数据一致性", "source": "semantic",
             "loc": ["P0002"], "quote": "第2段测试正文", "detail": f"第{i + 1}条数值不一致",
             "suggest": f"核实并统一第{i + 1}条数值", "fix": "comment"}
            for i in range(30)
        ]
        _write(run / "issues.json", issues)
        # --scope s7 自动 prepare 并认领两片
        r = squad.next_step(run, scope="s7", lean=True, max_slots=4)
        tids = [a["task_id"] for a in r["assignments"]]
        self.assertEqual(tids, ["S7-brief-p01", "S7-brief-p02"])

        idx = _read(run / "tasks/s7_packets/index.json")
        self.assertEqual([p["count"] for p in idx["parts"]], [15, 15])

        # 含内部标识（P0002）的提要应被 validate_out 拦下且不写 done
        p1_ids = idx["parts"][0]["ids"]
        _write(run / "tasks/out/S7-brief-p01.json", [
            {"id": iid, "title": "数值不一致", "detail": "P0002 的数值对不上", "advice": "核实统一"}
            for iid in p1_ids
        ])
        with contextlib.redirect_stdout(io.StringIO()):
            rc_bad = vo.main(["--run", str(run), "tasks/out/S7-brief-p01.json", "--task", "S7-brief-p01", "--mark-done"])
        self.assertEqual(rc_bad, 1)
        self.assertFalse(squad.done_path(run, "S7-brief-p01").exists())

        # 写合法三行提要并用 validate_out --mark-done 自动标 done
        for part in idx["parts"]:
            tid = part["task_id"]
            rows = [
                {"id": iid, "title": f"特征数值存在偏差{iid[-2:]}",
                 "detail": f"文中前后两处关于该项指标的取值不一致，需按复核口径统一。",
                 "advice": "核实采用值并统一全文表述"}
                for iid in part["ids"]
            ]
            _write(run / part["output"], rows)
            with contextlib.redirect_stdout(io.StringIO()):
                rc_ok = vo.main(["--run", str(run), part["output"], "--task", tid, "--mark-done"])
            self.assertEqual(rc_ok, 0)

        # 下一次 next 自动收卷、合并 S7-comment-brief.json 并落 writeback/comment_briefs.json
        r2 = squad.next_step(run, scope="s7", claim_more=False)
        self.assertEqual(r2["counts"]["complete"], 2)
        wb = _read(run / "writeback/comment_briefs.json")
        self.assertEqual(len(wb["briefs"]), 30)
        self.assertTrue((run / "tasks/out/S7-comment-brief.json").is_file())

    def test_next_complete_and_watch_unbound_warning_and_2s_default(self):
        self.assertEqual(squad.WATCH_INTERVAL, 2.0)
        run = _make_base_run(BASE / "e5" / "watch_cmd", n_paras=6, mode="fast")
        _write(run / "tasks/index.json", {"schema": "dr-dr/taskbooks@1", "tasks": [
            {"task_id": "S4-a", "path": "tasks/S4-a.md", "output": "tasks/out/S4-a.json", "template": "s4_deep_review"},
            {"task_id": "S4-b", "path": "tasks/S4-b.md", "output": "tasks/out/S4-b.json", "template": "s4_deep_review"},
            {"task_id": "S4-c", "path": "tasks/S4-c.md", "output": "tasks/out/S4-c.json", "template": "s4_deep_review"},
        ]})
        for tid in ("S4-a", "S4-b", "S4-c"):
            (run / f"tasks/{tid}.md").write_text(f"# {tid}\n", encoding="utf-8")

        squad.next_step(run, scope="semantic", max_slots=2)
        # 只绑定了 S4-a，漏绑 S4-b → watch 立刻带 unbound_running 告警
        w = squad.watch(run, scope="semantic", timeout=0.1, interval=0.05, binds=["S4-a=run-1"])
        self.assertEqual(w.get("unbound_running"), ["S4-b"])

        # next --complete S4-a 一次完成收卷并认领 S4-c
        _write(run / "tasks/out/S4-a.json", {"task_id": "S4-a", "candidates": []})
        r = squad.next_step(run, scope="semantic", max_slots=2, complete_ids=["S4-a"])
        self.assertEqual(r.get("completed_before_next"), ["S4-a"])
        self.assertEqual([a["task_id"] for a in r["assignments"]], ["S4-c"])


class IncrementalRerunTests(unittest.TestCase):
    """E6：run.py 续跑增量复用未变上游，--force-rerun 可强制全量重算。"""

    def test_semantic_collect_reuses_extract_and_force_rerun_rebuilds(self):
        d = BASE / "e6"
        shutil.rmtree(d, ignore_errors=True)
        d.mkdir(parents=True)
        docx = d / "sample.docx"
        synth_report.make_docx(docx, *synth_report.SMALL)
        out = d / "run1"

        # 首轮全跑
        p1 = subprocess.run(
            [sys.executable, "-X", "utf8", str(ROOT / "scripts/run.py"), str(docx),
             "--out", str(out), "--mode", "fast", "--polish", "no", "--strong-articles", "no",
             "--packages", "core,hydro", "--open", "no", "--area", "甲水库", "--yes"],
            capture_output=True, text=True, encoding="utf-8",
        )
        self.assertEqual(p1.returncode, 0, p1.stdout + p1.stderr)
        doc_p = out / "extract" / "doc.json"
        mt1 = doc_p.stat().st_mtime_ns
        time.sleep(0.05)

        # 续跑 --semantic-collect：应复用 extract / deterministic / facts / calc / taskbooks
        p2 = subprocess.run(
            [sys.executable, "-X", "utf8", str(ROOT / "scripts/run.py"), str(docx),
             "--out", str(out), "--semantic-collect"],
            capture_output=True, text=True, encoding="utf-8",
        )
        self.assertEqual(p2.returncode, 0, p2.stdout + p2.stderr)
        self.assertEqual(doc_p.stat().st_mtime_ns, mt1)
        cfg2 = _read(out / "run_config.json")
        reused = set((cfg2.get("last_run") or {}).get("reused_steps") or [])
        self.assertTrue({"extract", "deterministic", "facts", "calc", "taskbooks"}.issubset(reused), reused)

        # --force-rerun：强制重抽，mtime 更新且无 reused_steps
        time.sleep(0.05)
        p3 = subprocess.run(
            [sys.executable, "-X", "utf8", str(ROOT / "scripts/run.py"), str(docx),
             "--out", str(out), "--semantic-collect", "--force-rerun"],
            capture_output=True, text=True, encoding="utf-8",
        )
        self.assertEqual(p3.returncode, 0, p3.stdout + p3.stderr)
        self.assertGreater(doc_p.stat().st_mtime_ns, mt1)
        cfg3 = _read(out / "run_config.json")
        self.assertFalse((cfg3.get("last_run") or {}).get("reused_steps"))


class P1PipelineEfficiencyTests(unittest.TestCase):
    """P1 算力与耗时优化单测：超大文档按正文并组 / S5 入口旁路低置信与窄化仲裁 / S6 跳过文内互证条目。"""

    def test_large_doc_switches_to_prose_grouping(self):
        # 模拟 2026 大纲量级：80 块、总正文 ~480KB、每块 ~30 段
        body_para = {"pid": "P0001", "text": "某流域防洪排涝工程特征参数说明。" * 8}
        blocks = [
            {"chapter_id": f"CH{i + 1:02d}", "json_bytes": 9000, "paragraph_count": 30,
             "heading_path": [f"第{(i // 10) + 1}章", f"节{i + 1}"],
             "paragraphs": [body_para] * 16, "tables": []}
            for i in range(80)
        ]
        groups = bt.group_blocks(blocks, slots=4)
        # 切换到正文并组后应压在 16–24 组（而非按 18KB JSON 切成 40 组）
        self.assertLessEqual(len(groups), 24)
        self.assertGreaterEqual(len(groups), 12)
        self.assertEqual([b["chapter_id"] for g in groups for b in g], [b["chapter_id"] for b in blocks])

    def test_s5_low_conf_bypass_narrow_arb_and_s6_internal_routing(self):
        import build_s5_packets as b5
        import build_s5_arbitration as b5a
        import build_s6_packets as b6
        import semantic_collect as sc

        run = _make_base_run(BASE / "p1_routing", n_paras=12, mode="fast")
        # 构造 5 类候选：
        # #0 低置信（0.60）：入口跳过 S5/S6，直接进 supplements
        # #1 B级文内双端矛盾 + S5 keep/downgrade：保守降级免仲裁，且跳过 S6 并升为 E3
        # #2 B级引用外部规范 SL 252-2017 + S5 keep/keep：必须进 S6
        # #3 A级 + S5 keep/downgrade：A 级仍需仲裁
        # #4 B级 + S5 keep/drop：涉及 drop 仍需仲裁
        cands = [
            {"pkg": "core", "req": "gram_003", "req_name": "通顺性", "sev": "C", "evi": "E4",
             "loc": "P0002", "quote": "第2段测试正文", "detail": "P0002 措辞可更简练", "suggest": "精简", "fix": "comment", "confidence": 0.60},
            {"pkg": "hydro", "req": "cons_002", "req_name": "正文数据一致性", "sev": "B", "evi": "E4",
             "loc": ["P0003", "P0004"], "quote": "第3段测试正文", "detail": "P0003 与 P0004 同一特征参数数值不一致",
             "suggest": "核对两段数值并统一", "fix": "comment", "confidence": 0.90},
            {"pkg": "hydro", "req": "ds_001", "req_name": "设计标准引用", "sev": "B", "evi": "E4",
             "loc": "P0005", "quote": "第5段测试正文", "detail": "P0005 引用的 SL 252-2017 条文与现行要求不符",
             "suggest": "按 SL 252-2017 核对", "fix": "comment", "confidence": 0.90},
            {"pkg": "hydro", "req": "cons_002", "req_name": "正文数据一致性", "sev": "A", "evi": "E4",
             "loc": ["P0006", "P0007"], "quote": "第6段测试正文", "detail": "P0006 与 P0007 洪峰流量矛盾",
             "suggest": "核对洪峰", "fix": "comment", "confidence": 0.95},
            {"pkg": "core", "req": "cons_001", "req_name": "前后说法一致性", "sev": "B", "evi": "E4",
             "loc": ["P0008", "P0009"], "quote": "第8段测试正文", "detail": "P0008 与 P0009 说法相反",
             "suggest": "统一说法", "fix": "comment", "confidence": 0.85},
        ]
        _write(run / "tasks/out/S4-demo.json", {"task_id": "S4-demo", "candidates": cands})

        with contextlib.redirect_stdout(io.StringIO()):
            s5_idx = b5.build(run, batch_size=32, min_confidence=0.7)
        self.assertEqual(s5_idx["skipped_low_confidence"], ["S4-demo#0"])
        self.assertEqual(s5_idx["batches"][0]["keys"], ["S4-demo#1", "S4-demo#2", "S4-demo#3", "S4-demo#4"])

        _write(run / "tasks/out/S5-pass1-b01.json", {"task_id": "S5-pass1-b01", "passes": {"pass1": [
            {"candidate_key": "S4-demo#1", "decision": "keep", "reason": "属实"},
            {"candidate_key": "S4-demo#2", "decision": "keep", "reason": "属实"},
            {"candidate_key": "S4-demo#3", "decision": "keep", "reason": "重大矛盾"},
            {"candidate_key": "S4-demo#4", "decision": "keep", "reason": "属实"},
        ]}})
        _write(run / "tasks/out/S5-pass2-b01.json", {"task_id": "S5-pass2-b01", "passes": {"pass2": [
            {"candidate_key": "S4-demo#1", "decision": "downgrade", "reason": "属实偏轻", "new_sev": "C",
             "restated_detail": "P0003 与 P0004 参数口径有细微差异"},
            {"candidate_key": "S4-demo#2", "decision": "keep", "reason": "属实"},
            {"candidate_key": "S4-demo#3", "decision": "downgrade", "reason": "偏重", "new_sev": "B"},
            {"candidate_key": "S4-demo#4", "decision": "drop", "reason": "不成立"},
        ]}})

        # 仲裁列表应只包含 #3（A 级）与 #4（涉及 drop）；#1（B 级 keep/downgrade）免仲裁！
        confs = b5a.conflicts(run)
        self.assertEqual([c["candidate_key"] for c in confs], ["S4-demo#3", "S4-demo#4"])
        with contextlib.redirect_stdout(io.StringIO()):
            arb_rec = b5a.build(run)
        self.assertEqual(arb_rec["auto_downgrade"], ["S4-demo#1"])

        # 写回仲裁结果：#3 keep，#4 drop
        _write(run / "tasks/out/S5-arb-b01.json", {"task_id": "S5-arb-b01", "arbitration": [
            {"candidate_key": "S4-demo#3", "decision": "keep", "reason": "确属 A 级矛盾"},
            {"candidate_key": "S4-demo#4", "decision": "drop", "reason": "经核实不成立"},
        ]})

        # S6 打包：#1 文内双端互证跳过 S6；#2（外部标准）和 #3（A 级）进入 S6
        with contextlib.redirect_stdout(io.StringIO()):
            s6_idx = b6.build(run, batch_size=24, min_confidence=0.7, skip_internal=True)
        self.assertEqual(s6_idx["skipped_internal_verified"], ["S4-demo#1"])
        self.assertEqual(s6_idx["batches"][0]["keys"], ["S4-demo#2", "S4-demo#3"])

        _write(run / "tasks/out/S6-verify-b01.json", {"task_id": "S6-verify-b01", "verified": [
            {"candidate_key": "S4-demo#2", "ok": True, "evi": "E2", "source": "SL 252-2017", "note": "核对通过"},
            {"candidate_key": "S4-demo#3", "ok": True, "evi": "E3", "source": "P0006/P0007", "note": "核对通过"},
        ]})

        with contextlib.redirect_stdout(io.StringIO()):
            rep = sc.collect(run, min_confidence=0.7)
        self.assertEqual(rep["counts"]["accepted"], 3)
        self.assertEqual(rep["counts"]["supplements"], 1)
        by_ck = {i["semantic"]["candidate_key"]: i for i in _read(run / "issues.json") if i.get("source") == "semantic"}
        # #1 经保守降级为 C、采用降级陈述、跳过 S6 但证据升级为 E3
        self.assertEqual(by_ck["S4-demo#1"]["sev"], "C")
        self.assertEqual(by_ck["S4-demo#1"]["detail"], "P0003 与 P0004 参数口径有细微差异")
        self.assertEqual(by_ck["S4-demo#1"]["semantic"]["s5"]["source"], "two_pass_conservative")
        self.assertEqual(by_ck["S4-demo#1"]["semantic"]["s6"]["state"], "skipped_internal")
        self.assertEqual(by_ck["S4-demo#1"]["evi"], "E3")
        # #0 直接进 supplements
        sups = _read(run / "supplements.json")
        self.assertEqual(sups[0]["candidate_key"], "S4-demo#0")
        self.assertEqual(sups[0]["s5"]["decision"], "skipped_low_conf")


if __name__ == "__main__":
    unittest.main()
