# -*- coding: utf-8 -*-
"""validate_out.py — 写完成标记之前，用一条命令自检任务产出（S4 候选 / S5 两遍 / 仲裁 / S6 查证 / S8 读者发现）。

为什么要它（2026-12-23 进贤复盘）：任务书没把输出规则写全，worker 为了弄清“置信度低于多少会被拦下、
quote 怎样才算回扫得到”去读回收器源码、自己 import 校验函数试错——25 个章节任务为此花了 157 轮、81 分钟。
规则写进任务书，校验交给本命令：worker 不必再看 scripts/ 里的任何源码。

本命令只读不改，用的就是回收器（semantic_collect.validate_candidate）那一套判定，所以这里报的问题
回收时一定会报。用法：

  python -X utf8 scripts/issues/validate_out.py --run <out> tasks/out/S4-deep-G01.json
  python -X utf8 scripts/issues/validate_out.py --run <out> tasks/out/S5-pass1-b01.json [--task S5-pass1-b01]
  python -X utf8 scripts/issues/validate_out.py --run <out> tasks/out/S6-verify-b02.json
  python -X utf8 scripts/issues/validate_out.py --run <out> tasks/out/S8-line-L01.json

按文件名识别类型：
  S5-arb* / *arbitration*  `arbitration` 数组：decision 枚举、理由非空、downgrade 必带 restated_detail
  S5-*                    `passes.pass1|pass2`：同上
  S6-*                    `verified` 数组：ok 是布尔；ok 且 evi 为 E1–E3 时必须给 source
  S8-line-*               `findings` 数组（S8 读者）：kind/consequence/confidence 枚举、statement 非空、
                          定位必须存在；原文错误类至少一条 quotes 能逐字回扫到原文，缺失类要 search_terms + nearest
  其余（S4-*、人工提案等） `candidates` 数组：逐条跑回收器的 validate_candidate（字段、枚举、loc 存在、quote 回扫）
关键覆盖（漏了或多写了 candidate_key 回收时会错配）：--task 给了就对派单板 board.json 里的 expect.keys；
没给就按文件名里的批号去证据包索引（tasks/s5_packets、tasks/s6_packets 的 index.json）里取。

退出码：0 通过；1 有问题（逐条打印）；2 文件读不了或类型认不出。另给置信度分层，让 worker 知道
有多少条够得上主清单（≥ 阈值）、有多少条只会进“低置信补充建议”。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import semantic_collect as sc  # noqa: E402

DECISIONS = ("keep", "downgrade", "drop")
STRONG_VERDICTS = ("符合", "部分符合", "不符合", "不适用", "未能判断")
CALC_VERDICTS = ("计算错误", "容差内", "口径问题", "证据不足")
BATCH_RE = re.compile(r"-b(\d+)$", re.I)


def kind_of(stem: str) -> str:
    low = stem.lower()
    if low.startswith("s8-line") or low.startswith("s8_line"):
        return "s8line"
    if low.startswith("s7"):
        return "s7"
    if low.startswith("s6") and not low.startswith("s6b"):
        return "s6"
    if low.startswith("s5"):
        return "arb" if ("arb" in low or "arbitration" in low) else "s5"
    if low.startswith("s4-facts") or low.startswith("s4_facts"):
        return "s4_facts"
    if low.startswith("s4-calc") or low.startswith("s4_calc"):
        return "s4_calc"
    if low.startswith("s4-strong") or low.startswith("s4_strong"):
        return "s4_strong"
    return "s4"


def _safe_name(task_id: str) -> str:
    return "".join(c if (c.isalnum() or c in "-_.") else "_" for c in str(task_id))


def mark_done(run: Path, task_id: str) -> Path:
    """校验通过后原子写入完成标记 tasks/squad/done/<task_id>.json，省掉 worker 最后一轮单独写文件。"""
    p = Path(run) / "tasks" / "squad" / "done" / f"{_safe_name(task_id)}.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps({"task_id": task_id, "status": "done"}, ensure_ascii=False),
                   encoding="utf-8", newline="\n")
    os.replace(tmp, p)
    return p


def _load(path: Path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except Exception:
        return default


def expected_keys(run: Path, stem: str, kind: str, task_id: str = "") -> list[str]:
    """这条产出应当覆盖哪些 candidate_key。取不到就返回空（不做覆盖检查）。"""
    if task_id:
        board = _load(run / "tasks" / "squad" / "board.json", {}) or {}
        ex = ((board.get("tasks") or {}).get(task_id) or {}).get("expect") or {}
        if ex.get("keys"):
            return [str(k) for k in ex["keys"]]
    if kind == "s7":
        idx = _load(run / "tasks" / "s7_packets" / "index.json", {}) or {}
        for p in idx.get("parts") or []:
            if str(p.get("task_id") or "").lower() == stem.lower():
                return [str(k) for k in p.get("ids") or []]
        if stem.lower() == "s7-comment-brief":
            issues = _load(run / "issues.json", []) or []
            return [str(it.get("id")) for it in issues if isinstance(it, dict) and it.get("fix") != "revise" and it.get("id")]
        return []
    m = BATCH_RE.search(stem)
    if not m:
        return []
    sub = {"s5": "s5_packets", "s6": "s6_packets"}.get(kind)
    if not sub:
        return []
    idx = _load(run / "tasks" / sub / "index.json", {}) or {}
    for b in idx.get("batches") or []:
        if str(b.get("file", "")).lower().endswith(f"batch{int(m.group(1)):02d}.json"):
            return [str(k) for k in b.get("keys") or []]
    return []


def _as_bool(v):
    if isinstance(v, bool):
        return v
    if isinstance(v, str) and v.strip().lower() in ("true", "yes", "ok", "1", "false", "no", "0"):
        return v.strip().lower() in ("true", "yes", "ok", "1")
    return None


def check(run: Path, path: Path, task_id: str = "", min_confidence: float = sc.DEFAULT_MIN_CONFIDENCE) -> dict:
    run, path = Path(run), Path(path)
    res = {"file": path.name, "kind": kind_of(path.stem), "task_id": task_id or path.stem, "problems": [],
           "n": 0, "summary": ""}
    data = _load(path, None)
    kind = res["kind"]
    if kind == "s7":
        items = data.get("briefs") if isinstance(data, dict) else data
        if not isinstance(items, list):
            res["problems"].append("提要文件应为 JSON 数组或 {'briefs': [...]}")
            res["fatal"] = True
            return res
        wb_dir = str(HERE.parent / "writeback")
        if wb_dir not in sys.path:
            sys.path.insert(0, wb_dir)
        from comment_format import validate_brief
        issues = _load(run / "issues.json", []) or []
        by_id = {str(it.get("id")): it for it in issues if isinstance(it, dict) and it.get("id")}
        res["n"] = len(items)
        ok, seen = 0, set()
        got_ids = []
        for i, b in enumerate(items):
            if not isinstance(b, dict):
                res["problems"].append(f"#{i}：条目不是对象")
                continue
            iid = str(b.get("id") or "").strip()
            if not iid:
                res["problems"].append(f"#{i}：缺 id")
                continue
            if iid in seen:
                res["problems"].append(f"{iid}：重复")
                continue
            seen.add(iid)
            got_ids.append(iid)
            if by_id and iid not in by_id:
                res["problems"].append(f"{iid}：不在 issues.json 里")
                continue
            if by_id and str(by_id[iid].get("fix")) == "revise":
                res["problems"].append(f"{iid}：是修订类，不需要提要")
                continue
            _t, _a, errs = validate_brief(b)
            if errs:
                for e in errs:
                    res["problems"].append(f"{iid}：{e}")
            else:
                ok += 1
        want = expected_keys(run, path.stem, kind, task_id)
        if want:
            for k in want:
                if k not in seen:
                    res["problems"].append(f"{k}：本片要求覆盖，产出里没有")
            for k in got_ids:
                if k not in want:
                    res["problems"].append(f"{k}：不属于本片")
            res["coverage"] = {"want": len(want), "have": len([k for k in got_ids if k in want])}
        res["summary"] = f"{len(items)} 条提要；校验通过 {ok} 条"
        return res
    if not isinstance(data, dict):
        res["problems"].append("文件不是合法 JSON，或顶层不是对象")
        res["fatal"] = True
        return res
    if kind == "s8line":
        rows = data.get("findings")
        if not isinstance(rows, list):
            res["problems"].append("缺少 findings 数组")
            res["fatal"] = True
            return res
        try:
            open_dir = str(HERE.parent / "open")
            if open_dir not in sys.path:
                sys.path.insert(0, open_dir)
            import s8_host as s8
            host = s8.Host(run)
        except Exception as e:          # 没有文档模型（extract/doc.json 缺失）就没法核对定位与引文
            res["problems"].append(f"读不了文档模型，无法核对 S8 发现的定位与引文：{e}")
            res["fatal"] = True
            return res
        res["n"] = len(rows)
        ok = 0
        for i, r in enumerate(rows):
            label = f"#{i}"
            if not isinstance(r, dict):
                res["problems"].append(f"{label}：条目不是对象")
                continue
            bad0 = len(res["problems"])
            kindv = r.get("kind")
            if kindv not in s8.KINDS:
                res["problems"].append(f"{label}：kind 必须是 原文错误/缺失（现在是 {kindv!r}）")
            for key, allowed in (("consequence", s8.CONS), ("confidence", s8.CONF)):
                if r.get(key) not in allowed:
                    res["problems"].append(f"{label}：{key} 必须是 {'/'.join(allowed)} 之一（现在是 {r.get(key)!r}）")
            if not str(r.get("statement") or "").strip():
                res["problems"].append(f"{label}：缺 statement（问题陈述）")
            locs = [x for x in (r.get("loc") or []) if isinstance(x, str)]
            near = [x for x in (r.get("nearest") or []) if isinstance(x, str)]
            vloc = [x for x in locs if host.valid_loc(x)]
            vnear = [x for x in near if host.valid_loc(x)]
            if locs and len(vloc) < len(locs):
                bad = [x for x in locs if not host.valid_loc(x)]
                res["problems"].append(f"{label}：loc 里有不存在的定位 {', '.join(map(str, bad[:6]))}")
            if kindv == "缺失":
                if not (r.get("search_terms") and vnear):
                    res["problems"].append(f"{label}：缺失类必须给 search_terms，和至少一个存在的 nearest 定位")
            elif not (vloc or vnear):
                res["problems"].append(f"{label}：没有指向任何具体段落或表格（loc / nearest 都不存在）")
            quotes = r.get("quotes") or []
            if not isinstance(quotes, list):
                res["problems"].append(f"{label}：quotes 必须是数组")
                quotes = []
            good = [q for q in quotes if isinstance(q, dict) and host.verify_quote(q)]
            if kindv == "原文错误" and not good:
                res["problems"].append(f"{label}：原文错误类至少要有一条 quotes 能逐字回扫到原文"
                                       "（quotes[].text 必须逐字出自 quotes[].loc 指的那段/那张表）")
            if len(res["problems"]) == bad0:
                ok += 1
        res["summary"] = f"{len(rows)} 条发现；逐条检查通过 {ok} 条"
    elif kind == "s4_facts":
        rows = data.get("fields")
        if not isinstance(rows, list):
            res["problems"].append("缺少 fields 数组")
            res["fatal"] = True
            return res
        import fact_review as fr
        doc = sc.load(run / "extract" / "doc.json", {}) or {}
        conflicts = (_load(run / "facts" / "fact_conflicts.json", None)
                     or _load(run / "facts" / "facts_conflicts.json", None))
        if conflicts is None:
            facts = _load(run / "facts" / "facts.json", None) or _load(run / "facts.json", []) or []
            conflicts = [f for f in facts if isinstance(f, dict) and str(f.get("status", "")).startswith("conflict")]
        rv = fr.review_conflicts([{"task_id": res["task_id"], "file": path.name, "fields": rows}], conflicts, doc)
        res["n"] = len(rows)
        for inv in rv.get("invalid") or []:
            k = inv.get("key") or f"#{inv.get('index')}"
            for e in inv.get("errors") or []:
                res["problems"].append(f"{k}：{e}")
        want_keys = [str(c.get("key") or "").strip() for c in (conflicts or []) if isinstance(c, dict) and c.get("key")]
        got_keys = set((rv.get("decisions") or {}).keys())
        for wk in want_keys:
            if wk not in got_keys and not any(inv.get("key") == wk for inv in (rv.get("invalid") or [])):
                res["problems"].append(f"{wk}：本次冲突清单要求复核，产出里缺少该 key")
        c = rv.get("counts") or {}
        res["summary"] = f"{len(rows)} 条复核；通过 {c.get('decisions', 0)}/{len(want_keys)}（撤单 {c.get('clear', 0)}、批注 {c.get('annotate', 0)}）"
    elif kind == "s4_calc":
        rows = data.get("rows")
        props = data.get("propositions")
        unres = data.get("unresolved")
        if not any(isinstance(x, list) for x in (rows, props, unres)):
            res["problems"].append("缺少 rows / propositions / unresolved 数组")
            res["fatal"] = True
            return res
        doc = sc.load(run / "extract" / "doc.json", {}) or {}
        docidx = sc.doc_index(doc) if doc.get("paragraphs") else None
        rows = rows if isinstance(rows, list) else []
        props = props if isinstance(props, list) else []
        unres = unres if isinstance(unres, list) else []
        res["n"] = len(rows) + len(props) + len(unres)
        for i, r in enumerate(rows):
            if not isinstance(r, dict):
                res["problems"].append(f"rows[{i}]：条目不是对象")
                continue
            label = str(r.get("id") or f"rows[{i}]")
            if not r.get("id"):
                res["problems"].append(f"rows[{i}]：缺 id")
            if str(r.get("verdict") or "") not in CALC_VERDICTS:
                res["problems"].append(f"{label}：verdict 必须是 {'/'.join(CALC_VERDICTS)} 之一（现在是 {r.get('verdict')!r}）")
            if not str(r.get("note") or "").strip():
                res["problems"].append(f"{label}：note 不能为空")
        for i, p in enumerate(props):
            if not isinstance(p, dict):
                res["problems"].append(f"propositions[{i}]：条目不是对象")
                continue
            label = str(p.get("pending_id") or f"propositions[{i}]")
            if not (p.get("formula") or p.get("expr")):
                res["problems"].append(f"{label}：缺 formula 或 expr")
            if not isinstance(p.get("inputs"), dict) or not p["inputs"]:
                res["problems"].append(f"{label}：inputs 必须是非空对象")
            if docidx and p.get("loc") and p.get("quote"):
                locs = sc.parse_locs(p.get("loc"))
                nq = sc.norm_text(p.get("quote"))
                ok = any((l in docidx["pnorm"] and nq in docidx["pnorm"][l]) or (l in docidx["thay"] and nq in docidx["thay"][l])
                         for l in locs)
                if not ok:
                    res["problems"].append(f"{label}：quote 在 loc({p.get('loc')}) 处回扫不到")
        for i, u in enumerate(unres):
            if not isinstance(u, dict):
                res["problems"].append(f"unresolved[{i}]：条目不是对象")
                continue
            if not u.get("pending_id") or not str(u.get("reason") or "").strip():
                res["problems"].append(f"unresolved[{i}]：缺 pending_id 或 reason")
        res["summary"] = f"fail 解释 {len(rows)} 条、命题 {len(props)} 条、未决 {len(unres)} 条"
    elif kind == "s4_strong":
        rows = data.get("results")
        if not isinstance(rows, list):
            res["problems"].append("缺少 results 数组")
            res["fatal"] = True
            return res
        doc = sc.load(run / "extract" / "doc.json", {}) or {}
        docidx = sc.doc_index(doc) if doc.get("paragraphs") else None
        res["n"] = len(rows)
        ok = 0
        for i, r in enumerate(rows):
            if not isinstance(r, dict):
                res["problems"].append(f"#{i}：条目不是对象")
                continue
            bad0 = len(res["problems"])
            label = str(r.get("id") or f"#{i}")
            if not r.get("id"):
                res["problems"].append(f"#{i}：缺 id（强条编号，如 mp_001）")
            vd = str(r.get("verdict") or "")
            if vd not in STRONG_VERDICTS:
                res["problems"].append(f"{label}：verdict 必须是 {'/'.join(STRONG_VERDICTS)} 之一（现在是 {vd!r}）")
            if not str(r.get("conclusion") or "").strip():
                res["problems"].append(f"{label}：conclusion 不能为空")
            if vd in ("不符合", "部分符合") and docidx:
                locs = sc.parse_locs(r.get("loc"))
                nq = sc.norm_text(r.get("quote"))
                if not locs:
                    res["problems"].append(f"{label}：判 {vd} 必须给可定位的 loc（P####/T###）")
                elif not nq:
                    res["problems"].append(f"{label}：判 {vd} 必须给逐字 quote")
                elif not any((l in docidx["pnorm"] and nq in docidx["pnorm"][l]) or (l in docidx["thay"] and nq in docidx["thay"][l])
                             for l in locs):
                    res["problems"].append(f"{label}：quote 在 loc({r.get('loc')}) 处回扫不到")
            if len(res["problems"]) == bad0:
                ok += 1
        res["summary"] = f"{len(rows)} 条强条对照；校验通过 {ok} 条"
    elif kind == "s4":
        rows = data.get("candidates")
        if not isinstance(rows, list):
            res["problems"].append("缺少 candidates 数组")
            res["fatal"] = True
            return res
        doc = sc.load(run / "extract" / "doc.json", {}) or {}
        docidx = sc.doc_index(doc)
        tid = str(data.get("task_id") or path.stem)
        res["n"] = len(rows)
        high = low = 0
        for i, c in enumerate(rows):
            ck = f"{tid}#{i}"
            label = str((c.get("candidate_key") if isinstance(c, dict) else None) or ck)
            if isinstance(c, dict) and c.get("candidate_key") and str(c["candidate_key"]) != ck:
                res["problems"].append(f"#{i} {label}：candidate_key 应为 {ck}（= task_id + # + 数组下标）")
            reasons, _locs, _quote = sc.validate_candidate(c, i, docidx)
            for r in reasons:
                res["problems"].append(f"#{i} {label}：{r}")
            if not reasons:
                conf = float(c.get("confidence") or 0)
                high, low = high + (conf >= min_confidence), low + (conf < min_confidence)
        bad = len({p.split(" ", 1)[0] for p in res["problems"]})
        res["summary"] = (f"{len(rows)} 条候选；校验通过 {len(rows) - bad} 条"
                          f"（置信度 ≥ {min_confidence:.2f}、够得上主清单的 {high} 条，"
                          f"低于阈值、只进补充建议的 {low} 条）")
    elif kind == "s5":
        pass_name = "pass2" if "pass2" in path.stem.lower() else "pass1"
        passes = data.get("passes")
        rows = (passes or {}).get(pass_name) if isinstance(passes, dict) else None
        if not isinstance(rows, list):
            res["problems"].append(f"缺少 passes.{pass_name} 数组（结果必须写在根键 passes.{pass_name} 下）")
            res["fatal"] = True
            return res
        res["n"] = len(rows)
        _check_decisions(rows, res)
        _check_coverage(rows, expected_keys(run, path.stem, kind, task_id), res)
        kept = sum(1 for r in rows if isinstance(r, dict) and str(r.get("decision") or "").lower() == "drop")
        res["summary"] = f"{len(rows)} 条判定；drop {kept} 条"
    elif kind == "arb":
        rows = data.get("arbitration")
        if not isinstance(rows, list):
            res["problems"].append("缺少 arbitration 数组")
            res["fatal"] = True
            return res
        res["n"] = len(rows)
        _check_decisions(rows, res)
        keys = expected_keys(run, path.stem, kind, task_id)
        if not keys:
            inp = _load(run / "tasks" / "squad" / "inputs" / f"{path.stem}.json", {}) or {}
            keys = [str(c.get("candidate_key")) for c in inp.get("conflicts") or [] if c.get("candidate_key")]
        _check_coverage(rows, keys, res)
        res["summary"] = f"{len(rows)} 条裁决"
    else:  # s6
        rows = data.get("verified")
        if not isinstance(rows, list):
            res["problems"].append("缺少 verified 数组")
            res["fatal"] = True
            return res
        res["n"] = len(rows)
        ok = failed = sourced = 0
        evis = {"E1": 0, "E2": 0, "E3": 0, "E4": 0}
        for i, r in enumerate(rows):
            if not isinstance(r, dict):
                res["problems"].append(f"#{i}：条目不是对象")
                continue
            label = str(r.get("candidate_key") or f"#{i}")
            if not r.get("candidate_key"):
                res["problems"].append(f"#{i}：缺 candidate_key")
            good = _as_bool(r.get("ok"))
            if good is None:
                res["problems"].append(f"{label}：ok 必须是布尔 true/false（现在是 {r.get('ok')!r}）")
                continue
            ok += good
            failed += not good
            if not good:
                if not str(r.get("note") or r.get("reason") or "").strip():
                    res["problems"].append(f"{label}：判不通过必须写明缺的是什么证据（note）")
                continue
            ev = str(r.get("evi") or "").upper()
            if ev not in evis:
                res["problems"].append(f"{label}：evi 必须是 E1/E2/E3/E4（现在是 {r.get('evi')!r}）")
                continue
            evis[ev] += 1
            has_src = bool(str(r.get("source") or "").strip())
            sourced += has_src
            if ev in ("E1", "E2", "E3") and not has_src:
                res["problems"].append(f"{label}：evi={ev} 必须给 source（依据的段落号与原文片段／标准编号），否则证据等级升不上去")
            if ev == "E4" and has_src:
                res["problems"].append(f"{label}：evi=E4 时 source 应留空（给了出处就不该只给 E4）")
        _check_coverage(rows, expected_keys(run, path.stem, kind, task_id), res)
        res["summary"] = (f"{len(rows)} 条查证；通过 {ok}（E1 {evis['E1']}／E2 {evis['E2']}／E3 {evis['E3']}／E4 {evis['E4']}，"
                          f"其中给出处 {sourced}）；未通过 {failed}")
    return res


def _check_decisions(rows, res):
    for i, r in enumerate(rows):
        if not isinstance(r, dict):
            res["problems"].append(f"#{i}：条目不是对象")
            continue
        label = str(r.get("candidate_key") or f"#{i}")
        if not r.get("candidate_key"):
            res["problems"].append(f"#{i}：缺 candidate_key")
        dec = str(r.get("decision") or "").strip().lower()
        if dec not in DECISIONS:
            res["problems"].append(f"{label}：decision 必须是 keep/downgrade/drop（现在是 {r.get('decision')!r}）")
        if not str(r.get("reason") or "").strip():
            res["problems"].append(f"{label}：reason 不能为空")
        if dec == "downgrade" and not str(r.get("restated_detail") or "").strip():
            res["problems"].append(f"{label}：downgrade 必须给 restated_detail（降级后仍成立的陈述，回收器用它取代原陈述）")


def _check_coverage(rows, keys, res):
    keys = [str(k) for k in keys]
    if not keys:
        return
    got = [str(r.get("candidate_key")) for r in rows if isinstance(r, dict) and r.get("candidate_key")]
    missing = [k for k in keys if k not in got]
    extra = [k for k in got if k not in keys]
    dup = sorted({k for k in got if got.count(k) > 1})
    for k in missing:
        res["problems"].append(f"{k}：本批要求覆盖，产出里没有")
    for k in extra:
        res["problems"].append(f"{k}：不属于本批")
    for k in dup:
        res["problems"].append(f"{k}：出现了多次")
    res["coverage"] = {"want": len(keys), "have": len(got) - len(extra)}


def report(res: dict) -> int:
    label = {"s4": "S4 候选", "s4_facts": "S4 事实卡复核", "s4_calc": "S4 计算复核",
             "s4_strong": "S4 强条对照", "s5": "S5 复核", "arb": "S5 仲裁", "s6": "S6 查证",
             "s7": "S7 批注提要", "s8line": "S8 读者发现"}[res["kind"]]
    head = f"[validate_out] {res['file']}（{label}）：{res['summary'] or '无法检查'}"
    if res["problems"]:
        print(head)
        print(f"[validate_out] 有 {len(res['problems'])} 处问题，改完重新校验；没通过不要写 done：")
        for p in res["problems"][:200]:
            print("  -", p)
        if len(res["problems"]) > 200:
            print(f"  - ……其余 {len(res['problems']) - 200} 处略")
        return 1
    cov = res.get("coverage")
    print(head + (f"；覆盖 {cov['have']}/{cov['want']} 个 key" if cov else "") + "。OK")
    return 0


def main(argv=None) -> int:
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    ap = argparse.ArgumentParser(description="写 done 之前自检任务产出（S4/S5/仲裁/S6/S8）")
    ap.add_argument("--run", required=True, help="运行目录")
    ap.add_argument("files", nargs="+", help="要检查的产出文件（相对运行目录或绝对路径）")
    ap.add_argument("--task", default="", help="派单板任务 id；给了就对账 board.json 里登记的关键 key")
    ap.add_argument("--mark-done", action="store_true",
                    help="全部校验通过（OK）时自动原子写入完成标记 tasks/squad/done/<task_id>.json；未通过绝不写")
    ap.add_argument("--min-confidence", type=float, default=sc.DEFAULT_MIN_CONFIDENCE,
                    help="主清单的置信度阈值（只影响分层统计，默认 0.70）")
    ap.add_argument("--json", action="store_true", dest="as_json", help="输出 JSON")
    a = ap.parse_args(argv)
    run = Path(a.run).resolve()
    outs, worst = [], 0
    for f in a.files:
        p = Path(f)
        p = p if p.is_absolute() else run / f
        if not p.is_file():
            outs.append({"file": f, "problems": [f"文件不存在：{p}"], "fatal": True, "kind": "s4", "n": 0, "summary": ""})
            worst = max(worst, 2)
            continue
        res = check(run, p, a.task, a.min_confidence)
        outs.append(res)
        worst = max(worst, 1 if res["problems"] else 0)
    done_files = []
    if a.mark_done and worst == 0 and outs:
        for f, res in zip(a.files, outs):
            p = Path(f)
            tid = a.task or (re.sub(r"^S8[-_]line[-_]", "", p.stem, flags=re.I) if res["kind"] == "s8line" else p.stem)
            done_files.append(mark_done(run, tid).as_posix())
    if a.as_json:
        out_obj = {"ok": worst == 0, "results": outs}
        if a.mark_done:
            out_obj["done_marked"] = done_files
        print(json.dumps(out_obj, ensure_ascii=False, indent=1))
        return worst
    for res in outs:
        report(res)
    if a.mark_done:
        if worst == 0 and done_files:
            print(f"[validate_out] 已自动写入完成标记：{', '.join(done_files)}")
        else:
            print("[validate_out] 校验未通过，未写入完成标记。")
    return worst


if __name__ == "__main__":
    sys.exit(main())
