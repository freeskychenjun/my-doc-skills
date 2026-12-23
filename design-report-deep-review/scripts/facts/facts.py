# -*- coding: utf-8 -*-
"""事实卡 v2：按 packages/<pkg>/fact_fields.json 从正文段落与表格回扫指标值。

- numeric 字段：按字段目标单位用 evidence/numeric_units.py 的系数换算（不再逐字段复制换算表），按精度容差聚类；
- text 字段（项目身份）：原文短语聚类，只作信息卡；
- mentions 字段（水文成果）：多值罗列（重现期/洪峰/洪量/径流深/排涝模数/设计水位），不做冲突裁决；
- --candidates：两遍模型候选入口（{field,loc,quote,value,unit}），可一次给 pass1/pass2 两个 JSON；
  仅当 loc 存在、quote 逐字在原文、value 出现在 quote 中才采纳（source=model_candidate_confirmed）。
  两遍取并集，但同字段/同定位/同值的证据只计一次（含确定性正则已抽到的同一处），避免放大
  mention_count 或多数派；逐条审计写 fact_candidate_log.json（accepted/appended/reason/file/pass）。

用法:
  python scripts/facts/facts.py --extract _run/<slug>/extract --pkg hydro [--out _run/<slug>/facts] [--candidates pass1.json pass2.json]
"""
import argparse
import json
import re
import sys
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parents[2]
EVIDENCE_DIR = SKILL_ROOT / "scripts" / "evidence"
if str(EVIDENCE_DIR) not in sys.path:
    sys.path.insert(0, str(EVIDENCE_DIR))
try:
    from numeric_units import convert as unit_convert
except Exception:  # pragma: no cover
    unit_convert = None


def norm(s):
    return re.sub(r"\s+", "", (s or "").replace("\u3000", ""))


def dec_places(rawnum):
    rawnum = str(rawnum).strip()
    return len(rawnum.split(".")[1]) if "." in rawnum else 0


def same_value(a, b, tol=1e-9):
    """按两者中较粗的小数位判定修约一致。"""
    da, db = dec_places(a[0]), dec_places(b[0])
    dp = min(da, db)
    return abs(float(a[1]) - float(b[1])) <= 0.5 * (10 ** (-dp)) + tol


def cluster_mentions(mentions):
    """mentions: list of dict with 'rawnum','nvalue'. Returns clusters list."""
    items = []
    for m in mentions:
        items.append((str(m["rawnum"]), float(m["nvalue"]), m))
    items.sort(key=lambda t: (t[1], -dec_places(t[0])))
    clusters = []
    for raw, v, m in items:
        placed = False
        for c in clusters:
            if same_value((c["rep_raw"], c["rep_value"]), (raw, v)):
                c["mentions"].append(m)
                placed = True
                break
        if not placed:
            clusters.append({"rep_raw": raw, "rep_value": v, "mentions": [m]})
    return clusters


def pick_table_cols(table, hint):
    caption = table.get("caption") or ""
    if hint not in norm(caption):
        return None
    return caption


# ---- 水库对象绑定（object_bind）：多水库报告里把特征值归到各自水库，不把别的水库的值池进同一张卡。
# 归到哪个对象看段落/章节的主语：段落里先点名的是 {area} 就归它，先点名别的 X水库/X电站 就不是；
# 段落没点名时看 section 路径（如“水库调度规程 / 七星水库 / 防洪调度”）。
# 仅当 --area 在本报告正文里出现时才启用过滤；否则沿用旧行为（默认“两湖”对水库报告不误筛）。
_OBJ_TOKEN_RE = re.compile(r"(?<![\u4e00-\u9fa5])([\u4e00-\u9fa5]{2,3})(?:水库|水电站|电站|大坝)")
_OBJ_SUFFIX_RE = re.compile(r"(?:水库工程|水库|水电站|电站|大坝|枢纽)$")
_OBJ_GENERIC_RE = re.compile(
    r"老旧|病险|中小型|小型|中型|大型|梯级|水库|水电站|电站|大坝|枢纽|部分|全部|各个|所有|各类|"
    r"相关|主要|重要|一般|其他|另外|以上|以下|控制|附近|周边|下游|上游|干流|支流|流域|渠道|坝后|"
    r"调节|保障|利用|联合|承接|收集|施工|分析|评估|提高|全面|根据|由于|考虑|情况|时候|以及|"
    r"一旦|加强|包括|参数|落实|结合|开展|增设|目前|保证|承担|确保|距离|满足|完善|守牢|进行|"
    r"采取|要求|涉及|位于|存在|达到|超过|低于|高于|属于|成为|作为|具有|设有|建有|均为|共计|合计|"
    r"一是|二是|三是|四是|五是|六是|七是|八是|九是|十是|水情|工情|雨情|险情|汛情|灾情|该|此|这|两|各|每|全|某|本|其|座")


