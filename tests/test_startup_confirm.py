# -*- coding: utf-8 -*-
"""启动前确认护栏：非交互且未 --yes 时不静默按默认值开跑；mode 也必须在启动确认里问。"""
from __future__ import annotations

import importlib.util
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]


def _load_cli():
    spec = importlib.util.spec_from_file_location("dr_run_startup_confirm", ROOT / "scripts" / "run.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _args(**kw):
    base = {"yes": False, "mode": "fast", "polish": "auto", "strong_articles": "auto",
            "packages": "", "open": "auto", "open_tier": "auto", "open_writeback": "auto",
            "area": "两湖"}
    base.update(kw)
    return types.SimpleNamespace(**base)


class StartupConfirmGuardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cli = _load_cli()

    def test_non_interactive_without_yes_needs_confirmation(self):
        run = self.cli
        self.assertTrue(run.needs_startup_confirmation(_args(), interactive=False, saved_cfg={}))
        self.assertTrue(run.needs_startup_confirmation(_args(), interactive=False, saved_cfg={"packages": ["core"]}))

    def test_interactive_yes_and_confirmed_dir_pass(self):
        run = self.cli
        self.assertFalse(run.needs_startup_confirmation(_args(), interactive=True, saved_cfg={}))
        self.assertFalse(run.needs_startup_confirmation(_args(yes=True), interactive=False, saved_cfg={}))
        self.assertFalse(run.needs_startup_confirmation(_args(), interactive=False, saved_cfg={"confirmed": True}))

    def test_mode_is_asked_at_startup(self):
        run = self.cli
        with mock.patch("builtins.input", return_value="y") as inp:
            self.assertEqual(run.resolve_mode(_args(), interactive=True), "deep")
        self.assertEqual(inp.call_args.args[0], "0. 是否用整章深度档（--mode deep，按二/三级标题切整章出任务书）？ [y/N] ：")
        with mock.patch("builtins.input", return_value=""):
            self.assertEqual(run.resolve_mode(_args(), interactive=True), "fast")
        with mock.patch("builtins.input", return_value="y"):
            self.assertEqual(run.resolve_mode(_args(mode="deep"), interactive=True), "deep")
        with mock.patch("builtins.input", side_effect=AssertionError("非交互不应提问")):
            self.assertEqual(run.resolve_mode(_args(mode="deep"), interactive=False), "deep")

    def test_checklist_lists_every_item_with_defaults(self):
        run = self.cli
        text = run.startup_checklist(Path("R.docx"), Path("<out>/x"), _args(), ["core", "hydro"])
        for needle in ("[待确认]", "--mode", "--polish", "--strong-articles", "--packages",
                       "--open-tier", "默认", "fast", "deep"):
            self.assertIn(needle, text, needle)
        for not_asked in ("--open-writeback", "--area"):                  # 这两项不询问，不进确认清单
            self.assertNotIn(not_asked, text)

    def test_non_interactive_cli_exits_2_before_running_pipeline(self):
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            docx = td / "假报告.docx"
            docx.write_bytes(b"not a real docx")
            out = td / "out"
            p = subprocess.run([sys.executable, "-X", "utf8", str(ROOT / "scripts" / "run.py"),
                                str(docx), "--out", str(out)],
                               cwd=str(ROOT), stdin=subprocess.DEVNULL,
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                               text=True, encoding="utf-8", errors="replace")
            self.assertEqual(p.returncode, 2, p.stdout[-2000:])
            self.assertIn("[待确认]", p.stdout)
            self.assertIn("--mode", p.stdout)
            self.assertFalse((out / "extract").exists())          # 没有执行流水线


if __name__ == "__main__":
    unittest.main()
