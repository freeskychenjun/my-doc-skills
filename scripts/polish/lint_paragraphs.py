# -*- coding: utf-8 -*-
"""薄封装：规则表只在 scripts/evidence/lint_paragraphs.py 维护一份。

迁移润色流水线时曾复制了一份，改规则要同步改两处；2026-12-19 代码审查（P2-10）
指出后改为从 evidence 目录加载，避免两份规则表漂移。
"""
import importlib.util
import os
import sys

_EVIDENCE_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                              "evidence", "lint_paragraphs.py")
_spec = importlib.util.spec_from_file_location("_evidence_lint_paragraphs", _EVIDENCE_FILE)
_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_mod)

AUTO_TYPO = _mod.AUTO_TYPO
LINT_TYPO = _mod.LINT_TYPO
TYPO_MAP = _mod.TYPO_MAP
REGEX_RULES = _mod.REGEX_RULES
AUTO_REGEX = _mod.AUTO_REGEX
auto_fix = _mod.auto_fix
lint = _mod.lint

if __name__ == "__main__":
    _mod.main()
