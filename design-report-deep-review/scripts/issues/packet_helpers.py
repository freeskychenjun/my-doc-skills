# -*- coding: utf-8 -*-
"""packet_helpers.py — S5 / S6 证据包共享工具：引用预取、标准/法规预查、缺失类预检索、批次内共享引用去重。

为什么要它（2026-12-31 Phase 1 提速）：
  1. S5 证据包此前不带 `cited` 与标准清单命中，导致两遍复核各自反复调 doctools 查同一批表和标准；
  2. S6 证据包此前同时存 `evidence_text` 与 `evidence`（原文重复两遍），且同批多条候选引用同一张大表时整表复制多份；
  3. 批次顶层 `shared_refs` 把同批出现 ≥2 次的段落/表格只放一份，候选里用 `{"ref": key}` 指向它——不丢一字原文，体积降 40%–60%。
"""
from __future__ import annotations

import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

from doc_text import table_caption  # noqa: E402

PID_RE = re.compile(r"(?<![A-Za-z0-9])P(\d{1,4})(?!\d)")
TID_RE = re.compile(r"(?<![A-Za-z0-9])T(\d{1,4})(?!\d)")
TNUM_RE = re.compile(r"表\s*(\d+(?:\.\d+)+)")
CITED_MAX = 10

STD_CODE_RE = re.compile(
    r"(?<![A-Za-z0-9])((?:GB/T|GB|SL/T|SL|DL/T|DL|NB/T|NB|JTG|TB|DB\d{2}/T|DB\d{2}|CJJ|HJ|NY/T|CJ/T)"
    r"\s*\d+(?:\.\d+)?(?:[-—–]\d{2,4})?)"
)
BOOK_TITLE_RE = re.compile(r"《([^《》]{2,36}?(?:法|条例|规范|标准|规程|导则|办法|规定|细则))》")
MISSING_HINT_RE = re.compile(r"未给出|未见|缺少|缺失|未提及|通篇|未提供|无相关|未说明|未附|未列|均未|未进行|没有给出|找不到")
MISSING_AFTER_RE = re.compile(
    r"(?:未给出|未见|缺少|缺失|未提及|未提供|未附|未列|没有给出|无)([\u4e00-\u9fffA-Za-z0-9]{2,12})"
)
QUOTED_TERM_RE = re.compile(r"[“「\"]([^”」\"\n]{2,12})[”」\"]")
STOP_TERMS = {"相关", "相应", "具体", "明确", "任何", "内容", "说明", "依据", "资料", "数据", "参数", "过程", "计算", "结果", "情况"}

_REFS_CACHE = None


def _norm_code(s: str) -> str:
    return re.sub(r"[\s—–\-_·.]", "", str(s or "")).upper()


def _references_index() -> dict:
    global _REFS_CACHE
    if _REFS_CACHE is None:
        p = ROOT / "references" / "references_index.json"
        try:
            _REFS_CACHE = json.loads(p.read_text(encoding="utf-8-sig")) if p.is_file() else {}
        except Exception:
            _REFS_CACHE = {}
    return _REFS_CACHE


def cited_refs(doc: dict, text: str, exclude) -> list[tuple[str, str]]:
    """从 detail/suggest 文本里找出被引用的段落号与表格号，返回 [('P', pid) | ('T', tid)]，去重保序。"""
    out, seen = [], set(exclude or ())
    for m in PID_RE.finditer(text or ""):
        pid = f"P{int(m.group(1)):04d}"
        if pid not in seen:
            seen.add(pid)
            out.append(("P", pid))
    tids = {str(t.get("tid")) for t in (doc.get("tables") or [])}
    for m in TID_RE.finditer(text or ""):
        tid = f"T{int(m.group(1)):03d}"
        if tid not in seen and tid in tids:
            seen.add(tid)
            out.append(("T", tid))
    nums = defaultdict(list)
    for t in (doc.get("tables") or []):
        num = table_caption(t)[1]
        if num:
            nums[num].append(t.get("tid"))
    for m in TNUM_RE.finditer(text or ""):
        num = m.group(1)
        hit = nums.get(num)
        if not hit:
            cands = {v for k, vs in nums.items() if k.startswith(num) for v in vs}
            hit = sorted(cands) if len(cands) == 1 else []
        for tid in hit:
            if tid not in seen:
                seen.add(tid)
                out.append(("T", tid))
    return out


