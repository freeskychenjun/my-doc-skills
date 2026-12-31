# -*- coding: utf-8 -*-
"""doctools.py — 开放审查层（S8）调查员工具（方案 §15.5、§15.7、§15.11）。

全部基于一期的统一文档模型，命令行调用，输出 JSON：

  map      [--chapter 关键词]                 章节树（段落范围、表、一期问题数）、事实卡、文档范围
  search   词1 [词2 …] [--regex] [--chapter K] [--max N]   全文检索，覆盖表格，返回段落号/表号
  read     P0120 [P0140] [--max N]            按段落号区间读原文，区间内夹的表一并带出
  table    T012 [--rows N] [--from N]        读表格网格；也可以给表号，如 table 5.5.1（正文写“见表 5.5.1”时用）
  calc     --formula F --inputs JSON [--stated X] [--unit U]   调公式库复算，不依赖模型算术
  evidence --loc P0123 [P0124 …] | --chapter K  一期的确定性证据（问题单/事实卡/计算复核/数值单位）
  refs     词1 [词2 …] [--max N]        在标准、法规清单里按编号或名称找（只有编号与名称，没有条文全文）
  stop     --outcome finding|none|abandoned|unfinished --reason 文本   登记停止

每次调用向 <out>/open/trace.jsonl 追加一行。--line 指定线号，步数按线累计；子线（L03.1）占用父线（L03）的预算，
子线深度不超过 1。超过预算的调用不执行，只返回 budget_exhausted；速审档的线过了 open/deadline.json
记的截止时刻也不执行，返回 time_up（到点收工）。

S4/S5/S6 的 worker 也用它查原文（2026-12-23）：--line 填自己的任务 id（如 S4-deep-G01），只记轨迹、不占预算、
不受截止时刻约束。进贤实测 25 个章节任务里 45% 的轮次是 worker 手写 python 解析 extract/doc.json 来查段落和表格，
每次都要先摸清文件结构；任务书里给一条现成命令，这些轮次就省掉了。

用法：python -X utf8 scripts/open/doctools.py --run <out> --line L01 search "汛限水位"
      python -X utf8 scripts/open/doctools.py --run <out> --line S6-verify-b01 --compact read P0120 P0124
"""
from __future__ import annotations

import argparse
import bisect
import datetime as _dt
import json
import math
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
for _p in ("scripts", "scripts/evidence", "scripts/calc"):
    if str(ROOT / _p) not in sys.path:
        sys.path.insert(0, str(ROOT / _p))

import formula_lib  # noqa: E402
from doc_text import table_caption  # noqa: E402

DEFAULT_BUDGET = {"max_steps": 25, "subline_depth": 1, "concurrency": 4, "dispose_steps": 25}
STOP_OUTCOMES = ("finding", "none", "abandoned", "unfinished")


def load(path, default=None):
    p = Path(path)
    if not p.exists():
        return default
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return default


def norm(s):
    return re.sub(r"\s+", "", str(s or ""))