def _obj_base(name):
    return _OBJ_SUFFIX_RE.sub("", norm(str(name or "")))


def _same_object(a, b):
    x, y = _obj_base(a), _obj_base(b)
    return bool(x) and bool(y) and (x == y or x in y or y in x)


def _object_token_inventory(doc):
    """别的对象的已知名字池：全文出现 >=2 次，或出现在段首（段首是点名的对象）。
    只出现一次、又在句中的“X大坝”（如实测里的“月进行大坝”“保证大坝”“承担水库”）多是动词+通用名词，不是对象名。"""
    counts = {}
    starts = set()
    for p in doc.get("paragraphs", []):
        text = p.get("text") or ""
        for m in _OBJ_TOKEN_RE.finditer(text):
            tok = m.group(0)
            if _OBJ_GENERIC_RE.search(_obj_base(tok)):
                continue
            counts[tok] = counts.get(tok, 0) + 1
            if re.fullmatch(r"[\s\d（）()一二三四五六七八九十、.）]*", text[:m.start()]):
                starts.add(tok)
    return {tok for tok, n in counts.items() if n >= 2} | starts


def _other_object_hits(text, area, inventory):
    """段落里“另一个对象”的起始位置（只认已知对象名，过滤通用词如“中型水库”“该水库”）。"""
    out = []
    for m in _OBJ_TOKEN_RE.finditer(text or ""):
        tok = m.group(0)
        if tok not in inventory:
            continue
        if _same_object(tok, area) or (area and _obj_base(area) and _obj_base(area) in tok):
            continue
        if _OBJ_GENERIC_RE.search(_obj_base(tok)):
            continue
        out.append(m.start())
    return out


def _area_present(doc, area):
    return bool(area) and any(area in (p.get("text") or "") for p in doc.get("paragraphs", []))


def _obj_scope_ok(p, area, area_active, inventory):
    """object_bind 字段：该段落里的取值是否属于 {area}。"""
    if not area_active:
        return True
    text = p.get("text") or ""
    sec = p.get("section") or ""
    apos = [m.start() for m in re.finditer(re.escape(area), text)]
    if apos:
        opos = _other_object_hits(text, area, inventory)
        return (not opos) or min(apos) < min(opos)
    if area in sec:
        return True
    if _other_object_hits(sec, area, inventory):
        return False
    return not _other_object_hits(text, area, inventory)


def _numeric_or_none(text):
    try:
        return float(str(text).replace(",", ""))
    except Exception:
        return None


# 约数限定：取值是“近60万亩”“约105.3km2”这类概括说法。约数只当证据，不作为改数依据
# （瓦埠湖：“耕地面积近60万亩”与“保护耕地57万亩”并不矛盾，不能据多数派把 57 改成 60）。
APPROX_WORDS = {"近", "约", "约为", "约有", "约达", "大约", "共约", "近约"}


def load_spec(pkg="hydro"):
    """读取 fact_fields.json；pkg 可为逗号分隔的多个包，字段按顺序合并成一份规格。"""
    pkgs = [x.strip() for x in str(pkg).split(",") if x.strip()] or ["hydro"]
    specs = []
    for name in pkgs:
        p = SKILL_ROOT / "packages" / name / "fact_fields.json"
        if p.exists():
            specs.append(json.loads(p.read_text(encoding="utf-8")))
    if not specs:
        return None
    merged = dict(specs[0])
    merged["fields"] = [f for s in specs for f in s["fields"]]
    merged["package"] = ",".join(pkgs)
    return merged


