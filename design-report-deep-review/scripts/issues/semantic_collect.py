# -*- coding: utf-8 -*-
"""semantic_collect.py — S4/S5/S6（及人工三审）提案的确定性回收器（P1.1）。

读 <run>/tasks/out/*.json：
  - S4-*.json（以及人工提案 JSON）：{"task_id": "...", "candidates": [ ... ]}
  - S4-calc*.json：{"task_id": "...", "rows": [{"id": "C0001", "verdict": ..., "recalc": ...,
    "suggest_fix": ..., "note": ...}]}（模板 s4_calc_review.md）
  - S4-strong-articles*.json：{"task_id": "...", "results": [{"id": "mp_001", "verdict": ...,
    "loc": ..., "quote": ..., "conclusion": ..., "suggest": ...}]}（模板 s4_strong_articles.md）
  - S4-facts*.json：{"task_id": "...", "fields": [{"key": ..., "judgement": ...,
    "recommend_fix": ..., "rationale": ..., "evidence_locs": [...]}]}（模板 s4_fact_review.md）
  - S5-*.json：{"task_id": "...", "passes": {"pass1": [...], "pass2": [...]}}，可带 "arbitration"
  - S6-*.json：{"task_id": "...", "verified": [{"candidate_key": "...", "ok": true,
    "evi": "E2", "source": "条文/对照表出处"}]}
  - manual-*.json / human-*.json / *三审*.json：候选自带 human_verified，或 decisions/reviewed 决定。

引用一律用 candidate_key = "<task_id>#<candidate_index>"，或 source_task_id + candidate_index。

对每个候选做：schema → 置信度阈值 → loc 存在 → quote 回扫 → 去重/配对
→ S5 两遍一致或仲裁（或人工三审）→ S6 ok（有则必须 ok）：
  * 通过 → 并入 issues.json（source=semantic, fix 强制 comment）；
  * 其余（被拒/待复核/低置信/重复）→ suggestions.json（带原因，不丢）。

信任规则（2026-12-19 代码审查 P1-6）：
  * human_verified 只对 manual-/human-/三审 文件生效；
  * 引用不做全局下标回落（多文件时会套到别的候选上）；
  * S5 须两遍独立判定一致或经仲裁，单遍判定记 single_pass，不并入；
  * 语义来源的 evi 一律 E4，除非 S6 通过且给出证据出处；
  * JSON 解析失败、无法识别的 S4 schema 都记入 semantic_report，不静默丢弃。

用法：
  python scripts/issues/semantic_collect.py --run _run/anhui-rework
  （run.py --semantic-collect 会在 build_issues 之后自动调用它）
"""
from __future__ import annotations

import argparse
import datetime as _dt
import difflib
import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))
from doc_text import norm_frag, table_hay
from evidence.table_arith_merge import merge_into as merge_table_arithmetic
from evidence.unit_consistency import merge_into as merge_unit_consistency
from issues.issue_dedup import dedupe_issues

LOC_RE = re.compile(r"(?<![A-Za-z0-9])([PT]\d{2,4})")
ID_RE = re.compile(r"^I(\d+)$")
SEMANTIC_SOURCE = "semantic"
SEMANTIC_CATEGORY = "深度语义审查（S4–S6）"
STRONG_SOURCE = "strong_articles"
SEV_ORDER = ("A", "B", "C", "D")

DEFAULT_MIN_CONFIDENCE = 0.70
DEFAULT_DEDUPE_SIM = 0.80

PARSE_ERRORS = []


def load(path, default):
    try:
        # utf-8-sig：worker 可能用带 BOM 的写法（进贤 v2 实测 S5-pass1-b01.json 带 BOM，
        # 旧代码整份读不进来，32 条候选里 30 条被判成 pending_s5）。
        return json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except Exception:
        return default


def load_tracked(path):
    """读 tasks/out 下的 JSON；解析失败时记录并返回 (None, True)。"""
    try:
        return json.loads(Path(path).read_text(encoding="utf-8-sig")), False
    except Exception as e:  # noqa: BLE001
        PARSE_ERRORS.append({"file": Path(path).name, "error": str(e)[:200]})
        return None, True


def dump(path, obj):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding="utf-8")


def norm_text(s):
    return norm_frag(s)


def _is_semantic_group(g):
    return isinstance(g, dict) and (g.get("_source") == SEMANTIC_SOURCE or g.get("source") == SEMANTIC_SOURCE
                                    or g.get("category") == SEMANTIC_CATEGORY)


def _is_semantic_issue(it):
    return isinstance(it, dict) and it.get("source") == SEMANTIC_SOURCE


# ---------------------------------------------------------------------------
# 文档索引
# ---------------------------------------------------------------------------
def doc_index(doc):
    paras = {p.get("pid"): p for p in (doc.get("paragraphs") or []) if p.get("pid")}
    tables = {t.get("tid"): t for t in (doc.get("tables") or []) if t.get("tid")}
    pnorm = {pid: norm_text(p.get("text")) for pid, p in paras.items()}
    # 与 quality_gate.check_quotes 共用 doc_text.table_hay：题注 + 每行 " | " 拼接
    thay = {tid: table_hay(t) for tid, t in tables.items()}
    return {"paras": paras, "tables": tables, "pnorm": pnorm, "thay": thay}


def parse_locs(value):
    if isinstance(value, (list, tuple)):
        text = " ".join(str(v) for v in value)
    else:
        text = str(value or "")
    out = []
    for m in LOC_RE.findall(text):
        if m not in out:
            out.append(m)
    return out


