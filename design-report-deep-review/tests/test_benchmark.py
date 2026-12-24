# -*- coding: utf-8 -*-
"""人工标注基准计分脚本的单元测试（合成运行目录，不读真实 _run）。"""
import json
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "benchmark"))
import score  # noqa: E402


def _clip(cid, expected, locs, kw, category="multi_reservoir", status="confirmed"):
    return {
        "id": cid, "category": category, "report": "synthetic",
        "object": "甲", "indicator": kw, "condition": "",
        "locs": locs, "label": "x", "expected": expected,
        "allow_auto_revise": False, "match_sources": ["facts"],
        "match_keywords": [kw], "review_status": status,
    }


def _write(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False)


class BenchmarkScoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="bench_")
        self.run_dir = os.path.join(self.tmp, "synthetic")
        issues = [
            {"id": "I0001", "source": "facts", "req": "fact_consistency", "req_name": "跨章事实卡一致性·设计洪水位",
             "loc": ["P0001", "P0002"], "fix": "comment", "sev": "B", "detail": "设计洪水位出现2种取值"},
            {"id": "I0002", "source": "facts", "req": "fact_consistency", "req_name": "跨章事实卡一致性·校核洪水位",
             "loc": ["P0003"], "fix": "revise", "sev": "B", "detail": "校核洪水位出现2种取值"},
            {"id": "I0003", "source": "facts", "req": "fact_consistency", "req_name": "跨章事实卡一致性·人口",
             "loc": ["P0004"], "fix": "comment", "sev": "B", "detail": "人口出现3种取值"},
            {"id": "I0009", "source": "semantic", "req": "x", "loc": ["P0001"], "fix": "comment",
             "detail": "别的问题顺带提到设计洪水位"},
        ]
        _write(os.path.join(self.run_dir, "issues.json"), issues)
        _write(os.path.join(self.run_dir, "facts", "fact_attribution.json"), {
            "pending": [{"field": "总库容", "loc": "T001", "reason": "表格列为工况"}]})
        _write(os.path.join(self.run_dir, "writeback", "rewrites.json"), [
            {"id": "I0002", "paraIndex": 2, "original": "a", "newText": "b"},
            {"id": "POL-1", "paraIndex": 3, "original": "c", "newText": "d"},
        ])
        _write(os.path.join(self.run_dir, "run_config.json"), {
            "started_at": "2026-12-24T10:00:00", "finished_at": "2026-12-24T10:01:30"})
        _write(os.path.join(self.run_dir, "tasks", "squad", "board.json"), {
            "tasks": {
                "S4-a": {"state": "complete", "attempts": 3},
                "S4-b": {"state": "failed", "attempts": 1},
            }})
        self.clips = [
            _clip("C1", "flag_conflict", ["P0001", "P0002"], "设计洪水位"),
            _clip("C2", "no_conflict", ["P0003"], "校核洪水位"),
            _clip("C3", "no_conflict", ["P0004"], "人口", category="drainage"),
            _clip("C4", "pending_verify", ["T001"], "总库容", category="single_reservoir"),
        ]

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_metrics(self):
        rep = score.score_run(self.run_dir, self.clips)
        m = rep["metrics"]
        self.assertEqual(m["accuracy"]["hits"], 1)
        self.assertEqual(m["accuracy"]["submitted_scoped"], 3)  # I0001, I0002, I0003；语义 I0009 不匹配 match_sources
        self.assertAlmostEqual(m["accuracy"]["value"], 1 / 3, places=3)
        self.assertEqual(m["recall"]["expected_flagged"], 1)
        self.assertAlmostEqual(m["recall"]["value"], 1.0)
        self.assertEqual(m["wrong_auto_revisions"]["count"], 1)
        self.assertEqual(m["wrong_auto_revisions"]["rewrite_issue_ids"], ["I0002"])
        self.assertEqual(m["cross_object_false_positives"]["count"], 2)
        self.assertEqual(m["cross_object_false_positives"]["by_category"], {"multi_reservoir": 1, "drainage": 1})
        self.assertEqual(m["pending_verifications"]["total_in_run"], 1)
        self.assertEqual(m["pending_verifications"]["in_scope"], 1)
        self.assertEqual(m["evidence_insufficient"][0]["status"], "pending_verification")
        t = m["timing_rework"]
        self.assertEqual(t["last_run_seconds"], 90.0)
        self.assertEqual(t["task_retries"], 2)
        self.assertEqual(t["failed_tasks"], 1)

    def test_matching_requires_loc_and_source(self):
        # 同关键词但位置不在片段内、或来源不是 facts 的，都不算命中
        hits = [it for it in score._issues(self.run_dir) if score._match_label(it, self.clips[0])]
        self.assertEqual([it["id"] for it in hits], ["I0001"])

    def test_zero_denominators_are_na(self):
        empty_dir = os.path.join(self.tmp, "empty")
        _write(os.path.join(empty_dir, "issues.json"), [])
        rep = score.score_run(empty_dir, [self.clips[0]])
        m = rep["metrics"]
        self.assertIsNone(m["accuracy"]["value"])
        self.assertEqual(m["recall"]["value"], 0.0)
        rep2 = score.score_run(empty_dir, [self.clips[1]])
        self.assertIsNone(rep2["metrics"]["recall"]["value"])
        self.assertIsNone(rep2["metrics"]["accuracy"]["value"])

    def test_cli_filters_drafts_until_include_draft(self):
        clips_file = os.path.join(self.tmp, "clips.json")
        draft = dict(self.clips[0], review_status="draft")
        _write(clips_file, {"clips": [draft]})
        self.assertEqual(score._filter_clips([draft], "synthetic", False), [])
        self.assertEqual(len(score._filter_clips([draft], "synthetic", True)), 1)
        import io
        from contextlib import redirect_stdout
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = score.main(["--labels", clips_file, "--run", self.run_dir, "--json"])
        self.assertEqual(rc, 0)
        out = json.loads(buf.getvalue())
        self.assertEqual(out["reports"][0]["clips_used"], 0)  # 默认不计草稿

    def test_cli_json_output(self):
        clips_file = os.path.join(self.tmp, "clips.json")
        _write(clips_file, {"clips": self.clips})
        import io
        from contextlib import redirect_stdout
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = score.main(["--labels", clips_file, "--run", self.run_dir, "--json"])
        self.assertEqual(rc, 0)
        out = json.loads(buf.getvalue())
        self.assertEqual(out["reports"][0]["run"], "synthetic")
        self.assertFalse(out["reports"][0]["draft"])


if __name__ == "__main__":
    unittest.main()
