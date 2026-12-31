#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""build_taskbooks.py — 为 S4 深度审查 / S5 交叉验证 / S6 查证生成任务书。

设计原则：
  * 脚本只生成「任务书 + 输入切片」，绝不伪造语义结论；
  * fast 档使用旧 evidence 切片（extract/_slices/group*.json）；
  * deep 档按整章切出 tasks/chapters/CHxx.json，逐章生成任务书；
  * 事实卡冲突与计算复核 fail 单独生成复核任务书（默认只批注）；
  * 模型输出写到 tasks/out/，一期流水线不会自动采信未复核的模型提案。

2026-12-23 进贤复盘后的三处改动（25 个章节任务里 45% 的轮次是 worker 手写 python 查原文、15% 在读 skill 自己的源码）：
  * 任务书写全：42 条旧口径清单、本章已有的确定性结果（问题单、计算复核、事实卡）、查证工具命令、
    字段规则（含置信度阈值的作用）、填好的样例、一条校验命令，都直接在任务书里，worker 不必再自己摸索；
  * 任务书内嵌本章全文（段落带段落号、表格带网格），不必再解析章节 JSON；
  * 小章并组：不足 MIN_TASK_BYTES 的章节块并入相邻块，一个任务审一组（S4-deep-G01…）。只并小块——
    任务越少、单个越长，4 槽下收尾时越容易一个长任务独自占槽；并掉的是每个任务 2.4 分钟的固定开销。
    tasks/chapters/CHxx.json 照旧逐块落盘（门禁 deep_chapters 查的是它）。

用法：
  python scripts/issues/build_taskbooks.py --run _run/anhui
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
import time as sys_time
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(Path(__file__).resolve().parent))
for _s in (str(ROOT / "scripts" / "open"), str(ROOT / "scripts" / "issues")):
    if _s not in sys.path:
        sys.path.insert(0, _s)
from split_chapters import (split_document, validate_blocks,  # noqa: E402
                            MAX_PARAS as CH_MAX_PARAS, MAX_BYTES as CH_MAX_BYTES)
import doctools as dt  # noqa: E402
from semantic_collect import DEFAULT_MIN_CONFIDENCE  # noqa: E402
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

MIN_TASK_BYTES = 3 * 1024       # 极小块下限（兼容旧口径）
TARGET_TASK_BYTES = 18 * 1024   # 中小文档目标单组 JSON 字节数（约 45–70 段）
MAX_TASK_BYTES = 36 * 1024      # 中小文档并组 JSON 上限（单块本身超限时独立成组）
MAX_TASK_PARAS = 120            # 中小文档并组段落数上限（远低于 400 段硬限，保住模型注意力精度）
# 超大文档（正文渲染体量 > 200KB，如 2026 大纲 475KB / 2584 段）：按正文文本字节并组，避免 JSON 元数据膨胀把文档切得过碎
LARGE_DOC_PROSE_BYTES = 200 * 1024
TARGET_PROSE_BYTES = 24 * 1024  # 超大文档目标单组正文 ~24KB（约 100–130 段）
MAX_PROSE_BYTES = 42 * 1024     # 超大文档单组正文上限 ~42KB
LARGE_MAX_PARAS = 180           # 超大文档单组段落上限（仍远低于 400 段硬限）
DEFAULT_SLOTS = 4
BODY_TABLE_ROWS, BODY_CELL_MAX, BODY_MAX_CHARS = 12, 40, 60000
STRONG_CAT = "强制性条文检查"


def load(p: Path, default=None):
    if not p.exists():
        return default
    return json.loads(p.read_text(encoding="utf-8-sig"))


def dump(p: Path, obj):
    p.parent.mkdir(parents=True, exist_ok=True)
    # newline="\n"：避免 Windows 文本模式把换行扩成 \r\n，使章节文件超出按字节计的 120 KB 上限
    p.write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding="utf-8", newline="\n")


def render(tpl: str, ctx: dict) -> str:
    s = tpl
    for k, v in ctx.items():
        s = s.replace("{{" + k + "}}", str(v))
    return s


def rel(p: Path, base: Path) -> str:
    try:
        return str(p.relative_to(base)).replace("\\", "/")
    except Exception:
        return str(p)


TOP_RE = re.compile(r"^\d{1,2}[\s\u3000]+\S.{0,29}$")


def json_bytes(obj) -> int:
    return len(json.dumps(obj, ensure_ascii=False, indent=1).encode("utf-8"))


def _min_feasible_groups(sizes: list[int], paras: list[int], max_bytes: int, max_paras: int) -> int:
    """按上限贪心估算最少需要分成多少连续组（保证 DP 目标组数可行）。"""
    cnt, cur_b, cur_p = 0, 0, 0
    for b, p in zip(sizes, paras):
        if cnt > 0 and ((max_bytes and cur_b + b > max_bytes) or (max_paras and cur_p + p > max_paras)):
            cnt += 1
            cur_b, cur_p = b, p
        else:
            if cnt == 0:
                cnt = 1
            cur_b += b
            cur_p += p
    return max(1, cnt)