def cited_evidence(doc: dict, docidx, detail: str, suggest: str, exclude, para_ev_fn, table_ev_fn) -> list[dict]:
    """把 detail / suggest 引用的段落与表格原文打进 cited 列表。"""
    excl = set(exclude) if isinstance(exclude, (list, tuple, set)) else ({exclude} if exclude else set())
    refs = cited_refs(doc, f"{detail or ''}\n{suggest or ''}", excl)
    out = []
    for kind, ref in refs[:CITED_MAX]:
        if kind == "P":
            ev = para_ev_fn(doc, docidx, ref, None)
            if not ev.get("text") and ev.get("note") == "段落不存在":
                out.append({"pid": ref, "note": "候选引用的段落号在文档中不存在"})
                continue
            out.append({"pid": ref, "section": ev.get("section") or "", "text": ev.get("text") or ""})
        else:
            ev = table_ev_fn(doc, ref, None)
            item = {"tid": ref, "caption": ev.get("caption") or "", "grid": ev.get("grid") or []}
            if ev.get("row_idx") is not None:
                item["row_idx"] = ev["row_idx"]
            if ev.get("note"):
                item["note"] = ev["note"]
            out.append(item)
    return out


def prefetch_refs(text: str, max_queries: int = 5, max_hits: int = 4) -> list[dict]:
    """从候选 detail/suggest 提取标准编号或法规名称，预先对照 references_index.json。
    没有提到标准/法规时返回空列表（零冗余）。"""
    text = str(text or "")
    queries = []
    seen = set()
    for m in STD_CODE_RE.finditer(text):
        q = re.sub(r"\s+", " ", m.group(1)).strip()
        key = _norm_code(q)
        if key and key not in seen:
            seen.add(key)
            queries.append(("code", q))
    for m in BOOK_TITLE_RE.finditer(text):
        q = m.group(1).strip()
        if q and q not in seen:
            seen.add(q)
            queries.append(("title", q))
    if not queries:
        return []
    idx = _references_index()
    rows = []
    for kind, key in (("standard", "standards"), ("law", "laws")):
        for r in idx.get(key) or []:
            name = str(r.get("norm_name") or r.get("名称") or "")
            code = str(r.get("norm_code") or r.get("编号") or "")
            rows.append((kind, code, name, str(r.get("实施日期") or ""), (code + " " + name).lower(), _norm_code(code)))
    out = []
    for qkind, q in queries[:max_queries]:
        qn = _norm_code(q)
        ql = q.lower()
        hits = []
        for kind, code, name, date, hay, hay_nc in rows:
            if (qkind == "code" and qn and qn in hay_nc) or (ql in hay):
                hits.append({"kind": kind, "code": code, "name": name, **({"date": date} if date else {})})
        # 若带年份编号没精确命中，回退到不带年份的主号再搜一次（便于识别旧版/废止版本）
        if not hits and qkind == "code" and re.search(r"[-—–]\d{2,4}$", q):
            base_q = re.sub(r"[-—–]\d{2,4}$", "", q).strip()
            bn = _norm_code(base_q)
            for kind, code, name, date, hay, hay_nc in rows:
                if bn and bn in hay_nc:
                    hits.append({"kind": kind, "code": code, "name": name, **({"date": date} if date else {})})
        hits.sort(key=lambda x: (x["kind"], x["code"]))
        out.append({"query": q, "n": len(hits), "hits": hits[:max_hits]})
    return out


def _clean_term(t: str) -> str:
    t = re.sub(r"^[的与和及或等及其]+", "", str(t or "").strip())
    t = re.split(r"[的与和及或等，。；、：:（）()【】\s]", t, maxsplit=1)[0].strip()
    return t


