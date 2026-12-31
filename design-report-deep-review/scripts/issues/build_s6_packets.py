# -*- coding: utf-8 -*-
"""build_s6_packets.py — 为 S6 查证生成证据包（2026-12-19 溪山实测新增）。

汇总 S5 两遍判定与仲裁结果，取最终决定为 keep/downgrade 的候选，连同原文证据打包成批次。

证据包与 S5 同一思路：模型只读一个文件、只写一个文件。除定位处原文外，还把 detail / suggest 里
引用到的每个段落（P####）和表格（T### 或“表 4.3.3”）的原文一并打包为 `cited`，查证者不必自己
逐条回查 doc.json。

用法:
  python scripts/issues/build_s6_packets.py --run _run/xishan [--batch-size 24] [--min-confidence 0.7]
                                              [--max-bytes 112640] [--incremental]
输入: <run>/tasks/out/S5-*.json、<run>/tasks/s5_packets/batch*.json
输出: <run>/tasks/s6_packets/batchNN.json、index.json

2026-12-23：--incremental 保留已有批次、只为还没打包的候选追加新批（派单板流水用：某一批两遍投齐、定了的
候选就进 S6，不等全部 S5 交齐）；批的字节数到了 --max-bytes 也收批。collect_items 供派单板直接调用。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import semantic_collect as sc  # noqa: E402
from build_s5_arbitration import needs_arbitration  # noqa: E402
from build_s5_packets import _chunk, _para_evidence, _table_evidence  # noqa: E402
from packet_helpers import (  # noqa: E402
    CITED_MAX,
    PID_RE,
    TID_RE,
    TNUM_RE,
    cited_evidence,
    cited_refs,
    dedupe_batch_refs,
    expand_batch_refs,
    prefetch_missing_search,
    prefetch_refs,
)

S6_MAX_BYTES = 110 * 1024   # 一批证据包的字节数上限（到了就收批，见 build_s5_packets._chunk）

# 必须走 S6 查证的外部依据 / 计算复核 / 全文缺失信号
_S6_EXTERNAL_RE = re.compile(
    r"(?<![A-Za-z])(?:GB|SL|DL|NB|JTG|JTS|CJJ|DB|TB)(?:/[TZ])?\s*\d|"
    r"办防函|规范|规程|导则|技术要求|强条|强制性条文|法规|条例|管理规定|P-?[ⅢI3]|适线|复算"
)
_S6_MISSING_RE = re.compile(r"全文未|全篇未|未给出|未提供|未提及|未见|缺项|缺失|漏列|遗漏|未附|未列")
_S6_EXTERNAL_REQ_PREFIXES = ("ds_", "law_", "mp_", "ci_", "calc_")
_S6_LOCAL_REQS = {"gram_001", "gram_002", "gram_003", "gram_004", "gram_007", "std_002"}


def needs_s6(item: dict, s5_pkt: dict | None = None) -> tuple[bool, str]:
    """判定已过 S5 两遍确认的候选是否需要再进 S6 查证（2026大纲实测：84.5% 为文内互证条目，S6 310/310 零拦截）。
    保留 S6：A 级重大问题、涉及外部标准/法规/计算复核、全文缺失类、引文在 S5 窗口之外、或单点无互证条目；
    跳过 S6：非 A 级且文内双端原文（或局部语法/体例）已在 S5 两遍核实过的纯内部条目。"""
    s5_pkt = s5_pkt or {}
    sev = str(item.get("sev") or s5_pkt.get("sev") or "").upper()
    if sev == "A":
        return True, "sev_A"
    req = str(item.get("req") or s5_pkt.get("req") or "").strip().lower()
    detail = str(item.get("detail") or "")
    suggest = str(item.get("suggest") or "")
    if item.get("refs_hits") or req.startswith(_S6_EXTERNAL_REQ_PREFIXES) or _S6_EXTERNAL_RE.search(f"{detail}\n{suggest}"):
        return True, "external_std_or_calc"
    if item.get("search_preview") or _S6_MISSING_RE.search(detail):
        return True, "missing_claim"
    if s5_pkt.get("quote_outside_evidence"):
        return True, "quote_outside_evidence"
    locs = item.get("loc") or []
    cited = item.get("cited") or []
    if len(locs) < 2 and len(cited) == 0 and req not in _S6_LOCAL_REQS:
        return True, "single_loc_uncited"
    return False, "internal_verified"


def load(p, default=None):
    try:
        return json.loads(Path(p).read_text(encoding='utf-8-sig'))
    except Exception:
        return default


def _cited_refs(doc, text, exclude):
    return cited_refs(doc, text, exclude)


def _cited_evidence(doc, docidx, detail, suggest, loc0):
    return cited_evidence(doc, docidx, detail, suggest, {loc0}, _para_evidence, _table_evidence)


def collect_items(run: Path, min_confidence: float = 0.0, only=None, files=None,
                  skip_internal: bool = True, return_internal: bool = False):
    """两遍一致或经仲裁（以及非 A 级 keep/downgrade 保守降级）、最终决定为 keep/downgrade 的候选，连同证据。
    返回 (items, unresolved, low_conf)；return_internal=True 时返回 4 元组追加 skipped_internal。
    两遍票数不够、或两遍不一致且需仲裁却还没仲裁的，都在 unresolved 里。
    files 给了只读这些 S5／仲裁产出（派单板只交已交卷的：没交卷的 worker 还在整体重写输出文件）。"""
    only = {k for k in (only or []) if k}
    out_dir = run / 'tasks' / 'out'
    paths = ([Path(f) if Path(f).is_absolute() else run / f for f in files] if files
             else sorted(out_dir.glob('S5-*.json')))
    doc = sc.load(run / 'extract' / 'doc.json', {}) or {}
    docidx = sc.doc_index(doc)
    votes = defaultdict(list)
    for p in paths:
        if 'arbitration' in p.stem.lower() or 'arb' in p.stem.lower():
            continue
        for pname, lst in ((load(p, {}) or {}).get('passes') or {}).items():
            for e in lst or []:
                k = e.get('candidate_key')
                if k:
                    votes[k].append((str(e.get('decision') or '').lower(), str(e.get('reason') or '')))
    arb = {}
    # 仲裁结果可能分片写成多份（S5-arb-b01.json…）或合成一份 S5-arbitration.json，与回收器口径一致：全部读取
    for p in paths:
        data = load(p, {})
        if not isinstance(data, dict):
            continue
        for k in ("arbitration", "arbitrated", "final"):
            for e in (data.get(k) or []) if isinstance(data.get(k), list) else []:
                if isinstance(e, dict) and e.get('candidate_key'):
                    arb[e['candidate_key']] = (str(e.get('decision') or '').lower(), str(e.get('reason') or ''))
    packets = {}
    for p in sorted((run / 'tasks' / 's5_packets').glob('batch*.json')):
        for c in expand_batch_refs(load(p, {}) or {}):
            packets[c.get('candidate_key')] = c
    items, unresolved, low_conf, skipped_internal = [], [], [], []
    for k, vs in votes.items():
        c = packets.get(k)
        decs = {d for d, _ in vs}
        if k in arb:
            dec, reason = arb[k]
        elif len(vs) >= 2 and len(decs) == 1:
            dec, reason = vs[-1]
        elif len(vs) >= 2 and not needs_arbitration(decs, (c or {}).get('sev')):
            # 两遍均认定问题成立（仅 keep vs downgrade）且非 A 级：保守取 downgrade，直接进入后续阶段
            dec = 'downgrade'
            reason = next((r for d, r in reversed(vs) if d == 'downgrade' and r), vs[-1][1])
        else:
            unresolved.append(k)
            continue
        if dec not in ('keep', 'downgrade'):
            continue
        if only and k not in only:
            continue
        if not c:
            continue
        if float(c.get('confidence') or 0) < float(min_confidence):
            low_conf.append(k)      # 回收器会按同一阈值留在建议区，不必查证
            continue
        ev = c.get('evidence') or {}
        loc0 = (c.get('loc') or [''])[0]
        cited = c.get('cited') if 'cited' in c else _cited_evidence(doc, docidx, c.get('detail'), c.get('suggest'), loc0)
        refs_hits = c.get('refs_hits') if 'refs_hits' in c else prefetch_refs(f"{c.get('detail') or ''}\n{c.get('suggest') or ''}")
        search_prev = c.get('search_preview') if 'search_preview' in c else prefetch_missing_search(doc, c.get('detail') or '', c.get('quote') or '')
        item = {
            'candidate_key': k, 'loc': c.get('loc'), 'quote': c.get('quote'),
            'detail': c.get('detail'), 'suggest': c.get('suggest'),
            'sev': c.get('sev'), 'req': c.get('req') or '', 'req_name': c.get('req_name'),
            'confidence': c.get('confidence'),
            'evidence': ev,
            'cited': cited or [],
            's5': {'decision': dec, 'reason': reason},
        }
        if refs_hits:
            item['refs_hits'] = refs_hits
        if search_prev:
            item['search_preview'] = search_prev
        if skip_internal and not only:
            req_s6, _why = needs_s6(item, c)
            if not req_s6:
                skipped_internal.append(k)
                continue
        items.append(item)
    if return_internal:
        return items, unresolved, low_conf, skipped_internal
    return items, unresolved, low_conf


def build(run: Path, batch_size: int = 24, min_confidence: float = 0.0, only=None,
          max_bytes: int = S6_MAX_BYTES, incremental: bool = False, files=None, keep_tail: bool = True,
          skip_internal: bool = True):
    """keep_tail=False（派单板流水时用）：末尾不到半批的零头先不打包，同 build_s5_packets.build。"""
    items, unresolved, low_conf, skipped_internal = collect_items(
        run, min_confidence, only, files, skip_internal=skip_internal, return_internal=True)
    pdir = run / 'tasks' / 's6_packets'
    pdir.mkdir(parents=True, exist_ok=True)
    idx = load(pdir / 'index.json', {}) or {}
    old_batches = list(idx.get('batches') or []) if incremental else []
    if not incremental:
        for old in pdir.glob('batch*.json'):
            old.unlink()
    else:
        have = {k for b in old_batches for k in b.get('keys') or []}
        items = [x for x in items if x['candidate_key'] not in have]
        low_conf = sorted(set(low_conf) - have)
        unresolved = sorted(set(unresolved) - have)
        skipped_internal = sorted((set(idx.get('skipped_internal_verified') or []) | set(skipped_internal)) - have)
    batches = list(old_batches)
    chunks = _chunk(items, batch_size, max_bytes)
    held = 0
    if not keep_tail and len(chunks) > 1 and len(chunks[-1]) * 2 < batch_size:
        held = len(chunks.pop())
    for b, chunk in enumerate(chunks, len(old_batches) + 1):
        name = f'batch{b:02d}.json'
        slim_chunk, shared = dedupe_batch_refs(chunk)
        payload = {'batch': b, **({'shared_refs': shared} if shared else {}), 'candidates': slim_chunk}
        (pdir / name).write_text(json.dumps(payload, ensure_ascii=False, indent=1),
                                 encoding='utf-8')
        batches.append({'file': f'tasks/s6_packets/{name}', 'count': len(chunk),
                        'keys': [x['candidate_key'] for x in chunk]})
    index = {'schema': 'dr-dr/s6-packets@2', 'total': sum(x['count'] for x in batches), 'batch_size': batch_size,
             'max_bytes': max_bytes, 'min_confidence': min_confidence, 'batches': batches,
             'unresolved_conflicts': unresolved, 'skipped_low_confidence': low_conf,
             'skipped_internal_verified': skipped_internal, 'held_tail': held}
    (pdir / 'index.json').write_text(json.dumps(index, ensure_ascii=False, indent=1), encoding='utf-8')
    int_note = f'；文内互证跳过 S6 共 {len(skipped_internal)} 条' if skipped_internal else ''
    print(f'[build_s6_packets] 待查证 {index["total"]} 条 → {len(batches)} 批（每批 ≤{batch_size}'
          + (f' 且 ≤{max_bytes // 1024}KB' if max_bytes else '')
          + (f'；本次新增 {sum(x["count"] for x in batches[len(old_batches):])} 条' if incremental else '')
          + f'；两遍不一致且未仲裁 {len(unresolved)} 条；'
          f'置信度 < {min_confidence} 未打包 {len(low_conf)} 条{int_note}）')
    for b in batches[len(old_batches):]:
        print(f"   {b['file']}: {b['count']} 条")
    return index


def main():
    ap = argparse.ArgumentParser(description='为 S6 查证生成证据包')
    ap.add_argument('--run', required=True)
    ap.add_argument('--batch-size', type=int, default=24)
    ap.add_argument('--min-confidence', type=float, default=0.0,
                    help='低于该置信度的候选不打包（回收器同样会按阈值留在建议区）')
    ap.add_argument('--max-bytes', type=int, default=S6_MAX_BYTES, help='一批的字节数上限（0 表示不限）')
    ap.add_argument('--incremental', action='store_true', help='保留已有批次，只为还没打包的候选追加新批')
    ap.add_argument('--only-keys', default='',
                    help='只为这些 candidate_key 打包（文本文件，每行一个）；用于仲裁后只查证新增条目')
    a = ap.parse_args()
    only = None
    if a.only_keys:
        only = [ln.strip() for ln in Path(a.only_keys).read_text(encoding='utf-8').splitlines() if ln.strip()]
    build(Path(a.run).resolve(), max(1, a.batch_size), max(0.0, a.min_confidence), only, max(0, a.max_bytes), a.incremental)
    return 0


if __name__ == '__main__':
    sys.exit(main())