def _choose_group_count(n: int, total_b: int, total_p: int, k_min: int,
                        slots: int, target_bytes: int, max_bytes: int, max_paras: int) -> int:
    """确定均衡并组的目标组数：在上限约束下逼近 target_bytes，并按 slots 对齐减少 1 个任务的尾部波次。"""
    if n <= 1 or total_b <= MIN_TASK_BYTES:
        return 1
    k = max(k_min, int(round(total_b / max(1, target_bytes))))
    if total_b >= 4 * MIN_TASK_BYTES:
        k = max(k, 2)
    k = min(n, max(1, k))
    if slots >= 2 and n >= slots and k > slots:
        rem = k % slots
        # 4n+1 的孤立尾波（如 5/9/13/17）：在不逼近上限时收拢到 4n，直接省掉一整波墙钟
        if rem == 1 and k - 1 >= k_min:
            if total_b / (k - 1) <= max_bytes * 0.92 and (not total_p or total_p / (k - 1) <= max_paras * 0.92):
                k -= 1
        # 4n-1（如 7/11/15）：若每组仍有足够体量，扩成 4n 填满本波空槽、降低单任务长度
        elif rem == slots - 1 and k + 1 <= n and total_b / (k + 1) >= 2 * MIN_TASK_BYTES:
            k += 1
    return max(k_min, min(n, k))


def _block_prose_bytes(b: dict) -> int:
    """估算章节块实际嵌入任务书的正文字节数（不含 JSON 键名等结构开销）。"""
    if b.get("prose_bytes") is not None:
        return max(1, int(b["prose_bytes"]))
    paras = b.get("paragraphs")
    if not isinstance(paras, list):
        return 0
    total = sum(len(str(p.get("text") or "").encode("utf-8")) for p in paras if isinstance(p, dict))
    for t in b.get("tables") or []:
        if not isinstance(t, dict):
            continue
        for row in (t.get("grid") or [])[:BODY_TABLE_ROWS]:
            total += sum(len(str(cell or "")[:BODY_CELL_MAX].encode("utf-8")) for cell in (row or []))
    return max(1, total)


def group_blocks(blocks, slots: int = DEFAULT_SLOTS, target_bytes: int = TARGET_TASK_BYTES,
                 max_bytes: int = MAX_TASK_BYTES, max_paras: int = MAX_TASK_PARAS):
    """把章节块按文档顺序均衡并成 S4 任务组（Phase 2 E4 + 2026大纲超大文档按正文并组）：
      * 保持文档顺序、每块恰好属于一组（不动 CHxx.json，deep_chapters 门禁口径不变）；
      * 中小文档沿用目标 ~18KB JSON / ≤36KB / ≤120 段；
      * 超大文档（正文 > 200KB 且采用默认阈值时）自动改按正文字节并组（目标 24KB、上限 42KB / 180 段），
        既消除过碎冷启动开销，又让单组拥有跨节对照视野；
      * 组数尽量按并发槽位（默认 4）波次对齐，消除 1 个任务的孤立尾波；
      * 动态规划最小化各组体量方差，并轻微优先在同级一级章边界断开。
    返回 [[block, …], …]。"""
    n = len(blocks)
    if n == 0:
        return []
    if n == 1:
        return [list(blocks)]
    prose_sizes = [_block_prose_bytes(b) for b in blocks]
    use_prose = (
        target_bytes == TARGET_TASK_BYTES
        and max_bytes == MAX_TASK_BYTES
        and max_paras == MAX_TASK_PARAS
        and all(x > 0 for x in prose_sizes)
        and sum(prose_sizes) > LARGE_DOC_PROSE_BYTES
    )
    if use_prose:
        sizes = prose_sizes
        target_bytes, max_bytes, max_paras = TARGET_PROSE_BYTES, MAX_PROSE_BYTES, LARGE_MAX_PARAS
    else:
        sizes = [max(1, int(b.get("json_bytes") or 0)) for b in blocks]
    paras = [int(b.get("paragraph_count") or len(b.get("paragraphs") or [])) for b in blocks]
    tops = [str((b.get("heading_path") or [""])[0]) for b in blocks]
    total_b, total_p = sum(sizes), sum(paras)
    k_min = _min_feasible_groups(sizes, paras, max_bytes, max_paras)
    k_start = _choose_group_count(n, total_b, total_p, k_min, slots, target_bytes, max_bytes, max_paras)

    pref_b = [0]
    pref_p = [0]
    pref_sw = [0]   # 前缀一级章切换次数（鼓励同章相邻小节留在同组）
    for i in range(n):
        pref_b.append(pref_b[-1] + sizes[i])
        pref_p.append(pref_p[-1] + paras[i])
        pref_sw.append(pref_sw[-1] + (1 if i > 0 and tops[i] and tops[i - 1] and tops[i] != tops[i - 1] else 0))

    INF = float("inf")
    for k in range(k_start, n + 1):
        ideal = total_b / float(k)
        dp = [[INF] * (n + 1) for _ in range(k + 1)]
        prev = [[-1] * (n + 1) for _ in range(k + 1)]
        dp[0][0] = 0.0
        for g in range(1, k + 1):
            for j in range(g, n - (k - g) + 1):
                best_cost, best_i = INF, -1
                for i in range(g - 1, j):
                    if dp[g - 1][i] == INF:
                        continue
                    gb = pref_b[j] - pref_b[i]
                    gp = pref_p[j] - pref_p[i]
                    if j - i > 1:
                        if max_bytes and gb > max_bytes:
                            continue
                        if max_paras and gp > max_paras:
                            continue
                    imbalance = ((gb - ideal) / max(ideal, 1.0)) ** 2
                    switches = pref_sw[j] - pref_sw[i + 1] if j > i + 1 else 0
                    cost = dp[g - 1][i] + imbalance + 0.08 * switches
                    if cost < best_cost:
                        best_cost, best_i = cost, i
                dp[g][j] = best_cost
                prev[g][j] = best_i
        if dp[k][n] < INF:
            cuts = []
            cur = n
            for g in range(k, 0, -1):
                p = prev[g][cur]
                cuts.append((p, cur))
                cur = p
            cuts.reverse()
            return [list(blocks[a:b]) for a, b in cuts]
    return [[b] for b in blocks]