def extract_mentions(doc, spec):
    fields = spec["fields"]
    # 事实卡绑定具名对象：scope_include 里的 {area} 由运行时的 --area 给出（默认“两湖”，即安徽样例）。
    # 不能用“涝区”这类泛词代替——安徽实测会把各排片、各水位带的耕地都抽进同一张卡，真信号被淹没。
    area = str(spec.get("_area") or "两湖")
    area_active = _area_present(doc, area)
    obj_inventory = _object_token_inventory(doc) if area_active else set()
    obj_scope_cache = {}
    mentions = {f["key"]: [] for f in fields}
    for f in fields:
        key = f["key"]
        mode = f.get("mode", "numeric")
        target_unit = f.get("unit", "")
        obj_bind = bool(f.get("object_bind"))
        for pat in f.get("patterns", []):
            rx = re.compile(pat)
            for p in doc.get("paragraphs", []):
                text = p.get("text") or ""
                if not text.strip():
                    continue
                scope = [x.replace("{area}", re.escape(area)) for x in (f.get("scope_include") or [])]
                if scope and not any(re.search(x, text) for x in scope):
                    continue
                if f.get("scope_exclude") and any(re.search(x, text) for x in f["scope_exclude"]):
                    continue
                if f.get("require_context") and not any(c in text for c in f["require_context"]):
                    continue
                if obj_bind:
                    ok = obj_scope_cache.get(p.get("pid"))
                    if ok is None:
                        ok = _obj_scope_ok(p, area, area_active, obj_inventory)
                        obj_scope_cache[p.get("pid")] = ok
                    if not ok:
                        continue
                for mm in rx.finditer(text):
                    gd = mm.groupdict()
                    if mode == "text":
                        v = gd.get("t") or gd.get("v")
                        if not v or not str(v).strip():
                            continue
                        grp = "t" if gd.get("t") is not None else "v"
                        if any(x in str(v) for x in f.get("value_exclude", [])):
                            continue
                        start, end = mm.start(grp), mm.end(grp)
                        mentions[key].append({
                            "loc": p["pid"], "ix": p.get("ix"), "kind": p.get("kind"),
                            "raw": str(v).strip(), "rawnum": None, "unit": "",
                            "nvalue": None, "value": str(v).strip(), "mode": "text",
                            "source": "paragraph", "text": mm.group(0),
                            "snippet": text[max(0, start - 22):min(len(text), end + 22)],
                        })
                        continue
                    v = gd.get("v")
                    if v is None or not str(v).strip():
                        continue
                    near = f.get("near_exclude") or []
                    near_win = int(f.get("near_window", 24))
                    # 子口径：匹配点前面紧挨着“高程以下/其中/圩内”这类分项标记，说明是对象的某个分项而不是总量
                    # （瓦埠湖 P0403：“25.0m以下耕地面积为48.7万亩，其中20.0m以下分布耕地3.1万亩”）。
                    if near and any(re.search(x, text[max(0, mm.start() - near_win):mm.start()]) for x in near):
                        continue
                    ug = gd.get("u")
                    u = (ug or target_unit or "").strip()
                    start, end = mm.start("v"), (mm.end("u") if ug else mm.end("v"))
                    snippet = text[max(0, start - 22):min(len(text), end + 22)]
                    if mode == "mentions":
                        # 多值水文成果：保留原文写法（可能是“5～10年一遇”这类范围串），不聚成单一对错
                        mentions[key].append({
                            "loc": p["pid"], "ix": p.get("ix"), "kind": p.get("kind"),
                            "raw": text[start:end], "rawnum": str(v).strip(), "unit": u,
                            "nvalue": None, "value": str(v).strip(), "mode": "mentions",
                            "source": "paragraph", "text": mm.group(0), "snippet": snippet,
                        })
                        continue
                    # numeric
                    num = _numeric_or_none(v)
                    if num is None:
                        continue
                    try:
                        nv = unit_convert(num, u, target_unit) if unit_convert else (num if u == target_unit else None)
                    except Exception:
                        continue
                    if nv is None:
                        continue
                    mention = {
                        "loc": p["pid"], "ix": p.get("ix"), "kind": p.get("kind"),
                        "raw": text[start:end], "rawnum": str(v).strip(), "unit": u,
                        "nvalue": round(float(nv), 8), "value": num, "mode": "numeric",
                        "source": "paragraph", "text": mm.group(0), "snippet": snippet,
                    }
                    if str(gd.get("q") or "") in APPROX_WORDS:     # 只在约数时写这个键，其余提及的结构不变
                        mention["approx"] = True
                    mentions[key].append(mention)
        # table rules（只服务 numeric 字段；表内数值已按字段目标单位解读）
        if mode == "numeric":
            for tr in f.get("table_rules", []):
                for t in doc.get("tables", []):
                    caption = t.get("caption") or ""
                    if tr["caption_hint"] not in norm(caption):
                        continue
                    grid = t.get("grid") or []
                    if not grid:
                        continue
                    ncol = max(len(r) for r in grid)
                    hdr_rows = grid[:2]
                    headers = []
                    for ci in range(ncol):
                        parts = [str(r[ci]) for r in hdr_rows if ci < len(r) and r[ci] not in (None, "")]
                        headers.append(re.sub(r"\s+", "", "".join(parts)))
                    col_idxs = [ci for ci, h in enumerate(headers) if re.search(tr["col_match"], h)]
                    if not col_idxs:
                        for ci in range(ncol):
                            for r in hdr_rows:
                                if ci < len(r) and r[ci] is not None and re.search(tr["col_match"], norm(str(r[ci]))):
                                    col_idxs.append(ci)
                                    break
                    row_idx = None
                    for ri, row in enumerate(grid):
                        cells = [norm(str(c)) if c is not None else "" for c in row[:3]]
                        if any(re.match(tr["row_match"], c) for c in cells):
                            row_idx = ri
                            break
                    if row_idx is None:
                        continue
                    for ci in col_idxs:
                        if ci >= len(grid[row_idx]):
                            continue
                        cell = grid[row_idx][ci]
                        if cell is None or not re.search(r"\d", str(cell)):
                            continue
                        raw = str(cell).strip()
                        mnum = re.search(r"-?\d+(?:\.\d+)?", raw)
                        if not mnum:
                            continue
                        v = mnum.group(0)
                        nv = float(v)
                        rowlabel = "/".join([str(c) for c in grid[row_idx] if c not in (None, "")])
                        mentions[key].append({
                            "loc": t["tid"], "raw": raw, "rawnum": v, "unit": target_unit,
                            "nvalue": round(nv, 8), "value": float(v), "mode": "numeric",
                            "source": "table", "row": row_idx, "col": ci,
                            "rowlabel": rowlabel, "colheader": headers[ci] if ci < len(headers) else "",
                            "caption": caption,
                            "snippet": f"{caption} / {rowlabel} / {headers[ci] if ci < len(headers) else ''} = {raw}",
                        })
    return mentions


