# -*- coding: utf-8 -*-
"""默认套件的隔离守卫。

默认单测（tests/test_*.py）只能把 `_run/_selftest/` 当临时目录，不得读任何历史运行目录
（如 `_run/anhui-rework`、`_run/qixing-rework`）。2026-12-24 之前 test_rework.py 直接读这两个目录，
在没有历史运行的机器上报 5 个“文件缺失”，分不清是环境缺件还是逻辑回退。必须用真实源稿的断言
在显式运行的 tests/integration_real.py 里；这里守住默认套件不再悄悄读回去。
"""
from __future__ import annotations

import re
import unittest
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
TESTS = ROOT / "tests"
# 形如 ROOT / "_run" / "anhui-rework"、Path("_run/qixing-rework")、"--run _run/x"（路径字符串）
PATTERNS = (
    re.compile(r"""["']_run["']\s*/\s*["']([^"']+)["']"""),
    re.compile(r"""["']_run/([^/'"\\]+)"""),
)


class DefaultSuiteIsolationTests(unittest.TestCase):
    def test_default_suite_only_uses_selftest_as_scratch(self):
        offenders = []
        for f in sorted(TESTS.glob("test_*.py")):
            if f.name == Path(__file__).name:
                continue                       # 守卫自己的文档和正则里就写着这些示例
            text = f.read_text(encoding="utf-8")
            for pat in PATTERNS:
                for m in pat.finditer(text):
                    if m.group(1) != "_selftest":
                        offenders.append(f"{f.name}: {m.group(0)}")
        self.assertEqual(
            offenders, [],
            "默认套件读了历史运行目录（这些断言应放到 tests/integration_real.py）：\n  " + "\n  ".join(offenders))

    def test_integration_suite_is_not_part_of_default_discovery(self):
        """真实源稿的断言只在显式运行的集成套件里；默认 discovery 的 test_*.py 不应 import 它。
        查的是 import 依赖，不是文字提及（文档里指引读者去看集成套件是应该的）。"""
        import ast
        offenders = []
        for f in sorted(TESTS.glob("test_*.py")):
            for node in ast.walk(ast.parse(f.read_text(encoding="utf-8"), filename=str(f))):
                names = ([a.name for a in node.names] if isinstance(node, ast.Import)
                         else [node.module or ""] if isinstance(node, ast.ImportFrom) else [])
                if any("integration_real" in n for n in names):
                    offenders.append(f"{f.name}:{node.lineno} import {names}")
        self.assertEqual(offenders, [], "默认套件不应 import 集成套件：\n  " + "\n  ".join(offenders))
        self.assertFalse((TESTS / "test_integration_real.py").exists())


if __name__ == "__main__":
    unittest.main()