def shown_run(run: Path) -> str:
    """运行目录在任务书里的写法：带引号（项目路径里有空格，裸写进命令行就报错）。"""
    try:
        return '"' + run.resolve().relative_to(ROOT).as_posix() + '"'
    except ValueError:
        return f'"{run.resolve()}"'


def validate_cmd(run: Path, task_id: str, output_rel: str) -> str:
    return f'python -X utf8 scripts/issues/validate_out.py --run {shown_run(run)} {output_rel} --task {task_id} --mark-done'


def writer_cmd(run: Path, task_id: str, output_rel: str) -> str:
    return f'python -X utf8 scripts/issues/out_writer.py --run {shown_run(run)} {output_rel} --task {task_id}'


def _loc_snippet(R, loc: str, limit: int = 320) -> str:
    loc = str(loc or "").strip()
    if loc in R.by_pid:
        p = R.by_pid[loc]
        sec = str(p.get("section") or "").split(" / ")[-1]
        t = str(p.get("text") or "").replace("\n", " ").strip()
        if len(t) > limit:
            t = t[:limit] + "…"
        return f"[{loc}" + (f" {sec}" if sec else "") + f"] {t}"
    if loc in R.by_tid:
        tb = R.by_tid[loc]
        cap = R.table_label(tb)
        rows = (tb.get("grid") or [])[:4]
        head = "；".join(" | ".join(str(c or "")[:24] for c in r[:8]) for r in rows)
        if len(head) > limit:
            head = head[:limit] + "…"
        return f"[{loc} {cap}] {head}"
    return f"[{loc}]（未找到）"


def _formula_summary() -> str:
    fdoc = load(ROOT / "packages" / "hydro" / "formulas.json", {}) or {}
    items = fdoc.get("formulas") if isinstance(fdoc, dict) else (fdoc if isinstance(fdoc, list) else [])
    lines = []
    for f in items or []:
        if not isinstance(f, dict) or not f.get("id"):
            continue
        expr = f.get("expression") or f.get("formula") or ""
        name = f.get("name") or ""
        lines.append(f"- `{f['id']}` {name}" + (f"：`{expr}`" if expr else ""))
    return "\n".join(lines) or "（见 packages/hydro/formulas.json）"


def requirements_lines(strong: bool) -> str:
    """42 条旧口径连 id、名称、说明，一行一条。整份不到 6KB，直接进每份任务书，worker 不必再去翻 references。"""
    reqs = json.loads((ROOT / "references" / "requirements.json").read_text(encoding="utf-8-sig"))
    out = []
    for r in reqs:
        if r.get("category") == STRONG_CAT and not strong:
            continue
        mark = "（强条）" if r.get("category") == STRONG_CAT else ""
        text = str(r.get("content") or "").strip()
        if len(text) > 160:
            text = text[:160] + "…"
        out.append(f"- `{r.get('id')}` {r.get('name', '')}{mark}：{text}")
    return "\n".join(out)


def _loc_in(locs, where) -> bool:
    return any(str(x) in where for x in (locs or []) if x)


def chapter_context(R, pids, props=None) -> str:
    """本章已有的确定性结果：已入问题单的条目、计算复核、经过本章的事实卡、待复核计算命题。
    都是脚本查出来的，worker 不该再当候选报一遍；以前要自己翻四五个 JSON 才知道这里有什么。"""
    ps = set(pids)
    ts = {t["tid"] for t in R.tables if t.get("para_idx_before") in ps}
    where = ps | ts
    ident = "；".join(f"{f.get('key')}={f.get('value')}" for f in R.facts
                     if f.get("layer") == "项目身份" and f.get("key") and f.get("value"))
    issues = [it for it in R.issues if _loc_in(it.get("loc"), where)]
    calc = [c for c in R.calc if isinstance(c, dict) and _loc_in(c.get("loc"), where)]
    facts = [f for f in R.facts if f.get("mode") == "numeric" and f.get("layer") != "项目身份"
             and any(str(m.get("loc")) in where for m in f.get("mentions") or [])]
    props = [x for x in (props or []) if _loc_in(x.get("loc"), where)]
    out = []
    if ident:
        out += ["**项目身份**", ident, ""]
    out.append(f"**已入问题单（{len(issues)} 条）**")
    out += [f"- {it.get('id')}（{it.get('sev')}）{','.join(it.get('loc') or [])}：{str(it.get('detail') or '')[:140]}"
            for it in issues[:40]] or ["（无）"]
    out += ["", f"**计算复核（{len(calc)} 条；pass 的不必再看）**"]
    out += [f"- {c.get('id')} `{c.get('rule')}` @ {','.join(c.get('loc') or [])}：{c.get('status')}"
            f"（文中 {c.get('stated')}，复算 {c.get('expected')}）{str(c.get('detail') or c.get('reason') or '')[:80]}"
            for c in calc if c.get("status") != "pass"] or ["（无 fail／skip）"]
    out += ["", f"**经过本章的事实卡（{len(facts)} 张；同一个量在全文各处的取值与定位）**"]
    for f in facts[:30]:
        cl = "；".join(f"{c.get('raw')}×{c.get('count')}（{'、'.join((c.get('locs') or [])[:6])}）" for c in (f.get("clusters") or [])[:5]) or "—"
        line = f"- **{f.get('key')}**（{f.get('unit') or '无单位'}，一期判定：{f.get('status')}）：{cl}"
        if f.get("conflicts"):
            line += "；一期已记为冲突（另有 S4-facts 任务复核，不要重复报）"
        out.append(line)
    if not facts:
        out.append("（本章没有事实卡命中）")
    if props:
        out += ["", f"**待复核计算命题（{len(props)} 条未处理；全文候选见 calc/pending_propositions.json）**"]
        for x in props[:20]:
            have = "；".join(f"{k}={v.get('raw')}" for k, v in (x.get("have") or {}).items()) or "—"
            out.append(f"- {x.get('id')} `{x.get('rule_name')}` @ {','.join(x.get('loc') or [])}：已有 {have}；缺 "
                       f"{'、'.join((x.get('missing_labels') or {}).get(v, v) for v in x.get('missing') or [])}")
    return "\n".join(out)


