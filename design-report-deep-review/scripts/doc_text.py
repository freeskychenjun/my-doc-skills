# -*- coding: utf-8 -*-
"""doc_text.py — 文档模型检索文本的唯一口径。

回收器（semantic_collect）与质量门禁（quality_gate）必须用同一套归一化与
表格拼接，否则一条真实表格引文可能「回收器能找到、门禁找不到」。

表格检索文本 = 题注 + 每行单元格原文以 " | " 连接；不再另拼可能截断的
header，也不把相邻单元格无分隔地粘在一起。
"""
from __future__ import annotations

import re

SUPSUB = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹₀₁₂₃₄₅₆₇₈₉", "01234567890123456789")
WS_RE = re.compile(r"\s+")


def norm_frag(s):
    """去空白并归一上下标；只用于比对，不改写原文。"""
    return WS_RE.sub("", str(s or "")).translate(SUPSUB)


def table_hay(table):
    """一张表的可比对文本：题注 + 每行 ``" | ".join(cells)``。"""
    if not isinstance(table, dict):
        return ""
    parts = [str(table.get("caption") or "")]
    grid = table.get("grid") or []
    if isinstance(grid, list):
        for row in grid:
            if isinstance(row, (list, tuple)):
                parts.append(" | ".join("" if c is None else str(c) for c in row))
            else:
                parts.append(str(row))
    else:
        parts.append(str(grid))
    return norm_frag("\n".join(parts))


def doc_hay(doc):
    """整篇文档模型的可检索正文（段落 + 各表 table_hay）。"""
    doc = doc if isinstance(doc, dict) else {}
    parts = [str(p.get("text") or "") for p in (doc.get("paragraphs") or []) if isinstance(p, dict)]
    parts.extend(table_hay(t) for t in (doc.get("tables") or []))
    return norm_frag("\n".join(parts))


IN_TABLE_CAPTION = re.compile(r"^\s*(附表|表)\s*(\d+(?:\.\d+)+)")


def table_caption(table):
    """一张表有效的 (题名, 表号)。
    表题写在表格首行（跨列合并的单元格里）时，抽取会把上一张表的题名挂到这张表上——进贤 19 张表里 4 张如此：
    “表5.5.1 各站设计灌溉流量成果表”被标成“3.7.3 …排涝设计水位成果表”，正文“见表5.5.1”按表号找不到表，
    读的人可能据此报“引用的表不存在”。首行只有一个非空格、且形如“表5.5.1 ××”的，以它为准。"""
    grid = (table or {}).get("grid") or []
    if grid and isinstance(grid[0], (list, tuple)):
        cells = [str(c).strip() for c in grid[0] if c is not None and str(c).strip()]
        if len(cells) == 1:
            m = IN_TABLE_CAPTION.match(cells[0])
            if m:
                return cells[0], m.group(2)
    return str((table or {}).get("caption") or ""), str((table or {}).get("caption_num") or "")