def _info_fact(ms, f, fact):
    """text / mentions 模式的只展现事实（不做单值对错裁决）。"""
    mode = f.get("mode", "text")
    groups = {}
    for m in ms:
        k = (norm(str(m.get("value"))), str(m.get("unit", "")))
        g = groups.setdefault(k, {"value": m.get("value"), "raw": str(m.get("value")),
                                  "unit": m.get("unit", ""), "count": 0, "mentions": []})
        g["count"] += 1
        g["mentions"].append(m)
    clusters = sorted(groups.values(), key=lambda c: (-c["count"], str(c["raw"])))
    top = clusters[0]
    fact["value"] = top["value"]
    fact["status"] = "identity" if mode == "text" else "reference_multi"
    fact["conf"] = 0.5
    fact["adopted"] = False
    fact["mention_count"] = len(ms)
    fact["distinct"] = len(clusters)
    fact["clusters"] = []
    for c in clusters:
        locs = sorted({str(m["loc"]) for m in c["mentions"]})
        fact["clusters"].append({"value": c["value"], "raw": c["raw"], "unit": c["unit"],
                                 "count": c["count"], "locs": locs,
                                 "alls": [{"loc": m["loc"], "raw": m["raw"]} for m in c["mentions"]]})
    fact["mentions"] = sorted(ms, key=lambda m: str(m["loc"]))
    return fact