def find_chapters(doc: dict):
    """返回 [(title, start_ix, end_ix)]；兼容标题样式缺失、正文写着“3  水文”的文档。"""
    ps = doc.get("paragraphs", [])
    styled = [i for i, p in enumerate(ps)
              if p.get("kind") == "heading" and p.get("heading_level") == 1]
    min_start = styled[0] if styled else 0
    starts = []
    for i, p in enumerate(ps):
        t = (p.get("text") or "").strip()
        if not t:
            continue
        is_top = (p.get("kind") == "heading" and p.get("heading_level") == 1)
        if (not is_top and i >= min_start and p.get("kind") == "body"
                and "\t" not in t and TOP_RE.match(t) and len(t) <= 40):
            # 排除纯数值/单位行与含句读的正文
            if not re.search(r"[。；，、：:]", t) and re.search(r"[\u4e00-\u9fff]", t):
                is_top = True
        if is_top:
            starts.append(i)
    if not starts:
        starts = [0]
    if starts[0] != 0:
        starts = [0] + starts
    # 去掉过近的重复起点（同一行被两个规则同时命中已排除，这里保险）
    starts = sorted(set(starts))
    chapters = []
    for k, st in enumerate(starts):
        en = starts[k + 1] if k + 1 < len(starts) else len(ps)
        title = (ps[st].get("text") or f"第{k + 1}章").strip()
        chapters.append((title, st, en))
    return chapters


