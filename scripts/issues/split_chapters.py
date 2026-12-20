#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""split_chapters.py — deep 档章节切分（返工 P1.3）。

目标（返工要求，2026-12-19）：
  * 按二级标题切；某块超限时再按三级（必要时更细的标题）切；
  * 单块 <= 400 段，且序列化后的章节 JSON <= 120 KB（122880 字节）；
  * 仍然超限时按段落边界硬切，并同样保证两个上限；
  * 段落不重不漏，表格按 para_idx_before 归入包含该锚点的块。

本模块只做确定性的切分，不生成任务书、不抽取语义结论。
build_taskbooks.py 调用 split_document() 后把每块写成 tasks/chapters/CHxx.json。
"""
from __future__ import annotations

import json
import re
from typing import Dict, List, Tuple

MAX_PARAS = 400
MAX_BYTES = 120 * 1024  # 122880

_PARA_KEEP = ("pid", "kind", "text", "page", "heading_level")
TOP_RE = re.compile(r"^\d{1,2}[\s\u3000]+\S.{0,29}$")
TEXT_HEAD_RE = re.compile(r"^\s*(\d+(?:\.\d+){1,5})[\s\u3000]+(.+?)\s*$")


def _find_top_chapters(doc: dict):
    """与 build_taskbooks.find_chapters 等价的一级章定位（避免反向 import）。"""
    ps = doc.get("paragraphs", [])
    styled = [i for i, p in enumerate(ps)
              if p.get("kind") == "heading" and p.get("heading_level") == 1]
    # 有样式化的一级标题时，只在其后接受“3  水文”这类正文式章标题；
    # 这样能跳过七星样例目录区里的“1 概述\t1”等目录行。
    min_start = styled[0] if styled else 0
    starts = []
    for i, p in enumerate(ps):
        t = (p.get("text") or "").strip()
        if not t:
            continue
        is_top = (p.get("kind") == "heading" and p.get("heading_level") == 1)
        if (not is_top and i >= min_start and p.get("kind") == "body"
                and "\t" not in t and TOP_RE.match(t) and len(t) <= 40):
            if not re.search(r"[。；，、：:]", t) and re.search(r"[\u4e00-\u9fff]", t):
                is_top = True
        if is_top:
            starts.append(i)
    if not starts:
        starts = [0]
    if starts[0] != 0:
        starts = [0] + starts
    starts = sorted(set(starts))
    chapters = []
    for k, st in enumerate(starts):
        en = starts[k + 1] if k + 1 < len(starts) else len(ps)
        title = (ps[st].get("text") or f"第{k + 1}章").strip()
        chapters.append((title, st, en))
    return chapters


def _shrink_para(p: dict) -> dict:
    return {kk: p.get(kk) for kk in _PARA_KEEP if p.get(kk) not in (None, "")}


def _shrink_table(t: dict) -> dict:
    return {"tid": t.get("tid"), "caption": t.get("caption"),
            "caption_num": t.get("caption_num"), "para_idx_before": t.get("para_idx_before")}


class _Ctx:
    def __init__(self, doc: dict):
        self.ps = doc.get("paragraphs", []) or []
        self.tables = doc.get("tables", []) or []
        self.pid2ix = {p.get("pid"): i for i, p in enumerate(self.ps)}
        self.table_ix = []
        for t in self.tables:
            ix = self.pid2ix.get(t.get("para_idx_before"))
            if ix is not None:
                self.table_ix.append(ix)
            else:
                self.table_ix.append(-1)
        self._fit_cache: Dict[Tuple[int, int], bool] = {}

    def build(self, st: int, en: int, title: str = "", heading_path=None,
              role: str = "", extra: dict | None = None) -> dict:
        seg = self.ps[st:en]
        body = {
            "paragraphs": [_shrink_para(p) for p in seg],
            "tables": [_shrink_table(self.tables[i]) for i, ix in enumerate(self.table_ix)
                       if st <= ix < en],
        }
        d = dict(extra or {})
        d.update({
            "title": title,
            "heading_path": list(heading_path or [title]),
            "role": role,
            "split_part": (extra or {}).get("split_part", 1),
            "range": [seg[0].get("pid") if seg else "", self.ps[en - 1].get("pid") if en > st else ""],
            "paragraph_count": len(seg),
            "paragraph_range": [st, en],
            "byte_limit": MAX_BYTES,
            "paragraph_limit": MAX_PARAS,
        })
        d["paragraphs"] = body["paragraphs"]
        d["tables"] = body["tables"]
        return d

    def json_bytes(self, d: dict) -> int:
        # 与 build_taskbooks.dump 的写入方式保持一致（indent=1, ensure_ascii=False）
        return len(json.dumps(d, ensure_ascii=False, indent=1).encode("utf-8"))

    def fits(self, st: int, en: int) -> bool:
        if st >= en or en - st > MAX_PARAS:
            return False
        key = (st, en)
        if key in self._fit_cache:
            return self._fit_cache[key]
        # 先粗算段落数，再完整构造（含表格）量字节
        d = self.build(st, en)
        ok = self.json_bytes(d) <= MAX_BYTES
        self._fit_cache[key] = ok
        return ok


def _text_heading_level(p: dict):
    """样式缺失时识别“5.1 涝区概况 / 5.1.1 基本情况”这类编号标题。

    安徽两湖源文档的“5 建设规模”一章把 5.1/5.1.1/… 都排成了正文样式，
    只认 style 会在该章退化成按 400 段硬切（本次返工的触发点）。
    """
    if p.get("kind") not in ("body", "heading"):
        return None
    t = (p.get("text") or "").strip()
    if (not t or len(t) > 60 or "\t" in t
            or re.search(r"[。；，、：:]", t) or re.search(r"\s+\d{1,3}$", t)):
        return None
    m = TEXT_HEAD_RE.match(t)
    if not m or not re.search(r"[\u4e00-\u9fff]", m.group(2)):
        return None
    return len(m.group(1).split("."))


def _heading_positions(ps: List[dict], st: int, en: int, level: int) -> List[int]:
    out = []
    for i in range(st, en):
        p = ps[i]
        if p.get("kind") == "heading" and p.get("heading_level") == level:
            out.append(i)
        elif _text_heading_level(p) == level:
            out.append(i)
    return out


def _units_at(ps: List[dict], st: int, en: int, level: int) -> List[Tuple[int, int]]:
    """按给定标题级别切成若干连续区间；区间包含标题段本身。"""
    pos = [i for i in _heading_positions(ps, st, en, level) if i > st]
    if not pos:
        return [(st, en)]
    bounds = [st] + pos + [en]
    return [(bounds[k], bounds[k + 1]) for k in range(len(bounds) - 1)]


def _title_for(ctx: _Ctx, st: int, en: int, parent_path: List[str], role: str, part: int, kinds: List[str]) -> str:
    ps = ctx.ps
    first = ps[st] if st < len(ps) else {}
    t = (first.get("text") or "").strip()
    if first.get("kind") == "heading" and t:
        base = t
    else:
        base = (parent_path[-1] if parent_path else "章节") + "（章首）"
    if role == "hard-split":
        base = f"{base} · 续{part}"
    elif role == "h2":
        base = base
    elif role == "h3":
        base = base
    return base[:160]


def split_document(doc: dict, max_paras: int = MAX_PARAS, max_bytes: int = MAX_BYTES) -> List[dict]:
    """返回切好的章节块列表（按原文档顺序）。每块含 paragraphs/tables/heading_path 等。"""
    global MAX_PARAS, MAX_BYTES
    old = (MAX_PARAS, MAX_BYTES)
    MAX_PARAS, MAX_BYTES = int(max_paras), int(max_bytes)
    try:
        ctx = _Ctx(doc)
        ps = ctx.ps
        n = len(ps)
        if n == 0:
            return []

        # 顶层章（一级标题；兼容正文“N 标题”的形式）。切分逻辑与旧 find_chapters 等价。
        tops = _find_top_chapters(doc)
        blocks: List[dict] = []

        def add_block(st: int, en: int, title: str, path: List[str], role: str,
                      extra: dict | None = None):
            if st >= en:
                return
            d = ctx.build(st, en, title=title, heading_path=path, role=role, extra=extra or {})
            blocks.append(d)

        def split_hard(st: int, en: int, title: str, path: List[str]):
            part = 0
            cur = st
            while cur < en:
                part += 1
                # 最大的 end（<= cur+max_paras）满足字节上限
                lo, hi = cur + 1, min(en, cur + MAX_PARAS)
                best = lo
                # 先查上限是否可行；二分找最大可行端
                if not ctx.fits(cur, hi):
                    a, b = lo, hi
                    best = cur + 1
                    while a <= b:
                        mid = (a + b) // 2
                        if ctx.fits(cur, mid):
                            best = mid
                            a = mid + 1
                        else:
                            b = mid - 1
                else:
                    best = hi
                if best <= cur:
                    best = cur + 1  # 单个超长段落兜底，由门禁/质检标出
                seg_title = title if part == 1 else f"{title} · 续{part}"
                add_block(cur, best, seg_title, path, "hard-split", {"split_part": part,
                                                                     "oversize_single": (best == cur + 1 and not ctx.fits(cur, best))})
                cur = best

        def ensure(st: int, en: int, path: List[str], title: str, next_level: int):
            """给定区间已属于某一级标题；若超限则继续按更深一级标题/硬切。"""
            if ctx.fits(st, en):
                role = "h2" if len(path) <= 2 else "h3"
                add_block(st, en, title, path, role)
                return
            for lvl in range(next_level, 7):
                pos = [i for i in _heading_positions(ps, st, en, lvl) if i > st]
                if pos:
                    bounds = [st] + pos + [en]
                    # prefix before first deeper heading keeps parent title
                    for k in range(len(bounds) - 1):
                        a, b = bounds[k], bounds[k + 1]
                        first = ps[a]
                        is_h = (first.get("kind") == "heading" and first.get("heading_level") == lvl) or (_text_heading_level(first) == lvl)
                        sub_title = (first.get("text") or "").strip() if is_h else (title + "（章首）")
                        sub_path = path + ([sub_title] if is_h else [])
                        ensure(a, b, sub_path, sub_title or title, lvl + 1)
                    return
            split_hard(st, en, title, path)

        for top_i, (top_title, st, en) in enumerate(tops, 1):
            # 顶层章一定先按二级标题切（若存在）；不因整章未超限而跳过
            h2_units = _units_at(ps, st, en, 2)
            for a, b in h2_units:
                first = ps[a]
                is_h2 = (first.get("kind") == "heading" and first.get("heading_level") == 2) or (_text_heading_level(first) == 2)
                title = (first.get("text") or "").strip() if is_h2 else f"{top_title}（章首）"
                path = [top_title] if not is_h2 else [top_title, title]
                ensure(a, b, path, title, 3)

        # 顺序编号（CH01...），并把顶层章序号与小节序号作为元数据
        for i, d in enumerate(blocks, 1):
            d["chapter_id"] = f"CH{i:02d}"
            d["task_id"] = d["chapter_id"]
            d["id"] = d["chapter_id"]
            d["order"] = i
            # 把可控字段排前，便于阅读
            ordered = {k: d[k] for k in ("chapter_id", "task_id", "order", "title", "heading_path",
                                         "role", "split_part", "paragraph_count", "range",
                                         "paragraph_range") if k in d}
            for k, v in d.items():
                if k not in ordered:
                    ordered[k] = v
            blocks[i - 1] = ordered
        # json_bytes 只写进索引，不写进块本身，避免“字段使块超出上限”的自指问题。
        return blocks
    finally:
        MAX_PARAS, MAX_BYTES = old


def validate_blocks(doc: dict, blocks: List[dict], max_paras: int = MAX_PARAS,
                    max_bytes: int = MAX_BYTES) -> dict:
    """独立质检：段落连续覆盖、无重复、表格全部归属、两个上限达标。"""
    errs = []
    ps = doc.get("paragraphs", []) or []
    n = len(ps)
    cursor = 0
    covered_tables: List[int] = []
    pid2ix = {p.get("pid"): i for i, p in enumerate(ps)}
    table_by_ix: Dict[int, List[dict]] = {}
    for t in doc.get("tables", []) or []:
        ix = pid2ix.get(t.get("para_idx_before"))
        if ix is not None:
            table_by_ix.setdefault(ix, []).append(t)
    for b in blocks:
        r = b.get("paragraph_range") or [0, 0]
        st, en = int(r[0]), int(r[1])
        if st != cursor:
            errs.append(f"段落不连续/重叠：{b.get('chapter_id')} 从 {st} 开始，期望 {cursor}")
        if en <= st:
            errs.append(f"空块：{b.get('chapter_id')}")
        cursor = en
        cnt = int(b.get("paragraph_count", len(b.get("paragraphs", []))))
        if cnt > max_paras:
            errs.append(f"{b.get('chapter_id')} 段数 {cnt} > {max_paras}")
        jb = len(json.dumps(b, ensure_ascii=False, indent=1).encode("utf-8"))
        if jb > max_bytes:
            errs.append(f"{b.get('chapter_id')} JSON {jb}B > {max_bytes}B")
        if b.get("oversize_single"):
            errs.append(f"{b.get('chapter_id')} 含超限单段")
        # 表的归属应与锚点落在本段范围内一致
        got = {t.get("tid") for t in b.get("tables", [])}
        want = set()
        for i in range(st, en):
            for t in table_by_ix.get(i, []):
                want.add(t.get("tid"))
        if got != want:
            errs.append(f"{b.get('chapter_id')} 表格归属不一致：缺 {sorted(want - got)[:3]} 多 {sorted(got - want)[:3]}")
        covered_tables.extend(got)
    if cursor != n:
        errs.append(f"段落未覆盖到文末：{cursor} != {n}")
    all_tids = [t.get("tid") for t in doc.get("tables", []) or []]
    # 无锚点的表不参与切分（与旧实现一致），不算错误
    orphan = [t.get("tid") for t in doc.get("tables", []) or [] if t.get("para_idx_before") not in pid2ix]
    anchored = [tid for tid in all_tids if tid not in orphan]
    if sorted(covered_tables) != sorted(anchored):
        errs.append(f"表格覆盖率异常：覆盖 {len(covered_tables)}，应有锚点 {len(anchored)}")
    if len(covered_tables) != len(set(covered_tables)):
        errs.append("存在重复归属的表格")
    return {"ok": not errs, "errors": errs, "blocks": len(blocks),
            "paragraphs": n, "tables_covered": len(covered_tables),
            "tables_orphan": len(orphan),
            "max_paragraphs": max((b.get("paragraph_count", 0) for b in blocks), default=0),
            "max_bytes": max((len(json.dumps(b, ensure_ascii=False, indent=1).encode("utf-8")) for b in blocks), default=0)}


def _cli():
    import argparse
    from pathlib import Path
    ap = argparse.ArgumentParser(description="deep 档章节切分自测/检修工具")
    ap.add_argument("--doc", required=True, help="extract/doc.json 路径")
    ap.add_argument("--out", default="", help="可选：写出切分块到该目录（CHxx.json + index.json）")
    a = ap.parse_args()
    docp = Path(a.doc)
    doc = json.loads(docp.read_text(encoding="utf-8-sig"))
    blocks = split_document(doc)
    v = validate_blocks(doc, blocks)
    print(json.dumps(v, ensure_ascii=False))
    if a.out:
        out = Path(a.out)
        out.mkdir(parents=True, exist_ok=True)
        for b in blocks:
            (out / (b["chapter_id"] + ".json")).write_text(
                json.dumps(b, ensure_ascii=False, indent=1), encoding="utf-8", newline="\n")
        (out / "index.json").write_text(json.dumps(
            {"schema": "dr-dr/chapter-index@1", "limits": {"paragraphs": MAX_PARAS, "bytes": MAX_BYTES},
             "validation": v, "blocks": [{k: b.get(k) for k in
                ("chapter_id", "title", "heading_path", "role", "split_part", "paragraph_count",
                 "paragraph_range", "range")} | {"json_bytes": len(json.dumps(b, ensure_ascii=False, indent=1).encode("utf-8"))}
                for b in blocks]},
            ensure_ascii=False, indent=1), encoding="utf-8", newline="\n")
    return 0 if v["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(_cli())
