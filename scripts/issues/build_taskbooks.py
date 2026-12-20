#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""build_taskbooks.py — 为 S4 深度审查 / S5 交叉验证 / S6 查证生成任务书。

设计原则：
  * 脚本只生成「任务书 + 输入切片」，绝不伪造语义结论；
  * fast 档使用旧 evidence 切片（extract/_slices/group*.json）；
  * deep 档按整章切出 tasks/chapters/CHxx.json，逐章生成任务书；
  * 事实卡冲突与计算复核 fail 单独生成复核任务书（默认只批注）；
  * 模型输出写到 tasks/out/，一期流水线不会自动采信未复核的模型提案。

用法：
  python scripts/issues/build_taskbooks.py --run _run/anhui
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(Path(__file__).resolve().parent))
from split_chapters import (split_document, validate_blocks,  # noqa: E402
                            MAX_PARAS as CH_MAX_PARAS, MAX_BYTES as CH_MAX_BYTES)
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass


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
        "- 写入前请核对每条 `quote` 是否能在 `extract/doc.json` / `extract/tables.json` 中逐字找到。\n\n"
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
        "- 开放审查（`--open yes`）：`S8-plan.json`（规划，`doc_scope` + `lines`）、`S8-line-Lxx.json`（调查线产出）、"
        "`S8-review-W1-bxx.json`（复核，`reviews` 数组）、`S8-second-*.json`（高后果发现的第二复核）；由 `scripts/open/s8_host.py` 回收。\n",
        encoding="utf-8",
    )

    tpl_dir = ROOT / "templates" / "prompts"
    tpls = {n: (tpl_dir / f"{n}.md").read_text(encoding="utf-8")
            for n in ("s4_deep_review", "s5_cross_verify", "s6_verify",
                      "s4_strong_articles", "s4_fact_review", "s4_calc_review")}

    index = []
    written = []

    def emit(task_id, tpl_name, ctx, source_note=""):
        txt = render(tpls[tpl_name], ctx)
        if source_note:
            txt += "\n\n---\n\n" + source_note
        p = tasks / f"{task_id}.md"
        p.write_text(txt, encoding="utf-8")
        index.append({"task_id": task_id, "path": rel(p, run), "template": tpl_name,
                      "output": rel(outdir / f"{task_id}.json", run)})
        written.append(p)

    # ---------- fast：旧证据切片 ----------
    if mode == "fast":
        for sp in slices:
            sl = load(sp, {}) or {}
            reqs = sl.get("requirements", []) or []
            if isinstance(reqs, dict):
                reqs = reqs.get("items", []) or []
            req_ids = []
            for r in reqs:
                if isinstance(r, dict) and r.get("id"):
                    req_ids.append(f"{r['id']}({r.get('name', '')})")
            tid = f"S4-fast-{sp.stem}"
            emit(tid, "s4_deep_review", {
                "TASK_ID": tid, "DOC_NAME": doc_name, "MODE": "fast（旧证据切片）",
                "SOURCES": f"`{rel(sp, run)}`",
                "REQUIREMENT_IDS": "、".join(req_ids) if req_ids else "（该切片未绑定 requirement；按通用口径审查）",
                "OUTPUT_FILE": f"tasks/out/{tid}.json",
            })
    else:
        # ---------- deep：章节切片（按二级/三级标题切，超限硬切，单块≤400段且≤120KB） ----------
        blocks = split_document(doc)
        chv = validate_blocks(doc, blocks)
        chdir = tasks / "chapters"
        chdir.mkdir(parents=True, exist_ok=True)
        for old in list(chdir.glob("CH*.json")) + list(tasks.glob("S4-deep-CH*.md")):
            try:
                old.unlink()
            except OSError:
                pass
        for ch_doc in blocks:
            chid = ch_doc["chapter_id"]
            title = ch_doc["title"]
            seg = ch_doc["paragraphs"]
            cp = chdir / f"{chid}.json"
            dump(cp, ch_doc)
            tid = f"S4-deep-{chid}"
            emit(tid, "s4_deep_review", {
                "TASK_ID": tid, "DOC_NAME": doc_name, "MODE": "deep（章节切片 + 事实卡）",
                "SOURCES": f"`{rel(cp, run)}`（章节切片）；引用表格时回查 `extract/tables.json`",
                "REQUIREMENT_IDS": "见 `extract/_slices/group*.json` 的 requirements，或 `references/requirements.json`（42 条）",
                "OUTPUT_FILE": f"tasks/out/{tid}.json",
            }, source_note=("所属章：" + " > ".join(ch_doc.get("heading_path", [title])) +
                           f"；段落数：{len(seg)}；章内表格数：{len(ch_doc['tables'])}；"
                           f"切分方式：{ch_doc.get('role', '')}；"
                           f"段落范围：{ch_doc.get('range', ['', ''])[0]}–{ch_doc.get('range', ['', ''])[1]}"))
        dump(chdir / "index.json", {
            "schema": "dr-dr/chapter-index@1",
            "limits": {"paragraphs": CH_MAX_PARAS, "bytes": CH_MAX_BYTES},
            "validation": chv,
            "blocks": [dict({k: b.get(k) for k in
                             ("chapter_id", "title", "heading_path", "role", "split_part",
                              "paragraph_count", "paragraph_range", "range")},
                            json_bytes=len(json.dumps(b, ensure_ascii=False, indent=1).encode("utf-8")))
                       for b in blocks],
        })

    # ---------- 事实卡冲突复核 ----------
    conflicts = [f for f in facts if str(f.get("status", "")).startswith("conflict")]
    if conflicts:
        lines = ["## 本任务书需复核的冲突字段"]
        for f in conflicts:
            cl = "；".join(f"{c.get('raw')}×{c.get('count')} @ {','.join(c.get('locs', [])[:8])}"
                           for c in f.get("clusters", []))
            lines.append(f"- **{f.get('key')}**（{f.get('unit')}，status={f.get('status')}，policy={f.get('policy')}）：{cl}")
        tid = "S4-facts"
        emit(tid, "s4_fact_review", {
            "TASK_ID": tid,
            "OUTPUT_FILE": f"tasks/out/{tid}.json",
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
            lines += ["## 本任务书需复核的 fail 条目", ""]
        for c in fails if fails else []:
            lines.append(
                f"- **{c.get('id')}** `{c.get('rule')}` @ {','.join(c.get('loc', []) if isinstance(c.get('loc'), list) else [str(c.get('loc'))])}："
                f"stated={c.get('stated')} expected={c.get('expected')} diff={c.get('diff')}\n"
                f"  - quote：{str(c.get('quote', ''))[:260]}\n"
                f"  - detail：{str(c.get('detail') or c.get('reason') or '')[:300]}"
            )
        if fails and skips:
            lines += ["", f"另有 {len(skips)} 条 skip（原因类别：{dict(skip_reason)}）。"]
        if pitems:
            lines += ["", f"## 待复核计算命题（{len(pitems)} 条未处理；完整内容见 `calc/pending_propositions.json`）", "",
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
                    f"\n  - quote：{str(x.get('quote'))[:200]}"
                    f"\n  - 候选：{cands or '全文无候选'}")
            if len(pitems) > 30:
                lines.append(f"- ……其余 {len(pitems) - 30} 条见文件")
        tid = "S4-calc"
        emit(tid, "s4_calc_review", {
            "TASK_ID": tid, "OUTPUT_FILE": f"tasks/out/{tid}.json",
        }, source_note="\n".join(lines))

    # ---------- 强条逐条对照（仅 --strong-articles yes） ----------
    if strong and "hydro" in packages:
        reqs = load(ROOT / "references" / "requirements.json", []) or []
        mp = [r for r in reqs if r.get("category") == "强制性条文检查"]
        lines = ["## 11 条强制性条文 id", "", "、".join(f"{r.get('id')}({r.get('name', '')})" for r in mp), ""]
        lines.append("完整条文原文见 `references/requirements.json`（category=强制性条文检查）。")
        tid = "S4-strong-articles"
        emit(tid, "s4_strong_articles", {
            "TASK_ID": tid, "DOC_NAME": doc_name,
            "SOURCES": "`extract/doc.json`（整份）、`extract/fulltext.md`、`extract/tables.json`",
            "REQUIREMENT_IDS": "、".join(r.get("id", "") for r in mp),
            "OUTPUT_FILE": f"tasks/out/{tid}.json",
        }, source_note="\n".join(lines))

    # ---------- S5 / S6 通用任务书 ----------
    emit("S5-cross-verify", "s5_cross_verify", {
        "TASK_ID": "S5-cross-verify",
        "CANDIDATES": "`tasks/out/S4-*.json`（先完成 S4 任务书并产出候选后填写）",
        "OUTPUT_FILE": "tasks/out/S5-cross-verify.json",
    })
    emit("S6-verify", "s6_verify", {
        "TASK_ID": "S6-verify",
        "CANDIDATES": "`tasks/out/S5-cross-verify.json` 中 decision=keep/downgrade 的条目",
        "OUTPUT_FILE": "tasks/out/S6-verify.json",
    })

    summary = {
        "schema": "dr-dr/taskbooks@1",
        "run_dir": str(run),
        "doc_name": doc_name,
        "mode": mode,
        "strong_articles": strong,
        "counts": {"taskbooks": len(index), "facts_conflicts": len(conflicts),
                   "calc_fail": len(fails), "calc_skip": len(skips), "calc_pending": len(pitems),
                   "chapter_blocks": (len(blocks) if mode != "fast" else 0),
                   "chapter_validation_ok": (bool(chv["ok"]) if mode != "fast" else None)},
        "tasks": index,
        "note": "任务书只提供 S4/S5/S6 的作业输入与输出格式；模型输出位于 tasks/out/。默认不采信；run.py --semantic-collect 或 scripts/issues/semantic_collect.py 会按确定性规则（quote/loc 回扫、去重、置信度阈值、S5 两遍+仲裁、S6）回收：通过者以 fix=comment 进入 issues/findings，其余留在 suggestions.json。",
    }
    dump(tasks / "index.json", summary)
    (tasks / "README.md").write_text(
        "# 深度审查任务书（S4/S5/S6）\n\n"
        f"- 文档：{doc_name}\n- 档位：{mode}\n- 任务书数：{len(index)}\n"
        "- 事实卡冲突：%d 个；计算复核 fail：%d 条；skip：%d 条\n\n"
        "## 怎么用\n"
        "任务书里的 `<out>` 指本次运行目录（本 README 所在目录的上一级）。\n\n"
        "1. 打开 `tasks/index.json`，按 `tasks[].path` 找到任务书。\n"
        "2. S4：把任务书内容交给模型（或自己按任务书审）。输出写到 `tasks/out/<task_id>.json`，每条候选带 `candidate_key`（`<task_id>#<下标>`）。\n"
        "3. S5：先 `python scripts/issues/build_s5_packets.py --run <out>` 生成证据包；复核者每批只读一个证据包、只写一个结果文件："
        "`tasks/out/S5-pass1-bNN.json` 与 `S5-pass2-bNN.json`（两个独立上下文；同一文件里写两遍不算两票）。\n"
        "4. 两遍不一致的：`python scripts/issues/build_s5_arbitration.py --run <out>` 生成 `tasks/s5_packets/arbitration.json`，"
        "逐条裁决写到 `tasks/out/S5-arbitration.json`（条目多时可拆成分片 `S5-arb-bNN.json`）。\n"
        "5. S6：`python scripts/issues/build_s6_packets.py --run <out>` 生成 `tasks/s6_packets/batchNN.json`，逐批查证写 `tasks/out/S6-verify-bNN.json`。\n"
        "6. 重跑 `run.py --semantic-collect`（或 `scripts/issues/semantic_collect.py --run <out>`）回收：quote/loc 回扫、置信度阈值、去重、"
        "S5 两遍+仲裁、S6；通过的候选一律 fix=comment 并入 issues.json / findings.json，其余留在 `suggestions.json`。\n\n"
        "派子代理的纪律：同时在跑的不超过 4 个（实测 15 个以上并发会把运行时内存耗尽、全部中断）；每个子代理只读一个文件、只写一个文件；"
        "每完成 3–4 条就把已有结果整体重写进输出文件（增量写盘，中断可续）。\n\n"
        "## 目录\n"
        "- `tasks/*.md`：任务书；`tasks/index.json`：索引\n"
        "- `tasks/chapters/CHxx.json`：deep 档章节切片（按二级/三级标题切分，单块≤400 段且≤120 KB，超限按段落硬切；含章内表格位置）；`tasks/chapters/index.json` 为切分索引与自检\n"
        "- `tasks/out/`：模型输出目录\n" % (len(conflicts), len(fails), len(skips)),
        encoding="utf-8")

    print(f"[build_taskbooks] mode={mode} 任务书 {len(index)} 份 → {tasks}")
    print(f"[build_taskbooks] facts_conflicts={len(conflicts)} calc_fail={len(fails)} calc_skip={len(skips)}")
    if mode != "fast":
        print(f"[build_taskbooks] chapter_blocks={len(blocks)} validation_ok={chv['ok']} "
              f"max_paragraphs={chv['max_paragraphs']} max_bytes={chv['max_bytes']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
