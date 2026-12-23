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
from build_s5_packets import _chunk, _para_evidence, _table_evidence  # noqa: E402
from doc_text import table_caption  # noqa: E402

PID_RE = re.compile(r'(?<![A-Za-z0-9])P(\d{1,4})(?!\d)')
TID_RE = re.compile(r'(?<![A-Za-z0-9])T(\d{1,4})(?!\d)')
TNUM_RE = re.compile(r'表\s*(\d+(?:\.\d+)+)')
CITED_MAX = 10          # 每条候选最多打包多少个被引用的段落/表格
S6_MAX_BYTES = 110 * 1024   # 一批证据包的字节数上限（到了就收批，见 build_s5_packets._chunk）


def load(p, default=None):
    try:
        return json.loads(Path(p).read_text(encoding='utf-8-sig'))
    except Exception:
        return default


def _cited_refs(doc, text, exclude):
    """从 detail/suggest 文本里找出被引用的段落号与表格号，返回 [('P', pid) | ('T', tid)]，去重保序。"""
    out, seen = [], set(exclude)
    for m in PID_RE.finditer(text or ''):
        pid = f'P{int(m.group(1)):04d}'
        if pid not in seen:
            seen.add(pid)
            out.append(('P', pid))
    tids = {str(t.get('tid')) for t in (doc.get('tables') or [])}
    for m in TID_RE.finditer(text or ''):
        tid = f'T{int(m.group(1)):03d}'
        if tid not in seen and tid in tids:
            seen.add(tid)
            out.append(('T', tid))
    # 按表号引用：同一张表跨页拆成多个表体时 caption_num 相同，全部带上（表题写在表格首行时以首行为准）
    nums = defaultdict(list)
    for t in (doc.get('tables') or []):
        num = table_caption(t)[1]
        if num:
            nums[num].append(t.get('tid'))
    for m in TNUM_RE.finditer(text or ''):
        num = m.group(1)
        hit = nums.get(num)
        if not hit:          # 表号可能带前缀（如 “表4.3.3  溪山水库…”），退化为前缀匹配且唯一时才认
            cands = {v for k, vs in nums.items() if k.startswith(num) for v in vs}
            hit = sorted(cands) if len(cands) == 1 else []
        for tid in hit:
            if tid not in seen:
                seen.add(tid)
                out.append(('T', tid))
    return out


def _cited_evidence(doc, docidx, detail, suggest, loc0):
    refs = _cited_refs(doc, f'{detail or ""}\n{suggest or ""}', {loc0})
    out = []
    for kind, ref in refs[:CITED_MAX]:
        if kind == 'P':
            ev = _para_evidence(doc, docidx, ref, None)
            if not ev.get('text') and ev.get('note') == '段落不存在':
                out.append({'pid': ref, 'note': '候选引用的段落号在文档中不存在'})
                continue
            out.append({'pid': ref, 'section': ev.get('section') or '', 'text': ev.get('text') or ''})
        else:
            ev = _table_evidence(doc, ref, None)
            out.append({'tid': ref, 'caption': ev.get('caption') or '', 'grid': ev.get('grid') or [],
                        **({'note': ev['note']} if ev.get('note') else {})})
    return out


def collect_items(run: Path, min_confidence: float = 0.0, only=None, files=None):
    """两遍一致或经仲裁、最终决定为 keep/downgrade 的候选，连同证据。
    返回 (items, unresolved, low_conf)。两遍票数不够、或两遍不一致又没仲裁的，都在 unresolved 里——
    流水时另一遍还没交的候选也在这里，等它交了下一次调用自然会出来。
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
        for c in (load(p, {}) or {}).get('candidates', []):
            packets[c.get('candidate_key')] = c
    items, unresolved, low_conf = [], [], []
    for k, vs in votes.items():
        if k in arb:
            dec, reason = arb[k]
        elif len(vs) >= 2 and len({d for d, _ in vs}) == 1:
            dec, reason = vs[-1]
        else:
            unresolved.append(k)
            continue
        if dec not in ('keep', 'downgrade'):
            continue
        if only and k not in only:
            continue
        c = packets.get(k)
        if not c:
            continue
        if float(c.get('confidence') or 0) < float(min_confidence):
            low_conf.append(k)      # 回收器会按同一阈值留在建议区，不必查证
            continue
        ev = c.get('evidence') or {}
        loc0 = (c.get('loc') or [''])[0]
        if ev.get('kind') == 'table':
            evidence_text = json.dumps(ev.get('grid') or [], ensure_ascii=False)
        else:
            evidence_text = ev.get('text') or ''
        items.append({
            'candidate_key': k, 'loc': c.get('loc'), 'quote': c.get('quote'),
            'detail': c.get('detail'), 'suggest': c.get('suggest'),
            'sev': c.get('sev'), 'req_name': c.get('req_name'), 'confidence': c.get('confidence'),
            'evidence_text': evidence_text,
            'evidence': ev,
            'cited': _cited_evidence(doc, docidx, c.get('detail'), c.get('suggest'), loc0),
            's5': {'decision': dec, 'reason': reason},
        })
    return items, unresolved, low_conf


def build(run: Path, batch_size: int = 24, min_confidence: float = 0.0, only=None,
          max_bytes: int = S6_MAX_BYTES, incremental: bool = False, files=None, keep_tail: bool = True):
    """keep_tail=False（派单板流水时用）：末尾不到半批的零头先不打包，同 build_s5_packets.build。"""
    items, unresolved, low_conf = collect_items(run, min_confidence, only, files)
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
    batches = list(old_batches)
    chunks = _chunk(items, batch_size, max_bytes)
    held = 0
    if not keep_tail and len(chunks) > 1 and len(chunks[-1]) * 2 < batch_size:
        held = len(chunks.pop())
    for b, chunk in enumerate(chunks, len(old_batches) + 1):
        name = f'batch{b:02d}.json'
        (pdir / name).write_text(json.dumps({'batch': b, 'candidates': chunk}, ensure_ascii=False, indent=1),
                                 encoding='utf-8')
        batches.append({'file': f'tasks/s6_packets/{name}', 'count': len(chunk),
                        'keys': [x['candidate_key'] for x in chunk]})
    index = {'schema': 'dr-dr/s6-packets@2', 'total': sum(x['count'] for x in batches), 'batch_size': batch_size,
             'max_bytes': max_bytes, 'min_confidence': min_confidence, 'batches': batches,
             'unresolved_conflicts': unresolved, 'skipped_low_confidence': low_conf, 'held_tail': held}
    (pdir / 'index.json').write_text(json.dumps(index, ensure_ascii=False, indent=1), encoding='utf-8')
    print(f'[build_s6_packets] 待查证 {index["total"]} 条 → {len(batches)} 批（每批 ≤{batch_size}'
          + (f' 且 ≤{max_bytes // 1024}KB' if max_bytes else '')
          + (f'；本次新增 {sum(x["count"] for x in batches[len(old_batches):])} 条' if incremental else '')
          + f'；两遍不一致且未仲裁 {len(unresolved)} 条；'
          f'置信度 < {min_confidence} 未打包 {len(low_conf)} 条')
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
