# -*- coding: utf-8 -*-
"""s8_host.py — 开放审查层（S8）主持脚本（方案 §15.4、§15.8–§15.12、§15.18）。

脚本能做的都由脚本做：规划输入、发线、引文核对、预聚类、发号、两根轴→等级、轨迹统计、入单隔离。
完整档里模型做三件事：提发现（调查员）、判真假（复核者）、定处置（定论者），三者不共享上下文。
速审档（交互启动选 1；非交互或 --yes 未指定 --open-tier 时回退）只要一拨读者：脚本把全文分成 4 块，每块一份附全文的任务书，
读者直接在发现里写处置，脚本核对、合并、出报告——按“100 页的报告 1 小时出结果”设计（§15.18；2026-12-21 从 30 分钟放宽到 1 小时）。

每跑一次按现状往下推一步，可反复调用（幂等）：
  prepare   生成 map / scope / 一期问题单摘要与主审查人任务书（已有规划输出时不覆盖任务书；速审档不出规划任务书）
  launch    读 tasks/out/S8-plan.json（第二波 S8-plan-wave2.json）→ 发调查线与调查员任务书
  collect   读 tasks/out/S8-line-*.json → 引文核对、证据门槛、预聚类 → 复核任务书
  finalize  读 tasks/out/S8-review-*.json → 三态、反证核对、两轴定级、指标
  dispose   读 tasks/out/S8-dispose-*.json → 定论：直接改 / 需补充 / 需核实 / 并入同一问题 / 认定不成立
            （没推翻的发现不再整批标“待人工判断”：能由报告自身定下来的直接定，定不下来的写清核实什么）
  入单      （默认开；--open-writeback no 只进报告，--open no 关闭整层）按定论写批注
  速审档    没有规划者、复核、定论包、归并者：发线即出读者任务书；收卷时读者写的处置过同一套核对，
            两块各报一次的同一个问题由脚本并（dispose_fast）

用法：python -X utf8 scripts/open/s8_host.py --run <out>
      python -X utf8 scripts/open/s8_host.py --run <out> --stage status
      python -X utf8 scripts/open/s8_host.py --run <out> --stage prepare   只准备（预算、章节地图、一期摘要、主审查人任务书），不发线；速审读者由派单板发线
      python -X utf8 scripts/open/s8_host.py --run <out> --stage dispose   只出/收定论包
      python -X utf8 scripts/open/s8_host.py --run <out> --stage audit --line O0041 --note '{"disposition": "verify", …}'   抽查改判
      python -X utf8 scripts/open/s8_host.py --run <out> --stage spotcheck   抽查页：直接改与 A 级条目连同原文摆出来
      python -X utf8 scripts/open/s8_host.py --run <out> --stage dispatch   列出当前可派的任务（任务书已出、产出未交），交一个补一个，不等整批
      python -X utf8 scripts/open/s8_host.py --run <out> --stage repeat --line L02   原线重发（两遍重合度）
      python -X utf8 scripts/open/s8_host.py --run <out> --stage launch-queued [--wave N]   把排队线补发为下一波（速审档：再派一拨）
      python -X utf8 scripts/open/s8_host.py --overlap a.json b.json     两遍重合度（方案 §15.14）
"""
from __future__ import annotations

import argparse
import datetime as _dt
import difflib
import json
import math
import re
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

import doctools as dt  # noqa: E402

OPEN_SOURCE = "open"
SOURCES = ("一期追深", "全局重点", "章节覆盖")
KINDS = ("原文错误", "缺失")
CONS = ("高", "中", "低")
CONF = ("强", "中", "弱")
SEV_MAP = {("高", "强"): "A", ("高", "中"): "B", ("高", "弱"): "C", ("中", "强"): "B", ("中", "中"): "C",
           ("中", "弱"): "C", ("低", "强"): "C", ("低", "中"): "C", ("低", "弱"): "D"}
STATUS = {"upheld": "未推翻", "weakened": "削弱后保留", "overturned": "已推翻（存疑，不入单）",
          "second": "第二复核者推翻（存疑，不入单）"}
VERDICT_ALIAS = {"推翻": "overturned", "削弱": "weakened", "未推翻": "upheld", "支持": "upheld"}
ASSERTIVE = re.compile(r"违规|违反|不符合(?:规范|标准|规定|要求)|达不到|错误")
LINE_OUTCOMES = ("finding", "none", "abandoned", "unfinished")
# 定论（方案 §15.17）：没推翻的发现逐条落定，不再整批“待人工判断”
DISPOSITIONS = ("fix", "supply", "verify")
DISP_LABEL = {"fix": "直接改", "supply": "需补充", "verify": "需核实", "merged": "并入同一问题", "": "未定论"}
SEV_RANK = {"A": 0, "B": 1, "C": 2, "D": 3, None: 9}
HEDGE = re.compile(r"请核实|建议核实|请确认|疑似|疑为|疑是|可能|或许|似乎|是否|有待|待定|不确定|拿不准|存疑")
QUOTED = re.compile(r"[“「‘\"][^”」’\"]{0,120}[”」’\"]")
INSTRUCTION = re.compile(r"另起一[段行]|作表题|（以下|此处删|删除此|【")
NUMTOK = re.compile(r"\d+(?:\.\d+)*")
PREFIX = re.compile(r"(附表|附图|表|图|式|第|条|款|项|SL|GB|DL|DB|NB|JTG|TB|SLT)$")
_LOC = re.compile(r"(?<![A-Za-z0-9])([PT]\d{2,4})")      # 与 semantic_collect.parse_locs 同一口径
STOP_CTX = "，。；：、,.;:！？!?（）()【】“”\"'‘’…—~～"
# 速审档（§15.18）：一拨读者直接写处置；读者在发现里写的处置字段
FAST = "fast"
TIER_LABEL = {FAST: "速审档", "standard": "完整档", "deep": "深度档"}
DISP_FIELDS = ("disposition", "problem", "basis", "edits", "need", "where", "what", "why", "then")


def hedged(s):
    """陈述里有没有“疑似/可能/请核实”这类不肯定的字眼。引号里逐字引的原文不算（原文自己可能有“尽可能”），
    “尽可能”“不可能”也不算。"""
    return bool(HEDGE.search(QUOTED.sub("", str(s or "")).replace("尽可能", "").replace("不可能", "")))


def load(path, default=None):
    return dt.load(path, default)


def dump(path, obj):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding="utf-8")


def norm(s):
    return dt.norm(s)


def now():
    return _dt.datetime.now().isoformat(timespec="seconds")


def locate(text, before):
    """before 在 text 里出现几次；忽略空白后恰有一次时，给出原文里的逐字写法（改法要能原样落回原文）。"""
    n = text.count(before)
    if n == 1 or not norm(before):
        return n, before
    keep = [i for i, ch in enumerate(text) if not ch.isspace()]
    flat = "".join(text[i] for i in keep)
    key = norm(before)
    if flat.count(key) != 1:
        return n, before
    s = flat.index(key)
    return 1, text[keep[s]:keep[s + len(key) - 1] + 1]


def _jac(a, b):
    """两组定位的交并比；定论包里“同位置的条目”靠它找。"""
    a, b = set(a or []), set(b or [])
    return len(a & b) / len(a | b) if (a | b) else 0.0


def same_as_heads(links, valid):
    """links：{编号: 主条编号或 None}；valid：可以作为主条的编号。沿链找出每条最终的主条；
    成环取编号最小的，环里其余各条也并到它。"""
    memo = {}
    for begin in links:
        if begin in memo:
            continue
        path, pos = [], {}
        while True:
            if begin in memo:
                h = memo[begin]
                break
            if begin in pos:
                cyc = path[pos[begin]:]
                h = min(cyc)
                for y in cyc:
                    memo[y] = h
                break
            pos[begin] = len(path)
            path.append(begin)
            s = links.get(begin)
            if not s or s not in valid:
                h = begin
                break
            begin = s
        for y in path:
            memo.setdefault(y, h)
    return memo


def edits_text(d):
    return "；".join(f"{e.get('loc')}{'[' + e['cell'] + ']' if e.get('cell') else ''}「{e.get('before')}」→「{e.get('after')}」"
                     for e in (d or {}).get("edits") or [])


def disposition_text(d):
    """公开的处置文字：只留已确定的问题事实和作者要做的事；没定论返回两个空串。

    依据、同值核对、去哪核实/为什么定不了等内容是校审者的研究线索，只进后台
    open/ 记录和校审报告的开放审查底稿，不进 issues.json/Word 批注。内部版见
    disposition_internal_text。
    """
    d = d or {}
    k = d.get("disposition") or ""
    if k == "fix":
        extra = f"；另需处理：{d['need']}" if d.get("need") else ""
        return d.get("problem") or "", f"改为：{edits_text(d)}{extra}"
    if k == "supply":
        return d.get("problem") or "", f"需补充：{d.get('need') or '—'}" + (
            f"（补在：{d.get('where')}）" if d.get("where") else "")
    if k == "verify":
        t = f"需进一步核实：{d.get('what') or '—'}"
        if d.get("then"):
            t += f"；核实后：{d['then']}"
        if d.get("need") and d.get("downgraded") != "fix_cascade":
            t += f"；还需：{d['need']}"
        return d.get("problem") or "", t
    return "", ""


def disposition_internal_text(d):
    """内部研究版（带依据、同值核对、核实线索），供底稿/调试用；不写进公开问题单。"""
    d = d or {}
    k = d.get("disposition") or ""
    if k == "fix":
        cor = [e.get("corroboration") or "" for e in d.get("edits") or []]
        note = ("；新值在报告别处有带单位的同值" if "unit" in cor else
                ("；新值在报告别处有同值（仅数值）" if "value" in cor else "")) + \
               ("；有新值报告内没有同值（定论者写明了来由）" if "" in cor else "")
        extra = f"；另需处理：{d['need']}" if d.get("need") else ""
        return d.get("problem") or "", f"改为：{edits_text(d)}（依据：{d.get('basis') or '—'}{note}）{extra}"
    if k == "supply":
        return d.get("problem") or "", f"需补充：{d.get('need') or '—'}" + (
            f"（补在：{d.get('where')}）" if d.get("where") else "")
    if k == "verify":
        t = f"需进一步核实：{d.get('what') or '—'}"
        if d.get("where"):
            t += f"；去哪核实：{d['where']}"
        if d.get("why"):
            t += f"；报告内定不了的原因：{d['why']}"
        if d.get("then"):
            t += f"；核实后：{d['then']}"
        if k == "verify" and d.get("need") and d.get("downgraded") != "fix_cascade":
            t += f"；还需：{d['need']}"
        return d.get("problem") or "", t
    return "", ""