def validate_candidate(c, idx, docidx):
    """返回 (reasons, locs, quote). reasons 为空=基础校验通过。"""
    reasons = []
    if not isinstance(c, dict):
        return ["schema: 候选不是对象"], [], ""
    for k in ("pkg", "sev", "evi", "loc", "quote", "detail", "suggest", "fix", "confidence"):
        if k not in c or c[k] in (None, ""):
            reasons.append(f"schema: 缺字段 {k}")
    pkg = c.get("pkg")
    if pkg not in ("core", "hydro"):
        reasons.append(f"schema: pkg 非法 {pkg!r}")
    sev = c.get("sev")
    if sev not in SEV_ORDER:
        reasons.append(f"schema: sev 非法 {sev!r}")
    evi = c.get("evi")
    if evi not in ("E1", "E2", "E3", "E4"):
        reasons.append(f"schema: evi 非法 {evi!r}")
    if c.get("fix") not in ("comment", "revise"):
        reasons.append(f"schema: fix 非法 {c.get('fix')!r}")
    conf = c.get("confidence")
    if isinstance(conf, bool) or not isinstance(conf, (int, float)) or not (0 <= float(conf) <= 1):
        reasons.append(f"schema: confidence 非法 {conf!r}")
    for k in ("detail", "suggest"):
        if k in c and not isinstance(c.get(k), str):
            reasons.append(f"schema: {k} 不是字符串")
    quote = str(c.get("quote") or "").strip()
    if not quote:
        reasons.append("schema: quote 为空")
    if len(quote) > 240:
        reasons.append(f"schema: quote 超过 240 字（实际 {len(quote)}）")

    locs = parse_locs(c.get("loc"))
    if not locs:
        reasons.append(f"loc: 无法从 {c.get('loc')!r} 解析段落/表格编号（P##/T##）")
    for loc in locs:
        if loc.startswith("P") and loc not in docidx["paras"]:
            reasons.append(f"loc: {loc} 不在 doc.json 段落中")
        elif loc.startswith("T") and loc not in docidx["tables"]:
            reasons.append(f"loc: {loc} 不在 doc.json 表格中")

    nq = norm_text(quote)
    if nq and locs and not any(r.startswith(("loc:", "schema:")) and "不在" in r for r in reasons):
        found = False
        for loc in locs:
            if loc.startswith("P"):
                if nq and nq in docidx["pnorm"].get(loc, ""):
                    found = True
                    break
            elif loc.startswith("T"):
                if nq and nq in docidx["thay"].get(loc, ""):
                    found = True
                    break
        if not found:
            reasons.append("quote: 在 loc 指定位置回扫不到（归一空白/上下标后仍非连续子串）")
    return reasons, locs, quote


# ---------------------------------------------------------------------------
# 去重/配对
# ---------------------------------------------------------------------------
def _locset(item):
    if _is_semantic_issue(item):
        return set(item.get("loc") or [])
    loc = item.get("loc")
    if isinstance(loc, list):
        return set(str(x) for x in loc)
    return set(parse_locs(loc))


def _issue_quote(item):
    return str(item.get("quote") or "")


def _issue_detail(item):
    return str(item.get("detail") or "")


def similarity(a, b):
    a, b = norm_text(a), norm_text(b)
    if not a or not b:
        return 0.0
    return difflib.SequenceMatcher(None, a, b).ratio()


def _norm_sev(x):
    x = str(x or "").strip().upper()
    return x if x in SEV_ORDER else ""


def _cited_locs(text):
    """问题陈述里引用到的定位（P0127 / T006），补零归一。"""
    out = set()
    for m in re.finditer(r"(?<![A-Za-z0-9])([PT])(\d{1,4})(?!\d)", str(text or "")):
        out.add(f"P{int(m.group(2)):04d}" if m.group(1) == "P" else f"T{int(m.group(2)):03d}")
    return out


DISTINCT_NUM_RE = re.compile(r"(?<![\d.A-Za-z])(\d+\.\d{2,}|\d{4,})(?![\d.])")


def _distinctive_numbers(text):
    """能标识“同一处数据”的数值：带两位以上小数的（6060.94、926.16、14.02），或非年份、非整千的 ≥4 位整数。
    节号（5.1）、年份（2008）、重现期（1000）、桩号、一位小数的概数都不算——溪山实测时把它们算进去，
    同一节里互相引用的不同问题被大量误判成重复（128 条里 25 条）。"""
    t = str(text or "")
    out = set()
    for m in DISTINCT_NUM_RE.finditer(t):
        tok = m.group(1)
        if t[m.end():m.end() + 1] in ("节", "章", "条", "款", "年", "月", "日"):
            continue
        if "." not in tok and (1900 <= int(tok) <= 2100 or tok.endswith("00")):
            continue
        out.add(tok)
    return out


def _cross_loc_same_source(cand_locs, cand_detail, it):
    """跨定位同源：定位不同，但一方的陈述明确引用了另一方的定位，且两处共有同一个特征数值。
    （瓦埠湖实测：征地补偿 926.16 对 6060.94 的同一矛盾在 P0127 与 P0620 各成一条；只按同 loc 判重时两条都进问题单）"""
    item_locs = _locset(it)
    cand_detail = str(cand_detail or "")
    item_detail = _issue_detail(it)
    linked = bool(item_locs & _cited_locs(cand_detail)) or bool(set(cand_locs) & _cited_locs(item_detail))
    if not linked:
        return ""
    a, b = _distinctive_numbers(cand_detail), _distinctive_numbers(item_detail)
    common = a & b
    # 至少两个共同数值，且两份陈述的数值集合重合度 ≥ 0.6（两边都主要在讲同一组数）才判同源。
    # 溪山实测：只要求“引用了对方定位 + 共有数值”时，同一张表里不同金额行引出的不同问题被误判成重复——
    # 误伤一条等于悄悄丢掉一条真问题，比多留一条重复批注代价大得多，所以自动规则只做高置信的那一档；
    # 其余重复交给复核者用 duplicate_of 明确指出。
    if len(common) < 2 or len(common) / max(1, len(a | b)) < 0.6:
        return ""
    return "、".join(sorted(common)[:4])


def find_duplicate(cand_locs, quote, detail, pool, threshold):
    """在已有 issue 池里找重复。返回 (idx, kind, ratio, note) 或 None。
    kind=quote/detail：同定位且引文/描述相似；kind=same_source：定位不同但同源（见 _cross_loc_same_source）。"""
    lset = set(cand_locs)
    nq = norm_text(quote)
    for i, it in enumerate(pool):
        ilocs = _locset(it)
        if not (lset & ilocs):
            common = _cross_loc_same_source(cand_locs, detail, it)
            if common:
                return i, "same_source", 1.0, f"定位不同但同源，共有数值 {common}"
            continue
        iq = norm_text(_issue_quote(it))
        if nq and iq:
            r = similarity(nq, iq)
            shorter, longer = (nq, iq) if len(nq) <= len(iq) else (iq, nq)
            if r >= threshold or (len(shorter) >= 8 and shorter in longer and len(shorter) / max(1, len(longer)) >= 0.55):
                return i, "quote", round(r, 3), ""
        r2 = similarity(detail, _issue_detail(it))
        if r2 >= 0.86:
            return i, "detail", round(r2, 3), ""
    return None