class Run:
    """一次运行目录的只读视图；所有工具共用。"""

    def __init__(self, run: Path):
        self.run = Path(run)
        self.doc = load(self.run / "extract" / "doc.json", {}) or {}
        self._meta = None
        self._facts = None
        self._calc = None
        self._issues = None
        self._units = None
        self.paras = self.doc.get("paragraphs", []) or []
        self.tables = self.doc.get("tables", []) or []
        # 表题写在表格首行时抽取会挂错题名（doc_text.table_caption）：任务书、table 命令、按表号找表都以首行为准
        for t in self.tables:
            cap, num = table_caption(t)
            if num and num != str(t.get("caption_num") or ""):
                t["caption"], t["caption_num"] = cap, num
        self.by_pid = {p["pid"]: p for p in self.paras}
        self.by_tid = {t["tid"]: t for t in self.tables}
        self.table_before = {}
        for t in self.tables:
            self.table_before.setdefault(t.get("para_idx_before"), []).append(t["tid"])

    @property
    def meta(self):
        if self._meta is None:
            self._meta = load(self.run / "extract" / "meta.json", {}) or {}
        return self._meta

    @meta.setter
    def meta(self, v):
        self._meta = v

    @property
    def facts(self):
        if self._facts is None:
            self._facts = load(self.run / "facts" / "facts.json", []) or []
        return self._facts

    @facts.setter
    def facts(self, v):
        self._facts = v

    @property
    def calc(self):
        if self._calc is None:
            self._calc = load(self.run / "calc" / "calc_checks.json", []) or []
        return self._calc

    @calc.setter
    def calc(self, v):
        self._calc = v

    @property
    def issues(self):
        if self._issues is None:
            self._issues = load(self.run / "issues.json", []) or []
        return self._issues

    @issues.setter
    def issues(self, v):
        self._issues = v

    @property
    def units(self):
        if self._units is None:
            self._units = load(self.run / "extract" / "number_units.json", []) or []
        return self._units

    @units.setter
    def units(self, v):
        self._units = v

    # ---- 章节 ----
    def chapters(self):
        if getattr(self, "_ch", None) is not None:
            return self._ch
        heads = self.meta.get("headings") or [
            {"level": p.get("heading_level") or 1, "text": p.get("text") or "", "para_idx": p["pid"]}
            for p in self.paras if p.get("kind") == "heading"]
        ix = {p["pid"]: p["ix"] for p in self.paras}
        last = self.paras[-1]["ix"] if self.paras else 0
        out = []
        for i, h in enumerate(heads):
            if (h.get("level") or 1) > 2:
                continue
            start = ix.get(h.get("para_idx"))
            if start is None:
                continue
            end = last
            for g in heads[i + 1:]:
                if (g.get("level") or 1) <= (h.get("level") or 1) and ix.get(g.get("para_idx"), 10 ** 9) > start:
                    end = ix[g["para_idx"]] - 1
                    break
            out.append({"title": norm(h.get("text")) or "(无标题)", "level": h.get("level") or 1, "start": start, "end": end})
        self._ch = out
        return out

    def chapter_of(self, pid):
        ix = self.by_pid.get(pid, {}).get("ix")
        if ix is None:
            return None
        for c in self.chapters():
            if c["start"] <= ix <= c["end"]:
                return c
        return None

    def pid_range(self, chapter):
        ps = [p["pid"] for p in self.paras if chapter["start"] <= p["ix"] <= chapter["end"]]
        return ps

    def find_chapters(self, kw):
        if not kw:
            return self.chapters()
        return [c for c in self.chapters() if kw in c["title"]]

    def chapters_within(self, ch):
        """落在某一章范围里的其他章（子章及其子孙）。"""
        return [k for k in self.chapters() if k is not ch and ch["start"] <= k["start"] and k["end"] <= ch["end"]]

    def deepest_chapter(self, ix):
        """包含某个段落序号的最深一级章。"""
        best = None
        for c in self.chapters():
            if c["start"] <= ix <= c["end"] and (best is None or c["start"] >= best["start"]):
                best = c
        return best

    def own_pids(self, ch):
        """名下归某一章自己的段落（不算它子章里的）。"""
        return [p["pid"] for p in self.paras if self.deepest_chapter(p["ix"]) is ch]

    def coverage_units(self, min_paras=6):
        """兜底阅读单元（开放审查用）：每个段落只归包含它的最深一级章，同一段落不会被两条兜底线各读一遍；
        自己名下段落太少又没有表的章，并进后面第一个够大的章（文档末尾的并进前一个单元）。
        返回 [[章, 章, …], …]，按文档顺序；一个单元对应一条兜底线。
        溪山、瓦埠湖实测：按“每章一条线”，父章和子章各读一遍同一段落，瓦埠湖 89 个章会派出近 90 条线。"""
        chs = sorted(self.chapters(), key=lambda c: (c["start"], -c["end"]))
        own = {id(c): 0 for c in chs}
        ntab = {id(c): 0 for c in chs}
        for p in self.paras:
            c = self.deepest_chapter(p["ix"])
            if c is not None:
                own[id(c)] += 1
        for t in self.tables:
            c = self.deepest_chapter(self.by_pid.get(t.get("para_idx_before"), {}).get("ix", -1))
            if c is not None:
                ntab[id(c)] += 1
        units, pending = [], []
        for c in chs:
            if not own[id(c)] and not ntab[id(c)]:
                continue                         # 内容全在子章里，由子章的单元负责
            if own[id(c)] < min_paras and not ntab[id(c)]:
                pending.append(c)
                continue
            units.append(pending + [c])
            pending = []
        if pending:
            units[-1].extend(pending) if units else units.append(pending)
        return units

    def read_units(self, want=4, max_paras=300, max_chars=40000, min_paras=12):
        """速审档的阅读块：全文按文档顺序分成若干块，每块归一个读者。每一段只归一块，不重不漏，
        第一个标题之前的段落归第一块（coverage_units 不管它们）。块数取 want 与硬上限（每块不超过
        max_paras 段、max_chars 字符）里较大的那个，但再小的文档也犯不着把块切到 min_paras 段以下
        （十几段的报告就一个读者从头读到尾）。块界尽量落在章的起点上（离理想分界点不超过一块的 10%
        才挪，挪不过来就按段落硬分），各块按“字符数 + 表格”配平（所以表少的那一块段数可能略超 max_paras）。
        返回 [{"pids", "chapters", "n_chars", "n_tables"}]。"""
        paras = self.paras
        if not paras:
            return []
        weight = []
        for p in paras:
            w = len(p.get("text") or "") + 1
            for tid in self.table_before.get(p["pid"], []):
                w += 200 + sum(len(str(c) or "") for row in (self.by_tid.get(tid) or {}).get("grid") or [] for c in row)
            weight.append(w)
        n_chars = sum(len(p.get("text") or "") for p in paras)
        n = max(want, math.ceil(len(paras) / max_paras), math.ceil(n_chars / max_chars))
        n = max(1, min(n, len(paras) // max(1, min_paras)))
        cum = [0]
        for w in weight:
            cum.append(cum[-1] + w)
        total, tol = cum[-1], cum[-1] / n * 0.10
        starts = [p["ix"] for p in paras if any(c["start"] == p["ix"] for c in self.chapters())]
        bounds, pos_of = [0], {p["ix"]: i for i, p in enumerate(paras)}
        for k in range(1, n):
            ideal = total * k / n
            pos = min(max(bisect.bisect_left(cum, ideal), bounds[-1] + 1), len(paras) - (n - k))
            near = [pos_of[s] for s in starts if s in pos_of and bounds[-1] < pos_of[s] < len(paras)
                    and abs(cum[pos_of[s]] - ideal) <= tol and pos_of[s] <= len(paras) - (n - k)]
            bounds.append(min(near, key=lambda i: abs(cum[i] - ideal)) if near else pos)
        bounds.append(len(paras))
        units = []
        for a, b in zip(bounds, bounds[1:]):
            pids = [p["pid"] for p in paras[a:b]]
            titles = []
            for p in paras[a:b]:
                c = self.deepest_chapter(p["ix"])
                t = c["title"] if c else "(无标题)"
                if not titles or titles[-1] != t:
                    titles.append(t)
            units.append({"pids": pids, "chapters": titles, "n_chars": sum(len(p.get("text") or "") for p in paras[a:b]),
                          "n_tables": sum(1 for t in self.tables if t.get("para_idx_before") in set(pids))})
        return units

    def block_text(self, pids):
        return render_block(self, pids)

    # ---- 表格文本 ----
    @staticmethod
    def table_text(t):
        cells = []
        for row in t.get("grid") or []:
            for c in row:
                if c not in (None, ""):
                    cells.append(str(c))
        return [str(t.get("caption") or ""), str(t.get("caption_num") or "")] + cells

    @staticmethod
    def table_label(t):
        cap = str(t.get("caption") or "").strip()
        return f"{t.get('caption_num') or ''} {cap}".strip()


# ---------------------------------------------------------------- 轨迹与预算
def trace_path(run: Path):
    return Path(run) / "open" / "trace.jsonl"


def read_trace(run: Path):
    p = trace_path(run)
    out = []
    if p.exists():
        for line in p.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line:
                try:
                    out.append(json.loads(line))
                except Exception:
                    pass
    return out


def line_family(line):
    return str(line or "").split(".")[0]


def steps_used(run: Path, line):
    fam = line_family(line)
    return sum(1 for e in read_trace(run) if e.get("tool") and line_family(e.get("line")) == fam)


def _log(run: Path, entry: dict):
    p = trace_path(run)
    p.parent.mkdir(parents=True, exist_ok=True)
    entry["ts"] = _dt.datetime.now().isoformat(timespec="seconds")
    with p.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")


def budget_of(run: Path):
    b = dict(DEFAULT_BUDGET)
    b.update(load(Path(run) / "open" / "budget.json", {}) or {})
    return b


def tool_base(run: Path, line: str = "", compact: bool = True) -> str:
    """任务书里让 worker 照抄的那条查证命令（到子命令之前为止）。运行目录带引号——项目路径里有空格
    （D:\\Claude Code\\…），裸写进命令行就报错、白耗轮次（溪山、瓦埠湖速审实测有读者 25 步里作废 6 步）。
    `line` 给 S4/S5/S6 的任务 id 时只记轨迹、不占预算。"""
    run = Path(run).resolve()
    try:
        shown = '"' + run.relative_to(ROOT).as_posix() + '"'
    except ValueError:
        shown = f'"{run}"'
    base = f"python -X utf8 scripts/open/doctools.py --run {shown}"
    if line:
        base += f" --line {line}"
    return base + (" --compact" if compact else "")


def deadline_of(run: Path, line):
    """这条线的截止时刻（速审档发线时写进 open/deadline.json）；子线沿用父线的。没有返回 None。"""
    d = load(Path(run) / "open" / "deadline.json", {}) or {}
    fam = line_family(line)
    return d.get(line) or d.get(fam) or None


def guard(run: Path, line):
    """线号与预算检查：通过返回 None，否则返回要直接输出的错误对象。
    步数用尽、或者过了截止时刻（open/deadline.json），工具都不再执行，只提示把已有结果写盘。
    S4/S5/S6 worker 的任务 id（S4-deep-G01、S6-verify-b02 …）不是调查线：不查截止时刻、不占预算。"""
    if (not line or str(line).upper().startswith(("S4", "S5", "S6"))):
        return None
    if not re.match(r"^(L\d+(?:\.\d+)*|PLAN\d*|DISP\d+)$", str(line)):
        return None                     # 复核包等非调查线：记轨迹，但不占预算
    dl = deadline_of(run, line)
    if dl:
        try:
            over = _dt.datetime.now() >= _dt.datetime.fromisoformat(dl)
        except (TypeError, ValueError):
            over = False
        if over:
            fam = line_family(line)
            if not any(e.get("event") == "stop" and e.get("reason") == "时间到" and line_family(e.get("line")) == fam
                       for e in read_trace(run)):
                _log(run, {"line": line, "event": "stop", "outcome": "unfinished", "reason": "时间到"})
            return {"error": "time_up", "line": line, "deadline": dl,
                    "note": "时间到了，工具不再执行。立刻把已有结果写盘收尾：读到哪写到哪，outcome 记 finding 或 unfinished。"}
    parts = str(line).split(".")
    b = budget_of(run)
    if len(parts) - 1 > int(b.get("subline_depth", 1)):
        return {"error": "subline_too_deep", "line": line, "max_depth": b.get("subline_depth", 1)}
    # 规划者只略读标题、表题、结论段；通读全文是调查员的事（溪山试点：不带预算的规划者 10 分钟读了 236 段，一无所出）。
    # 每一波的规划者各用一个线号（PLAN、PLAN2…），预算各算各的：第二波沿用 PLAN 的话，30 步已被第一波用掉。
    # 定论包（DISP01…）按包计预算
    if str(line).startswith("PLAN"):
        cap = int(b.get("plan_steps", 30))
    elif str(line).startswith("DISP"):
        cap = int(b.get("dispose_steps", 25))
    else:
        cap = int(b.get("max_steps", 25))
    used = steps_used(run, line)
    if used >= cap:
        stopped = any(e.get("event") == "stop" and line_family(e.get("line")) == line_family(line)
                      for e in read_trace(run))
        if not stopped:
            _log(run, {"line": line, "event": "stop", "outcome": "unfinished", "reason": "预算用尽"})
        return {"error": "budget_exhausted", "line": line, "steps_used": used, "max_steps": cap,
                "note": "本线预算已用尽。把已有结果整理后写盘：已能陈述的写成发现，其余在 outcome 里写 unfinished。"}
    return None


def _snippet(text, start, end, pad=50):
    return text[max(0, start - pad):min(len(text), end + pad)].replace("\n", " ")


# ---------------------------------------------------------------- 工具
def tool_map(R: Run, chapter=None):
    out = {"doc": Path(str(R.meta.get("file") or "")).name, "n_paras": len(R.paras), "n_tables": len(R.tables)}
    ident, nums = {}, []
    for f in R.facts:
        if f.get("layer") in ("项目身份",) or (f.get("mode") in ("text", "mentions") and f.get("value") and not nums):
            if f.get("key") and f.get("value"):
                ident[f["key"]] = f["value"] if isinstance(f.get("value"), str) else f.get("raw")
        elif f.get("status") not in (None, "no_mention") and f.get("value") is not None:
            nums.append({"key": f.get("key"), "value": f.get("value"), "unit": f.get("unit", ""), "status": f.get("status")})
    out["identity_cards"] = ident
    out["numeric_cards"] = nums[:40]
    chs = R.find_chapters(chapter)
    chs_out = []
    for c in chs:
        pids = set(R.pid_range(c))
        chs_out.append({**c, "n_paras": len(pids),
                        "tables": [t["tid"] for t in R.tables if t.get("para_idx_before") in pids],
                        "phase1_issues": sum(1 for it in R.issues for x in (it.get("loc") or []) if x in pids)})
    out["chapters"] = chs_out
    out["tables"] = [{"tid": t["tid"], "label": R.table_label(t), "after": t.get("para_idx_before")} for t in R.tables][:80]
    return out


def tool_search(R: Run, terms, regex=False, chapter=None, max_hits=20):
    pids = set(R.pid_range(chapter)) if chapter else None
    out = []
    for term in terms:
        try:
            rx = re.compile(term, re.I) if regex else re.compile(re.escape(term), re.I)
        except re.error as e:
            out.append({"term": term, "error": f"正则无效: {e}"})
            continue
        hits, n = [], 0
        for p in R.paras:
            if pids is not None and p["pid"] not in pids:
                continue
            t = p.get("text") or ""
            m = rx.search(t)
            if not m:
                continue
            n += 1
            if len(hits) < max_hits:
                hits.append({"loc": p["pid"], "sec": str(p.get("section") or "").split(" / ")[-1], "text": _snippet(t, m.start(), m.end())})
        for tb in R.tables:
            if pids is not None and tb.get("para_idx_before") not in pids:
                continue
            grid = tb.get("grid") or []
            for ri, row in enumerate(grid):
                for ci, cell in enumerate(row):
                    m = rx.search(str(cell or ""))
                    if not m:
                        continue
                    n += 1
                    if len(hits) < max_hits:
                        hits.append({"loc": tb["tid"], "cell": f"r{ri}c{ci}", "cap": R.table_label(tb), "text": _snippet(str(cell), m.start(), m.end(), 40)})
        out.append({"term": term, "n": n, "hits": hits, "truncated": n > len(hits)})
    return out


def tool_read(R: Run, from_pid, to_pid=None, max_paras=25):
    a = R.by_pid.get(from_pid)
    if not a:
        return {"error": f"段落不存在: {from_pid}"}
    if to_pid and R.by_pid.get(to_pid):
        end = R.by_pid[to_pid]["ix"]
    else:
        end = a["ix"] + max_paras - 1
    end = min(end, a["ix"] + max_paras - 1)
    items, last, cut = [], a["ix"], False
    for p in R.paras:
        if p["ix"] < a["ix"] or p["ix"] > end:
            continue
        last = p["ix"]
        if (p.get("text") or "").strip():
            t = p["text"]
            items.append({"loc": p["pid"], "kind": p.get("kind"), "text": t[:1500], **({"truncated": True} if len(t) > 1500 else {})})
        for tid in R.table_before.get(p["pid"], []):
            items.append({"table": tid, **_grid(R.by_tid[tid], 30, 120)})
    for p in R.paras:                      # 区间之后是否还有内容（提示续读）
        if p["ix"] > end:
            cut = True
            nxt = p["pid"]
            break
    return {"from": from_pid, "to": f"P{last:04d}", "items": items, **({"more_from": nxt} if cut else {})}


def _grid(t, max_rows, cell_max):
    grid = t.get("grid") or []
    rows = [[(str(c)[:cell_max] if c not in (None, "") else "") for c in row] for row in grid[:max_rows]]
    return {"caption": t.get("caption") or "", "num": t.get("caption_num") or "", "section": t.get("section") or "",
            "nrows": t.get("nrows", len(grid)), "grid": rows, **({"truncated_rows": True} if len(grid) > max_rows else {})}


def render_block(R: Run, pids, table_rows=30, cell_max=80, max_chars=0, tables="grid"):
    """把一块段落连同区间里夹的表渲染成任务书里的全文：每段前带段落号，表格给表号和网格（行数、格宽有上限，
    超出的提示用 table 续读）。读的人不必再一步步 read，也不必自己解析文档模型。

    tables="grid" 带网格；"hint" 只列 表号与表题。max_chars>0 而带网格的结果超长时，自动改成只列表题重渲一次——
    表多表长的章，带网格会把任务书撑到几十 KB。"""
    def one(with_grid):
        out, keep = [], set(pids)
        for p in R.paras:
            if p["pid"] not in keep:
                continue
            if (p.get("text") or "").strip():
                t = p["text"]
                out.append(f"[{p['pid']}] {t[:1500]}" + ("…（本段较长，read 该段看全文）" if len(t) > 1500 else ""))
            for tid in R.table_before.get(p["pid"], []):
                tb = R.by_tid.get(tid) or {}
                g = _grid(tb, table_rows, cell_max)
                cap, num = g.get("caption") or "", g.get("num") or ""
                if num and not re.match(r"\s*(?:附表|表)\s*" + re.escape(num), cap):   # 题名里已带表号的不重复写
                    cap = f"{num} {cap}".strip()
                out.append(f"  [{tid} {cap}]（共 {g.get('nrows')} 行）")
                if with_grid:
                    out += ["  | " + " | ".join(row) + " |" for row in g["grid"]]
                    if g.get("truncated_rows"):
                        out.append(f"  （只列出前 {table_rows} 行，其余用 table {tid} --from {table_rows} 续读）")
                elif len(g["grid"]) and g.get("truncated_rows"):
                    out.append(f"  （用 table {tid} 读）")
        return "\n".join(out)
    if tables == "hint":
        return one(False)
    text = one(True)
    if max_chars and len(text) > max_chars:
        text = one(False)
    return text


def tool_table(R: Run, tid, max_rows=60, row_from=0):
    """读表格网格的一段行。--from 起始行（从 0 数）：瓦埠湖定论时要看 112 行台账的第 55 行，整表重打很费步数。"""
    t = R.by_tid.get(tid)
    if not t:
        return {"error": f"表不存在: {tid}"}
    grid = t.get("grid") or []
    row_from = max(0, min(row_from, len(grid)))
    part = grid[row_from:row_from + max_rows]
    return {"loc": tid, "after": t.get("para_idx_before"), "header": t.get("header"),
            "caption": t.get("caption") or "", "num": t.get("caption_num") or "", "nrows": len(grid),
            "rows": f"{row_from}–{row_from + len(part) - 1}" if part else "",
            **({"more_from": row_from + max_rows} if row_from + max_rows < len(grid) else {}),
            "grid": [[(str(c)[:200] if c not in (None, "") else "") for c in row] for row in part]}


def _norm_code(s):
    return re.sub(r"[\s—–\-_·.]", "", str(s or "")).upper()


_REFS_CACHE = None


def _references_index():
    global _REFS_CACHE
    if _REFS_CACHE is None:
        _REFS_CACHE = load(ROOT / "references" / "references_index.json", {}) or {}
    return _REFS_CACHE


def tool_refs(terms, max_hits=20):
    """在标准、法规清单里按关键词找（编号或名称里包含每个词）。清单只有编号与名称、没有条文全文（见 references/）。
    S6 查证要核对候选里写的标准编号和名称对不对得上：以前要通读 15 万字的两个 Markdown，现在一条命令。"""
    idx = _references_index()
    out = []
    for kind, key in (("standard", "standards"), ("law", "laws")):
        for r in idx.get(key) or []:
            name = str(r.get("norm_name") or r.get("名称") or "")
            code = str(r.get("norm_code") or r.get("编号") or "")
            hay = (code + " " + name).lower()
            hay_nc = _norm_code(code)
            ok = True
            for t in terms:
                t = str(t)
                if t.lower() in hay or (_norm_code(t) and _norm_code(t) in hay_nc):
                    continue
                ok = False
                break
            if ok:
                out.append({"kind": kind, "code": code, "name": name, "date": str(r.get("实施日期") or ""),
                            **({"note": str(r.get("备注") or "")[:120]} if r.get("备注") else {})})
    out.sort(key=lambda x: (x["kind"], x["code"]))
    return {"terms": terms, "n": len(out), "hits": out[:max_hits], "truncated": len(out) > max_hits,
            "note": "清单只有编号与名称、没有条文全文：核对的是编号与名称是否存在且彼此对应；条款的具体内容这里查不到。"}


CAPTION_NUM_RE = re.compile(r"^\d+(?:\.\d+)+$")


def tool_table_by_num(R: Run, num, max_rows=60, row_from=0):
    """按表号找表：正文写“见表 5.5.1”时不必先去 doc.json 里翻。同一张表跨页拆成几个表体时表号相同，全部返回；
    表号只对得上前缀时，唯一的那张才认——拿不准就报错，不猜。"""
    num = str(num).strip()
    tids = sorted(t["tid"] for t in R.tables if str(t.get("caption_num") or "").strip() == num)
    if not tids:
        tids = sorted(t["tid"] for t in R.tables if str(t.get("caption_num") or "").strip().startswith(num))
        if len(tids) != 1:
            return {"error": f"表号 {num} 没有对应唯一的表（前缀相同的 {len(tids)} 张）", "cands": tids[:10]}
    return {"num": num, "tables": [tool_table(R, tid, max_rows, row_from) for tid in tids]}


def tool_calc(formula, inputs, stated=None, unit=None):
    if not formula or inputs is None:
        return {"error": "需要 --formula 与 --inputs"}
    try:
        prop = {"formula": formula, "inputs": json.loads(inputs) if isinstance(inputs, str) else inputs}
    except Exception as e:
        return {"error": f"inputs 不是合法 JSON: {e}"}
    if stated is not None:
        try:
            prop["stated"] = float(str(stated).replace(",", ""))
        except Exception:
            return {"error": "stated 不是数字"}
    if unit:
        prop["stated_unit"] = unit
    rec = formula_lib.evaluate_proposition(prop)
    keep = ("status", "expected", "stated", "tolerance", "tolerance_source", "deviation", "detail", "reason", "expression")
    return {k: rec.get(k) for k in keep if rec.get(k) is not None}


def tool_evidence(R: Run, locs=None, chapter=None):
    if locs:
        out = []
        for loc in locs:
            e = {"loc": loc}
            if loc in R.by_tid:
                e["table"] = R.table_label(R.by_tid[loc])
            e["issues"] = [{"id": it.get("id"), "source": it.get("source"), "sev": it.get("sev"),
                            "req": it.get("req_name") or it.get("req"), "detail": str(it.get("detail") or "")[:160]}
                           for it in R.issues if loc in (it.get("loc") or [])][:20]
            e["facts"] = sorted({f"{f.get('key')}={m.get('raw')}" for f in R.facts for m in f.get("mentions") or []
                                 if m.get("loc") == loc})[:20]
            e["calc"] = [{"id": c.get("id"), "status": c.get("status"), "expr": str(c.get("expression") or "")[:120]}
                         for c in R.calc if loc in (c.get("loc") or [])][:12]
            e["numbers"] = [f"{u.get('raw_num')}{u.get('unit')}" for u in R.units if u.get("loc") == loc][:30]
            out.append(e)
        return out
    pids = set()
    for c in R.find_chapters(chapter):
        pids |= set(R.pid_range(c))
    iss = [it for it in R.issues if any(x in pids for x in (it.get("loc") or []))]
    return {"chapter": chapter, "n_issues": len(iss),
            "issues": [{"id": it.get("id"), "sev": it.get("sev"), "source": it.get("source"), "loc": it.get("loc"),
                        "req": it.get("req_name") or it.get("req"), "detail": str(it.get("detail") or "")[:140]}
                       for it in iss][:40],
            "calc": [{"id": c.get("id"), "status": c.get("status"), "loc": c.get("loc"), "expr": str(c.get("expression") or "")[:100]}
                     for c in R.calc if any(x in pids for x in (c.get("loc") or []))][:20]}


def _extract_hits(tool, res):
    if isinstance(res, list):          # search（每词一组命中）或 evidence --loc（每定位一条）
        return sorted({h for item in res if isinstance(item, dict)
                       for h in [item.get("loc")] + [x.get("loc") for x in item.get("hits") or []] if h})
    if isinstance(res, dict) and tool == "refs":     # 标准/法规清单：命中的是编号，不是定位
        return [h.get("code") for h in res.get("hits") or [] if h.get("code")]
    if isinstance(res, dict):        # read / table
        hits = {h for x in res.get("items") or [] for h in (x.get("loc"), x.get("table")) if h}
        if res.get("loc"):
            hits.add(res["loc"])
        for tb in res.get("tables") or []:
            if isinstance(tb, dict) and tb.get("loc"):
                hits.add(tb["loc"])
        return sorted(hits)
    return []


def _as_str_list(v):
    if isinstance(v, (list, tuple)):
        return [str(x) for x in v if str(x).strip()]
    if v not in (None, ""):
        return [str(v)]
    return []


def _resolve_chapter(R: Run, chapter):
    if not chapter:
        return None
    if isinstance(chapter, dict):
        return chapter
    hits = R.find_chapters(str(chapter))
    return hits[0] if hits else None


def _run_one(run_path, line, tool, op, R_box):
    """执行单条工具调用并记轨迹。R_box=[Run|None] 按需懒创建，refs/calc 不读 doc.json。"""
    def get_R():
        if R_box[0] is None:
            R_box[0] = Run(run_path)
        return R_box[0]

    args = {}
    if tool == "map":
        ch = op.get("chapter")
        res = tool_map(get_R(), ch)
        if ch:
            args["chapter"] = ch
    elif tool == "search":
        terms = _as_str_list(op.get("terms") or op.get("term") or op.get("q"))
        if not terms:
            return {"error": "search 需要 terms"}
        regex = bool(op.get("regex", False))
        ch = op.get("chapter")
        mx = int(op.get("max", 20))
        R = get_R()
        res = tool_search(R, terms, regex, _resolve_chapter(R, ch), mx)
        args = {"terms": terms, **({"regex": True} if regex else {}), **({"chapter": ch} if ch else {})}
    elif tool == "read":
        fp = op.get("from_pid") or op.get("from") or op.get("start") or op.get("pid")
        tp = op.get("to_pid") or op.get("to") or op.get("end")
        if not fp:
            return {"error": "read 需要 from_pid"}
        mx = int(op.get("max", 25))
        res = tool_read(get_R(), str(fp), str(tp) if tp else None, mx)
        args = {"from_pid": str(fp), **({"to_pid": str(tp)} if tp else {})}
    elif tool == "table":
        tid = op.get("tid") or op.get("num") or op.get("table")
        if not tid:
            return {"error": "table 需要 tid 或表号"}
        rows = int(op.get("rows", 60))
        rf = int(op.get("row_from", op.get("from", 0)))
        s_tid = str(tid).strip()
        R = get_R()
        res = (tool_table_by_num(R, s_tid, rows, rf) if CAPTION_NUM_RE.match(s_tid)
               else tool_table(R, s_tid, rows, rf))
        args = {"tid": s_tid}
    elif tool == "calc":
        formula = op.get("formula") or op.get("expr")
        inputs = op.get("inputs")
        res = tool_calc(formula, inputs, op.get("stated"), op.get("unit"))
        if formula:
            args["formula"] = str(formula)
    elif tool == "refs":
        terms = _as_str_list(op.get("terms") or op.get("term") or op.get("q"))
        if not terms:
            return {"error": "refs 需要 terms"}
        mx = int(op.get("max", 20))
        res = tool_refs(terms, mx)
        args = {"terms": terms}
    elif tool == "evidence":
        locs = _as_str_list(op.get("loc") or op.get("locs"))
        ch = op.get("chapter")
        res = tool_evidence(get_R(), locs or None, ch)
        if locs:
            args["loc"] = locs
        if ch:
            args["chapter"] = ch
    else:
        return {"error": f"不支持的 batch 子命令：{tool}"}

    hits = _extract_hits(tool, res)
    _log(run_path, {"line": line, "step": steps_used(run_path, line) + 1,
                    "tool": tool, "args": args, "hit": hits[:12], "n": len(hits)})
    return res


def tool_batch(run_path, line, ops):
    """在单进程内顺序执行多条查证调用：只加载一次 doc.json，每条仍受预算/截止时刻守卫并单独记轨迹。"""
    if not isinstance(ops, list):
        return {"error": "batch 输入必须是 JSON 数组，每项形如 {\"tool\":\"search\",\"terms\":[\"词\"]}"}
    results = []
    R_box = [None]
    stopped = False
    for i, op in enumerate(ops):
        if not isinstance(op, dict):
            results.append({"i": i, "tool": "", "error": "条目不是 JSON 对象"})
            continue
        tool = str(op.get("tool") or "").strip().lower()
        err = guard(run_path, line)
        if err:
            results.append({"i": i, "tool": tool, "error": err})
            stopped = True
            break
        res = _run_one(run_path, line, tool, op, R_box)
        results.append({"i": i, "tool": tool, "result": res})
    return {"executed": len(results), "requested": len(ops),
            **({"stopped_by_guard": True} if stopped else {}),
            "results": results}


def main():
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    ap = argparse.ArgumentParser(description="开放审查层调查员工具（输出 JSON，自动记轨迹）")
    ap.add_argument("--run", required=True)
    ap.add_argument("--line", default="", help="线号，如 L03；子线 L03.1。S4/S5/S6 的 worker 填自己的任务 id")
    ap.add_argument("--compact", action="store_true", help="输出压成一行 JSON（省 token，给子代理读）")
    sub = ap.add_subparsers(dest="tool", required=True)
    m = sub.add_parser("map"); m.add_argument("--chapter")
    s = sub.add_parser("search"); s.add_argument("terms", nargs="+"); s.add_argument("--regex", action="store_true")
    s.add_argument("--chapter"); s.add_argument("--max", type=int, default=20)
    r = sub.add_parser("read"); r.add_argument("from_pid"); r.add_argument("to_pid", nargs="?"); r.add_argument("--max", type=int, default=25)
    t = sub.add_parser("table"); t.add_argument("tid"); t.add_argument("--rows", type=int, default=60)
    t.add_argument("--from", dest="row_from", type=int, default=0, help="起始行（从 0 数），配合 --rows 读一段")
    c = sub.add_parser("calc"); c.add_argument("--formula", required=True); c.add_argument("--inputs", required=True)
    c.add_argument("--stated"); c.add_argument("--unit")
    e = sub.add_parser("evidence"); e.add_argument("--loc", nargs="+"); e.add_argument("--chapter")
    f = sub.add_parser("refs"); f.add_argument("terms", nargs="+"); f.add_argument("--max", type=int, default=20)
    b = sub.add_parser("batch", help="一次执行多条查证（从 stdin / --file / --queries 读 JSON 数组）")
    b.add_argument("--file", default="", help="查询数组 JSON 文件")
    b.add_argument("--queries", default="", help="内联 JSON 数组字符串")
    st = sub.add_parser("stop"); st.add_argument("--outcome", required=True, choices=STOP_OUTCOMES); st.add_argument("--reason", default="")
    a = ap.parse_args()

    if a.tool == "stop":
        _log(a.run, {"line": a.line, "event": "stop", "outcome": a.outcome, "reason": a.reason})
        print(json.dumps({"ok": True, "line": a.line, "outcome": a.outcome}, ensure_ascii=False))
        return 0
    if a.tool == "batch":
        try:
            raw = (Path(a.file).read_text(encoding="utf-8-sig") if a.file else
                   a.queries if a.queries else sys.stdin.read()).strip()
            ops = json.loads(raw) if raw else []
        except Exception as ex:
            print(json.dumps({"error": f"batch 输入不是合法 JSON：{ex}"}, ensure_ascii=False))
            return 1
        res = tool_batch(a.run, a.line, ops)
        print(json.dumps(res, ensure_ascii=False, indent=None if a.compact else 1))
        return 0
    err = guard(a.run, a.line)
    if err:
        print(json.dumps(err, ensure_ascii=False))
        return 0
    R_box = [None]
    op = {k: v for k, v in vars(a).items() if k not in ("run", "line", "compact", "tool")}
    res = _run_one(a.run, a.line, a.tool, op, R_box)
    # --compact：一行 JSON。子代理一轮读几十段时，indent=1 的换行与空格要占掉三四成 token
    print(json.dumps(res, ensure_ascii=False, indent=None if a.compact else 1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