def prefetch_missing_search(doc: dict, detail: str, quote: str = "", search_terms=None,
                            max_terms: int = 2, max_hits: int = 5) -> list[dict]:
    """对缺失类候选预跑轻量全文检索（含表格），让 S5/S6 直接看到“别处到底有没有写”。"""
    detail = str(detail or "")
    terms = []
    seen = set()

    def add(t):
        t = str(t or "").strip()
        if not t or len(t) < 2 or len(t) > 16 or t in seen or t in STOP_TERMS:
            return
        if re.fullmatch(r"[\d.%+\-—–~～]+", t):
            return
        if quote and t == quote.strip():
            return
        seen.add(t)
        terms.append(t)

    for t in (search_terms or []):
        add(t)
    if not terms and not MISSING_HINT_RE.search(detail):
        return []
    if not terms:
        for m in QUOTED_TERM_RE.finditer(detail):
            add(m.group(1))
        for m in MISSING_AFTER_RE.finditer(detail):
            add(_clean_term(m.group(1)))
    if not terms:
        return []

    paras = doc.get("paragraphs") or []
    tables = doc.get("tables") or []
    out = []
    for term in terms[:max_terms]:
        low = term.lower()
        hits, n = [], 0
        for p in paras:
            t = str(p.get("text") or "")
            pos = t.lower().find(low)
            if pos < 0:
                continue
            n += 1
            if len(hits) < max_hits:
                sn = t[max(0, pos - 30):min(len(t), pos + len(term) + 35)].replace("\n", " ")
                hits.append({"loc": p.get("pid"), "text": sn})
        for tb in tables:
            grid = tb.get("grid") or []
            for ri, row in enumerate(grid):
                for ci, cell in enumerate(row or []):
                    cs = str(cell or "")
                    pos = cs.lower().find(low)
                    if pos < 0:
                        continue
                    n += 1
                    if len(hits) < max_hits:
                        sn = cs[max(0, pos - 20):min(len(cs), pos + len(term) + 25)].replace("\n", " ")
                        hits.append({"loc": tb.get("tid"), "cell": f"r{ri}c{ci}", "text": sn})
        out.append({"term": term, "n": n, "hits": hits, **({"truncated": True} if n > len(hits) else {})})
    return out


# ---------------------------------------------------------------- 批次内共享引用去重
def _ref_key(obj: dict) -> str | None:
    """为 evidence 或 cited 条目生成规范共享键；有引文专属窗口截断的段落按范围区分。"""
    if not isinstance(obj, dict) or obj.get("ref"):
        return None
    if obj.get("pid"):
        if obj.get("note"):
            return None   # 含自定义窗口截断或“不存在”提示：不强行复用
        return str(obj["pid"])
    if obj.get("tid"):
        tid = str(obj["tid"])
        ridx = obj.get("row_idx")
        if obj.get("note") and isinstance(ridx, list) and ridx:
            return f"{tid}#r{ridx[0]}-{ridx[-1]}"
        if obj.get("note"):
            return None
        return tid
    return None


def dedupe_batch_refs(candidates: list[dict]) -> tuple[list[dict], dict]:
    """把同批里出现 ≥2 次的段落/表格原文抽到批顶层 shared_refs，候选里保留 {"ref": key}。

    若某个 P#### 同时出现在某条的 evidence（带 prev/next）和另一条的 cited（只有 text），
    shared_refs 保存更完整的那一份，两者共用同一份原文、不丢信息。
    """
    counts: Counter = Counter()
    best: dict[str, dict] = {}

    def observe(obj):
        k = _ref_key(obj)
        if not k:
            return
        counts[k] += 1
        cur = best.get(k)
        # 优先保留字段更全的（如带 prev/next 的 evidence 版本）
        if cur is None or len(obj) > len(cur):
            best[k] = dict(obj)

    for c in candidates:
        observe(c.get("evidence"))
        for ct in c.get("cited") or []:
            observe(ct)

    shared = {k: best[k] for k, n in counts.items() if n >= 2}
    if not shared:
        return candidates, {}

    def shrink(obj):
        k = _ref_key(obj)
        if not k or k not in shared:
            return obj
        stub = {"ref": k}
        if obj.get("kind"):
            stub["kind"] = obj["kind"]
        if obj.get("pid"):
            stub["pid"] = obj["pid"]
        elif obj.get("tid"):
            stub["tid"] = obj["tid"]
        return stub

    new_cands = []
    for c in candidates:
        nc = dict(c)
        if "evidence" in nc:
            nc["evidence"] = shrink(nc["evidence"])
        if isinstance(nc.get("cited"), list):
            nc["cited"] = [shrink(ct) for ct in nc["cited"]]
        new_cands.append(nc)
    return new_cands, shared


def expand_batch_refs(batch_data: dict) -> list[dict]:
    """读 batchNN.json 时还原 shared_refs，下游（仲裁包 / S6 打包）无需关心是否去过重。"""
    if not isinstance(batch_data, dict):
        return []
    shared = batch_data.get("shared_refs") or {}
    cands = batch_data.get("candidates") or []
    if not shared:
        return cands

    def resolve(obj):
        if isinstance(obj, dict) and obj.get("ref") and obj["ref"] in shared:
            return dict(shared[obj["ref"]])
        return obj

    out = []
    for c in cands:
        if not isinstance(c, dict):
            continue
        nc = dict(c)
        if "evidence" in nc:
            nc["evidence"] = resolve(nc["evidence"])
        if isinstance(nc.get("cited"), list):
            nc["cited"] = [resolve(ct) for ct in nc["cited"]]
        out.append(nc)
    return out