# ---------------------------------------------------------------------------
# 任务书输出的三种专用 schema → 候选/记录
# ---------------------------------------------------------------------------
def _adapt_calc_rows(rows, calc_by_id):
    """s4_calc_review.md 的 rows → 候选（解释性批注，仍须过 S5）。"""
    out = []
    for r in rows:
        if not isinstance(r, dict):
            out.append(r)
            continue
        cid = str(r.get("id") or "")
        base = calc_by_id.get(cid) or {}
        verdict = str(r.get("verdict") or "")
        out.append({
            "pkg": "hydro", "req": "calc_review_" + cid,
            "req_name": str(base.get("rule_name") or "计算复核解释"),
            "sev": "B", "evi": "E4",
            "loc": base.get("loc") or r.get("loc") or [],
            "quote": str(base.get("quote") or r.get("quote") or "")[:240],
            "detail": f"S4 计算复核解释（{verdict or '未给结论'}）：{r.get('note') or ''}；复算：{r.get('recalc') or ''}",
            "suggest": f"处理建议：{r.get('suggest_fix') or 'comment'}；{r.get('note') or ''}",
            "fix": "comment",
            "confidence": 0.8 if verdict in ("计算错误", "口径问题") else 0.4,
            "calc_id": cid, "calc_verdict": verdict,
        })
    return out


def _adapt_strong_results(results, req_names):
    """s4_strong_articles.md 的 results → (候选, 全量对照记录)。"""
    cands, norm = [], []
    for r in results:
        if not isinstance(r, dict):
            continue
        rid = str(r.get("id") or "")
        verdict = str(r.get("verdict") or "")
        loc = r.get("loc")
        quote = str(r.get("quote") or "")[:240]
        norm.append({"id": rid, "name": req_names.get(rid, rid), "verdict": verdict, "loc": loc,
                     "quote": quote, "conclusion": str(r.get("conclusion") or ""),
                     "suggest": str(r.get("suggest") or "")})
        if verdict in ("不符合", "部分符合"):
            cands.append({
                "pkg": "hydro", "req": rid, "req_name": req_names.get(rid, "强制性条文"),
                "sev": "A" if verdict == "不符合" else "B", "evi": "E4",
                "loc": loc, "quote": quote,
                "detail": f"强制性条文 {rid} 逐条对照：{verdict}。{r.get('conclusion') or ''}",
                "suggest": str(r.get("suggest") or "请补充该条要求的论证或计算。"),
                "fix": "comment", "confidence": 0.85, "strong_verdict": verdict,
            })
    return cands, norm


# ---------------------------------------------------------------------------
# S5 / S6 / 人工三审 解析
# ---------------------------------------------------------------------------
def _iter_review_entries(data):
    """统一取出 S5/manual 的 reviewed / decisions / passes / reviews 列表。"""
    out = []
    if not isinstance(data, dict):
        return out
    for k in ("reviewed", "decisions"):
        v = data.get(k)
        if isinstance(v, list):
            out.extend((k, e) for e in v if isinstance(e, dict))
    for k in ("passes", "reviews"):
        v = data.get(k)
        if isinstance(v, dict):
            for pname, lst in v.items():
                if isinstance(lst, list):
                    out.extend((f"{k}.{pname}", e) for e in lst if isinstance(e, dict))
        elif isinstance(v, list):
            for i, lst in enumerate(v):
                if isinstance(lst, list):
                    out.extend((f"{k}#{i}", e) for e in lst if isinstance(e, dict))
                elif isinstance(lst, dict):
                    out.append((f"{k}#{i}", lst))
    return out


def _iter_arbitrations(data):
    out = []
    if not isinstance(data, dict):
        return out
    for k in ("arbitration", "arbitrated", "final"):
        v = data.get(k)
        if isinstance(v, list):
            out.extend(e for e in v if isinstance(e, dict))
    return out


def _iter_verified(data):
    out = []
    if not isinstance(data, dict):
        return out
    for k in ("verified", "verifications"):
        v = data.get(k)
        if isinstance(v, list):
            out.extend(e for e in v if isinstance(e, dict))
    return out


class RefResolver:
    """把 S5/S6 条目的 candidate_key / task_id+index / source_file+index 映射到候选全局序号。
    不做全局下标回落：多文件时那会套到别的候选上。"""

    def __init__(self, cands):
        self.cands = cands
        self.by_key = {}
        self.by_alias = defaultdict(list)
        for gi, cd in enumerate(cands):
            k = cd["candidate_key"]
            self.by_key[k] = gi
            self.by_alias[k].append(gi)
            if cd.get("file_stem"):
                self.by_alias[f"{cd['file_stem']}#{cd['index']}"].append(gi)

    def resolve(self, e):
        if not isinstance(e, dict):
            return None
        k = e.get("candidate_key") or e.get("key")
        if isinstance(k, str) and k:
            if k in self.by_key:
                return self.by_key[k]
            if k in self.by_alias and len(self.by_alias[k]) == 1:
                return self.by_alias[k][0]
            m = re.match(r"^(.*)#(\d+)$", k)
            if m:
                al = self.by_alias.get(f"{m.group(1)}#{m.group(2)}")
                if al and len(al) == 1:
                    return al[0]
        ti = e.get("source_task_id") or e.get("candidate_task_id") or e.get("task_id")
        idx = e.get("candidate_index")
        if idx is None:
            idx = e.get("index")
        if ti and isinstance(idx, int):
            al = self.by_alias.get(f"{ti}#{idx}")
            if al and len(al) == 1:
                return al[0]
        sf = e.get("source_file") or e.get("candidate_file")
        if sf and isinstance(idx, int):
            stem = Path(str(sf)).stem
            al = self.by_alias.get(f"{stem}#{idx}")
            if al and len(al) == 1:
                return al[0]
        return None