class Host:
    def __init__(self, run: Path):
        self.run_dir = Path(run).resolve()      # 任务书里要给读者绝对路径（产出文件、工具命令）
        self.odir = self.run_dir / "open"
        self.tasks = self.run_dir / "tasks"
        self.out = self.tasks / "out"
        self.R = dt.Run(self.run_dir)
        self.cfg = load(self.run_dir / "run_config.json", {}) or {}
        self._s4c = None                     # S4 已交卷的候选（s4_candidates，按 Host 实例缓存）

    # ------------------------------------------------------------ 基础
    def render(self, name, mapping):
        """占位符是纯文本替换（模板里有 JSON 花括号，不能用 str.format）。"""
        # 运行目录在项目里就用带引号的相对路径：项目路径里有空格（D:\Claude Code\…），绝对路径照抄进命令就报错、
        # 白耗时间和步数（溪山、瓦埠湖速审实测：有读者 25 步里作废 6 步）
        try:
            shown = '"' + self.run_dir.relative_to(ROOT).as_posix() + '"'
        except ValueError:
            shown = f'"{self.run_dir}"'
        base = f"python -X utf8 scripts/open/doctools.py --run {shown}"
        mapping = dict(mapping)
        mapping.setdefault("OUT", str(self.run_dir))
        mapping.setdefault("ROOT", str(ROOT))
        mapping.setdefault("PLAN_OUT", "S8-plan.json")
        line = mapping.get("LINE_ID") or mapping.get("REVIEW_LINE")
        mapping.setdefault("TOOL", base + (f" --line {line}" if line else ""))
        if mapping.get("LINE_ID"):
            lid = str(mapping["LINE_ID"])
            rel_out = f"tasks/out/S8-line-{lid}.json"
            mapping.setdefault("WRITER", f"python -X utf8 scripts/issues/out_writer.py --run {shown} {rel_out} --task {lid}")
            mapping.setdefault("VALIDATE", f"python -X utf8 scripts/issues/validate_out.py --run {shown} {rel_out} --task {lid} --mark-done")
        tpl = (ROOT / "templates" / "prompts" / f"{name}.md").read_text(encoding="utf-8")
        for k, v in mapping.items():
            tpl = tpl.replace("{{" + k + "}}", str(v))
        return tpl

    def tier(self):
        # 档位（方案 §15.13、§15.18）：fast=速审档（一拨读者直接写处置）；standard=完整档（三路+调查+复核+定论+归并）；
        # deep=完整档再加第二波与高后果第二复核者。run.py 的 --open-tier 指定，没指定时旧运行目录按运行档位算
        return self.cfg.get("open_tier") or ("deep" if self.cfg.get("mode") == "deep" else "standard")

    @property
    def fast(self):
        return self.tier() == FAST

    def budget(self):
        return dt.budget_of(self.run_dir)

    def valid_loc(self, x):
        return x in self.R.by_pid or x in self.R.by_tid

    def chapter_title(self, loc):
        if loc in self.R.by_pid:
            c = self.R.chapter_of(loc)
        elif loc in self.R.by_tid:
            c = self.R.chapter_of(self.R.by_tid[loc].get("para_idx_before"))
        else:
            c = None
        return c["title"] if c else ""

    def verify_quote(self, q):
        """原文片段是否逐字出自该定位（忽略空白）。"""
        if isinstance(q, str):
            return False
        loc, text = q.get("loc"), norm(q.get("text"))
        if not text or len(text) < 4:
            return False
        if loc in self.R.by_pid:
            return text in norm(self.R.by_pid[loc].get("text"))
        if loc in self.R.by_tid:
            return any(text in norm(c) for c in self.R.table_text(self.R.by_tid[loc]))
        return False

    def issue_by_id(self):
        return {it.get("id"): it for it in self.R.issues}

    def phase1_related(self, locs):
        out = []
        for it in self.R.issues:
            if it.get("source") == OPEN_SOURCE:
                continue
            if any(x in (it.get("loc") or []) for x in locs):
                out.append({"id": it.get("id"), "sev": it.get("sev"), "loc": it.get("loc"),
                            "quote": str(it.get("quote") or "")[:160],
                            "detail": str(it.get("detail") or "")[:240]})
        return out

    # ------------------------------------------------------------ prepare
    def prepare(self):
        self.odir.mkdir(parents=True, exist_ok=True)
        b = self.budget()
        b.setdefault("max_steps", 25)
        b.setdefault("subline_depth", 1)
        b.setdefault("concurrency", 4)
        b.setdefault("plan_steps", 30)
        if self.fast:
            # 速审档的时限（§15.18）：一拨读者的墙钟上限、分块、每人最多报几条；minutes 是整层的预算，
            # wave_min 是一拨的预计用时（溪山、瓦埠湖实测一拨 12～13 分钟），预算里还放得下一拨的才接着派
            b.setdefault("deadline_min", 22)
            b.setdefault("max_findings", 12)
            b.setdefault("units", 4)
            b.setdefault("unit_max_paras", 300)
            b.setdefault("unit_max_chars", 40000)
            b.setdefault("minutes", 60)
            b.setdefault("wave_min", 14)
        b["tier"] = self.tier()
        dump(self.odir / "budget.json", b)
        mp = dt.tool_map(self.R)
        dump(self.odir / "map.json", mp)
        name = mp.get("doc") or ""
        scope = {"file": name, "packages": self.cfg.get("packages"), "tier": self.tier(),
                 "report_type_hint": "、".join(k for k in ("水库", "排涝", "泵站", "水闸", "堤防", "灌区", "电站") if k in name) or "待主审查人判断",
                 "top_chapters": [c["title"] for c in mp["chapters"] if c["level"] == 1],
                 "identity_cards": mp.get("identity_cards") or {},
                 "note": "草稿：报告类型、设计阶段、专业范围由主审查人在 S8-plan.json 的 doc_scope 里改写。"}
        dump(self.odir / "scope.json", scope)
        by_ch = {}
        for it in self.R.issues:
            for x in it.get("loc") or []:
                t = self.chapter_title(x)
                if t:
                    by_ch.setdefault(t, []).append(
                        {"id": it.get("id"), "sev": it.get("sev"), "source": it.get("source"), "loc": it.get("loc"),
                         "req": it.get("req_name") or it.get("req"), "detail": str(it.get("detail") or "")[:160]})
                    break
        dump(self.odir / "phase1_summary.json", {
            "issues_total": len(self.R.issues),
            "by_source": {s: sum(1 for it in self.R.issues if it.get("source") == s)
                          for s in sorted({str(it.get("source")) for it in self.R.issues})},
            "by_chapter": by_ch,
            "fact_conflicts": len(load(self.run_dir / "facts" / "fact_conflicts.json", []) or []),
            "calc_fail": sum(1 for c in self.R.calc if c.get("status") == "fail"),
            "pending_props": len((load(self.run_dir / "calc" / "pending_propositions.json", {}) or {}).get("items") or []),
            "supplements": len(load(self.run_dir / "supplements.json", []) or [])})
        plan_md = self.tasks / "S8-plan.md"
        if not self.fast and not plan_md.exists():        # 速审档没有规划者：分块由脚本定
            plan_md.parent.mkdir(parents=True, exist_ok=True)
            plan_md.write_text(self.render("s8_plan", {
                "DOC_NAME": name, "N_ISSUES": len(self.R.issues), "TIER": self.tier(),
                "N_CHAPTERS": len(mp["chapters"]), "WAVE_NOTE": "", "LINE_ID": "PLAN"}), encoding="utf-8")

    # ------------------------------------------------------------ launch
    def launch(self, wave, plan_file):
        plan = load(plan_file, {}) or {}
        b = self.budget()
        nxt = self._next_line_no()
        lines, skipped = [], []
        for ln in plan.get("lines") or []:
            title, rationale = str(ln.get("title") or "").strip(), str(ln.get("rationale") or "").strip()
            if not title or not rationale:
                skipped.append({"title": title, "reason": "缺 title 或 rationale"})
                continue
            lines.append({"title": title, "source": ln.get("source") if ln.get("source") in SOURCES else "全局重点",
                          "rationale": rationale, "hypothesis": str(ln.get("hypothesis") or ""),
                          "questions": [str(q) for q in ln.get("questions") or []][:6],
                          "chapters": [str(c) for c in ln.get("chapters") or [] if str(c).strip()],
                          "seeds": [s for s in ln.get("seeds") or [] if self.valid_loc(s)],
                          "seeds_invalid": [s for s in ln.get("seeds") or [] if not self.valid_loc(s)]})
        # 章节覆盖兜底：每个阅读单元至少一名带工具的读者（§15.4）。规划线点到某一章时，它里面的子章一并算覆盖
        covered = set()
        for ln in lines:
            for c in ln["chapters"]:
                for ch in self.R.find_chapters(c):
                    covered |= {id(k) for k in [ch] + self.R.chapters_within(ch)}
        for unit in self.R.coverage_units():
            rest = [ch for ch in unit if id(ch) not in covered]
            if not rest:
                continue
            titles = [ch["title"] for ch in rest]
            lead = "无标题部分（表格等）" if titles[0] == "(无标题)" else titles[0]
            lines.append({"title": f"章节覆盖：{lead}" + (f"（含{len(rest) - 1}个小节）" if len(rest) > 1 else ""),
                          "source": "章节覆盖",
                          "rationale": "该章没有调查线覆盖；无预设怀疑，兜住摘要和事实卡的有损压缩",
                          "hypothesis": "", "questions": [], "chapters": titles, "seeds": [], "_auto": True,
                          "range_pids": sorted({p for ch in rest for p in self.R.own_pids(ch)})})
        prev_lines = [ln for f in self.odir.glob("lines_wave*.json") for ln in (load(f, {}) or {}).get("lines") or []]
        prev_read = set()
        for ln in prev_lines:                      # 前一波已读过的章节：覆盖线不再重复开（排队的也要去掉，否则补发时会再冒出来）
            for c in ln["chapters"]:
                for ch in self.R.find_chapters(c):
                    prev_read |= {k["title"] for k in [ch] + self.R.chapters_within(ch)}
        primary = [x for x in lines if not x.get("_auto")]
        auto = [x for x in lines if x.get("_auto") and not (set(x["chapters"]) & prev_read)]
        ordered = primary + auto
        total = len(ordered)                       # 去掉已读章节之后再算，否则上限按过滤前的条数算、会多发
        # 深度档第一波只发 60%，其余留给第二波；标准档没有第二波，一次发完（否则排在后面的章永远没人读）
        cap = int(b.get(f"wave{wave}_lines") or 0) or (max(1, math.ceil(0.6 * total)) if self.tier() == "deep" else total)
        wave_lines, queued = ordered[:cap], ordered[cap:]
        scope = plan.get("doc_scope") or load(self.odir / "scope.json", {})
        issues = self.R.issues
        for x in wave_lines:
            x["line_id"] = f"L{nxt:02d}"
            nxt += 1
            x["wave"] = wave
            pids = set()
            for c in x["chapters"]:
                for ch in self.R.find_chapters(c):
                    pids |= set(self.R.pid_range(ch))
            related = [{"id": it.get("id"), "sev": it.get("sev"), "loc": it.get("loc"),
                        "detail": str(it.get("detail") or "")[:140]}
                       for it in issues if it.get("source") != OPEN_SOURCE
                       and (any(p in pids for p in (it.get("loc") or [])) or any(s in (it.get("loc") or []) for s in x["seeds"]))]
            x["phase1_related"] = related[:12]
        dump(self.odir / f"lines_wave{wave}.json", {
            "wave": wave, "plan_file": Path(plan_file).name, "generated_at": now(), "doc_scope": scope,
            "lines": wave_lines, "queued": [{"title": q["title"], "source": q["source"], "chapters": q["chapters"]} for q in queued],
            "skipped": skipped})
        for x in wave_lines:
            self._write_line(x, scope)

    def _next_line_no(self):
        nums = [int(m.group(1)) for f in self.odir.glob("lines_wave*.json")
                for ln in (load(f, {}) or {}).get("lines") or [] for m in [re.match(r"L(\d+)", str(ln.get("line_id")))] if m]
        nums += [int(x["line_id"][1:]) for x in (load(self.odir / "lines_repeat.json", {}) or {}).values()]
        return (max(nums) + 1) if nums else 1

    def _write_line(self, x, scope):
        rs = [x["range_pids"]] if x.get("range_pids") else \
            [self.R.pid_range(ch) for c in x["chapters"] for ch in self.R.find_chapters(c)]
        runs = []                                   # 不连着的段落范围分开写（兜底单元里被规划线点到的小节不在其中）
        for r in rs:
            for pid in sorted(r, key=lambda p: self.R.by_pid.get(p, {}).get("ix", 0)):
                if runs and self.R.by_pid.get(runs[-1][1], {}).get("ix", -9) + 1 == self.R.by_pid.get(pid, {}).get("ix"):
                    runs[-1][1] = pid
                else:
                    runs.append([pid, pid])
        b = self.budget()
        md = self.tasks / f"S8-line-{x['line_id']}.md"
        md.write_text(self.render("s8_investigate", {
            "LINE_ID": x["line_id"], "TITLE": x["title"], "SOURCE": x["source"], "RATIONALE": x["rationale"],
            "HYPOTHESIS": x["hypothesis"] or "（规划者未给假设，由你自行形成并验证）",
            "QUESTIONS": "\n".join(f"- {q}" for q in x["questions"]) or "（无）",
            "SEEDS": "、".join(x["seeds"] + x.get("seeds_invalid", [])) or "（无，先 map/search 定位）",
            "CHAPTERS": "、".join(x["chapters"]) or "（未限定章节）",
            "RANGE": "、".join(f"{a}–{z}" if a != z else a for a, z in runs) or "—",
            "PHASE1_RELATED": "\n".join(f"- {r['id']}（{r['sev']}）{','.join(r['loc'] or [])}：{r['detail']}" for r in x["phase1_related"]) or "（无）",
            "DOC_SCOPE": json.dumps(scope, ensure_ascii=False), "MAX_STEPS": b.get("max_steps", 25)}), encoding="utf-8")
        dt._log(self.run_dir, {"line": x["line_id"], "event": "start", "title": x["title"],
                               "source": x["source"], "wave": x.get("wave")})

    # ------------------------------------------------------------ 两遍重合度
    def repeat(self, line_id):
        """把一条已跑过的线原样再发一次（新线号、独立调查员、独立预算），给两遍重合度用（§15.14）。返回新线号。"""
        rf = self.odir / "lines_repeat.json"
        rep = load(rf, {}) or {}
        if line_id in rep:
            return rep[line_id]["line_id"]
        src, scope = None, {}
        for f in sorted(self.odir.glob("lines_wave*.json")):
            lw = load(f, {}) or {}
            for ln in lw.get("lines") or []:
                if ln.get("line_id") == line_id:
                    src, scope = ln, lw.get("doc_scope") or {}
        if not src:
            return None
        x = dict(src)
        x["line_id"] = f"L{self._next_line_no():02d}"
        x["repeat_of"] = line_id
        rep[line_id] = x
        dump(rf, rep)
        self._write_line(x, scope)
        return x["line_id"]

    def two_pass(self, line_id):
        """同一条线、两个独立调查员，按定位相交配对（§15.14）。两遍都只算引文核对过、带定位的发现。"""
        rep = (load(self.odir / "lines_repeat.json", {}) or {}).get(line_id)
        if not rep:
            return None
        data = load(self.out / f"S8-line-{rep['line_id']}.json", {}) or {}
        if not isinstance(data, dict) or not data.get("findings"):
            return None
        second = []
        for x in data["findings"]:
            if not isinstance(x, dict):
                continue
            loc = [l for l in (x.get("loc") or []) if self.valid_loc(l)]
            quotes = [q for q in (x.get("quotes") or []) if self.verify_quote(q)]
            if str(x.get("statement") or "").strip() and loc and quotes:
                second.append({"statement": str(x["statement"]).strip(), "loc": loc, "quotes": quotes})
        first = [{"id": f["id"], "statement": f["statement"], "loc": f["loc"]}
                 for w in self.all_waves() for f in w.get("findings") or [] if f.get("line") == line_id]
        res = overlap(first, second)
        res.update({"line": line_id, "repeat_line": rep["line_id"],
                    "note": "按定位相交配对：量的是两遍注意力是否落在同一批段落和表上，偏宽（同一条线的发现本来就扎堆）；"
                            "发现本身是否相同要逐条对读。重合度过低说明自主调查不稳定，不上标准档"})
        dump(self.odir / f"two_pass-{line_id}.json", {**res, "first": first, "second": second})
        return res

    def closed(self, wave):
        """某一波是否收口：已发的线都有产出，且没有待复核的发现。"""
        launched = (load(self.odir / f"lines_wave{wave}.json", {}) or {}).get("lines") or []
        done = {ln["line_id"] for ln in launched if (self.out / f"S8-line-{ln['line_id']}.json").exists()}
        fw = load(self.odir / f"findings_wave{wave}.json", {}) or {}
        return bool(launched) and all(ln["line_id"] in done for ln in launched) \
            and not any(not f.get("verdict") for f in fw.get("findings") or [])

    def launch_queued(self, wave, skip=(), note=""):
        """把某一波排队没发的线发出去，记作下一波（线号续编、这一波不限 60%）。返回新波次号；没有可发的返回 None。

        不发的在原处留痕（`_launched`）：别的波里同名线已发的记 other_wave；兜底线的章节已被别的线读过的记 chapter_read；
        被更细的线取代、由调用方点名的（`skip` 关键字）记 retired:<note>。
        速审档没有规划线：把还没人读的块再派一拨。
        """
        if self.fast:
            waves = [wave] + [int(m.group(1)) for f in self.odir.glob("lines_wave*.json")
                              for m in [re.search(r"wave(\d+)", f.name)] if m]
            nxt_wave = max(waves) + 1
            return nxt_wave if self.launch_fast(nxt_wave) else None
        lf = self.odir / f"lines_wave{wave}.json"
        lw = load(lf, {}) or {}
        launched, read = set(), set()
        for f in self.odir.glob("lines_wave*.json"):
            for ln in (load(f, {}) or {}).get("lines") or []:
                launched.add(ln.get("title"))
                for c in ln.get("chapters") or []:
                    for ch in self.R.find_chapters(c):
                        read |= {k["title"] for k in [ch] + self.R.chapters_within(ch)}
        queued = []
        for q in lw.get("queued") or []:
            if q.get("_launched"):
                continue
            chs = [str(c) for c in q.get("chapters") or []]
            if q.get("title") in launched:               # 规划者在别的波里把同一条线提出来了：不重复发
                q["_launched"] = "other_wave"
            elif q.get("source") == "章节覆盖" and chs and all(c in read for c in chs):   # 与发线时同一条规则：读过的章节不再兜底
                q["_launched"] = "chapter_read"
            elif any(k and k in str(q.get("title")) for k in skip):
                q["_launched"] = f"retired: {note}"
            else:
                queued.append(q)
        if not queued:
            dump(lf, lw)
            return None
        # 波次号跳过已占用的：已发的、已有规划文件的、任务书已出（第二波规划者还没交卷）的
        waves = [wave] + [int(m.group(1)) for f in list(self.odir.glob("lines_wave*.json"))
                          + list(self.out.glob("S8-plan-wave*.json")) + list(self.tasks.glob("S8-plan-wave*.md"))
                          for m in [re.search(r"wave(\d+)", f.name)] if m]
        nxt_wave = max(waves) + 1
        plan = self.out / f"S8-plan-wave{nxt_wave}.json"
        dump(plan, {"doc_scope": lw.get("doc_scope") or {}, "from_queued": wave, "lines": [
            {"title": q["title"], "source": q.get("source") if q.get("source") in SOURCES else "全局重点",
             "chapters": [str(c) for c in q.get("chapters") or []],
             "rationale": "前一波预算内没排上的线，这一波补发"} for q in queued]})
        for q in queued:
            q["_launched"] = nxt_wave
        dump(lf, lw)
        b = self.budget()
        b[f"wave{nxt_wave}_lines"] = len(queued)
        dump(self.odir / "budget.json", b)
        self.launch(nxt_wave, plan)
        return nxt_wave

    # ------------------------------------------------------------ 速审档（§15.18）：一拨读者、直接写处置
    def fast_units(self):
        b = self.budget()
        return self.R.read_units(want=int(b.get("units", 4)), max_paras=int(b.get("unit_max_paras", 300)),
                                 max_chars=int(b.get("unit_max_chars", 40000)))

    def _unit_issues(self, u):
        """一期在这一块已查出的问题（定位落在块内的段落或表格上都算）。"""
        pids = set(u["pids"])
        locs = pids | {t["tid"] for t in self.R.tables if t.get("para_idx_before") in pids}
        return [{"id": it.get("id"), "sev": it.get("sev"), "loc": it.get("loc"),
                 "detail": str(it.get("detail") or "")[:140]}
                for it in self.R.issues if it.get("source") != OPEN_SOURCE and any(x in locs for x in (it.get("loc") or []))][:40]

    def s4_candidates(self):
        """深度审查（S4）已交卷的候选（还没复核）。deep 档的速审读者发线晚于 S4，这时候选还没进问题单——要等 S5 两遍
        复核、S6 查证之后才回收——不列出来读者会把它们再报一遍（进贤实测：与 S4 重复率 0.857，没有一条独立入单）。
        只认派单板账本里已交卷的 S4 任务；没有账本（单独跑 s8_host）时按产出文件算。"""
        if self._s4c is not None:
            return self._s4c
        board = load(self.tasks / "squad" / "board.json", {}) or {}
        done = sorted({str(t.get("output")) for t in (board.get("tasks") or {}).values()
                       if t.get("stage") == "S4" and t.get("state") == "complete" and t.get("output")})
        paths = [self.run_dir / p for p in done] if done else sorted(self.out.glob("S4-*.json"))
        out = []
        for p in paths:
            data = load(p, {}) or {}
            for i, c in enumerate((data.get("candidates") or []) if isinstance(data, dict) else []):
                if not isinstance(c, dict):
                    continue
                loc = c.get("loc")
                text = " ".join(map(str, loc)) if isinstance(loc, (list, tuple)) else str(loc or "")
                out.append({"id": str(c.get("candidate_key") or f"{p.stem}#{i}"), "sev": c.get("sev"),
                            "loc": _LOC.findall(text), "quote": str(c.get("quote") or "")[:160],
                            "detail": str(c.get("detail") or "")[:240],
                            "confidence": c.get("confidence")})
        self._s4c = out
        return out

    def _semantic_collected(self):
        return (self.run_dir / "semantic_report.json").exists()

    def s4_related(self, locs):
        """与这些定位相交的 S4 候选。id 是 candidate_key，回收后问题单条目的 semantic.candidate_key 与它相同。
        一旦语义回收已执行（semantic_report.json 存在），已采纳的 S4 候选都在 issues.json 里由 phase1_related
        覆盖，落选/低置信补充候选不应再拿来抑制 S8 发现，因此直接返回空。"""
        if self._semantic_collected():
            return []
        min_conf = float(self.cfg.get("semantic_min_confidence") or 0.7)
        out = []
        for c in self.s4_candidates():
            conf = c.get("confidence")
            if conf is not None:
                try:
                    if float(conf) < min_conf:
                        continue
                except (TypeError, ValueError):
                    pass
            if any(x in c["loc"] for x in locs):
                out.append({"id": c["id"], "s4": True, "sev": c["sev"], "loc": c["loc"],
                            "quote": c.get("quote") or "", "detail": c["detail"]})
        return out

    def _unit_s4(self, u):
        """这一块里 S4 已报的候选：定位落在块内的段落，或挂在块内段落上的表格。"""
        pids = set(u["pids"])
        locs = pids | {t["tid"] for t in self.R.tables if t.get("para_idx_before") in pids}
        rows = [c for c in self.s4_candidates() if any(x in locs for x in c["loc"])]
        if not rows:
            return "（深度审查在这一块没有报候选）"
        return "\n".join(f"- {c['sev']} {','.join(c['loc'][:4])}（{c['id']}）：{c['detail']}" for c in rows[:40])

    def _fact_chains(self, pids):
        """经过这一块的数值事实卡：同一个量在全文各处的取值与定位，读者据此跨章追查。
        项目身份类的卡不出（它们的“取值”是地名、站名这类文本碎片，当链看全是噪声；工程名等已在文档范围里）。"""
        out = []
        for f in self.R.facts:
            if f.get("mode") != "numeric" or not any(m.get("loc") in pids for m in f.get("mentions") or []):
                continue
            cl = f.get("clusters") or []
            vals = "；".join(f"{c.get('raw')}×{c.get('count')}（{'、'.join((c.get('locs') or [])[:8])}）" for c in cl[:6]) or "—"
            line = f"- **{f.get('key')}**（{f.get('unit') or '无单位'}，一期判定：{f.get('status')}）：{vals}"
            if f.get("conflicts"):
                line += "；一期已记为冲突"
            out.append(line)
        return "\n".join(out[:30]) or "（这一块没有事实卡命中）"

    def launch_fast(self, wave):
        """速审档发线：还没人读的块按文档顺序取并发数那么多块，各出一份附全文的读者任务书，其余排队。
        每个读者从派出起有 deadline_min 分钟，截止时刻写进 open/deadline.json，工具到点不再执行。返回这一拨的线。"""
        units = self.fast_units()
        if not units:
            return []
        issued = {ln.get("unit") for f in self.odir.glob("lines_wave*.json")
                  for ln in (load(f, {}) or {}).get("lines") or []}
        todo = [(i + 1, u) for i, u in enumerate(units) if (i + 1) not in issued]
        if not todo:
            return []
        b = self.budget()
        per = max(1, int(b.get("concurrency", 4)))
        part, rest = todo[:per], todo[per:]
        nxt = self._next_line_no()
        scope = load(self.odir / "scope.json", {}) or {}
        deadline = (_dt.datetime.now() + _dt.timedelta(minutes=int(b.get("deadline_min", 22)))).isoformat(timespec="seconds")
        lines, dl = [], load(self.odir / "deadline.json", {}) or {}
        for no, u in part:
            lid = f"L{nxt:02d}"
            nxt += 1
            x = {"line_id": lid, "wave": wave, "source": "章节通读", "unit": no, "n_units": len(units), "_fast": True,
                 "title": f"通读第 {no} 块：" + "、".join(u["chapters"][:4]) + ("…" if len(u["chapters"]) > 4 else ""),
                 "chapters": u["chapters"], "range_pids": u["pids"], "n_paras": len(u["pids"]),
                 "n_chars": u["n_chars"], "n_tables": u["n_tables"], "deadline": deadline,
                 "phase1_related": self._unit_issues(u)}
            lines.append(x)
            dl[lid] = deadline
            self._write_fast(x, u, scope)
        dump(self.odir / "deadline.json", dl)
        dump(self.odir / f"lines_wave{wave}.json", {
            "wave": wave, "fast": True, "generated_at": now(), "doc_scope": scope, "deadline": deadline,
            "n_units": len(units), "lines": lines,
            "queued": [{"unit": no, "n_paras": len(u["pids"]), "n_tables": u["n_tables"],
                        "title": f"第 {no} 块：" + "、".join(u["chapters"][:4]) + ("…" if len(u["chapters"]) > 4 else "")}
                       for no, u in rest]})
        # 前几拨里排着、这一拨派出去的块：在原处留去向（同完整档的排队线）
        for f in self.odir.glob("lines_wave*.json"):
            lw = load(f, {}) or {}
            hit = [q for q in lw.get("queued") or [] if q.get("unit") in {no for no, _ in part} and not q.get("_launched")]
            if hit:
                for q in hit:
                    q["_launched"] = wave
                dump(f, lw)
        return lines

    def launch_fast_units(self, unit_nos, wave=1):
        """按块解锁速审读者（Phase 2 E5）：只把指定编号且尚未发出的块立刻发出，合入 lines_wave{wave}.json。
        deep 档下覆盖某块段落的 S4 组全部交卷时即可单独解锁该块，不必等全文 S4 全交齐。"""
        units = self.fast_units()
        if not units:
            return []
        want = {int(x) for x in (unit_nos or []) if 1 <= int(x) <= len(units)}
        if not want:
            return []
        issued = {ln.get("unit") for f in self.odir.glob("lines_wave*.json")
                  for ln in (load(f, {}) or {}).get("lines") or []}
        part = [(no, units[no - 1]) for no in sorted(want) if no not in issued]
        if not part:
            return []
        b = self.budget()
        nxt = self._next_line_no()
        scope = load(self.odir / "scope.json", {}) or {}
        deadline = (_dt.datetime.now() + _dt.timedelta(minutes=int(b.get("deadline_min", 22)))).isoformat(timespec="seconds")
        dl = load(self.odir / "deadline.json", {}) or {}
        wf = self.odir / f"lines_wave{wave}.json"
        lw = load(wf, None)
        existing_lines = list((lw or {}).get("lines") or [])
        new_lines = []
        for no, u in part:
            lid = f"L{nxt:02d}"
            nxt += 1
            x = {"line_id": lid, "wave": wave, "source": "章节通读", "unit": no, "n_units": len(units), "_fast": True,
                 "title": f"通读第 {no} 块：" + "、".join(u["chapters"][:4]) + ("…" if len(u["chapters"]) > 4 else ""),
                 "chapters": u["chapters"], "range_pids": u["pids"], "n_paras": len(u["pids"]),
                 "n_chars": u["n_chars"], "n_tables": u["n_tables"], "deadline": deadline,
                 "phase1_related": self._unit_issues(u)}
            new_lines.append(x)
            dl[lid] = deadline
            self._write_fast(x, u, scope)
        all_lines = existing_lines + new_lines
        now_issued = issued | {no for no, _ in part}
        rest = [(i + 1, u) for i, u in enumerate(units) if (i + 1) not in now_issued]
        dump(self.odir / "deadline.json", dl)
        dump(wf, {
            "wave": wave, "fast": True, "generated_at": (lw or {}).get("generated_at") or now(),
            "doc_scope": scope, "deadline": deadline, "n_units": len(units), "lines": all_lines,
            "queued": [{"unit": no, "n_paras": len(u["pids"]), "n_tables": u["n_tables"],
                        "title": f"第 {no} 块：" + "、".join(u["chapters"][:4]) + ("…" if len(u["chapters"]) > 4 else "")}
                       for no, u in rest]})
        return new_lines

    def _render_fast(self, x, u, scope):
        b = self.budget()
        rel = "\n".join(f"- {r['id']}（{r['sev']}）{','.join(r['loc'] or [])}：{r['detail']}" for r in x["phase1_related"]) or "（无）"
        head = {k: scope.get(k) for k in ("report_type_hint", "identity_cards") if scope.get(k)}
        return self.render("s8_read", {
            "LINE_ID": x["line_id"], "UNIT": f"{x['unit']}/{x['n_units']}",
            "CHAPTERS": "、".join(u["chapters"]) or "（无标题）",
            "N_PARAS": len(u["pids"]), "N_CHARS": u["n_chars"], "N_TABLES": u["n_tables"],
            "RANGE": f"{u['pids'][0]}–{u['pids'][-1]}", "DEADLINE": x["deadline"][11:16],
            "MAX_STEPS": b.get("max_steps", 25), "MAX_FINDINGS": b.get("max_findings", 12),
            "DOC_SCOPE": json.dumps(head, ensure_ascii=False), "PHASE1_RELATED": rel,
            "S4_SECTION": self._unit_s4(u),
            "FACT_CHAINS": self._fact_chains(set(u["pids"])),
            # BODY 放在最后替换：全文是原文，不让它里面的字样再被别的占位符替换
            "BODY": self.R.block_text(u["pids"])})

    def _write_fast(self, x, u, scope, log=True):
        self.tasks.mkdir(parents=True, exist_ok=True)      # 流水线里 S4–S6 的任务书在写回之后才生成，这时 tasks/ 可能还没有
        (self.tasks / f"S8-line-{x['line_id']}.md").write_text(self._render_fast(x, u, scope), encoding="utf-8")
        if log:
            dt._log(self.run_dir, {"line": x["line_id"], "event": "start", "title": x["title"],
                                   "source": x["source"], "wave": x.get("wave")})

    def arm_deadline(self, lids):
        """读者真正开工时才起算截止时刻，返回 {线号: 截止时刻}。
        读者经派单板派发时，任务书在发线那一刻就写好了，排队可能等很久（deep 档要排在 S4 后面）：截止时刻却从发线起算，
        轮到读者开工时往往已经过期，工具一步都不执行。认领时调用本方法：重算截止时刻、重写任务书里的时间与
        open/deadline.json。已经交卷的线不动。"""
        lids = {str(x) for x in (lids or [])}
        if not lids:
            return {}
        deadline = (_dt.datetime.now() + _dt.timedelta(minutes=int(self.budget().get("deadline_min", 22)))).isoformat(timespec="seconds")
        units = {i + 1: u for i, u in enumerate(self.fast_units())}
        scope = load(self.odir / "scope.json", {}) or {}
        dl = load(self.odir / "deadline.json", {}) or {}
        out = {}
        for lf in self.odir.glob("lines_wave*.json"):
            lw = load(lf, {}) or {}
            hit = False
            for ln in lw.get("lines") or []:
                if ln.get("line_id") not in lids or (self.out / f"S8-line-{ln['line_id']}.json").exists():
                    continue
                u = units.get(ln.get("unit"))
                if not u:
                    continue
                ln["deadline"] = deadline
                dl[ln["line_id"]] = deadline
                self._write_fast(ln, u, scope, log=False)
                out[ln["line_id"]] = deadline
                hit = True
            if hit:
                dump(lf, lw)
        dump(self.odir / "deadline.json", dl)
        return out

    @staticmethod
    def _distinct_nums(text):
        """抽取能标识同一数据问题的特征数值（排除段落号/表号/节号/年份）。"""
        s = re.sub(r"[PT]\d{3,4}", " ", str(text or ""))
        s = re.sub(r"[图表]\s*\d+(?:[.\-]\d+)+|\d+\.\d+\.\d+", " ", s)
        out = set()
        for m in re.finditer(r"(?<![\d.A-Za-z])(\d+\.\d+|\d{3,})(?![\d.])", s):
            tok = m.group(1)
            if s[m.end():m.end() + 1] in ("年", "节", "章", "条", "款"):
                continue
            if "." not in tok and 1900 <= int(tok) <= 2100:
                continue
            out.add(tok)
        return out

    @staticmethod
    def _cn_bigrams(text):
        s = re.sub(r"[PT]\d{3,4}|[图表]\s*\d+(?:[.\-]\d+)+", "", str(text or ""))
        s = re.sub(r"[^\u4e00-\u9fa5]", "", s)
        return {s[i:i + 2] for i in range(len(s) - 1)} if len(s) >= 2 else set()

    def _same_phase1(self, f, r):
        """速审档判定 S8 发现与定位重叠的一期条目是不是同一件事（2026大纲实测：仅靠 loc 交集会导致
        同一段落/大表上的 C 级小问题直接吞掉 A 级重大设计缺陷）。"""
        disp = f.get("disposition") if isinstance(f.get("disposition"), dict) else (
            f.get("_disp") if isinstance(f.get("_disp"), dict) else {})
        ftext = norm(str(disp.get("problem") or "") + " " + str(f.get("statement") or ""))
        itext = norm(str(r.get("detail") or ""))
        if not ftext or not itext:
            return False
        fquotes = [norm(q.get("text")) for q in (f.get("quotes") or []) if isinstance(q, dict) and q.get("text")]
        iquote = norm(r.get("quote"))
        quote_match = False
        if iquote and len(iquote) >= 8 and not re.fullmatch(r"[图表]\d+(?:[.\-]\d+)+.{0,6}", iquote):
            for fq in fquotes:
                if len(fq) < 8:
                    continue
                shorter, longer = (fq, iquote) if len(fq) <= len(iquote) else (iquote, fq)
                if ((shorter in longer and len(shorter) / max(1, len(longer)) >= 0.5)
                        or difflib.SequenceMatcher(None, fq, iquote).ratio() >= 0.72):
                    quote_match = True
                    break
        bg_f, bg_i = self._cn_bigrams(ftext), self._cn_bigrams(itext)
        bg_common = bg_f & bg_i
        bg_overlap = len(bg_common) / max(1, min(len(bg_f), len(bg_i)))
        seq_sim = difflib.SequenceMatcher(None, ftext[:240], itext[:240]).ratio()
        num_common = self._distinct_nums(ftext) & self._distinct_nums(itext)
        same = (
            seq_sim >= 0.45
            or bg_overlap >= 0.40
            or (quote_match and bg_overlap >= 0.28)
            or (len(num_common) >= 2 and bg_overlap >= 0.20)
            or (len(num_common) == 1 and bg_overlap >= 0.28)
            or (len(bg_common) >= 5 and bg_overlap >= 0.28 and seq_sim >= 0.22)
        )
        if not same:
            return False
        # 严重度保护：S8 严重度明显高于一期条目（如 A 级对 C 级）时，要求高置信语义重合才允许归并
        f_sev = SEV_RANK.get(f.get("sev"), 9)
        r_sev = SEV_RANK.get(r.get("sev"), 9)
        if f_sev + 2 <= r_sev and not (seq_sim >= 0.55 or bg_overlap >= 0.55):
            return False
        return True

    def finalize_fast(self, wave):
        """速审档没有复核：发现原样保留，标“未经独立复核”；与一期的重复须同时满足定位重叠与内容重合。"""
        fw_path = self.odir / f"findings_wave{wave}.json"
        fw = load(fw_path, {}) or {}
        findings = fw.get("findings") or []
        for f in findings:
            if f.get("verdict") not in (None, "upheld"):
                continue
            f.update({"verdict": "upheld", "confidence_final": f["confidence"], "status": "未经独立复核", "evi": "E4"})
            f["sev"] = SEV_MAP[(f["consequence"], f["confidence"])]
            text = f["statement"]
            if ASSERTIVE.search(text):
                f["wording_softened"] = True
                text = "请核实：" + text
            f["final_statement"] = text
            matched = [r["id"] for r in (f.get("related_phase1") or []) if self._same_phase1(f, r)]
            f["dup_of_phase1"] = matched
            f["dup_source"] = "定位+内容重合（速审档没有复核，按脚本判定）" if matched else ""
        if findings:
            fw["generated_at"] = now()
            dump(fw_path, fw)
        return bool(findings)

    def _same_problem(self, a, b, ra, rb):
        """两块各报一次的发现是不是同一个问题：定位有交集，而且已确定的事实里有相同的数字（两位以上）或文字大半相同。
        只看定位会把同一处的两件事并掉，所以定位之外还要有这一层。"""
        if not (set(a["loc"]) & set(b["loc"])):
            return False
        ta = norm(str(ra.get("problem") or "") + a["statement"])
        tb = norm(str(rb.get("problem") or "") + b["statement"])
        na = {t for t in NUMTOK.findall(ta) if len(t) > 1}
        nb = {t for t in NUMTOK.findall(tb) if len(t) > 1}
        return bool(na & nb) or difflib.SequenceMatcher(None, ta, tb).ratio() >= 0.6

    def dispose_fast(self, findings):
        """速审档的定论：读者在发现里直接写处置，脚本逐条过核对（与定论者是同一套，不放宽）；没写的、
        写得不合约的退成“需核实”并写明原因。读者各读各的，同一个问题被两块各报一次的由脚本并；
        处置不同的只在报告里互相指一下。抽查改判（overrides）重收后仍然生效。"""
        dpath = self.odir / "dispositions.json"
        disp = load(dpath, {}) or {}
        results = {}
        for f in findings:
            raw = f.get("_disp") if isinstance(f.get("_disp"), dict) else {}
            d = str(raw.get("disposition") or "").strip()
            rec, why = None, "读者没有给处置"
            if d in DISPOSITIONS + ("reject",):
                it = {"id": f["id"], "disposition": d, "edits": raw.get("edits"), "rebuttal": raw.get("rebuttal"),
                      **{k: str(raw.get(k) or "").strip() for k in ("problem", "basis", "need", "where", "what", "why", "then")}}
                cand = {g["id"] for g in findings if g["id"] != f["id"] and set(g["loc"]) & set(f["loc"])}
                rec, why = self._check_disposition(it, cand, f.get("sev"))
            if why or rec is None:
                why = str(why).split(": ", 1)[-1].strip()
                rec = {"id": f["id"], "disposition": "verify", "problem": "",
                       "what": str(f.get("suggest") or f.get("final_statement") or f["statement"]).strip(),
                       "why": why if why == "读者没有给处置" else f"读者给的处置不合约（{why}），按原陈述退为需核实",
                       "downgraded": d or "none"}
            results[f["id"]] = rec
        heads = [f for f in findings if results[f["id"]]["disposition"] in DISPOSITIONS]
        links, pairs, skipped = {}, set(), []
        for i, a in enumerate(heads):
            for b in heads[i + 1:]:
                ra, rb = results[a["id"]], results[b["id"]]
                if not (set(a["loc"]) & set(b["loc"])):
                    continue
                if ra["disposition"] != rb["disposition"]:
                    pairs.add(tuple(sorted((a["id"], b["id"]))))     # 同一处的两件事：各自成条，报告里互相指一下
                    skipped.append(f"{b['id']} → {a['id']}：处置不同（{DISP_LABEL[rb['disposition']]}与{DISP_LABEL[ra['disposition']]}），不并")
                    continue
                if not self._same_problem(a, b, ra, rb):
                    continue
                lo, hi = sorted((a, b), key=lambda g: (SEV_RANK.get(g.get("sev"), 9), g["id"]))
                links[hi["id"]] = lo["id"]
        memo = same_as_heads(links, {f["id"] for f in heads})
        for i in links:
            h = memo.get(i, i)
            if h == i:
                continue                                # 成环：这一条留作主条
            prev = dict(results[i])
            results[i] = {"id": i, "disposition": "merged", "same_as": h, "merged_by": "script",
                          "addendum": prev.get("problem") if prev.get("problem") != results[h].get("problem") else "",
                          "problem": prev.get("problem"), "prev": {k: v for k, v in prev.items() if k != "id"}}
        results.update({i: dict(r) for i, r in (disp.get("overrides") or {}).items() if i in results})
        disp.update(results=results, failed={}, related=sorted(pairs), reconciled=True, fast=True,
                    reconcile_skipped=sorted(skipped))
        dump(dpath, disp)
        return results

    def auto_fast(self):
        b = self.budget()
        waves = sorted(int(m.group(1)) for f in self.odir.glob("lines_wave*.json")
                       for m in [re.search(r"wave(\d+)", f.name)] if m)
        if not waves:
            self.launch_fast(1)
            waves = [1]
        for w in waves:
            self.collect(w)
            self.finalize_fast(w)
        # 最新一拨都交卷了、时间预算里还放得下一拨的，排队的块接着派（并发上限 4：上一拨没收口不派下一拨）。
        # 放不下的留着，要查就 --stage launch-queued
        first = load(self.odir / "lines_wave1.json", {}) or {}
        last = load(self.odir / f"lines_wave{waves[-1]}.json", {}) or {}
        try:
            elapsed = (_dt.datetime.now() - _dt.datetime.fromisoformat(str(first.get("generated_at")))).total_seconds() / 60
        except (TypeError, ValueError):
            elapsed = 0.0
        idle = []
        for ln in last.get("lines") or []:
            f = self.out / f"S8-line-{ln['line_id']}.json"
            data = (load(f, {}) or {}) if f.exists() else {}
            over = str(ln.get("deadline") or "") and _dt.datetime.now() >= _dt.datetime.fromisoformat(ln["deadline"])
            # 没交卷的、只写了骨架（outcome 还是 unfinished）且没到截止时刻的，都算还在读
            if not f.exists() or ((data.get("outcome") or "unfinished") == "unfinished" and not over):
                idle.append(ln["line_id"])
        if last.get("queued") and not idle and elapsed + float(b.get("wave_min", 14)) <= float(b.get("minutes", 60)):
            nxt = self.launch_fast(waves[-1] + 1)
            if nxt:
                print(f"[s8_host] 时间预算还够（已用 {elapsed:.0f} 分钟）：排队的块接着派了第 {waves[-1] + 1} 拨，"
                      f"任务书 {len(nxt)} 份，一条消息同时派出，截止 {nxt[0]['deadline'][11:16]}")
        summary, findings, kept = self.summarize()
        if findings:
            self.dispose_fast(findings)
            summary, findings, kept = self.summarize()
        n = self.writeback(kept)
        self.status(summary, kept)
        if n:
            print(f"[s8_host] 开放发现入单 {n} 条（source=open，evi=E4，fix=comment，批注按处置写）")
        return 0

    def spotcheck(self, only=None, limit=20):
        """抽查页（§15.18 第 7 步）：把“直接改”和 A 级的条目连同原文摆出来，主会话回原文看一眼，站不住的用
        --stage audit 改判。速审档没有独立复核，这一道是唯一的把关。返回打印的条数。"""
        summary, findings, kept = self.summarize()
        if only:
            rows = [f for f in findings if f["id"] == only]
        else:
            rows = sorted((f for f in kept if (f.get("disposition") or {}).get("disposition") == "fix" or f.get("sev") == "A"),
                          key=lambda f: (SEV_RANK.get(f.get("sev"), 9), f["id"]))[:limit]
        for f in rows:
            d = f.get("disposition") or {}
            k = d.get("disposition")
            print("=" * 64)
            print(f"{f['id']}｜{f.get('sev')} 级｜{DISP_LABEL.get(k, '')}｜读者 {f['line']}｜定位：{'、'.join(f['loc'][:8])}")
            print("已确定的事实：" + str(d.get("problem") or f.get("final_statement") or "")[:500])
            if k == "fix":
                print("改法：" + edits_text(d))
                print("依据：" + str(d.get("basis") or "")[:400] + (f"；另需：{d['need']}" if d.get("need") else ""))
            elif k == "supply":
                print(f"补什么：{d.get('need')}｜补在哪：{d.get('where')}")
            elif k == "verify":
                print(f"核实什么：{d.get('what')}｜去哪核实：{d.get('where')}\n为什么报告内定不了：{d.get('why')}｜核实后：{d.get('then')}")
            seen = set()
            for e in d.get("edits") or []:                 # 改法落在哪：整段原文
                tgt = self._edit_target(e)
                if tgt:
                    print(f"  原文 {e['loc']}{'[' + e['cell'] + ']' if e.get('cell') else ''}：{tgt[1][:700]}")
                    seen.add(e["loc"])
            for q in f.get("quotes") or []:
                if q.get("loc") not in seen:
                    seen.add(q.get("loc"))
                    print(f"  引文 {q['loc']}：“{q['text']}”")
            for l in f["loc"]:
                if l in seen or not self.valid_loc(l):
                    continue
                seen.add(l)
                if l in self.R.by_tid:
                    t = self.R.by_tid[l]
                    print(f"  相关表 {l} {self.R.table_label(t)}（{len(t.get('grid') or [])} 行）：" +
                          "；".join(" | ".join(str(c or "") for c in row) for row in (t.get("grid") or [])[:6])[:420])
                else:
                    print(f"  相关段 {l}：{str(self.R.by_pid[l].get('text') or '')[:280]}")
            if f.get("dup_of_phase1"):
                print("  一期同题：" + "、".join(f["dup_of_phase1"]))
        print("-" * 64)
        print(f"共 {len(rows)} 条。站不住的改判：--stage audit --line <编号> --note "
              "'{\"disposition\": \"verify\", \"what\": \"…\", \"where\": \"…\", \"why\": \"…\", \"audit_reason\": \"…\"}'")
        return len(rows)

    def _status_fast(self, summary):
        lines = summary["lines"].get("detail") or []
        units = summary.get("units") or {}
        waiting = [ln["line_id"] for ln in lines if ln.get("outcome") == "not_started"]
        if not lines:
            return "文档没有段落，分不出阅读块"
        dl, left = units.get("deadline"), ""
        if dl:
            try:
                m = int((_dt.datetime.fromisoformat(dl) - _dt.datetime.now()).total_seconds() // 60)
                left = "，已过截止时间" if m <= 0 else f"，还剩 {m} 分钟"
            except (TypeError, ValueError):
                left = ""
        if waiting and left != "，已过截止时间":
            return (f"等 {len(waiting)} 个读者产出 tasks/out/S8-line-*.json（截止 {str(dl)[11:16] if dl else '—'}{left}）；"
                    "一条消息同时派出，别一个个派")
        if waiting:
            return f"已过截止时间：没交卷的 {len(waiting)} 块记为未查完，现在重跑本脚本收卷"
        tail = (f"；还有 {units.get('queued', 0)} 块没排进时间预算，要查就 --stage launch-queued 再派一拨（约 15 分钟）"
                if units.get("queued") else "")
        return f"这一拨已收口{tail}"

    # ------------------------------------------------------------ collect
    def collect(self, wave):
        lw = load(self.odir / f"lines_wave{wave}.json", {}) or {}
        lines = lw.get("lines") or []
        outs = [(ln, self.out / f"S8-line-{ln['line_id']}.json") for ln in lines]
        if not any(f.exists() for _, f in outs):
            return False
        idmap = load(self.odir / "idmap.json", {}) or {}
        packs = load(self.odir / "review_packets.json", {}) or {}
        counter = [max([int(v[1:]) for v in idmap.values()] or [0])]

        def oid(key):
            if key not in idmap:
                counter[0] += 1
                idmap[key] = f"O{counter[0]:04d}"
            return idmap[key]

        findings, rejected, doubts = [], [], []
        for ln, f in outs:
            if not f.exists():
                continue                        # 还没交卷的线不算“输出不合约”（否则没启动的线会被记成被剔除的发现）
            data = load(f, {}) or {}
            fs = data.get("findings") if isinstance(data, dict) else None
            if not isinstance(fs, list):
                rejected.append({"line": ln["line_id"], "reason": "输出不是约定的 JSON（缺 findings 数组）", "file": f.name})
                fs = []
            for i, x in enumerate(fs):
                if not isinstance(x, dict):
                    continue
                key = f"{ln['line_id']}#{i}"
                rec = {"id": oid(key), "line": ln["line_id"], "wave": wave, "key": key,
                       "kind": x.get("kind") if x.get("kind") in KINDS else "原文错误",
                       "consequence": x.get("consequence") if x.get("consequence") in CONS else "中",
                       "confidence": x.get("confidence") if x.get("confidence") in CONF else "弱",
                       "statement": str(x.get("statement") or "").strip(), "suggest": str(x.get("suggest") or "").strip(),
                       "loc": [l for l in (x.get("loc") or []) if self.valid_loc(l)],
                       "search_terms": [str(t) for t in (x.get("search_terms") or [])][:12],
                       "nearest": [l for l in (x.get("nearest") or []) if self.valid_loc(l)][:8],
                       "strategy": str(x.get("strategy") or ""), "verdict": None}
                if self.fast:      # 速审档：读者在发现里直接写的处置，收卷后在 dispose_fast 里核对
                    rec["_disp"] = ({k: x.get(k) for k in DISP_FIELDS if x.get(k) not in (None, "", [])}
                                    if x.get("disposition") else None)
                quotes = x.get("quotes") or []
                rec["quotes"] = [{"loc": q.get("loc"), "text": str(q.get("text"))} for q in quotes
                                 if isinstance(q, dict) and self.verify_quote(q)]
                rec["quotes_rejected"] = len(quotes) - len(rec["quotes"])
                if not rec["statement"] or not (rec["loc"] or rec["nearest"]):
                    rejected.append({**rec, "reason": "没有陈述，或不指向任何具体段落（通用说教）"})
                elif rec["kind"] == "原文错误" and not rec["quotes"]:
                    rejected.append({**rec, "reason": "原文错误类发现没有一条引文通过核对"})
                elif rec["kind"] == "缺失" and not (rec["search_terms"] and rec["nearest"]):
                    doubts.append({**rec, "reason": "缺失类发现钉不住证据：缺检索轨迹或最近相关段落"})
                else:
                    rec["loc"] = rec["loc"] or rec["nearest"][:2]
                    rec["related_phase1"] = self.phase1_related(rec["loc"])
                    # 深度审查已报、还没回收进问题单的候选也算“已查出”：读者再报同一个问题的不新开条目，
                    # 等候选回收后挂到它上面作补充（writeback 按 semantic.candidate_key 对回）
                    rec["related_phase1"] += self.s4_related(rec["loc"])
                    findings.append(rec)
            for x in (data.get("doubts") or []) if isinstance(data, dict) else []:
                if isinstance(x, dict) and x.get("note"):
                    doubts.append({"line": ln["line_id"], "note": str(x["note"])[:200],
                                   "loc": [l for l in (x.get("loc") or []) if self.valid_loc(l)]})
        self._cluster(findings)
        head_of = {}
        for f in sorted(findings, key=lambda z: z["id"]):
            head_of.setdefault(f["cluster"], f)
        for f in findings:        # 同一簇进同一个复核包：两条线撞上同一个问题时，由复核者判并入哪一条
            head = head_of[f["cluster"]]
            f["chapter"] = next((self.chapter_title(l) for l in head["loc"] if self.chapter_title(l)), "")
        # 复核包：按章、每包 ≤10 条；已入包的条目不重复入包
        packed = {i for p in packs.values() for i in p.get("ids") or []}
        groups = {}
        if not self.fast:          # 速审档没有复核环节：不出复核包
            for f in sorted(findings, key=lambda z: z["id"]):
                if f["id"] not in packed:
                    groups.setdefault(f["chapter"], []).append(f)
        n_pack = len(packs)
        trace = dt.read_trace(self.run_dir)
        pending = []                      # 先定包再渲染：同簇条目分在别的包里时，要能把它的编号和陈述列出来
        size = int(self.budget().get("review_batch", 10))     # 内存紧张时调小：每包越小，单个复核者越轻
        for ch, fs in groups.items():
            for k in range(0, len(fs), size):
                part = fs[k:k + size]
                n_pack += 1
                name = f"S8-review-W{wave}-b{n_pack:02d}"
                packs[name] = {"ids": [f["id"] for f in part], "chapter": ch}
                for f in part:
                    f["review_packet"] = name
                pending.append((name, ch, part))
        for name, ch, part in pending:
            lns = sorted({f["line"] for f in part})
            read_locs = sorted({h for e in trace if e.get("tool") and e.get("line") in lns for h in e.get("hit") or []})
            body = []
            for f in part:
                body.append(
                    f"- **{f['id']}**（线 {f['line']}，{f['kind']}，后果 {f['consequence']}，把握 {f['confidence']}；同组 {f['cluster']}）\n"
                    f"  - 陈述：{f['statement']}\n"
                    f"  - 建议：{f['suggest'] or '—'}\n"
                    f"  - 定位：{'、'.join(f['loc'])}")
                for q in f["quotes"][:6]:
                    body.append(f"    - 原文 {q['loc']}：“{q['text'][:160]}”")
                if f["kind"] == "缺失":
                    body.append(f"    - 检索轨迹：{'、'.join(f['search_terms'])}；最近相关：{'、'.join(f['nearest'])}")
                for r in f["related_phase1"][:4]:
                    body.append(f"    - 定位重叠的一期条目 {r['id']}：{r['detail'][:100]}")
                others = [g for g in findings if g is not f and g["cluster"] == f["cluster"]]
                if others:      # 定位重叠被聚成同簇：可能是几条线撞上同一件事，由复核者判是不是、并入哪一条
                    body.append("    - 同簇条目（可能是同一个问题）：" + "；".join(
                        f"{g['id']}（{g.get('review_packet') or '—'}）{g['statement'][:60]}" for g in others[:12]))
            (self.tasks / f"{name}.md").write_text(self.render("s8_review", {
                "PACKET_ID": name, "ROLE": "复核者", "CHAPTER": ch or "（未归章）",
                "READ_LOCS": "、".join(read_locs[:80]) or "（无轨迹）", "FINDINGS": "\n".join(body),
                "OUTPUT_NAME": name, "REVIEW_LINE": name}), encoding="utf-8")
        if not self.fast:
            dump(self.odir / "review_packets.json", packs)
        dump(self.odir / "idmap.json", idmap)
        prev = load(self.odir / f"findings_wave{wave}.json", {}) or {}
        old = {f["id"]: f for f in prev.get("findings") or []}
        for f in findings:                      # 复核结论由 finalize 从复核文件重算；这里只保留入包信息
            if f["id"] in old and old[f["id"]].get("review_packet"):
                f["review_packet"] = old[f["id"]]["review_packet"]
        dump(self.odir / f"findings_wave{wave}.json", {
            "wave": wave, "generated_at": now(), "findings": findings, "rejected": rejected, "doubts": doubts})
        return True

    def _cluster(self, findings):
        parent = list(range(len(findings)))

        def find(i):
            while parent[i] != i:
                parent[i] = parent[parent[i]]
                i = parent[i]
            return i

        owner = {}
        for i, f in enumerate(findings):
            for loc in f["loc"]:
                if loc in owner:
                    parent[find(i)] = find(owner[loc])
                else:
                    owner[loc] = i
        groups = {}
        for i in range(len(findings)):
            groups.setdefault(find(i), []).append(i)
        for gi, idxs in enumerate(sorted(groups.values(), key=lambda g: min(g)), 1):
            for i in idxs:
                findings[i]["cluster"] = f"W-C{gi:02d}"

    # ------------------------------------------------------------ finalize
    def finalize(self, wave):
        fw_path = self.odir / f"findings_wave{wave}.json"
        fw = load(fw_path, {}) or {}
        findings = fw.get("findings") or []
        if not findings:
            return False
        reviews = {}
        for f in sorted(self.out.glob(f"S8-review-W{wave}-*.json")):
            for r in (load(f, {}) or {}).get("reviews") or []:
                if isinstance(r, dict) and r.get("id"):
                    r["_file"] = f.name
                    reviews[r["id"]] = r
        for f in findings:
            r = reviews.get(f["id"])
            if not r:
                continue
            v = str(r.get("verdict") or "")
            v = VERDICT_ALIAS.get(v, v if v in STATUS else "upheld")
            reb = [q for q in (r.get("rebuttal") or []) if isinstance(q, dict) and self.verify_quote(q)]
            note = ""
            if v == "overturned" and not reb:
                v, note = "upheld", "推翻没有带定位并通过核对的反证，按未推翻处理"
            conf = f["confidence"]
            if v == "weakened" and conf != "弱":
                conf = CONF[CONF.index(conf) + 1]
            f.update({"verdict": v, "confidence_final": conf, "rebuttal": reb,
                      "restated": str(r.get("restated") or "").strip(), "review_reason": str(r.get("reason") or "")[:400],
                      "review_file": r["_file"], "review_note": note,
                      "conflict_with": [str(x) for x in r.get("conflict_with") or []],
                      "dup_of_phase1": [x for x in (r.get("dup_of_phase1") or []) if x in self.issue_by_id()]
                      if r.get("dup_of_phase1") is not None else None})
            _ids = {x["id"] for x in findings if x["id"] != f["id"]}
            f["dup_of_open"] = [x for x in (r.get("dup_of_open") or []) if x in _ids]
        # 深度档：高后果发现的第二个独立复核者
        second = {}
        for f in sorted(self.out.glob(f"S8-second-W{wave}-*.json")):
            for r in (load(f, {}) or {}).get("reviews") or []:
                if isinstance(r, dict) and r.get("id"):
                    second[r["id"]] = r
        need_second = []
        for f in findings:
            r = second.get(f["id"])
            if r:
                reb = [q for q in (r.get("rebuttal") or []) if isinstance(q, dict) and self.verify_quote(q)]
                rv = VERDICT_ALIAS.get(str(r.get("verdict") or ""), str(r.get("verdict") or ""))
                if rv == "overturned" and reb:
                    f.update({"verdict": "second", "rebuttal": reb, "second_reason": str(r.get("reason") or "")[:400]})
                elif rv == "weakened" and f.get("verdict") == "upheld":
                    # 第二票说“说重了”而第一票没削：两票看的是同一句原陈述，取更窄的说法、把握降一级
                    rest = str(r.get("restated") or "").strip()
                    f.update({"verdict": "weakened", "second": "weakened", "second_reason": str(r.get("reason") or "")[:400],
                              "confidence_final": CONF[min(CONF.index(f["confidence_final"]) + 1, len(CONF) - 1)]})
                    if rest:
                        f["restated"] = rest
                else:
                    f["second"] = "support"
            elif (self.tier() == "deep" and f.get("verdict") in ("upheld", "weakened") and f["consequence"] == "高"):
                need_second.append(f)
        packets = load(self.odir / "second_packets.json", {}) or {}
        covered = {i for p in packets.values() for i in p.get("ids") or []}
        need_second = [f for f in need_second if f["id"] not in covered]
        if need_second:
            name = f"S8-second-W{wave}-b{len(packets) + 1:02d}"
            packets[name] = {"ids": [f["id"] for f in need_second]}
            dump(self.odir / "second_packets.json", packets)
            body = "\n".join(f"- **{f['id']}** {f['statement']}\n  - 定位：{'、'.join(f['loc'])}" for f in need_second)
            (self.tasks / f"{name}.md").write_text(self.render("s8_review", {
                "PACKET_ID": name, "ROLE": "第二独立复核者（只针对高后果发现）", "CHAPTER": "跨章",
                "READ_LOCS": "（不提供；请自行检索）", "OUTPUT_NAME": name, "REVIEW_LINE": name,
                "FINDINGS": "这是对高后果发现的第二次独立投票：overturned（须带反证）、weakened（给 restated）或 upheld。你看的是调查员的原陈述，不是第一票的更正。\n" + body}),
                encoding="utf-8")
        by_id = {x["id"]: x for x in findings}
        merged_ids = set()
        for f in findings:
            if f.get("verdict") in (None, "second"):
                f["sev"] = f.get("sev") or SEV_MAP[(f["consequence"], f["confidence"])]
            else:
                f["sev"] = SEV_MAP[(f["consequence"], f["confidence_final"])]
            f["status"] = STATUS.get(f.get("verdict"), "待复核")
            refs = []
            if f.get("verdict") in ("upheld", "weakened"):
                # 并入的对方必须自己站得住；互相指认时保留编号在前的，不成环
                for x in f.get("dup_of_open") or []:
                    g = by_id.get(x)
                    if x not in merged_ids and g is not None and g.get("verdict") in ("upheld", "weakened"):
                        refs.append(x)
            f["dup_of_open"] = refs
            if refs:
                f["status"] = "并入 " + "、".join(refs) + "（同一个问题，不重复计数）"
                merged_ids.add(f["id"])
            f["evi"] = "E4"
            text = f.get("restated") or f["statement"]
            if ASSERTIVE.search(text):
                f["wording_softened"] = True
                text = "请核实：" + text
            f["final_statement"] = text
            if f.get("dup_of_phase1") is None:
                f["dup_of_phase1"] = [r["id"] for r in f.get("related_phase1") or []]
                f["dup_source"] = "定位重叠（复核者未判，兜底）"
            else:
                f["dup_source"] = "复核者判定"
        fw["generated_at"] = now()
        dump(fw_path, fw)
        return True

    # ------------------------------------------------------------ 定论（方案 §15.17）
    def _flat_texts(self):
        """全文每个段落、每个表格单元的文本（去空白）：“改法里的新值在报告别处有没有同值”用。"""
        if getattr(self, "_flat", None) is None:
            flat = {p["pid"]: norm(p.get("text") or "") for p in self.R.paras}
            for t in self.R.tables:
                for ri, row in enumerate(t.get("grid") or []):
                    for ci, cell in enumerate(row):
                        flat[f"{t['tid']}#r{ri}c{ci}"] = norm(cell)
            self._flat = flat
        return self._flat

    def _edit_target(self, e):
        """改法所指的（键, 原文）：段落用 pid，表格单元用 “T012#r3c4”。找不到返回 None。"""
        loc = str(e.get("loc") or "")
        if e.get("cell"):
            m = re.fullmatch(r"r(\d+)c(\d+)", str(e["cell"]))
            grid = (self.R.by_tid.get(loc) or {}).get("grid") or []
            if m and int(m.group(1)) < len(grid) and int(m.group(2)) < len(grid[int(m.group(1))]):
                return f"{loc}#{e['cell']}", str(grid[int(m.group(1))][int(m.group(2))] or "")
            return None
        p = self.R.by_pid.get(loc)
        return (loc, str(p.get("text") or "")) if p is not None else None

    def _new_numbers(self, before, after, own_key):
        """改法新引入的数值在报告别处有没有同值。没有新数值返回 None；都有同值返回其中最弱的一档
        （“unit”带后面跟的单位或字样的同值，“value”仅数值相同）；有一个找不到就返回空串。
        这是必要条件不是充分条件：改法对不对仍看定论者给的依据。"""
        new = Counter(NUMTOK.findall(after)) - Counter(NUMTOK.findall(before))
        if not new:
            return None
        flat = self._flat_texts()

        def elsewhere(s):
            return any(k != own_key and s in v for k, v in flat.items())

        left, lvl = dict(new), "unit"
        for m in NUMTOK.finditer(after):
            tok = m.group()
            if not left.get(tok):
                continue
            left[tok] -= 1
            # 表号、图号、条款号要连前面的字样一起找同值：溪山实测，顺延出来的“表4.1.1”被章节号“4.1.1 河流水系”当成了同值
            pre = PREFIX.search(after[:m.start()].rstrip())
            pre = pre.group() if pre else ""
            ctx = re.split("[" + re.escape(STOP_CTX) + r"\s]", after[m.end():], maxsplit=1)[0][:6]
            if ctx and elsewhere(norm(pre + tok + ctx)):
                continue
            rx = re.compile((r"(?<![\d.])" if not pre else "") + re.escape(pre + tok) + r"(?![\d.])")
            if any(k != own_key and rx.search(v) for k, v in flat.items()):
                lvl = "value"
            else:
                return ""
        return lvl

    def _check_disposition(self, it, cand, sev=None):
        """校验定论者的一条产出。返回 (定论记录, 不合约的理由)；理由非空时这条不入库，整包要重交。
        能降级的不判失败：改法定位不到、新值无同值、陈述不肯定、推翻没带反证——都退成“需核实”并写明原因。
        新值在报告里没有同值、但定论者用 why_new 写明了来由（如表号顺延）的单处改法保留，标 why_new。"""
        fid = str(it.get("id") or "")
        rec = {"id": fid, **{k: str(it.get(k) or "").strip() for k in
                             ("problem", "basis", "need", "where", "what", "why", "then", "addendum")}}
        same = str(it.get("same_as") or "").strip()
        if same:
            if same == fid or same not in cand:
                return None, f"{fid}: same_as 指向 {same or '空'}，不在可并的条目里"
            rec.update({"same_as": same, "disposition": "merged"})
            return rec, ""
        d = str(it.get("disposition") or "").strip()
        if d not in DISPOSITIONS + ("reject",):
            return None, f"{fid}: disposition 不是 fix/supply/verify/reject（{d or '缺'}）"
        rec["disposition"] = d
        if not rec["problem"]:
            return None, f"{fid}: 缺 problem（已确定的事实，一句话）"

        if d == "fix":
            edits = it.get("edits")
            if not isinstance(edits, list) or not edits:
                return None, f"{fid}: fix 没有 edits"
            ok, notes = [], []
            for e in edits:
                if not isinstance(e, dict):
                    continue
                before, after = str(e.get("before") or ""), str(e.get("after") or "")
                tgt = self._edit_target(e)
                if tgt is None or not before.strip() or not after.strip():
                    notes.append(f"{e.get('loc')}「{before[:30]}」→「{after[:30]}」定位不到或改动为空")
                    continue
                key, text = tgt
                cnt, raw = locate(text, before)
                if cnt != 1:
                    notes.append(f"{e.get('loc')}「{before[:30]}」在原文出现 {cnt} 次（须恰 1 次）")
                    continue
                if raw == after:
                    notes.append(f"{e.get('loc')}「{before[:30]}」→「{after[:30]}」改动为空")
                    continue
                x = {"loc": str(e.get("loc") or ""), "before": raw, "after": after}
                if norm(after) == norm(raw):
                    x["whitespace"] = True        # 只动空白的改法（标题去掉制表符、编号后补空格）：溪山、瓦埠湖实测，原先是按“改动为空”退掉的
                if e.get("cell"):
                    x["cell"] = str(e["cell"])
                if INSTRUCTION.search(after):
                    notes.append(f"「{after[:30]}」是改动说明而不是改后的文字（挪表题、拆行这类结构性改动写不成逐字替换）")
                    continue
                lvl = self._new_numbers(raw, after, key)
                if lvl is not None:
                    x["numeric"] = True
                if lvl == "":
                    why_new = str(e.get("why_new") or "").strip()
                    if len(why_new) < 6:
                        notes.append(f"「{after[:30]}」的新数值在报告别处没有同值")
                        continue
                    x["why_new"] = why_new       # 表号顺延之类由报告自身顺序推出来的新值：保留，报告里标明“报告内无同值”
                elif lvl:
                    x["corroboration"] = lvl
                ok.append(x)
            if notes:
                rec["edit_notes"] = notes
            if not ok or notes:
                # 有一处没过核对，整套改法就不完整：瓦埠湖放量实测，表号顺延的 5 处里顺延出来的新号没有同值、被摘掉，
                # 剩下 4 处照用反而造成新的重号。整套留作建议改法，退为需核实
                if any("改动说明" in x for x in notes):      # 瓦埠湖放量：挪表题的改法写成了“（以下另起一段作表题）表7.2.1 …”
                    rec.update({"disposition": "supply", "downgraded": "fix_structural",
                                "need": "结构性改动，改后的文字不是逐字替换：" + "；".join(str(e.get("after")) for e in edits if isinstance(e, dict)),
                                "where": rec["basis"]})
                    return rec, ""
                if ok:
                    full = edits_text({"edits": edits})
                    rec.update({"disposition": "verify", "downgraded": "fix", "where": rec["basis"],
                                "what": f"建议改法（整套）：{full}。其中 {len(notes)} 处没过脚本的核对，整套核对后再用",
                                "why": "；".join(notes)})
                    return rec, ""
                what = ("改法在原文里定位不到（原文片段不逐字，或出现次数不是一次），请核对后修改"
                        if any("没有同值" not in x for x in notes) else "改法的新数值在报告别处找不到同值，报告内确认不了新值，请核对来源后修改")
                rec.update({"disposition": "verify", "downgraded": "fix", "what": what, "why": "；".join(notes)})
                return rec, ""
            rec["edits"] = ok
            # 瓦埠湖放量：A 级发现把征地费 926.16 改成 6060.94、连带总投资 +5134 万并要重算经济评价——牵动头条数字、
            # 还带连锁修正的数字改法不进“直接改”，建议改法留着，退为需核实。同一问题另两位定论者本来就判的需核实
            if sev == "A" and any(x.get("numeric") for x in ok) and (any(x.get("why_new") for x in ok) or rec["need"]):
                rec.update({"disposition": "verify", "downgraded": "fix_cascade",
                            "what": f"建议改法：{edits_text(rec)}；这是 A 级问题、改的又是数字，改后还有别的数要跟着重算，先确认口径再改"
                                    + (f"。改后还要：{rec['need']}" if rec["need"] else ""),
                            "where": rec["basis"], "then": rec["then"] or "确认后按建议改法修改，连锁要改的数一并重算",
                            "why": "改法牵动关键数字并带连锁重算，按规则不列入“直接改”，由作者确认依据后动手"})
                return rec, ""
            if hedged(rec["problem"] + " " + rec["basis"]):
                rec.update({"disposition": "verify", "downgraded": "fix", "what": f"确认后改：{edits_text(rec)}",
                            "where": rec["basis"], "why": "定论者的陈述不肯定（含“疑似/可能/请核实”一类字眼），不算定论"})
            return rec, ""

        if d == "supply":
            if len(rec["need"]) < 6:
                return None, f"{fid}: supply 的 need 太短或缺失"
            if hedged(rec["need"]):
                rec.update({"disposition": "verify", "downgraded": "supply", "what": rec["need"],
                            "why": "“补什么”的措辞不肯定（含“疑似/可能”一类字眼）"})
            return rec, ""
        if d == "verify":
            if len(rec["what"]) < 6 or len(rec["why"]) < 6:
                return None, f"{fid}: verify 缺 what（核实什么）或 why（为什么报告内定不了）"
            return rec, ""
        reb = [q for q in (it.get("rebuttal") or []) if isinstance(q, dict) and self.verify_quote(q)]
        if not reb:
            rec.update({"disposition": "verify", "downgraded": "reject", "what": "定论者认为本条不成立，但没有给出可核对的原文反证",
                        "why": rec["problem"]})
            return rec, ""
        rec["rebuttal"] = reb
        return rec, ""

    def _disp_body(self, f, ids, kept):
        """定论任务书里一条发现的全部输入。"""
        # 同位置 = 定位有交集。瓦埠湖试跑：两条共用 P0459 的同一个取值问题，定位交并比只有 1/3，按 0.5 的门槛没被列成“同位置”
        near = sorted([g for g in kept if g["id"] != f["id"] and set(g["loc"]) & set(f["loc"])],
                      key=lambda g: -_jac(g["loc"], f["loc"]))[:12]
        lines = [f"- **{f['id']}**（等级 {f.get('sev')}，{f['kind']}，线 {f['line']}，复核："
                 f"{'削弱后保留' if f.get('verdict') == 'weakened' else '未推翻'}）",
                 f"  - 陈述：{(f.get('final_statement') or f['statement'])[:500]}"]
        if f.get("suggest"):
            lines.append(f"  - 调查员的建议（没定论，常写“请核实”，不要照抄）：{f['suggest'][:200]}")
        lines.append(f"  - 定位：{'、'.join(f['loc'][:6])}")
        for q in f["quotes"][:4]:
            lines.append(f"    - 原文 {q['loc']}：“{q['text'][:160]}”")
        if f["kind"] == "缺失":
            lines.append(f"  - 检索轨迹：{'、'.join(f['search_terms'][:8])}；最近相关：{'、'.join(f['nearest'][:4])}")
        iss = self.issue_by_id()
        tag = "复核者判为同一个问题" if f.get("dup_source") == "复核者判定" else "定位重叠，复核者未判"
        for iid in (f.get("dup_of_phase1") or [])[:3]:
            it = iss.get(iid)
            if it:
                lines.append(f"  - 同位置的一期条目（{tag}）{iid}：{str(it.get('detail') or '')[:120]}")
        inside = [g["id"] for g in near if g["id"] in ids]
        if inside:
            lines.append(f"  - 本包里同位置的条目（可能是同一个问题，也可能不是）：{'、'.join(inside)}")
        for g in near:
            if g["id"] not in ids:
                lines.append(f"  - 别包里同位置的条目 {g['id']}：“{(g.get('final_statement') or g['statement'])[:70]}”")
        if f.get("review_reason"):
            lines.append(f"  - 复核者的话：{f['review_reason'][:200]}")
        return "\n".join(lines)

    def dispose(self, kept):
        """定论环节。kept 是复核后保留（未被并入）的发现：没出过包的按章出定论任务书，同一位置的排在一起；
        交了卷的校验入册（open/dispositions.json）。返回定论包 {名称: [ids]}。
        任务书与产出一一对应：tasks/S8-dispose-bNN.md ↔ tasks/out/S8-dispose-bNN.json。"""
        dpath = self.odir / "dispositions.json"
        disp = load(dpath, {}) or {}
        results, failed = disp.setdefault("results", {}), disp.setdefault("failed", {})
        checked = disp.setdefault("checked", {})
        ppath = self.odir / "dispose_packets.json"
        packets = load(ppath, {}) or {}
        by = {f["id"]: f for f in kept}
        packed = {i for p in packets.values() for i in p.get("ids") or []}
        size = max(1, int(self.budget().get("dispose_batch", 10)))
        groups = {}
        pending2 = self.pending_second_ids()
        for f in sorted(kept, key=lambda z: (z.get("chapter") or "", z["loc"][0] if z["loc"] else "", z["id"])):
            # 深度档高后果发现还在等第二复核者：先别定论，否则第二票推翻/削弱后定论要重做
            if f["id"] not in packed and f["id"] not in results and f["id"] not in pending2:
                groups.setdefault(f.get("chapter") or "", []).append(f)
        n = len(packets)
        main, rest = [], []
        for ch, fs in groups.items():
            full, rem = divmod(len(fs), size)
            main += [(ch, fs[k * size:(k + 1) * size]) for k in range(full)]
            rest.extend(fs[full * size:])          # 小章凑不满一包的余头，合成跨章包，省得一两条也占一个定论者
        main += [("跨章", rest[k:k + size]) for k in range(0, len(rest), size)]
        for ch, part in main:
            n += 1
            packets[f"S8-dispose-b{n:02d}"] = {"ids": [f["id"] for f in part], "chapter": ch}
        if groups:
            dump(ppath, packets)
        for name, p in packets.items():
            task = self.tasks / f"{name}.md"
            part = [by[i] for i in p.get("ids") or [] if i in by]
            if task.exists() or not part:
                continue
            body = "\n".join(self._disp_body(g, {x["id"] for x in part}, kept) for g in part)
            task.write_text(self.render("s8_dispose", {
                "PACKET_ID": name, "CHAPTER": p.get("chapter") or "（未归章）", "N": len(part),
                "DISP_STEPS": int(self.budget().get("dispose_steps", 25)),
                "REVIEW_LINE": "DISP" + name.rsplit("-b", 1)[-1], "OUTPUT_NAME": name, "FINDINGS": body}),
                encoding="utf-8")
        for name, p in packets.items():
            ids = [i for i in p.get("ids") or [] if i in by]
            if not ids or all(i in results for i in ids):
                failed.pop(name, None)
                continue
            f = self.out / f"{name}.json"
            if not f.exists():
                continue
            stamp = [f.stat().st_mtime_ns, f.stat().st_size]
            if checked.get(name) == stamp:
                continue                    # 这个版本交的卷已经校验过、不合约：等重交（骨架版本常先被记成不合约，交齐后自动清掉）
            data = load(f, {}) or {}
            raw = data.get("items") if isinstance(data, dict) else None
            items = raw if isinstance(raw, list) else []
            errs = [] if isinstance(raw, list) else ["输出不是约定的 JSON（缺 items 数组）"]
            got = {str(x.get("id") or ""): x for x in items if isinstance(x, dict)}
            for i in ids:
                if i not in got:
                    errs.append(f"{i}: 没有给出定论")
            ok = {}
            for i, x in got.items():
                if i not in ids:
                    continue                # 不是本包的条目，忽略
                # 可并的只限本包和同位置（定位有交集）的条目
                cand = set(ids) | {g["id"] for g in kept if g["id"] != i and set(g["loc"]) & set(by[i]["loc"])}
                rec, why = self._check_disposition(x, cand, (by.get(i) or {}).get("sev"))
                if why:
                    errs.append(why)
                else:
                    ok[i] = rec
            checked[name] = stamp
            if errs:
                failed[name] = errs
                continue
            failed.pop(name, None)          # 瓦埠湖实测：骨架版本被记成不合约，重交合格后旧记录没清，状态一直报不合约
            results.update(ok)
            results.update({i: dict(r) for i, r in (disp.get("overrides") or {}).items() if i in ids})   # 抽查改判过的，重收后仍是改判的
        dump(dpath, disp)
        # 归并任务书要用收卷之后的主条：瓦埠湖放量实测，拿收卷前的 kept 出的任务书只列了 89 条主条（应为 146 条）
        self._reconcile(disp, self.summarize()[2])
        dump(dpath, disp)
        return packets

    def audit(self, fid, rec):
        """抽查改判。定论入库之后，终审抽查回原文，发现某条的改法其实站不住（溪山实测：“转弯角为62.30。”
        被定成补“°”，可它也可能是 62°30′）——在这里改判，原记录留在 prev 里，报告里标“抽查改判”。
        改判后的记录同样要过脚本的核对。返回 (是否改了, 说明)。"""
        dpath = self.odir / "dispositions.json"
        disp = load(dpath, {}) or {}
        results = disp.setdefault("results", {})
        old = results.get(fid) or {}
        if old.get("disposition") not in DISPOSITIONS:
            return False, f"{fid} 不是已定论的主条，不能改判"
        FIELDS = ("problem", "basis", "need", "where", "what", "why", "then")
        new = {k: str(rec[k] if k in rec else (old.get(k) or "")).strip() for k in FIELDS}
        new.update(id=fid, disposition=str(rec.get("disposition") or old.get("disposition") or ""),
                   audit_reason=str(rec.get("audit_reason") or "").strip())
        if rec.get("edits"):
            new["edits"] = rec["edits"]
        if isinstance(rec.get("rebuttal"), list):
            new["rebuttal"] = rec["rebuttal"]
        if new["disposition"] == old.get("disposition") and not new.get("audit_reason"):
            return False, "处置没变，也没写改判理由"
        checked, why = self._check_disposition(new, set(), None)
        if why:
            return False, why
        checked.update(downgraded="audit", audit_reason=new["audit_reason"], prev=dict(old))
        disp.setdefault("overrides", {})[fid] = checked
        results[fid] = checked
        dump(dpath, disp)
        return True, f"{fid} 改判为 {DISP_LABEL.get(checked['disposition'], checked['disposition'])}（原：{DISP_LABEL.get(old.get('disposition'), '')}）"

    def _reconcile(self, disp, kept):
        """终审归并：各定论包是分开定的，同一个问题常被两个包各定一遍（瓦埠湖放量实测：年运行费、征地费口径、
        表 6.3.7 行名错位都各定了一次，结论还不一样）。全部包收齐后出一份归并任务书，
        归并者只看陈述和定位、不回原文，把同一个问题的并成一条。被并的主条原定论留在 prev 里。"""
        packets = load(self.odir / "dispose_packets.json", {}) or {}
        results, failed = disp.setdefault("results", {}), disp.setdefault("failed", {})
        heads = [f for f in kept if (f.get("disposition") or {}).get("disposition") in DISPOSITIONS]
        if not packets or not heads or disp.get("reconciled"):
            return ""
        if not self.work_settled():
            return ""                                   # 还有线/复核没收口，定论还可能增加或变化，先不归并
        if any((f.get("disposition") or {}).get("disposition") not in DISPOSITIONS for f in kept):
            return ""                                   # 还有保留发现没定论（新出的定论包未收），不能拿旧名单先归并
        by = {f["id"]: f for f in heads}
        if any(i in by and i not in results for p in packets.values() for i in p.get("ids") or []):
            return ""                                   # 还有包没交齐
        task, out = self.tasks / "S8-reconcile.md", self.out / "S8-reconcile.json"
        if not task.exists() or disp.get("reconcile_heads") != len(heads):
            def _act(f):                                  # 动作摘要：归并者据此判断哪条的结论更完整、该留哪条
                d = f.get("disposition") or {}
                s = edits_text(d) if d.get("disposition") == "fix" else (d.get("need") or d.get("what") or "")
                return str(s or "").replace("\n", " ")[:300]
            def _line(f):
                d = f.get("disposition") or {}
                return (f"- **{f['id']}**（{f.get('sev')}，{DISP_LABEL[d['disposition']]}，{'、'.join(f['loc'][:4])}）："
                        f"{str(d.get('problem') or '')[:260]}｜动作：{_act(f)}")
            body = "\n".join(_line(f) for f in sorted(heads, key=lambda z: (SEV_RANK.get(z.get("sev"), 9), z["id"])))
            task.write_text(self.render("s8_reconcile", {"PACKET_ID": "S8-reconcile", "N": len(heads), "FINDINGS": body}),
                            encoding="utf-8")
            disp["reconcile_heads"] = len(heads)
            disp.pop("reconcile_checked", None)          # 名单变了：旧产出按新名单重新校验
        if not out.exists():
            return "等归并者产出 tasks/out/S8-reconcile.json"
        stamp = [out.stat().st_mtime_ns, out.stat().st_size]
        if disp.get("reconcile_checked") == stamp:
            return "归并不合约，见 open/dispositions.json 的 failed"
        data = load(out, {}) or {}
        merges = data.get("merges") if isinstance(data, dict) else None
        errs = [] if isinstance(merges, list) else ["输出不是约定的 JSON（缺 merges 数组）"]
        # n 是归并者自己报的“过了多少条”，要等于任务书的条数：只写了骨架就断掉的（瓦埠湖放量实测：子代理中途被限额打断，
        # 留下 {"merges": []}）不能当成“确实没有重复”
        want = disp.get("reconcile_heads") or len(heads)
        if data.get("n") != want:
            errs.append(f"n={data.get('n')!r}，应为 {want}（清单没过完，或只是骨架）")
        links, addenda, skipped, pairs = {}, {}, [], list(disp.get("related") or [])
        for m in (merges if isinstance(merges, list) else []):
            if not isinstance(m, dict):
                continue
            i, t = str(m.get("id") or "").strip(), str(m.get("same_as") or "").strip()
            if i not in by or t not in by:
                errs.append(f"{i or '?'} → {t or '?'}：编号不在已定论的主条里")
                continue
            if i == t:
                errs.append(f"{i} 指向自己")
                continue
            ki = DISP_LABEL.get((by[i].get("disposition") or {}).get("disposition"), "")
            kt = DISP_LABEL.get((by[t].get("disposition") or {}).get("disposition"), "")
            if ki != kt:
                # 瓦埠湖实测：能直接改的那条被并进需核实的条，改法就从“直接改”里消失了——处置不同是同一处的两件事，各自成条，
                # 只在报告里互相指一下“同一处另见”
                skipped.append(f"{i} → {t}：处置不同（{ki}与{kt}），不并")
                pairs.append(sorted((i, t)))
                continue
            links[i], addenda[i] = t, str(m.get("addendum") or "").strip()
        rel = data.get("related") if isinstance(data, dict) else None
        for m in (rel if isinstance(rel, list) else []):     # 归并者列的“处置不同、同一处”的对照，不并，只互相指一下
            if not isinstance(m, dict):
                continue
            i, t = str(m.get("id") or "").strip(), str(m.get("other") or "").strip()
            if i not in by or t not in by or i == t:
                errs.append(f"{i or '?'} ↔ {t or '?'}：编号不在已定论的主条里")
                continue
            pairs.append(sorted((i, t)))
        disp["related"] = sorted({tuple(p) for p in pairs})
        disp["reconcile_checked"] = stamp
        disp["reconcile_skipped"] = skipped
        if errs:
            failed["S8-reconcile"] = errs
            return "归并不合约，见 open/dispositions.json 的 failed"
        memo = same_as_heads(links, set(by))
        for i, t in links.items():
            if memo.get(i) == i:
                continue                               # 成环：这一条留作主条
            prev = dict(results[i])
            results[i] = {"id": i, "disposition": "merged", "same_as": memo[i], "addendum": addenda[i],
                          "problem": prev.get("problem"), "reconciled": True,
                          "prev": {k: v for k, v in prev.items() if k != "id"}}
        failed.pop("S8-reconcile", None)
        disp["reconciled"] = True
        return ""

    def _apply_dispositions(self, findings):
        """把定论结果贴到发现上：认定不成立的标出来；并入同一问题的按 same_as 归到主条（成环取编号最小的）。
        主条自己被认定不成立的，并进来的不并，退回未定论。"""
        by = {f["id"]: f for f in findings}
        memo = same_as_heads({f["id"]: (f.get("disposition") or {}).get("same_as") for f in findings}, set(by))
        for f in findings:
            d = f.get("disposition") or {}
            if d.get("disposition") == "reject":
                f["rejected_by"] = "disposer"
                f["status"] = "定论者认定不成立（不入单）"
                continue
            f.pop("rejected_by", None)
            h = memo.get(f["id"])
            if d.get("disposition") != "merged" or not h or h == f["id"]:
                continue
            g = by.get(h) or {}
            if g.get("verdict") not in ("upheld", "weakened") or (g.get("disposition") or {}).get("disposition") == "reject":
                f["same_as_dropped"] = h       # 主条站不住：本条退回未定论
                continue
            f["dup_of_open"] = [h]
            f["status"] = f"并入 {h}（同一个问题，不重复计数）"
            g = by[h]
            g.setdefault("merged_in", []).append(f["id"])
            # 并条不看等级（瓦埠湖试跑：B 级并进了 C 级主条）：主条按并入各条里的最高等级显示
            if SEV_RANK.get(f.get("sev"), 9) < SEV_RANK.get(g.get("sev"), 9):
                g["sev"], g["sev_note"] = f["sev"], f"等级取并入各条的最高（{f['id']}）"

    def _mark_edit_overlaps(self, findings):
        """不同条目的“直接改”落在同一段（或同一表格单元）的同一处时互相标出来：各包是分开定的，
        瓦埠湖试跑里一条的整句替换盖住了另一条要改的半句，报告里要提示一并处理。"""
        spans = {}
        for f in findings:
            if f.get("dup_of_open") or f.get("rejected_by"):
                continue
            for e in (f.get("disposition") or {}).get("edits") or []:
                tgt = self._edit_target(e)
                if tgt is None:
                    continue
                key, text = tgt
                s = text.find(e["before"])
                if s < 0:
                    continue
                a, b = (s, s + len(e["before"])) if not e.get("cell") else (0, len(text))
                for g, gs, ge in spans.get(key, []):
                    if a < ge and gs < b:
                        f.setdefault("edit_overlap", []).append(g["id"])
                        g.setdefault("edit_overlap", []).append(f["id"])
                spans.setdefault(key, []).append((f, a, b))

    # ------------------------------------------------------------ 汇总与入单
    def all_waves(self):
        return [load(f, {}) or {} for f in sorted(self.odir.glob("findings_wave*.json"),
                                                  key=lambda p: int(re.search(r"wave(\d+)", p.name).group(1)))]

    def summarize(self):
        waves = self.all_waves()
        findings = [f for w in waves for f in w.get("findings") or []]
        disp = load(self.odir / "dispositions.json", {}) or {}
        results = disp.get("results") or {}
        for f in findings:
            if f["id"] in results:
                f["disposition"] = results[f["id"]]
        self._apply_dispositions(findings)
        self._mark_edit_overlaps(findings)
        # 归并时“处置不同、同一处”的对照：不并，只在主条之间互相指一下（被并的条目算到各自主条头上）
        alias = {f["id"]: ((f.get("dup_of_open") or [f["id"]])[0] if f.get("dup_of_open") else f["id"]) for f in findings}
        xlink = {}
        for a, b in (disp.get("related") or []):
            ha, hb = alias.get(a, a), alias.get(b, b)
            if ha != hb:
                xlink.setdefault(ha, set()).add(hb)
                xlink.setdefault(hb, set()).add(ha)
        for f in findings:
            if xlink.get(f["id"]):
                f["related"] = sorted(xlink[f["id"]])
            else:
                f.pop("related", None)
        # 保留 = 复核没推翻、没并入别的条目、也没被定论者认定不成立
        kept = [f for f in findings if f.get("verdict") in ("upheld", "weakened")
                and not f.get("dup_of_open") and not f.get("rejected_by")]

        def _dk(f):
            return (f.get("disposition") or {}).get("disposition") or ""
        trace = dt.read_trace(self.run_dir)
        lines, queued, rng, launched = [], [], {}, set()
        for lf in sorted(self.odir.glob("lines_wave*.json")):       # 线的统计直接来自轨迹与产出文件，不依赖是否已收集
            lw = load(lf, {}) or {}
            for ln in lw.get("lines") or []:
                if ln.get("range_pids"):
                    rng[ln["line_id"]] = set(ln["range_pids"])       # 速审档：读者负责的段落，按发线时的记录算
                if ln.get("unit"):
                    launched.add(ln["unit"])
            for ln in lw.get("lines") or []:
                f = self.out / f"S8-line-{ln['line_id']}.json"
                data = (load(f, {}) or {}) if f.exists() else {}
                stop = next((e for e in reversed(trace) if e.get("event") == "stop"
                             and dt.line_family(e.get("line")) == dt.line_family(ln["line_id"])), {})
                lines.append({"line_id": ln["line_id"], "title": ln["title"], "source": ln["source"],
                              "wave": ln.get("wave"), "chapters": ln.get("chapters") or [],
                              "outcome": (data.get("outcome") if isinstance(data, dict) else None) or stop.get("outcome") or "not_started",
                              "reason": (data.get("reason") if isinstance(data, dict) else None) or stop.get("reason") or "",
                              "steps": dt.steps_used(self.run_dir, ln["line_id"]),
                              "n_findings": sum(1 for x in findings if x.get("line") == ln["line_id"])})
            queued += [q for q in lw.get("queued") or [] if not q.get("_launched")]   # 补发过的记在它自己的波里
        for src, ln in ((load(self.odir / "lines_repeat.json", {}) or {}) or {}).items():
            f = self.out / f"S8-line-{ln['line_id']}.json"
            data = (load(f, {}) or {}) if f.exists() else {}
            lines.append({"line_id": ln["line_id"], "title": ln["title"], "source": ln["source"], "repeat_of": src,
                          "wave": None, "chapters": ln.get("chapters") or [],
                          "outcome": (data.get("outcome") if isinstance(data, dict) else None) or "not_started",
                          "reason": (data.get("reason") if isinstance(data, dict) else None) or "",
                          "steps": dt.steps_used(self.run_dir, ln["line_id"]),
                          "n_findings": len(data.get("findings") or []) if isinstance(data, dict) else 0})
        chapters = {}
        for e in trace:
            if not e.get("tool"):
                continue
            for h in e.get("hit") or []:
                t = self.chapter_title(h)
                if t:
                    chapters.setdefault(t, set()).add(str(e.get("line")))
        ch_list = load(self.odir / "map.json", {}).get("chapters") or []
        if self.fast:
            # 速审档的覆盖按分块算：全文直接附在任务书里，读者不用工具读，轨迹里没有本块的触达记录
            chs = {c["title"]: c for c in self.R.chapters()}

            def _readers(c):
                ch = chs.get(c["title"])
                ps = set(self.R.pid_range(ch)) if ch else set()
                return sorted(l for l, s in rng.items() if s & ps)
            coverage = [{"chapter": c["title"], "lines": _readers(c)} for c in ch_list]
        else:
            coverage = [{"chapter": c["title"], "lines": sorted(chapters.get(c["title"], set()))} for c in ch_list]
        summary = {
            "schema": "dr-dr/open-summary@1", "generated_at": now(), "tier": self.tier(),
            "tier_label": TIER_LABEL.get(self.tier(), self.tier()),
            "writeback": bool(self.cfg.get("open_writeback")),
            "n_waves": len(waves),
            "lines": {"total": len(lines) + len(queued), "launched": len(lines), "queued": len(queued),
                      "by_outcome": {o: sum(1 for ln in lines if ln.get("outcome") == o)
                                     for o in LINE_OUTCOMES + ("not_started",)},
                      "steps": sum(int(ln.get("steps") or 0) for ln in lines),
                      "detail": lines},
            "findings": {"total": len(findings), "kept": len(kept),
                         "upheld": sum(1 for f in findings if f.get("verdict") == "upheld"),
                         "weakened": sum(1 for f in findings if f.get("verdict") == "weakened"),
                         "overturned": sum(1 for f in findings if f.get("verdict") in ("overturned", "second")),
                         "unreviewed": sum(1 for f in findings if f.get("verdict") is None),
                         "merged": sum(1 for f in findings if f.get("dup_of_open")
                                       and f.get("verdict") in ("upheld", "weakened")),
                         # 定论：保留的发现按“要作者做什么”分开数；undecided 是还没定论的（定论环节没跑完或不合约）
                         "by_disposition": {**{d: sum(1 for f in kept if _dk(f) == d) for d in DISPOSITIONS},
                                            "undecided": sum(1 for f in kept if _dk(f) not in DISPOSITIONS)},
                         "rejected_by_disposer": sum(1 for f in findings if f.get("rejected_by") == "disposer"),
                         "by_sev": {s: sum(1 for f in kept if f.get("sev") == s) for s in ("A", "B", "C", "D")},
                         "dup_rate_phase1": round(sum(1 for f in kept if f.get("dup_of_phase1")) / len(kept), 3) if kept else None,
                         "rejected": sum(len(w.get("rejected") or []) for w in waves),
                         "doubts": sum(len(w.get("doubts") or []) for w in waves)},
            "coverage": coverage,
            "disposition": {"packets": len(load(self.odir / "dispose_packets.json", {}) or {}),
                            "failed": disp.get("failed") or {},
                            "reconciled": bool(disp.get("reconciled")),
                            "reconcile_skipped": disp.get("reconcile_skipped") or [],
                            "audited": len(disp.get("overrides") or {})},
            "stop_note": "与一期重复率过半，或两遍重合度过低，就不上标准档（方案 §15.14）"}
        summary["lines"]["by_outcome"] = {k: v for k, v in summary["lines"]["by_outcome"].items() if v}
        if self.fast:
            dl = load(self.odir / "deadline.json", {}) or {}
            n_units = next((ln.get("n_units") for ln in lines if ln.get("n_units")), len(lines) + len(queued))
            # 截止时刻看还没交卷的那几条（都交了就看最后一条的）：前几拨的旧时刻不该压住这一拨的
            pend = [ln for ln in lines if ln.get("outcome") in ("unfinished", "not_started")] or lines
            dls = [dl[ln["line_id"]] for ln in pend if dl.get(ln.get("line_id"))]
            summary["units"] = {"total": n_units, "launched": len(launched) or len(lines),
                                "queued": len(queued), "deadline": max(dls) if dls else None,
                                "minutes": int(self.budget().get("minutes", 60)),
                                "unfinished": sum(1 for ln in lines if ln.get("outcome") in ("unfinished", "not_started"))}
            summary["tier_note"] = ("速审档：读者各读一块、直接写定论，没有独立复核；两块各报一次的同一个问题由脚本并。")
            summary["stop_note"] = ("速审档按 1 小时（60 分钟）预算：一拨 4 个读者，这一拨交卷后预算里还放得下一拨的，排队的块接着派；"
                                    "放不下的要查就 --stage launch-queued。")
        two = [t for t in (self.two_pass(src) for src in (load(self.odir / "lines_repeat.json", {}) or {})) if t]
        if two:
            summary["two_pass"] = two
        dump(self.odir / "findings.json", findings)
        dump(self.odir / "summary.json", summary)
        return summary, findings, kept

    def writeback(self, kept):
        if not self.cfg.get("open_writeback"):
            return 0
        path = self.run_dir / "issues.json"
        issues = [it for it in load(path, []) or [] if it.get("source") != OPEN_SOURCE]
        for it in issues:
            it.pop("open_supplements", None)
        max_id = 0
        for it in issues:
            m = re.match(r"I(\d+)", str(it.get("id") or ""))
            if m:
                max_id = max(max_id, int(m.group(1)))
        by_id = {it.get("id"): it for it in issues}
        # S4 候选回收后才有问题编号：dup_of_phase1 里记的是 candidate_key，按 semantic.candidate_key 对回
        by_cand = {str((it.get("semantic") or {}).get("candidate_key")): it for it in issues
                   if isinstance(it.get("semantic"), dict) and (it.get("semantic") or {}).get("candidate_key")}
        n = 0

        def _text(f):
            """批注文字用定论：前半是已确定的事实，后半是要作者做的事；没定论的退回调查员的原陈述。"""
            fact, todo = disposition_text(f.get("disposition"))
            return fact or f["final_statement"], todo or f["suggest"] or "请核实后统一或补充依据。"
        collected = self._semantic_collected()
        for f in kept:
            if f.get("dup_of_phase1"):
                fact, todo = _text(f)
                statement = " ".join(x for x in (fact, todo) if x)
                targets = []
                for iid in f["dup_of_phase1"]:       # 与一期重复：挂到对应条目作补充，不新开条目
                    tgt = by_id.get(iid) or by_cand.get(str(iid))
                    if tgt is not None:
                        targets.append(tgt)
                if targets:
                    for tgt in targets:
                        tgt.setdefault("open_supplements", []).append({"open_id": f["id"], "statement": statement})
                    continue
                if not collected:
                    continue                         # 尚未回收语义候选：pending S4 候选待回收后再对回
            max_id += 1
            n += 1
            fact, todo = _text(f)
            issues.append({"id": f"I{max_id:04d}", "pkg": "core", "req": "", "req_name": f"开放审查·{f['kind']}",
                           "sev": f["sev"], "evi": "E4", "loc": f["loc"],
                           "quote": f["quotes"][0]["text"] if f["quotes"] else f["loc"][0],
                           "detail": fact, "suggest": todo,
                           "fix": "comment", "source": OPEN_SOURCE,
                           "open": {"id": f["id"], "line": f["line"], "status": f["status"], "verdict": f["verdict"],
                                    "confidence": f["confidence_final"], "consequence": f["consequence"],
                                    "disposition": (f.get("disposition") or {}).get("disposition") or ""}})
        dump(path, issues)
        sp = self.run_dir / "issues_stats.json"
        stats = load(sp, {}) or {}
        if isinstance(stats, dict) and stats:
            stats.update({"total": len(issues),
                          "by_source": dict(Counter(str(it.get("source") or "") for it in issues)),
                          "by_sev": dict(Counter(str(it.get("sev") or "") for it in issues)),
                          "by_fix": dict(Counter(str(it.get("fix") or "") for it in issues))})
            dump(sp, stats)
        return n

    def dispose_progress(self, packets):
        """定论包的进度：(任务书数, 已交卷数, 没交卷的包号)。"""
        done, waiting = 0, []
        for name in packets:
            if (self.out / f"{name}.json").exists():
                done += 1
            else:
                waiting.append(name.rsplit("-b", 1)[-1])
        return len(packets), done, waiting

    def status(self, summary, kept):
        plan = self.out / "S8-plan.json"
        lines = summary["lines"].get("detail") or []
        bd, dsp = summary["findings"].get("by_disposition") or {}, summary.get("disposition") or {}
        failed = dsp.get("failed") or {}
        packets = load(self.odir / "dispose_packets.json", {}) or {}
        n_pack, n_done, waiting = self.dispose_progress(packets)
        if self.fast:
            nxt = self._status_fast(summary)
        elif not plan.exists():
            nxt = f"等主审查人产出 {plan.name}（任务书 tasks/S8-plan.md）"
        elif not lines:
            nxt = "规划已出，待发线：重跑本脚本"
        elif summary["findings"]["unreviewed"]:
            nxt = (f"未复核 {summary['findings']['unreviewed']} 条（任务书 tasks/out/S8-review-*.json；"
                   f"已出定论包 {n_pack} 个、已交 {n_done} 个——已复核的保留发现可先定论，不等全部复核收口）")
            if failed:
                nxt += f"；不合约包 {'、'.join(sorted(failed))}"
        elif failed:
            nxt = f"定论包 {'、'.join(sorted(failed))} 不合约，原因在 open/dispositions.json 的 failed，请按任务书重交"
        elif waiting and (self.tasks / f"S8-dispose-b{waiting[0]}.md").exists():
            nxt = f"等定论者产出 tasks/out/S8-dispose-b*.json（未交 {len(waiting)} 包：{', '.join(waiting[:12])}{'…' if len(waiting) > 12 else ''}）"
        elif (self.tasks / "S8-reconcile.md").exists() and not (load(self.odir / "dispositions.json", {}) or {}).get("reconciled"):
            nxt = "定论包都收齐了：等归并者产出 tasks/out/S8-reconcile.json（各包重复定论的同一个问题并成一条）"
        else:
            pending = [ln for ln in lines if ln.get("outcome") == "not_started"]
            nxt = (f"等调查员产出 tasks/out/S8-line-*.json（未启动 {len(pending)} 条）" if pending else "本波已收口")
        role, unit = ("读者", "块") if self.fast else ("线", "条")
        print(f"[s8_host] 档位 {TIER_LABEL.get(self.tier(), self.tier())}{'（没有独立复核）' if self.fast else ''}；"
              f"{role} {summary['lines']['launched']}（另 {summary['lines']['queued']} {unit}排队）；"
              f"发现 {summary['findings']['total']}：保留 {summary['findings']['kept']}、推翻 {summary['findings']['overturned']}、"
              f"待复核 {summary['findings']['unreviewed']}；与一期重复率 {summary['findings']['dup_rate_phase1']}；"
              f"入单 {len(kept) if self.cfg.get('open_writeback') else 0}（writeback={'on' if self.cfg.get('open_writeback') else 'off'}）")
        if summary["findings"]["kept"]:
            print(f"[s8_host] 定论：直接改 {bd.get('fix', 0)}、需补充 {bd.get('supply', 0)}、需核实 {bd.get('verify', 0)}、"
                  f"未定论 {bd.get('undecided', 0)}（定论包 {n_pack}，已交 {n_done}，不合约 {len(failed)}；"
                  f"定论者认定不成立 {summary['findings'].get('rejected_by_disposer', 0)}；抽查改判 {dsp.get('audited', 0)}"
                  f"{'；归并跳过 %d 对处置不同的' % len(dsp['reconcile_skipped']) if dsp.get('reconcile_skipped') else ''}）")
        print(f"[s8_host] 下一步：{nxt}")

    def pending_second_ids(self):
        """深度档高后果发现里，第二复核包还没交卷的那些编号。"""
        out = set()
        for name, p in (load(self.odir / "second_packets.json", {}) or {}).items():
            if not (self.out / f"{name}.json").exists():
                out |= set(p.get("ids") or [])
        return out

    def work_settled(self):
        """所有已发的调查线、复核包（深度档含第二复核包）都收口，没有待出的规划任务——才允许终审归并。"""
        if (self.tasks / "S8-plan.md").exists() and not (self.out / "S8-plan.json").exists():
            return False
        for p in self.tasks.glob("S8-plan-wave*.md"):
            if not (self.out / f"{p.stem}.json").exists():
                return False
        waves = sorted({int(m.group(1)) for f in self.odir.glob("lines_wave*.json")
                        for m in [re.search(r"wave(\d+)", f.name)] if m})
        if not waves or not all(self.closed(w) for w in waves):
            return False
        if self.tier() == "deep":
            for name in (load(self.odir / "second_packets.json", {}) or {}):
                if not (self.out / f"{name}.json").exists():
                    return False
        return True

    def ready_tasks(self):
        """当前可派的任务：任务书已出、产出还没交（上版不合约要重交的也算）。主会话自己扣掉正在跑的编号，
        一个交卷就重跑本命令取下一个，把并发槽喂满；不等整批交完。"""
        tasks = []

        def add(kind, label, ident, book, out, retry=False):
            if book.exists() and (not out.exists() or retry):
                tasks.append({"kind": kind, "label": label, "id": ident, "retry": bool(retry),
                              "taskbook": book.relative_to(self.run_dir).as_posix(),
                              "output": out.relative_to(self.run_dir).as_posix()})

        add("planner", "规划", "S8-plan", self.tasks / "S8-plan.md", self.out / "S8-plan.json")
        for p in sorted(self.tasks.glob("S8-plan-wave*.md")):
            add("planner", "规划", p.stem, p, self.out / f"{p.stem}.json")
        for lf in sorted(self.odir.glob("lines_wave*.json"),
                         key=lambda z: int(re.search(r"wave(\d+)", z.name).group(1))):
            for ln in (load(lf, {}) or {}).get("lines") or []:
                lid = ln["line_id"]
                add("line", "调查线", lid, self.tasks / f"S8-line-{lid}.md", self.out / f"S8-line-{lid}.json")
        for name in sorted((load(self.odir / "review_packets.json", {}) or {})):
            add("review", "复核", name, self.tasks / f"{name}.md", self.out / f"{name}.json")
        for name in sorted((load(self.odir / "second_packets.json", {}) or {})):
            add("second", "第二复核", name, self.tasks / f"{name}.md", self.out / f"{name}.json")
        disp = load(self.odir / "dispositions.json", {}) or {}
        failed = disp.get("failed") or {}
        for name in sorted((load(self.odir / "dispose_packets.json", {}) or {})):
            add("dispose", "定论", name, self.tasks / f"{name}.md", self.out / f"{name}.json", retry=name in failed)
        if self.work_settled():
            packet_ids = [i for p in (load(self.odir / "dispose_packets.json", {}) or {}).values()
                          for i in p.get("ids") or []]
            if all(i in (disp.get("results") or {}) for i in packet_ids):
                add("reconcile", "归并", "S8-reconcile", self.tasks / "S8-reconcile.md",
                    self.out / "S8-reconcile.json", retry="S8-reconcile" in failed)
        return tasks

    def dispatch(self):
        """把现有产出推进到最后（收卷、定论出包），再列出可派任务。"""
        self.prepare()
        if self.fast:
            self.auto_fast()
        else:
            self.advance_full()
        tasks = self.ready_tasks()
        if not tasks:
            print("[s8_host] 当前没有可派任务：等正在跑的子代理交卷后重跑本命令")
            return tasks
        print(f"[s8_host] 可派任务 {len(tasks)} 个（任务书已出、产出未交；正在跑的自己从清单里扣掉）：")
        for t in tasks:
            flag = "（上版不合约，需重交）" if t.get("retry") else ""
            print(f"- [{t['label']}] {t['id']}：{t['taskbook']} → {t['output']}{flag}")
        print("[s8_host] 一个交卷就重跑本命令取下一个，保持并发 ≤4 的槽位喂满；不要等整批交完再派。")
        return tasks

    def advance_full(self):
        wave = 1
        while True:
            plan = self.out / ("S8-plan.json" if wave == 1 else f"S8-plan-wave{wave}.json")
            lines_f = self.odir / f"lines_wave{wave}.json"
            if plan.exists() and not lines_f.exists():
                self.launch(wave, plan)
            if lines_f.exists():
                self.collect(wave)
                self.finalize(wave)
            if wave == 1 and self.tier() == "deep":
                fw = load(self.odir / "findings_wave1.json", {}) or {}
                lines_f = self.odir / "lines_wave1.json"
                closed = self.closed(1)       # 溪山试点：第一波还没复核就出了第二波任务书，种子写着“没有保留的发现”，之后也不再重生成
                if closed and not (self.tasks / "S8-plan-wave2.md").exists():
                    kept = [f for f in fw.get("findings") or [] if f.get("verdict") in ("upheld", "weakened")]
                    queued = (load(lines_f, {}) or {}).get("queued") or []
                    seeds = "\n".join(f"- {f['id']} {f['final_statement']}（{'、'.join(f['loc'])}）" for f in kept) or "（第一波没有保留的发现）"
                    qtxt = "\n".join(f"- {q['title']}" for q in queued) or "（无）"
                    (self.tasks / "S8-plan-wave2.md").write_text(self.render("s8_plan", {
                        "DOC_NAME": load(self.odir / "scope.json", {}).get("file", ""), "N_ISSUES": len(self.R.issues),
                        "TIER": self.tier(), "N_CHAPTERS": "-", "LINE_ID": "PLAN2", "PLAN_OUT": "S8-plan-wave2.json",
                        "WAVE_NOTE": ("## 第二波\n用剩余预算，优先追第一波发现的下游：下面是第一波保留的发现，"
                                      "以及第一波没排上的线。规划写到 `tasks/out/S8-plan-wave2.json`，格式同第一波。\n\n"
                                      f"### 第一波保留的发现\n{seeds}\n\n### 排队中的线\n{qtxt}")}), encoding="utf-8")
            # 下一波：补发的线（launch-queued 已写 lines 文件）直接接着处理；规划者交了卷的，等这一波收口再发
            if (self.odir / f"lines_wave{wave + 1}.json").exists() \
                    or ((self.out / f"S8-plan-wave{wave + 1}.json").exists() and self.closed(wave)):
                wave += 1
                continue
            break
        summary, findings, kept = self.summarize()
        if kept:      # 复核过一条就先给这一条出定论包（按章流水）：不必等全部复核完，未复核/等第二票的不会提前定论
            self.dispose(kept)
            summary, findings, kept = self.summarize()
        return summary, findings, kept

    def auto(self):
        self.prepare()
        if self.fast:
            return self.auto_fast()
        summary, findings, kept = self.advance_full()
        n = self.writeback(kept)
        self.status(summary, kept)
        if n:
            print(f"[s8_host] 开放发现入单 {n} 条（source=open，evi=E4，fix=comment，批注按定论写）")
        return 0


def overlap(a_path, b_path):
    """两遍重合度（方案 §15.14）：按定位相交配对，量的是注意力是否落在同一批位置，偏宽；发现是否相同要逐条对读。"""
    def items(x):
        x = x if isinstance(x, list) else (load(x, []) or [])
        return [f for f in x if isinstance(f, dict) and f.get("loc")]
    A, B = items(a_path), items(b_path)
    def matched(x, others):
        return any(set(x["loc"]) & set(y["loc"]) for y in others)
    ma, mb = sum(1 for f in A if matched(f, B)), sum(1 for f in B if matched(f, A))
    rate = (ma / len(A)) if A and B else None
    return {"a": len(A), "b": len(B), "a_matched": ma, "b_matched": mb,
            "overlap_rate": round(rate, 3) if rate is not None else None,
            "note": "两遍重合度过低说明自主调查不稳定，不上标准档"}


def main():
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    ap = argparse.ArgumentParser(description="开放审查层主持脚本")
    ap.add_argument("--run", default="")
    ap.add_argument("--stage", default="auto", choices=["auto", "status", "prepare", "repeat", "launch-queued", "dispose", "audit", "spotcheck", "dispatch"])
    ap.add_argument("--line", default="", help="--stage repeat 用：要原样重发的线号；--stage audit 用：抽查改判的发现编号；"
                                               "--stage spotcheck 用：只看这一条")
    ap.add_argument("--wave", type=int, default=1, help="--stage launch-queued 用：把哪一波的排队线发出去（默认 1）")
    ap.add_argument("--skip", default="", help="--stage launch-queued 用：不再发的排队线，标题关键字，逗号分隔")
    ap.add_argument("--note", default="", help="--stage launch-queued 用：--skip 的理由，留在原处；--stage audit 用：改判后的定论（JSON）")
    ap.add_argument("--overlap", nargs=2, metavar=("A", "B"))
    a = ap.parse_args()
    if a.overlap:
        print(json.dumps(overlap(*a.overlap), ensure_ascii=False))
        return 0
    if not a.run:
        ap.error("需要 --run")
    H = Host(Path(a.run))
    if a.stage == "audit":
        try:
            ok, msg = H.audit(a.line.strip(), json.loads(a.note or "{}"))
        except Exception as ex:
            ok, msg = False, f"改判没做成：{ex}"
        print(f"[s8_host] {'已' if ok else '未'}改判：{msg}")
        return 0 if ok else 1
    if a.stage == "status":
        summary, findings, kept = H.summarize()
        H.status(summary, kept)
        for t in summary.get("two_pass") or []:
            print(f"[s8_host] 两遍重合度 线 {t['line']}/{t['repeat_line']}：{t['a_matched']}/{t['a']} 与 "
                  f"{t['b_matched']}/{t['b']}，重合度 {t['overlap_rate']}")
        return 0
    if a.stage == "prepare":
        # 只准备（预算、章节地图、范围、一期摘要、主审查人任务书），不发线。速审读者由派单板发线：任务书在认领那一刻
        # 才生成、截止时刻从那一刻起算；deep 档还要等 S4 交齐（squad._sync_s8）
        H.prepare()
        print(f"[s8_host] 已准备 open/（档位 {TIER_LABEL.get(H.tier(), H.tier())}）；发线由 scripts/squad.py next 完成")
        return 0
    if a.stage == "spotcheck":
        H.spotcheck(a.line.strip() or None)
        return 0
    if a.stage == "dispose":
        if H.fast:
            return H.auto_fast()                      # 速审档没有定论包：读者写的处置在收卷时核对
        summary, findings, kept = H.summarize()
        if summary["findings"]["unreviewed"]:
            print(f"[s8_host] 还有 {summary['findings']['unreviewed']} 条没复核：先给已复核的保留发现出定论包，未复核的不提前定论")
        packets = H.dispose(kept) if kept else (load(H.odir / "dispose_packets.json", {}) or {})
        summary, findings, kept = H.summarize()
        H.status(summary, kept)
        n_pack, n_done, waiting = H.dispose_progress(packets)
        if waiting:
            print(f"[s8_host] 定论任务书 tasks/S8-dispose-b*.md 共 {n_pack} 包，已交 {n_done}，未交：{'、'.join(waiting)}")
        return 0
    if a.stage == "dispatch":
        H.dispatch()
        return 0
    if a.stage == "repeat":
        new = H.repeat(a.line)
        if not new:
            ap.error(f"没有线 {a.line}")
        print(f"[s8_host] 线 {a.line} 原样重发为 {new}：任务书 tasks/S8-line-{new}.md，产出 tasks/out/S8-line-{new}.json")
        return 0
    if a.stage == "launch-queued":
        skips = [k.strip() for k in a.skip.split(",") if k.strip()]
        if not a.note and skips:
            ap.error("--skip 要配 --note 写明理由")
        new = H.launch_queued(a.wave, skips, a.note)
        flags = {}
        for q in (load(H.odir / f"lines_wave{a.wave}.json", {}) or {}).get("queued") or []:
            k = str(q.get("_launched") or "").split(":")[0]
            flags[k] = flags.get(k, 0) + 1
        print(f"[s8_host] 第 {a.wave} 波排队线去向：{flags}")
        if not new:
            print(f"[s8_host] 第 {a.wave} 波没有排队未发的线")
            return 0
        n = len((load(H.odir / f"lines_wave{new}.json", {}) or {}).get("lines") or [])
        print(f"[s8_host] 第 {a.wave} 波的排队线补发为第 {new} 波：发线 {n} 条，任务书 tasks/S8-line-L*.md；重跑本脚本收集")
        return 0
    return H.auto()


if __name__ == "__main__":
    sys.exit(main())
