# -*- coding: utf-8 -*-
"""fact_review.py — S4-facts 复核结论的确定性校验、撤单与覆盖审计。

模型判断只有通过以下校验才生效：
  * key 属于本次冲突清单；
  * judgement 是约定枚举；
  * rationale 非空且有实际内容；
  * evidence_locs 至少一处真实存在于 doc.json，且至少一处位于该冲突的
    任一 cluster 定位内；
  * 「口径不同 / 不成立」可撤单（兼容旧备注的 comment 与新备注的 drop）；
    「同口径不同值 / 证据不足」只能批注，写 drop 无效。

同一 key 的冲突备注或合法备注与非法备注并存时保守处理：不撤单、不采用。
覆盖审计按 conflict key 计数：没有合法撤单就必须有 facts 问题；合法撤单后
不得仍留 facts 问题。门禁直接由 doc 与 tasks/out 重算，不信任缓存结果文件。
"""
from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from pathlib import Path

CLEAR_JUDGEMENTS = {"口径不同", "不成立"}
ANNOTATE_JUDGEMENTS = {"同口径不同值", "证据不足"}
JUDGEMENTS = CLEAR_JUDGEMENTS | ANNOTATE_JUDGEMENTS
ALLOWED_FIX = {"comment", "drop"}
MIN_RATIONALE = 8

_LOC_RE = re.compile(r"^\s*([PT])(\d+)\s*$")


def _loc_key(value):
    """P0259 / P259 → P259；T046 / T46 → T46。只用于匹配，不直接作显示 id。"""
    m = _LOC_RE.match(str(value or ""))
    if not m:
        return None
    return m.group(1) + str(int(m.group(2)))


def _doc_locs(doc):
    """规范化 loc key → doc.json 里的原始 id。"""
    out = {}
    for p in (doc or {}).get("paragraphs") or []:
        if isinstance(p, dict) and p.get("pid"):
            out[_loc_key(p["pid"])] = p["pid"]
    for t in (doc or {}).get("tables") or []:
        if isinstance(t, dict) and t.get("tid"):
            out[_loc_key(t["tid"])] = t["tid"]
    return out


def load_fact_notes(out_dir):
    """读取 tasks/out 下所有含 list ``fields`` 的 JSON，跳过 S5/S6/S6b。

    与 semantic_collect 的扫描范围保持一致；文件解析失败不在这里吞掉成
    「无备注」，而是忽略（若因此缺撤单，覆盖门禁会报缺失）。
    """
    notes = []
    for p in sorted(Path(out_dir).glob("*.json")):
        low = p.stem.lower()
        if low.startswith(("s5", "s6", "s6b")):
            continue
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        if not isinstance(data, dict) or not isinstance(data.get("fields"), list):
            continue
        notes.append({"task_id": str(data.get("task_id") or p.stem),
                      "file": p.name, "fields": data["fields"]})
    return notes


def _record_from_field(field, *, task_id, filename, index, cf, doc_locs):
    """校验一条 field。返回 (record|None, errors)。"""
    if not isinstance(field, dict):
        return None, ["字段不是对象"]
    errors = []
    key = str(field.get("key") or "").strip()
    cf = cf or {}
    if not key:
        errors.append("缺 key")
    elif not cf:
        errors.append(f"key「{key}」不在本次冲突清单")
    judgement = str(field.get("judgement") or "").strip()
    if judgement not in JUDGEMENTS:
        errors.append(f"judgement 非法：{judgement!r}")
    rec_in = str(field.get("recommend_fix") or "").strip()
    if rec_in not in ALLOWED_FIX:
        errors.append(f"recommend_fix 非法：{rec_in!r}")
    if judgement in ANNOTATE_JUDGEMENTS and rec_in == "drop":
        errors.append("同口径不同值/证据不足不能撤单（recommend_fix 不能为 drop）")
    rationale = str(field.get("rationale") or "").strip()
    if len(rationale) < MIN_RATIONALE:
        errors.append(f"rationale 为空或过短（须 ≥{MIN_RATIONALE} 字）")

    raw_ev = field.get("evidence_locs")
    if not isinstance(raw_ev, (list, tuple)) or not raw_ev:
        errors.append("evidence_locs 必须是非空数组")
        raw_ev = []
    evidence, bad = [], []
    for x in raw_ev:
        loc = doc_locs.get(_loc_key(x))
        if not loc:
            bad.append(str(x))
        elif loc not in evidence:
            evidence.append(loc)
    if bad:
        errors.append("evidence_locs 含 doc.json 中不存在的位置：" + "、".join(bad))
    if raw_ev and not evidence:
        errors.append("evidence_locs 无一落到真实段落/表格")
    if cf and evidence:
        cluster_locs = set()
        for c in cf.get("clusters") or []:
            if isinstance(c, dict):
                cluster_locs.update(str(x) for x in (c.get("locs") or []))
        if cluster_locs and not any(x in cluster_locs for x in evidence):
            errors.append("evidence_locs 至少一处须位于该冲突的定位内")

    if errors:
        return None, errors
    action = "clear" if judgement in CLEAR_JUDGEMENTS else "annotate"
    rec = {
        "key": key, "action": action, "judgement": judgement,
        "rationale": rationale, "evidence_locs": evidence,
        # 统一动作；recommend_fix_input 保留模型原话便于审计（旧备注是 comment）。
        "recommend_fix": "drop" if action == "clear" else "comment",
        "recommend_fix_input": rec_in,
        "task_id": task_id, "file": filename,
        "unit": cf.get("unit") or "",
        "conflict_status": cf.get("status") or "",
        "summary": cf.get("summary") or "",
        "clusters": [{"value": c.get("value"), "count": c.get("count"),
                      "locs": c.get("locs") or []}
                     for c in (cf.get("clusters") or []) if isinstance(c, dict)],
    }
    return rec, []