def build_facts(mentions_by_key, spec):
    facts, conflicts = [], []
    for f in spec["fields"]:
        key = f["key"]
        mode = f.get("mode", "numeric")
        ms = mentions_by_key.get(key, [])
        fact = {"key": key, "layer": f.get("layer", ""), "unit": f.get("unit", ""),
                "mode": mode, "aliases": f.get("aliases", []),
                "policy": f.get("policy", "comment_on_conflict"),
                "value": None, "conf": 0.0, "status": "no_mention",
                "mentions": [], "clusters": []}
        if not ms:
            facts.append(fact)
            continue
        if mode in ("text", "mentions"):
            facts.append(_info_fact(ms, f, fact))
            continue
        clusters = cluster_mentions(ms)
        for c in clusters:
            c["count"] = len(c["mentions"])
            c["value"] = c["rep_value"]
            c["raw"] = c["rep_raw"]
        clusters.sort(key=lambda c: (-c["count"], -dec_places(c["rep_raw"]), c["rep_value"]))
        top = clusters[0]
        total = len(ms)
        has_majority = len(clusters) > 1 and top["count"] >= 2 and top["count"] * 2 > total
        if len(clusters) == 1:
            status = "consistent" if total >= 2 else "single"
            conf = 0.99 if total >= 2 else 0.85
        elif has_majority:
            status = "conflict_majority"
            conf = 0.93
        else:
            status = "conflict_tie"
            conf = 0.5
        fact["value"] = top["value"]
        fact["status"] = status
        fact["conf"] = conf
        fact["adopted"] = len(clusters) == 1 or has_majority
        fact["mention_count"] = total
        for c in clusters:
            c["locs"] = sorted({str(m["loc"]) for m in c["mentions"]})
            c["alls"] = [{"loc": m["loc"], "raw": m["raw"]} for m in c["mentions"]]
        fact["clusters"] = [{"value": c["value"], "raw": c["rep_raw"], "count": c["count"],
                             "locs": c["locs"], "alls": c["alls"],
                             **({"approx": sum(1 for m in c["mentions"] if m.get("approx"))}
                                if any(m.get("approx") for m in c["mentions"]) else {})}
                            for c in clusters]
        if ms and all(m.get("approx") for m in ms):
            fact["approx_only"] = True       # 全部提及都是约数：事实卡的值只是量级，不能当精确值用
        for c in clusters:
            role = "majority" if (c is top and (len(clusters) == 1 or has_majority)) else ("minority" if len(clusters) > 1 else "only")
            if len(clusters) > 1 and c is not top:
                role = "minority"
            for m in c["mentions"]:
                mm = dict(m)
                mm["role"] = role
                fact["mentions"].append(mm)
        fact["mentions"].sort(key=lambda m: str(m["loc"]))
        facts.append(fact)
        if len(clusters) > 1 and f.get("policy") != "info":
            conflict = {"key": key, "unit": f.get("unit", ""), "policy": f.get("policy", "comment_on_conflict"),
                        "status": status, "has_majority": has_majority,
                        "majority_value": top["value"] if has_majority else None,
                        "majority_count": top["count"] if has_majority else None,
                        "total": total, "clusters": fact["clusters"],
                        "summary": f"{key}出现{len(clusters)}种取值：" + "；".join(
                            f"{c['raw']}{f.get('unit', '')}（{c['count']}处：{'、'.join(c['locs'])}）" for c in clusters)}
            conflicts.append(conflict)
    return facts, conflicts


def _norm_text(x):
    return re.sub(r"\s+", "", str(x if x is not None else ""))