def collect_reviews(out_dir, cands):
    """返回 reviews = {gi: {...}}, s6={gi: [..]}, files info。"""
    resolution = RefResolver(cands)
    s5_files, s6_files, manual_files = [], [], []
    unresolved = []
    direct = defaultdict(list)      # 人工三审的明确决定
    votes = defaultdict(list)       # S5 各遍判定 [(voter, dec, reason, new_sev, restated_detail)]
    arbitration = {}                # gi -> (decision, reason, new_sev, restated_detail)
    s6_results = defaultdict(list)  # gi -> [entry]

    for p in sorted(out_dir.glob("*.json")):
        stem = p.stem
        low = stem.lower()
        data, perr = load_tracked(p)
        if perr or not isinstance(data, dict):
            continue
        is_s5 = low.startswith("s5")
        is_s6 = low.startswith("s6") and not low.startswith("s6b")
        is_manual = any(x in low for x in ("manual", "human", "三审"))
        if is_manual and isinstance(data.get("candidates"), list):
            # 人工提案文件：候选自带 human_verified 时其后处理；文件名不算 S5。
            manual_files.append(p.name)
            continue
        if is_s6:
            s6_files.append(p.name)
            for e in _iter_verified(data):
                gi = resolution.resolve(e)
                if gi is not None:
                    # 人工复核文件（文件名含 manual/human/三审）的 S6 条目覆盖此前的 S6 判定：
                    # 查证不通过的条目“交回重议”后，由主审人给出最终结论
                    s6_results[gi].append((is_manual, e))
                else:
                    unresolved.append({"file": p.name, "ref": e.get("candidate_key") or e.get("candidate_index")})
            continue
        entries = _iter_review_entries(data)
        if not entries and not _iter_arbitrations(data):
            continue
        if is_s5 or is_manual or any(k in stem for k in ("S5", "review", "verify")):
            (s5_files if is_s5 else manual_files).append(p.name)
            for tag, e in entries:
                gi = resolution.resolve(e)
                if gi is None:
                    unresolved.append({"file": p.name, "ref": e.get("candidate_key") or e.get("candidate_index")})
                    continue
                dec = str(e.get("decision") or e.get("final_decision") or e.get("verdict") or "").strip().lower()
                if dec not in ("keep", "downgrade", "drop"):
                    continue
                reason = str(e.get("reason") or e.get("note") or "")
                if is_manual and not is_s5:
                    direct[gi].append((dec, reason, f"manual:{tag}"))
                else:
                    votes[gi].append((f"{p.name}:{tag}", dec, reason, _norm_sev(e.get("new_sev")),
                                      str(e.get("restated_detail") or "").strip(),
                                      str(e.get("duplicate_of") or "").strip()))
            for e in _iter_arbitrations(data):
                gi = resolution.resolve(e)
                if gi is None:
                    unresolved.append({"file": p.name, "ref": e.get("candidate_key") or e.get("candidate_index")})
                    continue
                dec = str(e.get("decision") or e.get("final_decision") or e.get("verdict") or "").strip().lower()
                if dec in ("keep", "downgrade", "drop"):
                    arbitration[gi] = (dec, str(e.get("reason") or e.get("note") or ""),
                                       _norm_sev(e.get("new_sev")), str(e.get("restated_detail") or "").strip(),
                                       str(e.get("duplicate_of") or "").strip())

    reviews = {}
    for gi in range(len(cands)):
        rec = {"decision": None, "reason": "", "source": "", "state": "unreviewed", "new_sev": "", "restated_detail": "",
               "duplicate_of": ""}
        if gi in arbitration:
            d, r, ns, rd, dk = arbitration[gi]
            rec.update(decision=d, reason=r, source="arbitration", state="reviewed", new_sev=ns, restated_detail=rd,
                       duplicate_of=dk)
        elif direct.get(gi):
            decs = {d for d, _, _ in direct[gi]}
            if len(decs) == 1:
                d, r, s = direct[gi][-1]
                rec.update(decision=d, reason=r, source=s, state="reviewed")
            else:
                rec.update(state="review_conflict", reason="多份人工/复核决定冲突且无仲裁")
        elif votes.get(gi):
            voters = {v[0] for v in votes[gi]}
            decs = {v[1] for v in votes[gi]}
            if len(voters) >= 2:
                if len(decs) == 1:
                    v = votes[gi][-1]
                    # 复核给出的严重度：一致票中取较低者（更保守）；降级后的陈述取有内容的那条
                    sevs = [x[3] for x in votes[gi] if x[3]]
                    ns = min(sevs, key=lambda s: SEV_ORDER.index(s)) if sevs else ""
                    rd = next((x[4] for x in reversed(votes[gi]) if x[4]), "")
                    dk = next((x[5] for x in reversed(votes[gi]) if len(x) > 5 and x[5]), "")
                    rec.update(decision=v[1], reason=v[2], source=v[0], state="reviewed", new_sev=ns, restated_detail=rd,
                               duplicate_of=dk)
                elif decs == {"keep", "downgrade"} and str((cands[gi].get("candidate") or {}).get("sev") or "").upper() != "A":
                    # 两遍均认定问题成立（仅 keep vs downgrade）且非 A 级：保守取 downgrade，不再启动仲裁
                    dvs = [x for x in votes[gi] if x[1] == "downgrade"]
                    v = dvs[-1] if dvs else votes[gi][-1]
                    sevs = [x[3] for x in dvs if x[3]] or [x[3] for x in votes[gi] if x[3]]
                    ns = max(sevs, key=lambda s: SEV_ORDER.index(s)) if sevs else ""
                    rd = next((x[4] for x in reversed(dvs) if x[4]), "") or next((x[4] for x in reversed(votes[gi]) if x[4]), "")
                    dk = next((x[5] for x in reversed(votes[gi]) if len(x) > 5 and x[5]), "")
                    rec.update(decision="downgrade", reason=v[2], source="two_pass_conservative", state="reviewed",
                               new_sev=ns, restated_detail=rd, duplicate_of=dk)
                else:
                    rec.update(state="pass_conflict", reason="S5 两遍结论不一致且无仲裁")
            else:
                rec.update(state="single_pass",
                           reason=f"S5 只有一遍判定（{sorted(voters)[0]}），需第二遍独立判定或仲裁")
        else:
            # 人工三审：候选自带 human_verified（只认 manual-/human-/三审 文件）
            c = cands[gi].get("candidate") or {}
            hv = c.get("human_verified", c.get("human_reviewed"))
            if cands[gi].get("manual_file") and (hv is True or str(hv).lower() in ("true", "keep", "yes")):
                rec.update(decision="keep", reason="人工提案文件候选自带 human_verified=true",
                           source="candidate.human_verified", state="reviewed")
        reviews[gi] = rec

    s6 = {}
    for gi in range(len(cands)):
        pairs = s6_results.get(gi) or []
        # 有人工复核条目时只看人工的；否则看全部 S6 条目
        ents = [e for m, e in pairs if m] if any(m for m, _ in pairs) else [e for _, e in pairs]
        if not ents:
            s6[gi] = {"state": "not_run", "ok": None, "note": "", "evi": None, "sourced": False}
            continue
        oks = []
        evis = []
        sourced = False
        for e in ents:
            ok = e.get("ok")
            if isinstance(ok, str):
                ok = ok.strip().lower() in ("true", "yes", "ok", "1")
            oks.append(bool(ok))
            ev = str(e.get("evi") or "").upper()
            if ev in ("E1", "E2", "E3") and (e.get("source") or e.get("evidence")):
                evis.append(ev)
                sourced = True
        s6[gi] = {"state": "ok" if all(oks) else "failed", "ok": all(oks),
                  "note": "; ".join(str(e.get("note") or e.get("reason") or "") for e in ents
                                    if (e.get("note") or e.get("reason")))[:400],
                  "evi": evis[0] if evis else None, "sourced": sourced,
                  "source": "; ".join(str(e.get("source") or e.get("evidence") or "") for e in ents
                                      if (e.get("source") or e.get("evidence")))[:600],
                  # 查证者更正后的陈述（只是节号/段落号等引用写错、实质成立时），回收器用它取代原陈述
                  "restated_detail": next((str(e.get("restated_detail") or "").strip() for e in ents
                                            if str(e.get("restated_detail") or "").strip()), ""),
                  "restated_suggest": next((str(e.get("restated_suggest") or "").strip() for e in ents
                                            if str(e.get("restated_suggest") or "").strip()), ""),
                  "manual_override": any(m for m, _ in pairs),
                  "duplicate_of": next((str(e.get("duplicate_of") or "").strip() for e in ents
                                        if str(e.get("duplicate_of") or "").strip()), "")}
    return reviews, s6, {"s5_files": s5_files, "s6_files": s6_files, "manual_files": manual_files,
                         "unresolved_refs": unresolved}


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------
def _refresh_stats(run, issues, n_accepted, n_suggestions, n_supplements=0, table_arithmetic=None,
                   issue_dedup=None, unit_consistency=None):
    """语义回收会追加条目，issues_stats.json 必须跟着刷新（瓦埠湖实测：回收后仍显示 7 条，与 issues.json 的 138 条对不上）。
    只重算计数类字段；legacy_*/fact_*/calc_*/numeric_guard 等过程字段原样保留。"""
    p = run / "issues_stats.json"
    stats = load(p, {}) or {}
    if not isinstance(stats, dict):
        stats = {}
    stats["total"] = len(issues)
    stats["by_source"] = dict(Counter(str(it.get("source") or "") for it in issues))
    stats["by_sev"] = dict(Counter(str(it.get("sev") or "") for it in issues))
    stats["by_pkg"] = dict(Counter(str(it.get("pkg") or "") for it in issues))
    stats["by_fix"] = dict(Counter(str(it.get("fix") or "") for it in issues))
    stats["revise_by_source"] = dict(Counter(str(it.get("source") or "") for it in issues if it.get("fix") == "revise"))
    stats["semantic"] = {"accepted": n_accepted, "suggestions": n_suggestions, "supplements": n_supplements,
                         "refreshed_at": _dt.datetime.now().isoformat(timespec="seconds")}
    if table_arithmetic is not None:
        stats["table_arithmetic"] = table_arithmetic
    if issue_dedup is not None:
        stats["issue_dedup"] = issue_dedup
    if unit_consistency is not None:
        stats["unit_consistency"] = unit_consistency
    dump(p, stats)