def main():
    ap = argparse.ArgumentParser(description="生成 S4/S5/S6 任务书")
    ap.add_argument("--run", required=True, help="运行目录，如 _run/anhui")
    args = ap.parse_args()
    run = Path(args.run).resolve()
    cfg = load(run / "run_config.json", {}) or {}
    ext = run / "extract"
    doc = load(ext / "doc.json", {}) or {}
    ps = doc.get("paragraphs", [])
    slices = sorted((ext / "_slices").glob("group*.json")) if (ext / "_slices").exists() else []
    facts = load(run / "facts" / "facts.json", None)
    if facts is None:
        facts = load(run / "facts.json", []) or []
    calc = load(run / "calc" / "calc_checks.json", []) or []
    if isinstance(calc, dict):
        calc = calc.get("checks", []) or calc.get("rows", []) or []

    mode = cfg.get("mode", "fast")
    strong = bool(cfg.get("strong_articles", False))
    packages = cfg.get("packages", ["core", "hydro"]) or ["core"]
    docx = cfg.get("docx") or doc.get("source") or ""
    doc_name = Path(docx).name if docx else "(文档)"

    tasks = run / "tasks"
    outdir = tasks / "out"
    outdir.mkdir(parents=True, exist_ok=True)
    # 不覆盖已有 out；仅写占位 README
    (outdir / "README.md").write_text(
        "# 任务书输出目录\n\n"
        "- 每个 `S4-*.md` / `S5-*.md` / `S6-*.md` 任务对应一个 `.json` 输出（UTF-8）。\n"
        "- 默认不自动采信这里的模型输出。带 `--semantic-collect` 重跑时，`scripts/issues/semantic_collect.py` 会做确定性回收：\n"
        "  S4 候选 → 回扫验真（loc/quote）→ 置信度阈值 → 去重 → S5（两遍+仲裁）→ S6（有则必须 ok）→\n"
        "  通过者并入 `issues.json`（一律 fix=comment）与 `findings.json` 语义组，其余（含未验证/被拒）进 `suggestions.json`。\n"
        "- 每条候选必须带 `candidate_key`（`<task_id>#<下标>`）；S5/S6 用同一个键定位。\n"
        "- 写完成标记之前先跑任务书末尾的校验命令（`scripts/issues/validate_out.py`），全过再写。\n\n"
        "## 文件命名（回收器按前缀识别，写错就不生效）\n"
        "- S4 候选：`S4-*.json`（`candidates` 数组）。章节多时可几份任务书合写一个输出文件，`task_id` 自定。\n"
        "- S5 两遍：`S5-pass1-bNN.json`（`passes.pass1`）与 `S5-pass2-bNN.json`（`passes.pass2`）——必须是两个文件、两个独立上下文；"
        "同一文件里写两遍只算一票。条目带 `decision`/`reason`/`new_sev`/`restated_detail`。\n"
        "- 仲裁：`S5-arbitration.json`，或分片 `S5-arb-bNN.json`（`arbitration` 数组）。两遍不一致且无仲裁的候选不进问题单。\n"
        "- S6 查证：`S6-verify-bNN.json`（`verified` 数组，条目带 `ok`/`evi`/`source`/`note`）。`ok=false` 的候选被拒；"
        "只有 `ok=true` 且给了 `source` 才把证据等级从 E4 升到 E2/E3。\n"
        "- 计算命题：`S4-calc*.json`（`rows` + `propositions` 数组 + `unresolved` 数组）；"
        "`run.py` 重跑时先把其中的命题并入 `calc_propositions.json` 交 formula_lib 复算（命题必须回扫）。"
        "人工补写的命题放 `calc_propositions-*.json`。\n"
        "- 开放审查（默认开，`--open no` 关闭）：`S8-plan.json`（规划，`doc_scope` + `lines`）、`S8-line-Lxx.json`（调查线产出）、"
        "`S8-review-W1-bxx.json`（复核，`reviews` 数组）、`S8-second-*.json`（高后果发现的第二复核）；由 `scripts/open/s8_host.py` 回收。\n",
        encoding="utf-8",
    )

    tpl_dir = ROOT / "templates" / "prompts"
    tpls = {n: (tpl_dir / f"{n}.md").read_text(encoding="utf-8")
            for n in ("s4_deep_review", "s5_cross_verify", "s6_verify",
                      "s4_strong_articles", "s4_fact_review", "s4_calc_review")}

    index = []
    written = []
    old_s4 = {str(e.get("task_id")) for e in ((load(tasks / "index.json", {}) or {}).get("tasks") or [])
              if str(e.get("task_id") or "").startswith("S4-")}

    def emit(task_id, tpl_name, ctx, source_note="", extra=None):
        txt = render(tpls[tpl_name], ctx)
        if source_note:
            txt += "\n\n---\n\n" + source_note
        p = tasks / f"{task_id}.md"
        p.write_text(txt, encoding="utf-8")
        entry = {"task_id": task_id, "path": rel(p, run), "template": tpl_name,
                 "output": rel(outdir / f"{task_id}.json", run)}
        entry.update(extra or {})
        index.append(entry)
        written.append(p)

    # S4 任务书的公共部分：规则清单、查证命令、校验命令（路径都带引号，worker 整条照抄即可）
    min_conf = f"{DEFAULT_MIN_CONFIDENCE:.2f}"
    strong_note = ("本次开了强制性条文逐条对照：标「强条」的 11 条另有专门任务书，这里只在问题明显涉及时引用。"
                   if strong else "标「强条」的 11 条本次不逐条对照（启动时未开），只在问题明显涉及时引用。")

    def s4_common(tid, out_rel):
        return {"DOC_NAME": doc_name, "ROOT": ROOT.as_posix(), "MIN_CONF": min_conf, "STRONG_NOTE": strong_note,
                "TOOL": dt.tool_base(run, tid), "WRITER": writer_cmd(run, tid, out_rel),
                "VALIDATE": validate_cmd(run, tid, out_rel)}

    # ---------- fast：旧证据切片 ----------
    if mode == "fast":
        for sp in slices:
            sl = load(sp, {}) or {}
            reqs = sl.get("requirements", []) or []
            if isinstance(reqs, dict):
                reqs = reqs.get("items", []) or []
            req_ids = [f"{r['id']}({r.get('name', '')})" for r in reqs if isinstance(r, dict) and r.get("id")]
            tid = f"S4-fast-{sp.stem}"
            out_rel = f"tasks/out/{tid}.json"
            ctx = {"TASK_ID": tid, "MODE": "fast（旧证据切片）", "OUTPUT_FILE": out_rel, **s4_common(tid, out_rel),
                   "SCOPE": (f"证据切片 `{rel(sp, run)}`；" + ("切片绑定的旧口径：" + "、".join(req_ids) if req_ids
                                                               else "该切片未绑定 requirement，按通用口径审查"))}
            ctx["REQUIREMENT_IDS"] = requirements_lines(strong)
            ctx["CONTEXT"] = "（fast 档不预置本章结果；需要时用 `evidence` 命令查。）"
            ctx["BODY"] = "（fast 档不内嵌全文：证据在上面那个切片文件里，用 Read 读它。）"
            emit(tid, "s4_deep_review", ctx)
    else:
        # ---------- deep：章节切片（按二级/三级标题切，超限硬切，单块≤400段且≤120KB），小章并成任务组 ----------
        blocks = split_document(doc)
        chv = validate_blocks(doc, blocks)
        chdir = tasks / "chapters"
        chdir.mkdir(parents=True, exist_ok=True)
        for old in list(chdir.glob("CH*.json")) + list(tasks.glob("S4-deep-CH*.md")) + list(tasks.glob("S4-deep-G*.md")):
            try:
                old.unlink()
            except OSError:
                pass
        # json_bytes 只进索引与并组，不写进块本身（免得块因多出字段而超出上限）
        sizes = {b["chapter_id"]: json_bytes(b) for b in blocks}
        for ch_doc in blocks:
            dump(chdir / f"{ch_doc['chapter_id']}.json", ch_doc)
        R = dt.Run(run)
        props = [x for x in ((load(run / "calc" / "pending_propositions.json", {}) or {}).get("items") or [])
                 if not x.get("processed")]
        groups = group_blocks([{**b, "json_bytes": sizes[b["chapter_id"]]} for b in blocks])
        req_text = requirements_lines(strong)
        for gi, grp in enumerate(groups, 1):
            tid = f"S4-deep-G{gi:02d}"
            ids = [b["chapter_id"] for b in grp]
            pids = [p["pid"] for b in grp for p in b["paragraphs"]]
            titles = []
            for b in grp:
                t = str(b.get("title") or "")
                if t and (not titles or titles[-1] != t):
                    titles.append(t)
            out_rel = f"tasks/out/{tid}.json"
            span = f"{ids[0]}–{ids[-1]}" if len(ids) > 1 else ids[0]
            ctx = {"TASK_ID": tid, "MODE": "deep（章节切片 + 事实卡）", "OUTPUT_FILE": out_rel, **s4_common(tid, out_rel),
                   "SCOPE": (f"{span}（{len(ids)} 个章节块）：{' > '.join(titles)[:300]}；"
                             f"段落 {pids[0]}–{pids[-1]} 共 {len(pids)} 段；表格 {sum(len(b['tables']) for b in grp)} 张")}
            # 长文本放最后替换：报告原文、问题陈述里万一出现占位符样式的字样，不会被后面的替换动到
            ctx["REQUIREMENT_IDS"] = req_text
            ctx["CONTEXT"] = chapter_context(R, pids, props)
            ctx["BODY"] = dt.render_block(R, pids, BODY_TABLE_ROWS, BODY_CELL_MAX, BODY_MAX_CHARS)
            emit(tid, "s4_deep_review", ctx,
                 extra={"chapters": ids, "json_bytes": sum(sizes[i] for i in ids), "paragraphs": len(pids)})
        dump(chdir / "index.json", {
            "schema": "dr-dr/chapter-index@1",
            "limits": {"paragraphs": CH_MAX_PARAS, "bytes": CH_MAX_BYTES},
            "validation": chv,
            "min_task_bytes": MIN_TASK_BYTES,
            "target_task_bytes": TARGET_TASK_BYTES,
            "max_task_bytes": MAX_TASK_BYTES,
            "max_task_paras": MAX_TASK_PARAS,
            "task_groups": [[b["chapter_id"] for b in g] for g in groups],
            "blocks": [dict({k: b.get(k) for k in
                             ("chapter_id", "title", "heading_path", "role", "split_part",
                              "paragraph_count", "paragraph_range", "range")},
                            json_bytes=sizes[b["chapter_id"]])
                       for b in blocks],
        })

    # ---------- 事实卡冲突复核 ----------
    R_shared = dt.Run(run) if doc.get("paragraphs") else None
    conflicts = [f for f in facts if str(f.get("status", "")).startswith("conflict")]
    if conflicts:
        lines = ["## 本任务书需复核的冲突字段（已内嵌各提及处原文上下文）"]
        for f in conflicts:
            cl = "；".join(f"{c.get('raw')}×{c.get('count')} @ {','.join(c.get('locs', [])[:8])}"
                           for c in f.get("clusters", []))
            lines.append(f"\n### {f.get('key')}（{f.get('unit') or '无单位'}，status={f.get('status')}，policy={f.get('policy')}）")
            lines.append(f"- 聚类：{cl}")
            seen_locs = []
            for m in (f.get("mentions") or [])[:24]:
                loc = str(m.get("loc") or "")
                raw = m.get("raw") or m.get("value")
                cond = m.get("condition") or ""
                if R_shared and loc and loc not in seen_locs:
                    seen_locs.append(loc)
                    lines.append(f"  - 取值 `{raw}`" + (f"（限定：{cond}）" if cond else "") + f" → {_loc_snippet(R_shared, loc, 360)}")
                else:
                    sn = str(m.get("snippet") or "").replace("\n", " ")[:220]
                    lines.append(f"  - 取值 `{raw}` @ {loc}：{sn}")
        tid = "S4-facts"
        out_rel = f"tasks/out/{tid}.json"
        emit(tid, "s4_fact_review", {
            "TASK_ID": tid, "OUTPUT_FILE": out_rel,
            "ROOT": ROOT.as_posix(), "TOOL": dt.tool_base(run, tid),
            "WRITER": writer_cmd(run, tid, out_rel), "VALIDATE": validate_cmd(run, tid, out_rel),
        }, source_note="\n".join(lines))

    # ---------- 计算复核 fail 解释 ----------
    fails = [c for c in calc if isinstance(c, dict) and c.get("status") == "fail"]
    skips = [c for c in calc if isinstance(c, dict) and c.get("status") == "skip"]
    skip_reason = Counter(str(c.get("reason", "")).split("：")[0].split("（")[0].strip() for c in skips)
    _pend = load(run / "calc" / "pending_propositions.json", {}) or {}
    pitems = [x for x in (_pend.get("items") or []) if not x.get("processed")]
    if fails or pitems:
        lines = []
        if fails:
            lines += ["## 本任务书需复核的 fail 条目（已内嵌原文）", ""]
        for c in fails if fails else []:
            clocs = c.get("loc", []) if isinstance(c.get("loc"), list) else [str(c.get("loc"))]
            lines.append(
                f"- **{c.get('id')}** `{c.get('rule')}` @ {','.join(clocs)}："
                f"stated={c.get('stated')} expected={c.get('expected')} diff={c.get('diff')}\n"
                f"  - quote：{str(c.get('quote', ''))[:260]}\n"
                f"  - detail：{str(c.get('detail') or c.get('reason') or '')[:300]}"
            )
            if R_shared and clocs:
                lines.append(f"  - 所在原文：{_loc_snippet(R_shared, clocs[0], 360)}")
        if fails and skips:
            lines += ["", f"另有 {len(skips)} 条 skip（原因类别：{dict(skip_reason)}）。"]
        if pitems:
            lines += ["", f"## 待复核计算命题（{len(pitems)} 条未处理；已内嵌原文与候选上下文）", "",
                      "下面每条是计算复核因句内缺输入而跳过的关系。`已有` 是本句抽到的量，`缺` 是公式还缺的输入，"
                      "`候选` 是全文里可能补上的线索——**只是线索**，必须核实同对象同口径（片名/圩型/现状或规划）才能用。", ""]
            for x in pitems[:30]:
                have = "；".join(f"{k}={v.get('raw')}" for k, v in (x.get("have") or {}).items()) or "—"
                cands = "；".join(
                    f"{(x.get('missing_labels') or {}).get(v, v)}←" + " / ".join(
                        f"{c.get('values') or c.get('raw')}@{c.get('loc')}（{c.get('why')}）" for c in (cs or [])[:2])
                    for v, cs in (x.get("candidates") or {}).items())
                lines.append(
                    f"- **{x.get('id')}** `{x.get('rule_name')}` @ {','.join(x.get('loc') or [])}"
                    f"（来自 {','.join(x.get('from_calc') or [])}）：已有 {have}；缺 "
                    f"{'、'.join((x.get('missing_labels') or {}).get(v, v) for v in x.get('missing') or [])}"
                    f"\n  - quote：{str(x.get('quote'))[:220]}"
                    f"\n  - 候选：{cands or '全文无候选'}")
                if R_shared:
                    seen_c = set()
                    for cs in (x.get("candidates") or {}).values():
                        for c in (cs or [])[:2]:
                            cl = str(c.get("loc") or "")
                            if cl and cl not in seen_c:
                                seen_c.add(cl)
                                lines.append(f"    - 候选原文：{_loc_snippet(R_shared, cl, 260)}")
            if len(pitems) > 30:
                lines.append(f"- ……其余 {len(pitems) - 30} 条见 `calc/pending_propositions.json`")
        lines += ["", "## 可用公式库速查", "", _formula_summary()]
        tid = "S4-calc"
        out_rel = f"tasks/out/{tid}.json"
        emit(tid, "s4_calc_review", {
            "TASK_ID": tid, "OUTPUT_FILE": out_rel,
            "ROOT": ROOT.as_posix(), "TOOL": dt.tool_base(run, tid),
            "WRITER": writer_cmd(run, tid, out_rel), "VALIDATE": validate_cmd(run, tid, out_rel),
        }, source_note="\n".join(lines))

    # ---------- 强条逐条对照（仅 --strong-articles yes） ----------
    if strong and "hydro" in packages:
        reqs = load(ROOT / "references" / "requirements.json", []) or []
        mp = [r for r in reqs if r.get("category") == "强制性条文检查"]
        lines = ["## 11 条强制性条文原文（已内嵌，无需另翻 references/requirements.json）", ""]
        for r in mp:
            lines.append(f"- **`{r.get('id')}` {r.get('name', '')}**：{str(r.get('content') or '').strip()}")
        if R_shared:
            chs = R_shared.chapters()
            if chs:
                lines += ["", "## 文档章节地图（供 batch 定位用）", ""]
                for ch in chs[:80]:
                    pids_ch = R_shared.pid_range(ch)
                    rng = f"{pids_ch[0]}–{pids_ch[-1]}" if pids_ch else "—"
                    lines.append(f"- L{ch.get('level')} {ch.get('title')}（{rng}，{len(pids_ch)} 段）")
        tid = "S4-strong-articles"
        out_rel = f"tasks/out/{tid}.json"
        emit(tid, "s4_strong_articles", {
            "TASK_ID": tid, "DOC_NAME": doc_name,
            "SOURCES": "优先用下方查证工具 `batch` 检索/读段，不要通读 `extract/doc.json`",
            "REQUIREMENT_IDS": "、".join(r.get("id", "") for r in mp),
            "OUTPUT_FILE": out_rel,
            "ROOT": ROOT.as_posix(), "TOOL": dt.tool_base(run, tid),
            "WRITER": writer_cmd(run, tid, out_rel), "VALIDATE": validate_cmd(run, tid, out_rel),
        }, source_note="\n".join(lines))

    # ---------- S5 / S6 通用任务书 ----------
    s5_out, s6_out = "tasks/out/S5-cross-verify.json", "tasks/out/S6-verify.json"
    emit("S5-cross-verify", "s5_cross_verify", {
        "TASK_ID": "S5-cross-verify",
        "CANDIDATES": "`tasks/out/S4-*.json`（先完成 S4 任务书并产出候选后填写）",
        "OUTPUT_FILE": s5_out,
        "ROOT": ROOT.as_posix(), "TOOL": dt.tool_base(run, "S5-cross-verify"),
        "WRITER": writer_cmd(run, "S5-cross-verify", s5_out),
        "VALIDATE": validate_cmd(run, "S5-cross-verify", s5_out),
    })
    emit("S6-verify", "s6_verify", {
        "TASK_ID": "S6-verify",
        "CANDIDATES": "`tasks/out/S5-cross-verify.json` 中 decision=keep/downgrade 的条目",
        "OUTPUT_FILE": s6_out,
        "ROOT": ROOT.as_posix(), "TOOL": dt.tool_base(run, "S6-verify"),
        "WRITER": writer_cmd(run, "S6-verify", s6_out),
        "VALIDATE": validate_cmd(run, "S6-verify", s6_out),
    })

    # 并组规则变了（或任务划分变了）：上次运行留下的、这次已不存在的 S4 产出挪到 tasks/out/_stale/，
    # 否则回收器会把旧的任务级产出和新的并组产出一起回收，同一个问题出现两遍
    new_s4 = {str(e["task_id"]) for e in index if str(e["task_id"]).startswith("S4-")}
    stale = sorted(old_s4 - new_s4)
    stale_dir = outdir / "_stale"
    for tid in stale:
        for p in (outdir / f"{tid}.json", run / "tasks" / "squad" / "done" / f"{tid}.json",
                  run / "tasks" / "squad" / "progress" / f"{tid}.json"):
            if p.is_file():
                stale_dir.mkdir(parents=True, exist_ok=True)
                dst = stale_dir / p.name
                if dst.exists():
                    dst = stale_dir / f"{p.stem}.{int(sys_time.time())}{p.suffix}"
                shutil.move(str(p), str(dst))
    if stale:
        print(f"[build_taskbooks] 上次运行的 {len(stale)} 个 S4 任务这次不存在了（任务划分变了）：{', '.join(stale[:6])}"
              f"{' …' if len(stale) > 6 else ''}；它们的旧产出挪到 tasks/out/_stale/，不参与回收。"
              f"派单板账本若还是旧的，换新的运行目录或删掉 tasks/squad/board.json 重跑。")

    n_groups = len({e["task_id"] for e in index if str(e["task_id"]).startswith("S4-deep-")})
    summary = {
        "schema": "dr-dr/taskbooks@1",
        "run_dir": str(run),
        "doc_name": doc_name,
        "mode": mode,
        "strong_articles": strong,
        "counts": {"taskbooks": len(index), "facts_conflicts": len(conflicts),
                   "calc_fail": len(fails), "calc_skip": len(skips), "calc_pending": len(pitems),
                   "chapter_blocks": (len(blocks) if mode != "fast" else 0),
                   "s4_groups": n_groups,
                   "chapter_validation_ok": (bool(chv["ok"]) if mode != "fast" else None)},
        "tasks": index,
        "stale_s4_tasks_moved": stale,
        "note": "任务书只提供 S4/S5/S6 的作业输入与输出格式；模型输出位于 tasks/out/。默认不采信；run.py --semantic-collect 或 scripts/issues/semantic_collect.py 会按确定性规则（quote/loc 回扫、去重、置信度阈值、S5 两遍+仲裁、S6）回收：通过者以 fix=comment 进入 issues/findings，其余留在 suggestions.json。",
    }
    dump(tasks / "index.json", summary)
    (tasks / "README.md").write_text(
        "# 深度审查任务书（S4/S5/S6）\n\n"
        f"- 文档：{doc_name}\n- 档位：{mode}\n- 任务书数：{len(index)}\n"
        f"- 事实卡冲突：{len(conflicts)} 个；计算复核 fail：{len(fails)} 条；skip：{len(skips)} 条\n\n"
        "## 怎么用\n"
        "任务书里的 `<out>` 指本次运行目录（本 README 所在目录的上一级）。\n\n"
        "1. 派活统一走 `scripts/squad.py`（见 SKILL.md「语义阶段怎么跑」）；主会话不要自己派。\n"
        "2. S4：deep 档按任务组出任务书（`S4-deep-G01…`，不足 3KB 的章节块并入相邻块），任务书里已内嵌全文、"
        "旧口径清单、脚本在本章已查出的结果和查证命令。输出写到 `tasks/out/<task_id>.json`，每条候选带 `candidate_key`（`<task_id>#<下标>`）。\n"
        "3. worker 写完成标记前先跑任务书末尾的校验命令（`scripts/issues/validate_out.py`），全过再写 done。\n"
        "4. S5：`python scripts/issues/build_s5_packets.py --run <out>` 生成证据包；复核者每批只读一个证据包、只写一个结果文件："
        "`tasks/out/S5-pass1-bNN.json` 与 `S5-pass2-bNN.json`（两个独立上下文；同一文件里写两遍不算两票）。\n"
        "5. 两遍不一致的：`python scripts/issues/build_s5_arbitration.py --run <out>` 生成 `tasks/s5_packets/arbitration.json`，"
        "逐条裁决写到 `tasks/out/S5-arbitration.json`（条目多时拆成分片 `S5-arb-bNN.json`）。\n"
        "6. S6：`python scripts/issues/build_s6_packets.py --run <out>` 生成 `tasks/s6_packets/batchNN.json`，逐批查证写 `tasks/out/S6-verify-bNN.json`。"
        "置信度低于 0.70 的候选不打包（它们只会进“低置信补充建议”）。\n"
        "7. 重跑 `run.py --semantic-collect`（或 `scripts/issues/semantic_collect.py --run <out>`）回收：quote/loc 回扫、置信度阈值、去重、"
        "S5 两遍+仲裁、S6；通过的候选一律 fix=comment 并入 issues.json / findings.json，其余留在 `suggestions.json`。\n\n"
        "派子代理的纪律：同时在跑的不超过 4 个（实测 15 个以上并发会把运行时内存耗尽、全部中断）；每个子代理只读任务书指定的文件、只写一个文件；"
        "每完成 3–4 条就把已有结果整体重写进输出文件（增量写盘，中断可续）。\n\n"
        "## 目录\n"
        "- `tasks/*.md`：任务书；`tasks/index.json`：索引（S4 条目带 `chapters`，列出它审的是哪几个章节块）\n"
        "- `tasks/chapters/CHxx.json`：deep 档章节切片（按二级/三级标题切分，单块≤400 段且≤120 KB，超限按段落硬切；含章内表格位置）；`tasks/chapters/index.json` 为切分索引与自检\n"
        "- `tasks/out/`：模型输出目录；`tasks/out/_stale/`：任务划分变了以后挪走的旧产出，不参与回收\n", encoding="utf-8")

    print(f"[build_taskbooks] mode={mode} 任务书 {len(index)} 份 → {tasks}")
    print(f"[build_taskbooks] facts_conflicts={len(conflicts)} calc_fail={len(fails)} calc_skip={len(skips)}")
    if mode != "fast":
        print(f"[build_taskbooks] chapter_blocks={len(blocks)} → S4 任务组 {n_groups} 个（均衡并组：目标 {TARGET_TASK_BYTES // 1024}KB，上限 {MAX_TASK_BYTES // 1024}KB / {MAX_TASK_PARAS} 段）；"
              f"validation_ok={chv['ok']} max_paragraphs={chv['max_paragraphs']} max_bytes={chv['max_bytes']}")
        big = [(Path(e["path"]).name, Path(e["path"]).stat().st_size) for e in index
               if str(e["task_id"]).startswith("S4-deep-") and (run / e["path"]).stat().st_size > 80 * 1024]
        if big:
            print(f"[build_taskbooks] 提醒：{len(big)} 份 S4 任务书超过 80KB（最大 {max(s for _, s in big)} 字节），worker 读起来慢：{', '.join(n for n, _ in big[:5])}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