def _same_field_value(mentions, key, base):
    """候选并集去重：同字段、同定位、同值（数值按目标单位归一）才视为同一处证据。

    两遍模型往往会命中同一句；确定性正则也可能已抽到同一处。直接 append 会凭空
    放大 mention_count / 多数派计数，所以只并集新增证据，重复项在日志里记
    confirmed_already_present（已回扫确认，不重复计入）。
    """
    for m in mentions.get(key) or []:
        if m.get("loc") != base.get("loc"):
            continue
        if base.get("mode") == "numeric":
            a = m.get("nvalue", m.get("value"))
            try:
                a, b = float(a), float(base.get("nvalue"))
                if abs(a - b) <= 1e-7 * max(1.0, abs(b)):
                    return True
            except (TypeError, ValueError):
                pass
        else:
            mv = m.get("value")
            if mv is None:
                mv = m.get("raw")
            if _norm_text(mv) == _norm_text(base.get("value")):
                return True
    return False


def add_candidates(doc, spec, mentions, paths):
    """两遍模型候选回扫：逐字验证 loc/quote/value，取并集并去重后再采纳。

    ``paths`` 可为一个路径或两个（pass1/pass2）路径。返回逐条日志：
    accepted=True/appended=True 表示回扫通过并新增一条证据；accepted=True/
    appended=False 表示回扫通过但该处证据已存在（确定性抽取或另一遍已给出）。
    """
    if isinstance(paths, (str, Path)):
        paths = [paths]
    log = []
    fields_by_key = {f["key"]: f for f in spec["fields"]}
    ps = {p.get("pid"): p for p in doc.get("paragraphs", [])}
    for path in paths:
        path = Path(path)
        raw = json.loads(path.read_text(encoding="utf-8"))
        items = raw.get("candidates") if isinstance(raw, dict) else raw
        stem = path.stem.lower()
        pass_label = "pass1" if "pass1" in stem else ("pass2" if "pass2" in stem else "candidates")
        for i, c in enumerate(items or []):
            key = c.get("field") or c.get("key")
            loc = c.get("loc") or c.get("pid")
            quote = c.get("quote") or ""
            val = c.get("value")
            u = c.get("unit") or ""
            rec = {"file": path.name, "pass": pass_label, "index": i, "field": key,
                   "loc": loc, "quote": quote, "value": val, "unit": u,
                   "accepted": False, "appended": False, "reason": ""}
            f = fields_by_key.get(key)
            if not f:
                rec["reason"] = "unknown_field"
                log.append(rec); continue
            p = ps.get(loc)
            if not p:
                rec["reason"] = "loc_not_found"
                log.append(rec); continue
            text = p.get("text") or ""
            if not quote or quote not in text:
                rec["reason"] = "quote_not_found"
                log.append(rec); continue
            if val is None or str(val) not in quote:
                rec["reason"] = "value_not_in_quote"
                log.append(rec); continue
            mode = f.get("mode", "numeric")
            target_unit = f.get("unit", "")
            base = {"loc": loc, "ix": p.get("ix"), "kind": p.get("kind"), "raw": str(val),
                    "rawnum": str(val), "unit": u or target_unit, "source": "model_candidate_confirmed",
                    "text": quote, "snippet": quote[:240], "candidate": True}
            if mode in ("text", "mentions"):
                base.update(value=str(val), nvalue=None, mode=mode)
            else:
                num = _numeric_or_none(val)
                if num is None:
                    rec["reason"] = "value_not_numeric"
                    log.append(rec); continue
                try:
                    nv = unit_convert(num, u or target_unit, target_unit)
                except Exception as e:
                    rec["reason"] = "unit_invalid: " + str(e)
                    log.append(rec); continue
                base.update(value=num, nvalue=round(nv, 8), unit=u or target_unit, mode="numeric")
            rec["accepted"] = True
            if _same_field_value(mentions, key, base):
                # 可能是确定性正则已抽到，也可能是 pass2 与 pass1 命中同一处。
                rec["reason"] = "confirmed_already_present"
                log.append(rec); continue
            mentions.setdefault(key, []).append(base)
            rec["appended"] = True
            rec["reason"] = "confirmed_by_rescan"
            log.append(rec)
    return log