def review_conflicts(notes, conflicts, doc):
    """校验 S4-facts 复核结论，返回可审计的 decisions/invalid/counts。"""
    doc_locs = _doc_locs(doc)
    by_key, keyless_conflicts = {}, []
    for cf in conflicts or []:
        if not isinstance(cf, dict):
            continue
        key = str(cf.get("key") or "").strip()
        if key:
            by_key[key] = cf
        else:
            keyless_conflicts.append(cf)

    valid_by = defaultdict(list)
    invalid, invalid_keys = [], set()
    reviewed_fields = 0
    notes_files = []
    for note in notes or []:
        if not isinstance(note, dict):
            continue
        task_id = str(note.get("task_id") or "")
        filename = str(note.get("file") or "")
        notes_files.append(filename)
        for i, field in enumerate(note.get("fields") or []):
            reviewed_fields += 1
            key = str(field.get("key") or "").strip() if isinstance(field, dict) else ""
            cf = by_key.get(key) if key else None
            rec, errors = _record_from_field(
                field, task_id=task_id, filename=filename, index=i, cf=cf, doc_locs=doc_locs)
            if errors:
                invalid.append({"task_id": task_id, "file": filename, "index": i,
                                "key": key or None, "errors": errors})
                if key in by_key:
                    invalid_keys.add(key)
            else:
                valid_by[key].append(rec)

    decisions = {}
    for key, cf in by_key.items():
        recs = valid_by.get(key) or []
        if not recs or key in invalid_keys:
            continue  # 有非法/矛盾备注的 key 保守不采用，原 facts 问题保留
        actions = {r["action"] for r in recs}
        if len(actions) > 1:
            invalid.append({"task_id": recs[0].get("task_id"), "file": recs[0].get("file"),
                            "index": None, "key": key,
                            "errors": ["同一 key 存在互相矛盾的复核动作（clear/annotate），不采用"]})
            continue
        rec = dict(recs[0])
        rec["source_count"] = len(recs)
        decisions[key] = rec

    clearances = [decisions[k] for k in by_key if k in decisions and decisions[k]["action"] == "clear"]
    annotations = [decisions[k] for k in by_key if k in decisions and decisions[k]["action"] == "annotate"]
    counts = {
        "reviewed_fields": reviewed_fields,
        "notes_files": len([x for x in notes_files if x]),
        "decisions": len(decisions), "clear": len(clearances), "annotate": len(annotations),
        "invalid": len(invalid),
    }
    return {"decisions": decisions, "clearances": clearances, "annotations": annotations,
            "invalid": invalid, "reviewed_fields": reviewed_fields,
            "notes_files": [x for x in notes_files if x], "counts": counts,
            "keyless_conflicts": len(keyless_conflicts)}


def audit_coverage(conflicts, issues, review):
    """独立核对每个冲突的去向：有效撤单，或仍至少一条 facts 问题。"""
    decisions = (review or {}).get("decisions") or {}
    facts_count = Counter()
    for it in issues or []:
        if isinstance(it, dict) and it.get("source") == "facts":
            facts_count[str(it.get("fact_key") or "")] += 1
    keys = []
    missing, inconsistent = [], []
    for cf in conflicts or []:
        if not isinstance(cf, dict):
            continue
        key = str(cf.get("key") or "").strip()
        if not key:
            continue
        keys.append(key)
        d = decisions.get(key)
        is_clear = bool(isinstance(d, dict) and d.get("action") == "clear")
        n = facts_count.get(key, 0)
        if is_clear:
            if n:
                inconsistent.append({"key": key, "facts_issues": n})
        elif not n:
            missing.append({"key": key, "conflict_status": cf.get("status") or "",
                            "summary": cf.get("summary") or ""})
    keyset = set(keys)
    unknown = sorted(k for k in facts_count if k and k not in keyset)
    return {"conflicts": len(keys), "facts_issues": sum(facts_count.values()),
            "missing": missing, "inconsistent": inconsistent, "unknown_fact_keys": unknown}