def collect(run, min_confidence=DEFAULT_MIN_CONFIDENCE, dedupe_sim=DEFAULT_DEDUPE_SIM):
    run = Path(run)
    out_dir = run / "tasks" / "out"
    out_dir.mkdir(parents=True, exist_ok=True)
    del PARSE_ERRORS[:]
    doc = load(run / "extract" / "doc.json", {}) or {}
    if not doc.get("paragraphs"):
        raise SystemExit(f"[semantic_collect] 缺少 {run / 'extract' / 'doc.json'}（先跑 S1 抽取）")
    docidx = doc_index(doc)
    issues = load(run / "issues.json", []) or []
    base = [it for it in issues if not _is_semantic_issue(it)]
    old_sem = [it for it in issues if _is_semantic_issue(it)]
    findings = load(run / "findings.json", []) or []
    if not isinstance(findings, list):
        findings = []
    findings = [g for g in findings if not _is_semantic_group(g)]

    calc_checks = load(run / "calc" / "calc_checks.json", None)
    if calc_checks is None:
        calc_checks = load(run / "calc_checks.json", []) or []
    calc_by_id = {str(c.get("id")): c for c in calc_checks if isinstance(c, dict)}
    reqs = load(ROOT / "references" / "requirements.json", []) or []
    req_names = {str(r.get("id")): str(r.get("name") or "") for r in reqs if isinstance(r, dict)}

    # ---- 候选：S4/人工提案 JSON（不含 S5/S6/S6b）；三种专用 schema 转成候选 ----
    cands = []
    cand_files = []
    unrecognized = []
    strong_groups = []
    fact_notes = []
    for p in sorted(out_dir.glob("*.json")):
        low = p.stem.lower()
        if low.startswith(("s5", "s6", "s6b")):
            continue
        data, perr = load_tracked(p)
        if perr or not isinstance(data, dict):
            continue
        task_id = str(data.get("task_id") or p.stem)
        is_manual = any(x in low for x in ("manual", "human", "三审"))
        kind = None
        rows = None
        if isinstance(data.get("candidates"), list):
            rows, kind = data["candidates"], "candidates"
        elif isinstance(data.get("rows"), list):
            rows, kind = _adapt_calc_rows(data["rows"], calc_by_id), "calc_rows"
        elif isinstance(data.get("results"), list):
            rows, norm = _adapt_strong_results(data["results"], req_names)
            strong_groups.append({"task_id": task_id, "file": p.name, "results": norm})
            kind = "strong_results"
        elif isinstance(data.get("fields"), list):
            fact_notes.append({"task_id": task_id, "file": p.name, "fields": data["fields"]})
            cand_files.append(p.name)
            continue
        else:
            if low.startswith("s4") or is_manual:
                unrecognized.append({"file": p.name, "keys": sorted(data.keys())[:12]})
            continue
        cand_files.append(p.name)
        for i, c in enumerate(rows or []):
            cands.append({"candidate_key": f"{task_id}#{i}", "task_id": task_id, "index": i,
                          "file": p.name, "file_stem": p.stem, "candidate": c,
                          "manual_file": is_manual, "kind": kind})

    reviews, s6, finfo = collect_reviews(out_dir, cands)
    cand_keys = {cd["candidate_key"] for cd in cands}   # duplicate_of 必须指向本次回收里真实存在的候选
    s5_idx = load(run / "tasks" / "s5_packets" / "index.json", {}) or {}
    s5_skipped_low = {str(k) for k in (s5_idx.get("skipped_low_confidence") or [])}
    s6_idx = load(run / "tasks" / "s6_packets" / "index.json", {}) or {}
    s6_skipped_internal = {str(k) for k in (s6_idx.get("skipped_internal_verified") or [])}
    # S6 是否真做了事：瓦埠湖实测 148 条全判 ok、零出处——既没拦下任何条目，也没让一条升级证据等级
    s6_sum = {"verified": sum(1 for v in s6.values() if v.get("state") != "not_run"),
              "ok": sum(1 for v in s6.values() if v.get("state") == "ok"),
              "failed": sum(1 for v in s6.values() if v.get("state") == "failed"),
              "sourced": sum(1 for v in s6.values() if v.get("sourced"))}
    s6_idle = bool(s6_sum["ok"]) and not s6_sum["sourced"]

    # 已有语义 issue 不参与"重复"判断；旧 42 条/事实卡/计算复核参与。
    pool = list(base)
    accepted = []
    acc_meta = []   # (issue, semantic meta, findings result)
    suggestions = []
    supplements = []      # 低置信但两遍复核一致且查证通过的候选（补充建议，不进问题单）
    by_status = Counter()
    max_id = 0
    for it in base:
        m = ID_RE.match(str(it.get("id") or ""))
        if m:
            max_id = max(max_id, int(m.group(1)))

    for gi, cd in enumerate(cands):
        c = cd["candidate"]
        ck = cd["candidate_key"]
        reasons, locs, quote = validate_candidate(c, cd["index"], docidx)
        if reasons:
            # 没有可定位数据也要保留原候选，便于人工补证
            status = "invalid"
            suggestions.append({"id": f"S{len(suggestions) + 1:04d}", "candidate_key": ck, "task_id": cd["task_id"],
                                "file": cd["file"], "index": cd["index"], "status": status,
                                "reason": "基础校验未通过：" + "；".join(reasons), "candidate": c})
            by_status[status] += 1
            continue

        conf = float(c.get("confidence", 0))
        # 置信度这里只记标记，取舍放到去重与 S5/S6 之后：两遍复核一致且查证通过的低置信候选是
        # “补充建议”，不该在第一道门就和没人复核过的候选一起被打成 low_confidence（溪山实测 28 条）。
        low_conf = conf < float(min_confidence)

        dup = find_duplicate(locs, quote, str(c.get("detail") or ""), pool, dedupe_sim)
        if dup is not None:
            di, kind, ratio, dnote = dup
            if not low_conf and str(pool[di].get("id") or "").startswith("SP"):
                # 判重对象是补充建议，而本条够得上主清单：补充建议不能吸收主清单候选，反过来由本条顶替它
                # （溪山实测：置信 0.85、S6 人工复核过的 S4-group07#13 被先到的低置信候选判成同源）。
                stale = pool.pop(di)
                supplements[:] = [x for x in supplements if x is not stale]
                by_status["supplement"] -= 1
                suggestions.append({"id": f"S{len(suggestions) + 1:04d}", "candidate_key": stale["candidate_key"],
                                    "task_id": stale["task_id"], "file": stale["file"], "index": stale["index"],
                                    "status": "duplicate", "duplicate_of": ck,
                                    "reason": f"与够得上主清单的候选 {ck} 同源，由其承载（补充建议让位）"})
                by_status["duplicate"] += 1
                dup = None
        if dup is not None:
            did = pool[di].get("id") or pool[di].get("req") or f"pool[{di}]"
            status = "duplicate"
            why = (f"与已有条目 {did} 同源（{dnote}；该条陈述已引用本定位，不重复列入）"
                   if kind == "same_source" else
                   f"与已有条目 {did} 重复（同 loc，{kind} 相似度 {ratio} ≥ 阈值 {dedupe_sim}）")
            suggestions.append({"id": f"S{len(suggestions) + 1:04d}", "candidate_key": ck, "task_id": cd["task_id"],
                                "file": cd["file"], "index": cd["index"], "status": status,
                                "reason": why, "duplicate_of": did, "candidate": c})
            by_status[status] += 1
            continue

        rv = reviews.get(gi, {})
        rec = rv.get("decision")
        if low_conf and rv.get("state") == "unreviewed" and ck in s5_skipped_low:
            # 置信度低于阈值且已在 S5 入口旁路跳过：直接进低置信补充建议，不进问题单、不写批注
            status = "supplement"
            supplements.append({
                "id": f"SP{len(supplements) + 1:04d}", "candidate_key": ck, "task_id": cd["task_id"],
                "file": cd["file"], "index": cd["index"], "status": status,
                "confidence": conf, "min_confidence": float(min_confidence),
                "sev": str(c.get("sev") or "C"), "evi": "E4", "loc": locs, "quote": quote,
                "detail": str(c.get("detail") or ""), "suggest": str(c.get("suggest") or ""),
                "s5": {"decision": "skipped_low_conf", "reason": "置信度低于阈值，未进 S5/S6，直接列为低置信补充建议", "new_sev": ""},
                "s6": {"state": "not_run", "ok": None, "source": ""},
                "reason": f"置信度 {conf:.2f} < 阈值 {min_confidence:.2f}；未进 S5/S6，直接列为补充建议",
            })
            pool.append(supplements[-1])
            by_status[status] += 1
            continue
        if rv.get("state") != "reviewed":
            status = "pass_conflict" if rv.get("state") == "pass_conflict" else (
                "review_conflict" if rv.get("state") == "review_conflict" else "pending_s5")
            msg = ((rv.get("reason") or "") if rv.get("state") == "single_pass" else
                   {"pending_s5": "尚未经 S5 交叉验证（缺两遍一致或仲裁的 keep/downgrade/drop 决定）；暂作建议，不进入问题单",
                    "pass_conflict": "S5 两遍结论不一致且无仲裁；暂作建议，不进入问题单",
                    "review_conflict": "多份人工/复核决定冲突且无仲裁；暂作建议，不进入问题单"}.get(status, rv.get("reason", "")))
            suggestions.append({"id": f"S{len(suggestions) + 1:04d}", "candidate_key": ck, "task_id": cd["task_id"],
                                "file": cd["file"], "index": cd["index"], "status": status, "reason": msg,
                                "candidate": c})
            by_status[status] += 1
            continue
        dk = str(rv.get("duplicate_of") or "").strip() or str(s6.get(gi, {}).get("duplicate_of") or "").strip()
        if dk and dk in cand_keys:
            status = "duplicate"
            suggestions.append({"id": f"S{len(suggestions) + 1:04d}", "candidate_key": ck, "task_id": cd["task_id"],
                                "file": cd["file"], "index": cd["index"], "status": status,
                                "reason": f"复核/查证判定与 {dk} 重复：{rv.get('reason') or s6.get(gi, {}).get('note') or ''}"[:300],
                                "duplicate_of": dk, "candidate": c})
            by_status[status] += 1
            continue
        if rec == "drop":
            status = "rejected_by_s5"
            suggestions.append({"id": f"S{len(suggestions) + 1:04d}", "candidate_key": ck, "task_id": cd["task_id"],
                                "file": cd["file"], "index": cd["index"], "status": status,
                                "reason": "S5/复核判定 drop：" + (rv.get("reason") or ""), "candidate": c})
            by_status[status] += 1
            continue
        s6r = s6.get(gi, {"state": "not_run", "ok": None})
        if s6r.get("state") == "not_run" and ck in s6_skipped_internal:
            s6r = {
                "state": "skipped_internal", "ok": True,
                "note": "文内双端原文或局部体例已在 S5 两遍核实，跳过 S6 重复查证",
                "evi": "E3", "sourced": True,
                "source": "文内原文互证（S5 两遍已核对）",
                "restated_detail": "", "restated_suggest": "", "manual_override": False,
            }
        if s6r.get("state") == "failed":
            status = "rejected_by_s6"
            suggestions.append({"id": f"S{len(suggestions) + 1:04d}", "candidate_key": ck, "task_id": cd["task_id"],
                                "file": cd["file"], "index": cd["index"], "status": status,
                                "reason": "S6 查证未通过：" + (s6r.get("note") or ""), "candidate": c})
            by_status[status] += 1
            continue

        # ---- 接收：一律 comment（语义候选绝不自动 revise，数字修订只走三检验）----
        sev = str(c.get("sev"))
        detail = str(c.get("detail") or "")
        rsev = str(rv.get("new_sev") or "")
        rdetail = str(rv.get("restated_detail") or "")
        if rec == "downgrade":
            # 严重度与“降级后仍成立的陈述”取自复核/仲裁记录（候选里没有这两个字段，不能从候选读）。
            # 复核给了 restated_detail 就用它取代原陈述——否则降级条目会带着原来偏重的说法进批注。
            sev = rsev if rsev in SEV_ORDER else {"A": "B", "B": "C", "C": "D", "D": "D"}.get(sev, sev)
            if rdetail:
                detail = rdetail
        elif rsev in SEV_ORDER and sev in SEV_ORDER and SEV_ORDER.index(rsev) > SEV_ORDER.index(sev):
            sev = rsev      # keep 但复核认为应降一档：采纳较低者；复核的上调不采纳
        s6_restate = str(s6r.get("restated_detail") or "").strip()
        if s6r.get("state") == "ok" and s6_restate:
            detail = s6_restate      # 查证者更正了陈述里的引用错误（节号/段落号），实质不变
        suggest = str(c.get("suggest") or "")
        if s6r.get("state") == "ok" and str(s6r.get("restated_suggest") or "").strip():
            suggest = str(s6r["restated_suggest"]).strip()
        # 证据等级不采信候选自报：一律 E4；只有 S6 通过（或文内互证经 S5 两遍核实跳过 S6）且给出处时才升级
        evi = "E4"
        if s6r.get("state") in ("ok", "skipped_internal") and s6r.get("sourced") and s6r.get("evi"):
            evi = s6r["evi"]
        if low_conf:
            # 去重、S5、S6 都过了，只差置信度：进 supplements.json 并在报告里单独成节。
            # 不进问题单、不写批注、不占 issue 编号；主清单口径仍由 --min-confidence 决定。
            status = "supplement"
            supplements.append({
                "id": f"SP{len(supplements) + 1:04d}", "candidate_key": ck, "task_id": cd["task_id"],
                "file": cd["file"], "index": cd["index"], "status": status,
                "confidence": conf, "min_confidence": float(min_confidence),
                "sev": sev, "evi": evi, "loc": locs, "quote": quote, "detail": detail, "suggest": suggest,
                "s5": {"decision": rec, "reason": rv.get("reason") or "", "new_sev": rsev},
                "s6": {"state": s6r.get("state"), "ok": s6r.get("ok"), "source": s6r.get("source") or ""},
                "reason": f"置信度 {conf:.2f} < 阈值 {min_confidence:.2f}；S5 {rec}、S6 {s6r.get('state')}",
            })
            pool.append(supplements[-1])     # 后续候选与补充建议重复时照常判重
            by_status[status] += 1
            continue
        max_id += 1
        iid = f"I{max_id:04d}"
        req = str(c.get("req") or "semantic")
        req_name = str(c.get("req_name") or "深度语义审查")
        issue = {
            "id": iid, "pkg": str(c.get("pkg")), "req": req, "req_name": req_name,
            "sev": sev,
            "evi": evi, "loc": locs, "quote": quote,
            "detail": detail, "suggest": suggest,
            "fix": "comment", "source": SEMANTIC_SOURCE,
            "semantic": {
                "candidate_key": ck, "task_id": cd["task_id"], "file": cd["file"], "index": cd["index"],
                "kind": cd.get("kind"), "confidence": conf,
                "s5": {"decision": rec, "reason": rv.get("reason") or "", "source": rv.get("source") or "",
                       "new_sev": rsev, "restated": bool(rec == "downgrade" and rdetail),
                       "original_detail": str(c.get("detail") or "") if (rec == "downgrade" and rdetail) else ""},
                "s6": {"state": s6r.get("state"), "ok": s6r.get("ok"), "note": s6r.get("note") or "",
                       "source": s6r.get("source") or "", "restated": bool(s6r.get("state") == "ok" and s6_restate),
                       "manual_override": bool(s6r.get("manual_override"))},
                "original_fix": c.get("fix"), "original_sev": c.get("sev"), "original_evi": c.get("evi"),
            },
        }
        accepted.append(issue)
        acc_meta.append((issue, cd))
        pool.append(issue)
        by_status["accepted"] += 1

    new_issues = base + accepted
    # 语义条目优先；确定性表内算术复算只补语义未覆盖的表（幂等，见 table_arith_merge）
    table_arith_report = merge_table_arithmetic(run, new_issues)
    # 确定性单位/数量级检查同样只补语义未覆盖的异常（幂等，见 unit_consistency）
    unit_report = merge_unit_consistency(run, new_issues)
    # 第二道问题级同根因归并：候选级去重只在同 loc 且文字近同才触发，同一根因换说法/换申报位置
    # 会重复占号并各写一条批注。保留证据最充分的主条目，其余原文完整归档在 merged_duplicates。
    new_issues, dedup_report = dedupe_issues(new_issues)
    merged_into = {d.get("id"): it.get("id") for it in new_issues for d in (it.get("merged_duplicates") or [])
                   if d.get("id")}
    dump(run / "issues.json", new_issues)
    dump(run / "issue_dedup.json", dedup_report)
    _refresh_stats(run, new_issues, len(accepted), len(suggestions), len(supplements),
                   table_arith_report["summary"], dedup_report, unit_report["summary"])

    results = []
    for issue, cd in acc_meta:
        if issue["id"] in merged_into:
            continue
        results.append({
            "id": issue["id"], "name": issue["req_name"], "verdict": "发现问题（深度语义）",
            "conclusion": issue["detail"],
            "issues": [{"loc": "、".join(issue["loc"]), "original": issue["quote"], "type": issue["req_name"],
                        "suggestion": issue["suggest"]}],
            "_source": SEMANTIC_SOURCE, "severity": issue["sev"], "evi": issue["evi"],
            "semantic": issue["semantic"],
        })
    if results:
        findings.append({"category": SEMANTIC_CATEGORY, "_source": SEMANTIC_SOURCE, "source": SEMANTIC_SOURCE,
                         "results": results})
    dump(run / "findings.json", findings)
    dump(run / "suggestions.json", suggestions)
    dump(run / "supplements.json", supplements)

    # 强条对照与事实冲突复核：单独落盘，不混入 42 条统计
    dump(run / "strong_articles.json", {"schema": "dr-dr/strong-articles@1",
                                        "generated_at": _dt.datetime.now().isoformat(timespec="seconds"),
                                        "groups": strong_groups})
    dump(run / "fact_review_notes.json", {"schema": "dr-dr/fact-review-notes@1",
                                          "generated_at": _dt.datetime.now().isoformat(timespec="seconds"),
                                          "notes": fact_notes})

    parse_errors = list({e["file"]: e for e in PARSE_ERRORS}.values())   # 同一文件在候选扫描与复核扫描各读一次
    report = {
        "schema": "dr-dr/semantic-report@2",
        "generated_at": _dt.datetime.now().isoformat(timespec="seconds"),
        "run": str(run),
        "thresholds": {"min_confidence": min_confidence, "dedupe_sim": dedupe_sim},
        "candidate_files": cand_files,
        "s5_files": finfo["s5_files"], "s6_files": finfo["s6_files"], "manual_files": finfo["manual_files"],
        "unrecognized_schema": unrecognized,
        "parse_errors": parse_errors,
        "unresolved_refs": finfo["unresolved_refs"],
        "strong_articles_files": [g["file"] for g in strong_groups],
        "fact_review_files": [g["file"] for g in fact_notes],
        "counts": {"candidates": len(cands), "accepted": len(accepted), "suggestions": len(suggestions),
                   "supplements": len(supplements),
                   "merged_duplicates": len(merged_into),
                   "accepted_after_dedup": len(accepted) - sum(1 for a in accepted if a["id"] in merged_into),
                   "replaced_previous_semantic": len(old_sem),
                   "strong_results": sum(len(g["results"]) for g in strong_groups),
                   "fact_review_fields": sum(len(g["fields"]) for g in fact_notes)},
        "by_status": dict(by_status),
        "s6": s6_sum,
        "supplements": [{"id": sp["id"], "candidate_key": sp["candidate_key"], "loc": sp["loc"], "sev": sp["sev"],
                         "evi": sp["evi"], "confidence": sp["confidence"], "s5": sp["s5"], "s6": sp["s6"]}
                        for sp in supplements],
        "accepted": [{"id": a["id"], "candidate_key": a["semantic"]["candidate_key"], "loc": a["loc"],
                      "sev": a["sev"], "evi": a["evi"], "s5": a["semantic"]["s5"], "s6": a["semantic"]["s6"]}
                     for a in accepted if a["id"] not in merged_into],
        "notes": [
            "语义候选一律 fix=comment，不自动改字；只有 E1 机械规则（facts/calc 三检验）能产生 fix=revise。",
            "S5 须两遍独立判定一致或经仲裁；单遍判定记 single_pass，留在 suggestions.json。",
            "human_verified 只对 manual-/human-/三审 文件生效；引用不做全局下标回落。",
            "语义来源的 evi 一律 E4；只有 S6 通过且给出证据出处时才升级为 E1/E2/E3。",
            "S6 存在但 ok!=true → rejected_by_s6；S6 未跑不阻止 comment 级并入（s6.state=not_run 可审计）。",
            f"阈值：confidence≥{min_confidence}；同 loc 且 quote/detail 相似度≥{dedupe_sim} 判重。",
            "置信度低于阈值、但去重与 S5/S6 都通过的候选记 supplement：只进 supplements.json 与报告“低置信补充建议”一节，"
            "不进问题单、不写批注。",
        ]
    }
    report["table_arithmetic"] = table_arith_report["summary"]
    report["unit_consistency"] = unit_report["summary"]
    report["issue_dedup"] = dedup_report
    report["notes"].append(
        f"问题级去重（fix=comment）：{dedup_report['raw_issues']} → {dedup_report['independent_issues']} 个独立问题，"
        f"合并 {dedup_report['merged_issues']} 条重复（{dedup_report['merged_groups']} 组）；被并条目的原文与建议保留在主条目 merged_duplicates。")
    if s6_idle:
        report["notes"].append(
            f"注意：S6 查证 {s6_sum['ok']} 条全部判 ok，却没有任何一条给出证据出处（evi/source）——"
            f"没有条目被拦下，证据等级也全部停留在 E4。ok 率 100% 时请核查 S6 是否空转"
            f"（对照 templates/prompts/s6_verify.md：引用属实、计算复核、缺失类检索、口径一致、标准编号核对）。")

    dump(run / "semantic_report.json", report)

    print(f"[semantic_collect] 候选文件 {len(cand_files)} 个 → 候选 {len(cands)} 条；接收 {len(accepted)} 条"
          f"（issues {len(base)}→{len(new_issues)}）；建议/待复核 {len(suggestions)} 条；补充建议 {len(supplements)} 条；"
          f"状态 {dict(by_status)}")
    if unrecognized or parse_errors or finfo["unresolved_refs"]:
        print(f"[semantic_collect] 注意：未识别 schema {len(unrecognized)} 个、解析失败 {len(parse_errors)} 个、"
              f"引用无法解析 {len(finfo['unresolved_refs'])} 条（详见 semantic_report.json）")
    if s6_sum["verified"]:
        print(f"[semantic_collect] S6：查证 {s6_sum['verified']} 条，通过 {s6_sum['ok']}，未通过 {s6_sum['failed']}，"
              f"给出处 {s6_sum['sourced']}" + ("；⚠ 全部通过且零出处，请核查 S6 是否空转" if s6_idle else ""))
    for s in suggestions[:8]:
        print(f"   - {s['candidate_key']} [{s['status']}] {s['reason'][:140]}")
    return report


def main():
    ap = argparse.ArgumentParser(description="S4/S5/S6 语义提案确定性回收（回扫验真→去重→S5/S6→issues/findings/suggestions）")
    ap.add_argument("--run", required=True, help="运行目录（含 extract/ tasks/out/ issues.json findings.json）")
    ap.add_argument("--min-confidence", type=float, default=DEFAULT_MIN_CONFIDENCE)
    ap.add_argument("--dedupe-sim", type=float, default=DEFAULT_DEDUPE_SIM)
    a = ap.parse_args()
    collect(Path(a.run), a.min_confidence, a.dedupe_sim)
    return 0


if __name__ == "__main__":
    sys.exit(main())