def write_md(facts, conflicts, path):
    lines = ["# 事实卡（fact card）", "",
             "| 层级 | 指标 | 值/高频写法 | 单位 | 状态 | 出现 | 高频写法 / 依据位置 |",
             "|---|---|---|---|---|---|---|"]
    for f in facts:
        if f.get("mode") in ("text", "mentions") and f.get("clusters"):
            # 信息卡只列高频写法，不选取唯一“正确值”
            val = "；".join(f"{c.get('raw')}×{c.get('count')}" for c in f["clusters"][:3])
            if len(f["clusters"]) > 3:
                val += " 等"
            locs = f"共{f.get('distinct')}种写法/{f.get('mention_count',0)}处，原文位置见 facts.json"
        else:
            locs = "、".join(str(m["loc"]) for m in f["mentions"][:12]) or "—"
            if len(f["mentions"]) > 12:
                locs += f" 等{len(f['mentions'])}处"
            val = f["value"] if f["value"] is not None else "—"
            if f.get("approx_only"):
                val = f"约{val}"
        lines.append(f"| {f.get('layer','')} | {f['key']} | {val} | {f['unit']} | {f['status']} | {f.get('mention_count',0)} | {locs} |")
    lines.append("")
    lines.append("> 项目身份（identity）与水文成果（reference_multi）是原文信息卡，只罗列证据、不裁决对错；数值规模参数才参与冲突/修订判定。")
    lines.append("")
    if conflicts:
        lines.append("## 冲突明细")
        for c in conflicts:
            lines.append(f"- **{c['key']}**（{c['status']}）：{c['summary']}")
    else:
        lines.append("未发现事实冲突。")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--extract", required=True, help="extract 目录（含 doc.json）")
    ap.add_argument("--pkg", default="hydro", help="检查包，可逗号分隔合并多包字段（如 hydro,reservoir）")
    ap.add_argument("--fields", default="")
    ap.add_argument("--area", default="两湖",
                    help="事实卡绑定的对象名，替换字段作用域里的 {area}（默认“两湖”即安徽样例；如 --area 瓦埠湖）")
    ap.add_argument("--out", default="")
    ap.add_argument("--candidates", nargs="+", action="extend", default=[],
                    help="两遍模型候选 JSON，可给多个文件（--candidates pass1.json pass2.json）；"
                         "每条 field/loc/quote/value/unit，必须逐字回扫命中才并入")
    a = ap.parse_args()
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    ext = Path(a.extract)
    doc = json.loads((ext / "doc.json").read_text(encoding="utf-8"))
    if a.fields:
        spec = json.loads(Path(a.fields).read_text(encoding="utf-8"))
        spec["_area"] = a.area
    else:
        spec = load_spec(a.pkg)
        if spec is None:
            ap.error(f"找不到检查包的字段规格: {a.pkg}")
        spec["_area"] = a.area
    out = Path(a.out) if a.out else ext.parent / "facts"
    out.mkdir(parents=True, exist_ok=True)
    mentions = extract_mentions(doc, spec)
    cand_log = []
    if a.candidates:
        for cand_path in a.candidates:
            cand_log.extend(add_candidates(doc, spec, mentions, cand_path))
        (out / "fact_candidate_log.json").write_text(
            json.dumps(cand_log, ensure_ascii=False, indent=1), encoding="utf-8")
    facts, conflicts = build_facts(mentions, spec)
    (out / "facts.json").write_text(json.dumps(facts, ensure_ascii=False, indent=1), encoding="utf-8")
    (out / "fact_conflicts.json").write_text(json.dumps(conflicts, ensure_ascii=False, indent=1), encoding="utf-8")
    write_md(facts, conflicts, out / "facts.md")
    print(f"facts={len(facts)} conflicts={len(conflicts)} -> {out}")
    for f in facts:
        print(f"  [{f.get('layer','')}] {f['key']}: value={f['value']} {f['unit']} status={f['status']} mentions={f.get('mention_count',0)}")
    for c in conflicts:
        print("  CONFLICT", c["summary"][:300])
    if a.candidates:
        acc = sum(1 for x in cand_log if x["accepted"])
        added = sum(1 for x in cand_log if x.get("appended"))
        print(f"  candidates: {acc}/{len(cand_log)} confirmed, {added} new evidence appended "
              f"(files={len(a.candidates)}; see fact_candidate_log.json)")


if __name__ == "__main__":
    main()
