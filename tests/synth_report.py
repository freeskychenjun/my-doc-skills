# -*- coding: utf-8 -*-
"""合成小报告（.docx）：给默认单测造一份真实可抽取的源稿，不依赖任何真实报告。

    from synth_report import make_docx
    make_docx(path, paras, tables)

paras ：("h1"|"h2"|"h3"|"body", 文本) 的列表；
tables：(题注, 表头列表, 行列表) 的列表，题注写成表格前的一段正文。
只写调用方给的路径；不改任何既有文件。
"""
from __future__ import annotations

from pathlib import Path


def make_docx(path, paras, tables=()) -> Path:
    from docx import Document
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    d = Document()
    for kind, text in paras:
        if kind == "body":
            d.add_paragraph(text)
        else:
            d.add_heading(text, level=int(kind[1]))
    for caption, header, rows in tables:
        d.add_paragraph(caption)
        t = d.add_table(rows=1 + len(rows), cols=len(header))
        t.style = "Table Grid"
        for i, h in enumerate(header):
            t.cell(0, i).text = str(h)
        for r, row in enumerate(rows, 1):
            for i, c in enumerate(row):
                t.cell(r, i).text = str(c)
    d.save(str(path))
    return path


# 一份够跑通流水线的小报告：两级标题、正文里带可被规则命中的数值，一张特性表。
SMALL = (
    [("h1", "1 工程概况"),
     ("h2", "1.1 基本情况"),
     ("body", "甲水库正常蓄水位100m，总库容1200万m3，集雨面积12.5km2。"),
     ("body", "乙水库正常蓄水位105m，总库容800万m3。"),
     ("h1", "2 设计标准"),
     ("h2", "2.1 洪水标准"),
     ("body", "甲水库设计洪水标准为50年一遇，校核洪水标准为1000年一遇。"),
     ("h1", "3 结论"),
     ("body", "本报告对两座水库的特征参数进行了复核。")],
    [("表1 水库特征参数表", ["项目", "甲水库", "乙水库"],
      [["正常蓄水位", "100m", "105m"], ["总库容", "1200万m3", "800万m3"], ["集雨面积", "12.5km2", "9.8km2"]])],
)
