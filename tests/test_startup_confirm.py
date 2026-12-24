# -*- coding: utf-8 -*-
"""启动前确认护栏：非交互且未 --yes 时不静默按默认值开跑；mode 也必须在启动确认里问。

2026-12-24 起，确认还绑定到源稿和有效配置（优化方案 §2.2）：同一份报告从启动到回收沿用用户确认的选项，
换一份报告则不能沿用旧结论。函数级用例只测纯逻辑；端到端用例用 tests/synth_report.py 合成的小报告真跑 run.py。
"""
from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import io
import json
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))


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


def _cli(run, **kw):
    """按 run.py 真实的命令行默认值造命名空间（没给 = None / auto / ''），不手抄。"""
    ns = vars(run.build_parser().parse_args(["<docx>"]))       # 必填的位置参数给个占位
    ns.update(kw)
    return types.SimpleNamespace(**ns)


def _sha(p: Path) -> str:
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def _run_cli(args):
    return subprocess.run([sys.executable, "-X", "utf8", str(ROOT / "scripts" / "run.py"), *map(str, args)],
                          cwd=str(ROOT), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")


# 方案 §2.2 回归用例表首轮的配置：deep、润色关、强条开、core + reservoir、开放关、对象为甲水库
FIRST = ["--mode", "deep", "--polish", "no", "--strong-articles", "yes", "--packages", "core,reservoir",
         "--open", "no", "--area", "甲水库"]
CONFIG_FIELDS = ("mode", "polish", "strong_articles", "packages", "open", "open_tier", "open_writeback",
                 "fact_area", "golden", "legacy_findings", "artifacts_allow", "deep_baseline",
                 "semantic_min_confidence")
# 首轮跑完后 run_config.json 里的样子（函数级用例直接用这份，端到端用例另外真跑验证）
SRC = {"path": r"D:\报告\甲水库报告.docx", "sha256": "a" * 64, "size": 35820}
SAVED = {
    "config_version": 2, "docx": SRC["path"], "out": r"D:\运行\out", "confirmed": True,
    "source": {"path": SRC["path"], "sha256": SRC["sha256"], "size": SRC["size"], "bound_at": "2026-12-24T10:00:00"},
    "packages": ["core", "reservoir"], "mode": "deep", "polish": False, "strong_articles": True,
    "fact_area": "甲水库", "open": False, "open_tier": "fast", "open_writeback": False,
    "golden": "", "legacy_findings": "", "artifacts_allow": [], "artifacts_allow_source": "none",
    "deep_baseline": "", "semantic_min_confidence": 0.7,
}


def _values(**kw):
    """main() 里最终生效值的规范形态（与 SAVED 相同）。"""
    v = {k: SAVED[k] for k in CONFIG_FIELDS}
    v.update(kw)
    return v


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
        # 沿用的深度档作为交互提问的默认值（回车即沿用）；没给也没沿用 → 默认 fast；非交互直接按当前值
        with mock.patch("builtins.input", return_value="") as inp:
            self.assertEqual(run.resolve_mode(_args(mode="deep"), interactive=True), "deep")
            self.assertIn("[Y/n]", inp.call_args.args[0])
            self.assertEqual(run.resolve_mode(_args(mode=None), interactive=True), "fast")
            self.assertIn("[y/N]", inp.call_args.args[0])
        self.assertEqual(run.resolve_mode(_args(mode=None), interactive=False), "fast")

    def test_checklist_lists_every_item_with_defaults(self):
        run = self.cli
        text = run.startup_checklist(Path("R.docx"), Path("<out>/x"), _args(), ["core", "hydro"])
        for needle in ("[待确认]", "--mode", "--polish", "--strong-articles", "--packages",
                       "--open-tier", "默认", "fast", "deep"):
            self.assertIn(needle, text, needle)
        for not_asked in ("--open-writeback", "--area"):                  # 这两项不询问，不进确认清单
            self.assertNotIn(not_asked, text)

    def test_non_interactive_cli_exits_2_before_running_pipeline(self):
        # 方案 §2.2 用例表第 5 行：全新目录、非交互、未确认 → 沿用待确认清单与退出码 2，不创建流水线产物
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            docx = td / "假报告.docx"
            docx.write_bytes(b"not a real docx")
            out = td / "out"
            p = _run_cli([docx, "--out", out])
            self.assertEqual(p.returncode, 2, p.stdout[-2000:])
            self.assertIn("[待确认]", p.stdout)
            self.assertIn("--mode", p.stdout)
            self.assertFalse((out / "extract").exists())          # 没有执行流水线
            self.assertFalse(out.exists())                        # 目录都没建


class StartupConfigInheritTests(unittest.TestCase):
    """续跑时配置怎么定：纯函数，不读终端、不写盘。"""

    @classmethod
    def setUpClass(cls):
        cls.cli = _load_cli()

    def test_unspecified_and_explicit_default_are_different(self):
        run = self.cli
        blank = run.cli_values(_cli(run))
        self.assertIsNone(blank["mode"])                 # --mode 没给
        self.assertIsNone(blank["fact_area"])            # --area 没给
        self.assertIsNone(blank["polish"])               # --polish auto（没给）
        self.assertIsNone(blank["semantic_min_confidence"])
        explicit = run.cli_values(_cli(run, mode="fast", area="两湖", polish="yes", semantic_min_confidence=0.7))
        self.assertEqual(explicit["mode"], "fast")       # 显式选了默认值，是“给了”
        self.assertEqual(explicit["fact_area"], "两湖")
        self.assertEqual(explicit["polish"], "yes")
        self.assertEqual(explicit["semantic_min_confidence"], 0.7)

    def test_same_source_rerun_inherits_every_confirmed_field(self):
        # 方案 §2.2 用例表第 1 行：原稿、原目录只加 --semantic-collect → 逐字段与首轮一致，不出现“两湖”
        run = self.cli
        plan = run.plan_startup(_cli(run, semantic_collect=True), SAVED, SRC, ["core", "hydro"])
        self.assertEqual(plan["code"], "ok")
        self.assertTrue(plan["inherit"])
        cur = plan["cur"]
        self.assertEqual(cur["packages"], ["core", "reservoir"])      # 自动推荐的 hydro 不顶掉已确认的检查包
        for k, v in (("mode", "deep"), ("polish", False), ("strong_articles", True), ("open", False),
                     ("open_tier", "fast"), ("fact_area", "甲水库"),
                     ("golden", ""), ("legacy_findings", ""), ("artifacts_allow", []), ("deep_baseline", ""),
                     ("semantic_min_confidence", 0.7)):
            self.assertEqual(cur[k], v, k)
        self.assertIsNone(cur["open_writeback"])       # 开放审查关着时写回随之关闭，不需要沿用它
        self.assertNotIn("两湖", json.dumps(cur, ensure_ascii=False))
        # 显式传回与已确认相同的值：不算变化
        same = run.plan_startup(_cli(run, mode="deep", area="甲水库", open="no", packages="core,reservoir"),
                                SAVED, SRC, ["core", "hydro"])
        self.assertEqual(same["code"], "ok")
        self.assertEqual(run.config_changes(_values(), SAVED), {})

    def test_explicit_change_of_a_choice_is_reported_as_change(self):
        run = self.cli
        changes = run.config_changes(_values(mode="fast"), SAVED)
        self.assertEqual(changes, {"mode": ("deep", "fast")})
        text = run.config_diff_text(Path("out"), changes, Path(SRC["path"]))
        for needle in ("[待确认]", "校审深度 --mode", "deep", "fast", "--yes", "原封不动"):
            self.assertIn(needle, text, needle)
        # 回归输入与回收阈值也是已确认配置的一部分：显式改了同样先列差异
        self.assertEqual(list(run.config_changes(_values(semantic_min_confidence=0.6), SAVED)),
                         ["semantic_min_confidence"])
        self.assertEqual(list(run.config_changes(_values(golden="tests/golden/anhui"), SAVED)), ["golden"])
        # 两轮都关着开放审查时，档位与写回不算差异
        self.assertEqual(run.config_changes(_values(open_tier="deep", open_writeback=True), SAVED), {})

    def test_object_or_package_change_needs_a_new_directory(self):
        run = self.cli
        for field, new in (("fact_area", "乙水库"), ("packages", ["core", "hydro"])):
            changes = run.config_changes(_values(**{field: new}), SAVED)
            self.assertIn(field, changes)
            self.assertTrue(any(k in run.NEW_DIR_FIELDS for k in changes))
        text = run.new_dir_text(Path("out"), run.config_changes(_values(fact_area="乙水库"), SAVED), Path(SRC["path"]))
        for needle in ("[拒绝]", "事实卡对象名 --area", "甲水库", "乙水库", "新的运行目录"):
            self.assertIn(needle, text, needle)

    def test_changed_source_is_rejected_even_with_yes(self):
        # 方案 §2.2 用例表第 3 行：同路径换稿 / 同名异稿 → 阻止，--yes 也不能把旧任务当作新稿证据
        run = self.cli
        changed = dict(SRC, sha256="b" * 64)
        for a in (_cli(run), _cli(run, yes=True, semantic_collect=True), _cli(run, yes=True, adopt_source=True)):
            plan = run.plan_startup(a, SAVED, changed, ["core", "hydro"])
            self.assertEqual(plan["code"], "reject")
            self.assertIn("[拒绝]", plan["lines"])
            self.assertIn("同路径换稿", plan["lines"])
            self.assertIn("只想回收旧任务", plan["lines"])
        renamed = dict(SRC, path=r"D:\别的目录\甲水库报告.docx", sha256="b" * 64)
        plan = run.plan_startup(_cli(run, yes=True), SAVED, renamed, ["core", "hydro"])
        self.assertEqual(plan["code"], "reject")
        self.assertIn("同名异稿", plan["lines"])
        # 路径不同但内容摘要相同：是同一份源稿，照常续跑，只提示一句
        copied = dict(SRC, path=r"D:\别的目录\甲水库报告.docx")
        plan = run.plan_startup(_cli(run), SAVED, copied, ["core", "hydro"])
        self.assertEqual(plan["code"], "ok")
        self.assertTrue(any("内容摘要一致" in n for n in plan["notes"]), plan["notes"])

    def test_legacy_config_without_digest_is_rejected_unless_adopted(self):
        run = self.cli
        legacy = {"docx": SRC["path"], "out": r"D:\运行\out", "packages": ["core", "hydro"], "mode": "deep",
                  "polish": True, "strong_articles": False, "fact_area": "进贤县", "yes": True, "exit_code": 0}
        for old in (legacy, dict(legacy, config_version=2, source={"path": SRC["path"]}, confirmed=True)):
            plan = run.plan_startup(_cli(run, yes=True), old, SRC, ["core", "hydro"])
            self.assertEqual(plan["code"], "reject")
            self.assertIn("[拒绝]", plan["lines"])
            self.assertIn("升级前", plan["lines"])
            self.assertIn("--adopt-source", plan["lines"])
        # 明确登记当前源稿为原稿后才沿用，且沿用的是旧配置里真正跑过的值
        plan = run.plan_startup(_cli(run, yes=True, adopt_source=True), legacy, SRC, ["core", "hydro"])
        self.assertEqual(plan["code"], "ok")
        self.assertEqual(plan["cur"]["mode"], "deep")
        self.assertEqual(plan["cur"]["fact_area"], "进贤县")
        self.assertEqual(plan["cur"]["packages"], ["core", "hydro"])
        self.assertTrue(any("--adopt-source" in n for n in plan["notes"]), plan["notes"])

    def test_debug_switches_and_this_run_actions_are_not_inherited(self):
        run = self.cli
        plan = run.plan_startup(_cli(run, skip_gate=True, no_writeback=True, semantic_collect=True),
                                SAVED, SRC, ["core", "hydro"])
        self.assertEqual(set(plan["cur"]), set(run.CHOICE_FIELDS + run.INHERIT_FIELDS))   # 只有配置字段
        for k in ("skip_gate", "no_writeback", "semantic_collect", "yes", "adopt_source"):
            self.assertNotIn(k, plan["cur"])       # 首轮 --skip-gate 跑过的目录，配置里不会留下“跳过门禁”

    def test_new_directory_takes_defaults_not_recommendation_for_open_writeback(self):
        run = self.cli
        plan = run.plan_startup(_cli(run, yes=True), None, SRC, ["core", "hydro"])
        self.assertEqual(plan["code"], "ok")
        self.assertFalse(plan["inherit"])
        self.assertEqual(plan["cur"]["packages"], ["core", "hydro"])
        for k in run.CHOICE_FIELDS + ("fact_area", "golden", "legacy_findings", "artifacts_allow", "deep_baseline",
                                      "semantic_min_confidence", "open_writeback"):
            if k != "packages":
                self.assertIsNone(plan["cur"][k], k)      # 新目录：没给的就是没给，由默认值/交互询问决定
        # 首轮开放审查关着时，写回跟着为关并不是用户的选择：之后显式 --open yes，写回按默认开
        plan = run.plan_startup(_cli(run, open="yes"), SAVED, SRC, ["core", "hydro"])
        self.assertEqual(plan["cur"]["open"], "yes")
        self.assertIsNone(plan["cur"]["open_writeback"])


class StartupRerunEndToEndTests(unittest.TestCase):
    """用合成小报告真跑 run.py（方案 §2.2 回归用例表）。首轮只在类级跑一次，各用例拷一份再续跑。"""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.base = Path(cls.tmp.name)
        import synth_report
        cls.sr = synth_report                          # 模块引用：挂在类上的函数会变成绑定方法
        cls.src = synth_report.make_docx(cls.base / "src" / "甲水库报告.docx", *synth_report.SMALL)
        cls.first_out = cls.base / "first"
        p = _run_cli([cls.src, "--out", cls.first_out, *FIRST, "--yes"])
        # 合成稿只选 core + reservoir、不润色、只有几段：任务书不足 5 份，既有门禁的 taskbooks 项会 FAIL。
        # 这里只验证启动与配置，不断言门禁；流水线本身必须走完。
        if p.returncode not in (0, 1):
            raise AssertionError(f"首轮流水线没有跑完（退出码 {p.returncode}）：\n{p.stdout[-1500:]}")
        cls.first_cfg = json.loads((cls.first_out / "run_config.json").read_text(encoding="utf-8"))

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def setUp(self):
        self.out = self.base / self.id().rsplit(".", 1)[-1]
        shutil.copytree(self.first_out, self.out)

    def tearDown(self):
        shutil.rmtree(self.out, ignore_errors=True)

    def _rerun(self, *extra):
        return _run_cli([self.src, "--out", self.out, *extra])

    def _cfg(self):
        return json.loads((self.out / "run_config.json").read_text(encoding="utf-8"))

    def test_collect_only_rerun_keeps_first_round_choices(self):
        # 用例表第 1 行：原稿、原目录只加 --semantic-collect → 回收后逐字段与首轮一致，不新开 S8，不出现“两湖”
        self.assertFalse((self.out / "open").exists())
        p = self._rerun("--semantic-collect")                # 不带 --yes：已确认过的目录沿用确认
        self.assertIn(p.returncode, (0, 1), p.stdout[-1500:])
        cfg = self._cfg()
        for k in CONFIG_FIELDS:
            self.assertEqual(cfg[k], self.first_cfg[k], k)
        self.assertEqual(cfg["packages"], ["core", "reservoir"])
        self.assertEqual(cfg["mode"], "deep")
        self.assertFalse(cfg["polish"])
        self.assertFalse(cfg["open"])
        self.assertEqual(cfg["fact_area"], "甲水库")
        self.assertNotIn("两湖", json.dumps(cfg, ensure_ascii=False))
        self.assertFalse((self.out / "open").exists())        # 没有新开 S8
        self.assertEqual(cfg["last_run"]["semantic_collect"], True)
        self.assertEqual(cfg["history"], [])                  # 没有任何配置变化
        self.assertEqual(cfg["confirmed_source"], "prior")

    def test_explicit_mode_change_needs_confirmation_and_leaves_old_report(self):
        # 用例表第 2 行：首轮 deep，续跑显式传 fast → 列差异并返回 2，旧报告不变
        watched = ("校审报告.html", "校审报告.md", "gate/gate_report.json", "issues.json", "run_config.json")
        before = {rel: _sha(self.out / rel) for rel in watched}
        p = self._rerun("--mode", "fast")
        self.assertEqual(p.returncode, 2, p.stdout[-1500:])
        for needle in ("[待确认]", "校审深度 --mode", "deep", "fast", "--yes"):
            self.assertIn(needle, p.stdout, needle)
        self.assertFalse((self.out / "extract" / "doc.json.tmp").exists())
        for rel in watched:
            self.assertEqual(_sha(self.out / rel), before[rel], f"{rel} 被改动")
        # 用户确认后（--yes）才执行，变化记入 history
        p = self._rerun("--mode", "fast", "--yes")
        self.assertIn(p.returncode, (0, 1), p.stdout[-1500:])
        cfg = self._cfg()
        self.assertEqual(cfg["mode"], "fast")
        self.assertEqual(cfg["history"][-1]["changes"]["mode"], {"from": "deep", "to": "fast"})
        self.assertEqual(cfg["history"][-1]["by"], "yes")
        # 其余已确认的字段不受影响
        for k in CONFIG_FIELDS:
            if k != "mode":
                self.assertEqual(cfg[k], self.first_cfg[k], k)

    def test_replaced_source_at_same_path_is_blocked_even_with_yes(self):
        # 用例表第 3 行：同路径替换正文后再回收（含传 --yes）→ 阻止；旧 issues、门禁及 Word 文件内容摘要不变
        word = next(self.out.glob("*校审修订*.docx"))
        watched = ("issues.json", "gate/gate_report.json", "run_config.json", "校审报告.html")
        before = {rel: _sha(self.out / rel) for rel in watched}
        before_word = _sha(word)
        original = self.src.read_bytes()                   # 源稿是类级共享的：本用例改写后必须原样还原
        try:
            self.sr.make_docx(self.src, self.sr.SMALL[0] + [("body", "甲水库正常蓄水位改为98m，其余参数不变。")],
                              self.sr.SMALL[1])              # 同路径、正文不同            self.assertNotEqual(self._cfg()["source"]["sha256"], _sha(self.src))
            for extra in (("--semantic-collect",), ("--semantic-collect", "--yes")):
                p = self._rerun(*extra)
                self.assertEqual(p.returncode, 3, p.stdout[-1500:])
                self.assertIn("[拒绝]", p.stdout)
                self.assertIn("同路径换稿", p.stdout)
                self.assertIn("只想回收旧任务", p.stdout)
            for rel in watched:
                self.assertEqual(_sha(self.out / rel), before[rel], f"{rel} 被改动")
            self.assertEqual(_sha(word), before_word)
            self.assertFalse((self.out / "run_config.json.tmp").exists())
            # 同名异稿放到别的路径也一样被阻止
            other = self.sr.make_docx(self.base / "别处" / self.src.name, self.sr.SMALL[0], self.sr.SMALL[1])
            p = _run_cli([other, "--out", self.out, "--yes"])
            self.assertEqual(p.returncode, 3, p.stdout[-1500:])
            self.assertIn("同名异稿", p.stdout)
            # 换了稿子要换新的运行目录
            p = _run_cli([self.src, "--out", self.base / "out-v2", *FIRST, "--yes"])
            self.assertIn(p.returncode, (0, 1), p.stdout[-1500:])
            self.assertEqual(json.loads((self.base / "out-v2" / "run_config.json").read_text(encoding="utf-8"))
                             ["source"]["sha256"], _sha(self.src))
        finally:
            self.src.write_bytes(original)

    def test_invalid_package_or_missing_regression_input_leaves_old_results(self):
        # 用例表第 4 行：输入无效检查包或不存在的回归目录 → 参数报错，原门禁和终检文件仍在
        gate, verify = self.out / "gate" / "gate_report.json", self.out / "writeback" / "verify_report.json"
        self.assertTrue(gate.is_file() and verify.is_file())
        before = (_sha(gate), _sha(verify), _sha(self.out / "run_config.json"))
        for extra in (("--packages", "core,no-such-pkg", "--yes"),
                      ("--golden", "tests/golden/no-such-golden", "--yes"),
                      ("--legacy-findings", "tests/golden/no-such-findings.json", "--yes"),
                      ("--deep-baseline", "tests/golden/no-such-baseline.json", "--yes"),
                      ("--semantic-min-confidence", "1.5", "--yes")):
            with self.subTest(extra=extra):
                p = self._rerun(*extra)
                self.assertEqual(p.returncode, 2, p.stdout[-800:])       # argparse 参数报错
                self.assertIn("error:", p.stdout)
                self.assertEqual((_sha(gate), _sha(verify), _sha(self.out / "run_config.json")), before)

    def test_object_change_requires_new_directory(self):
        before = _sha(self.out / "run_config.json")
        p = self._rerun("--area", "乙水库", "--yes")
        self.assertEqual(p.returncode, 3, p.stdout[-1500:])
        self.assertIn("[拒绝]", p.stdout)
        self.assertIn("事实卡对象名 --area", p.stdout)
        self.assertEqual(_sha(self.out / "run_config.json"), before)

    def test_debug_switch_applies_to_this_run_only(self):
        # 首轮正常跑了门禁；这次 --skip-gate 只对本次生效：旧门禁报告被清掉且不重生成，下次不带它照常再跑
        self.assertTrue((self.out / "gate" / "gate_report.json").is_file())
        p = self._rerun("--skip-gate")
        self.assertIn(p.returncode, (0, 1), p.stdout[-1500:])
        self.assertFalse((self.out / "gate" / "gate_report.json").exists())
        self.assertTrue(self._cfg()["last_run"]["skip_gate"])
        p = self._rerun()
        self.assertIn(p.returncode, (0, 1), p.stdout[-1500:])
        self.assertTrue((self.out / "gate" / "gate_report.json").is_file())
        self.assertFalse(self._cfg()["last_run"]["skip_gate"])

    def test_status_is_recorded_and_updated_atomically(self):
        cfg = self.first_cfg
        self.assertEqual(cfg["config_version"], 2)
        self.assertEqual(cfg["source"]["sha256"], _sha(self.src))
        self.assertEqual(cfg["source"]["path"], str(self.src.resolve()))
        self.assertEqual(cfg["status"], "finished")
        self.assertIn(cfg["exit_code"], (0, 1))
        self.assertFalse((self.first_out / "run_config.json.tmp").exists())
        # 续跑：开始时间更新、结束时间晚于开始时间，旧的结束时间与退出码不会原样留下来
        old = (cfg["started_at"], cfg["finished_at"], cfg["exit_code"])
        p = self._rerun("--skip-gate")
        self.assertEqual(p.returncode, 0, p.stdout[-1500:])      # --skip-gate 时退出码只取决于流水线各步
        cfg2 = self._cfg()
        self.assertGreaterEqual(cfg2["finished_at"], cfg2["started_at"])
        self.assertNotEqual(cfg2["finished_at"], old[1])
        self.assertEqual(cfg2["exit_code"], 0)

    def test_legacy_directory_is_adopted_only_on_request(self):
        # 升级前建的目录（配置里没有源稿摘要）：默认拒绝；--adopt-source 后沿用旧配置并留底旧配置
        cfg_path = self.out / "run_config.json"
        legacy = {k: v for k, v in self.first_cfg.items()
                  if k not in ("config_version", "source", "confirmed", "confirmed_source", "history", "last_run", "status")}
        cfg_path.write_text(json.dumps(legacy, ensure_ascii=False, indent=1), encoding="utf-8")
        p = self._rerun("--semantic-collect", "--yes")
        self.assertEqual(p.returncode, 3, p.stdout[-1500:])
        self.assertIn("升级前", p.stdout)
        p = self._rerun("--semantic-collect", "--yes", "--adopt-source")
        self.assertIn(p.returncode, (0, 1), p.stdout[-1500:])
        cfg = self._cfg()
        self.assertEqual(cfg["config_version"], 2)
        self.assertEqual(cfg["source"]["sha256"], _sha(self.src))
        for k in CONFIG_FIELDS:
            self.assertEqual(cfg[k], self.first_cfg[k], k)
        self.assertEqual(cfg["confirmed_source"], "adopted")
        self.assertEqual(json.loads((self.out / "run_config.pre-v2.json").read_text(encoding="utf-8")), legacy)
        self.assertIn("--adopt-source", (self.out / "run.log").read_text(encoding="utf-8"))


class StartupInProcessTests(unittest.TestCase):
    """在进程内调用 main()：拒绝路径不启动任何子进程、不写盘。"""

    @classmethod
    def setUpClass(cls):
        cls.cli = _load_cli()

    def _main(self, argv):
        buf = io.StringIO()
        with mock.patch.object(self.cli, "stdin_is_tty", return_value=False), contextlib.redirect_stdout(buf):
            code = self.cli.main([str(x) for x in argv])
        return code, buf.getvalue()

    def test_rejections_happen_before_any_pipeline_step(self):
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            from synth_report import SMALL, make_docx
            src = make_docx(td / "甲水库报告.docx", *SMALL)
            out = td / "out"
            code, text = self._main([src, "--out", out, *FIRST, "--yes"])
            self.assertIn(code, (0, 1), text[-800:])
            snapshot = {p.relative_to(out).as_posix(): _sha(p) for p in out.rglob("*") if p.is_file()}
            make_docx(src, SMALL[0] + [("body", "加了一段，内容变了。")], SMALL[1])
            with mock.patch.object(self.cli, "Runner", side_effect=AssertionError("被拒绝的启动不应执行流水线")):
                code, text = self._main([src, "--out", out, "--semantic-collect", "--yes"])
            self.assertEqual(code, 3)
            self.assertIn("[拒绝]", text)
            # 运行目录里一个字节都没动，也没有多出文件
            after = {p.relative_to(out).as_posix(): _sha(p) for p in out.rglob("*") if p.is_file()}
            self.assertEqual(after, snapshot)

    def test_unknown_package_and_bad_threshold_do_not_touch_the_directory(self):
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            from synth_report import SMALL, make_docx
            src = make_docx(td / "甲水库报告.docx", *SMALL)
            out = td / "out"
            cases = [(["--packages", "core,nope", "--yes"], "未知检查包"),
                     (["--golden", "tests/golden/nope", "--yes"], "golden 目录不存在"),
                     (["--legacy-findings", "tests/golden/nope.json", "--yes"], "--legacy-findings 不存在"),
                     (["--deep-baseline", "tests/golden/nope.json", "--yes"], "deep-baseline 不存在"),
                     (["--semantic-min-confidence", "2", "--yes"], "0～1")]
            with mock.patch.object(self.cli, "Runner", side_effect=AssertionError("参数报错不应执行流水线")):
                for argv, needle in cases:
                    with self.subTest(argv=argv):
                        buf = io.StringIO()
                        with contextlib.redirect_stderr(buf), self.assertRaises(SystemExit) as cm:
                            self._main([src, "--out", out, *argv])
                        self.assertEqual(cm.exception.code, 2)          # argparse 参数报错
                        self.assertIn(needle, buf.getvalue())
            self.assertFalse(out.exists())                  # 全新目录被拒绝时连目录都不建


if __name__ == "__main__":
    unittest.main()
