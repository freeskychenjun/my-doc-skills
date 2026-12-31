# -*- coding: utf-8 -*-
"""build_s5_packets.py — 为 S5 交叉验证生成证据包（2026-12-19 溪山实测新增）。

S5 复核要逐条回查原文；若让模型自己对每条候选去 doc.json / tables.json 定位，工具调用量极大
（128 条候选实测 40 多分钟无输出，且只在最后一次性写文件）。本脚本把“定位处的原文段落、
前后段、表格网格”预先打包成批次文件，S5 每批只读一个文件、只写一个文件。

用法:
  python scripts/issues/build_s5_packets.py --run _run/xishan [--batch-size 32] [--max-bytes 92160] [--incremental]
输入: <run>/tasks/out/S4-*.json（candidates；强条 results 按回收器口径转成候选）
输出: <run>/tasks/s5_packets/batchNN.json、index.json

2026-12-23：--incremental 保留已有批次、只为还没打包的候选追加新批（派单板流水用：S4 交一组就打一包，
S5 不必等全部 S4 交齐）；批的字节数到了 --max-bytes 也收批。collect_packets / existing_keys 供派单板直接调用。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import semantic_collect as sc  # noqa: E402
from doc_text import table_caption  # noqa: E402
from packet_helpers import (  # noqa: E402
    _ref_key,
    cited_evidence,
    dedupe_batch_refs,
    prefetch_missing_search,
    prefetch_refs,
)

PARA_MAX = 1500      # 段落全文上限，超出则取引文前后窗口
WINDOW = 500
NEIGHBOR_MAX = 200
TABLE_ROWS = 18         # 表格打包的行数上限
TABLE_KEEP_HEAD = 4     # 始终保留的表头行数
TABLE_AROUND = 6        # 引文所在行前后各带几行
GRID_ROWS, GRID_COLS, CELL_MAX = 18, 16, 240
S5_MAX_BYTES = 90 * 1024   # 一批证据包的字节数上限（到了就收批，见 _chunk）


def _clip(text, n):
    t = str(text or '')
    return t if len(t) <= n else t[:n] + '…'


def _cell(c):
    return str(c) if c is not None else ''


def _quote_visible(ev, quote):
    """引文是否落在证据包可见范围内（段落窗口内 / 表格所带行的某一格内）。"""
    q = str(quote or '').strip()
    if not q:
        return True
    if ev.get('kind') == 'table':
        return any(q in _cell(c) for r in (ev.get('grid') or []) for c in (r or []))
    return q in str(ev.get('text') or '')


def _para_evidence(doc, docidx, pid, quote):
    paras = doc.get('paragraphs') or []
    idx = next((i for i, p in enumerate(paras) if p.get('pid') == pid), -1)
    if idx < 0:
        return {'kind': 'paragraph', 'pid': pid, 'text': '', 'note': '段落不存在'}
    p = paras[idx]
    text = str(p.get('text') or '')
    ev = {'kind': 'paragraph', 'pid': pid, 'section': p.get('section') or '',
          'para_len': len(text)}
    if len(text) <= PARA_MAX:
        ev['text'] = text
    else:
        pos = text.find(quote) if quote else -1
        a = max(0, pos - WINDOW) if pos >= 0 else 0
        ev['text'] = ('…' if a else '') + text[a:a + PARA_MAX] + '…'
        ev['note'] = f'段落共 {len(text)} 字，此处取引文前后窗口'
    prev = next((paras[j] for j in range(idx - 1, -1, -1) if str(paras[j].get('text') or '').strip()), None)
    nxt = next((paras[j] for j in range(idx + 1, len(paras)) if str(paras[j].get('text') or '').strip()), None)
    if prev is not None:
        ev['prev'] = f"{prev.get('pid')}: {_clip(prev.get('text'), NEIGHBOR_MAX)}"
    if nxt is not None:
        ev['next'] = f"{nxt.get('pid')}: {_clip(nxt.get('text'), NEIGHBOR_MAX)}"
    return ev


def _table_evidence(doc, tid, quote):
    """表格证据：始终带表头；引文所在行必须可见（前后各 TABLE_AROUND 行）。
    长表只截前几行时，引文常落在可见范围之外，复核者只能去读残表（瓦埠湖实测 22 条表格候选 9 条如此，
    其中一条据残表被误判为 drop）。"""
    t = next((x for x in (doc.get('tables') or []) if x.get('tid') == tid), None)
    if not t:
        return {'kind': 'table', 'tid': tid, 'note': '表格不存在'}
    grid = t.get('grid') or []
    n = len(grid)
    q = str(quote or '').strip()
    hit = -1
    if q:
        for i, r in enumerate(grid):
            if q in [_cell(c) for c in (r or [])]:
                hit = i
                break
        if hit < 0:
            for i, r in enumerate(grid):
                if any(q in _cell(c) for c in (r or [])):
                    hit = i
                    break
    if n <= TABLE_ROWS:
        keep = list(range(n))
    elif hit < 0:
        keep = list(range(TABLE_ROWS))
    else:
        head = list(range(min(TABLE_KEEP_HEAD, n)))
        around = list(range(max(0, hit - TABLE_AROUND), min(n, hit + TABLE_AROUND + 1)))
        keep = sorted(set(head) | set(around))[:TABLE_ROWS]
    rows = []
    for i in keep:
        cells = []
        for c in (grid[i] or [])[:GRID_COLS]:
            s = _cell(c)
            cells.append(s if len(s) <= CELL_MAX or (q and q in s) else s[:CELL_MAX] + '…')
        rows.append(cells)
    ev = {'kind': 'table', 'tid': tid, 'caption': table_caption(t)[0],
          'nrows': n, 'ncols': t.get('ncols'), 'grid': rows, 'row_idx': keep}
    if len(keep) < n:
        ev['note'] = (f'共 {n} 行，此处只带表头与引文所在行前后各 {TABLE_AROUND} 行'
                      + (f'（引文在第 {hit + 1} 行）' if hit >= 0 else '（未定位到引文所在行）')
                      + f'；row_idx 为所带行在原表中的 0 起行号')
    if hit < 0 and q and n:
        ev['quote_row_missing'] = True
    return ev


def _item_effective_bytes(it, seen_refs: set) -> int:
    """估算一条候选合入本批后新增的字节数：已在 seen_refs 里的共享段落/表格不重复计体积。"""
    slim = dict(it)
    for field in ("evidence",):
        obj = slim.get(field)
        k = _ref_key(obj)
        if k:
            if k in seen_refs:
                slim[field] = {"ref": k}
            else:
                seen_refs.add(k)
    if isinstance(slim.get("cited"), list):
        nc = []
        for obj in slim["cited"]:
            k = _ref_key(obj)
            if k:
                if k in seen_refs:
                    nc.append({"ref": k})
                else:
                    seen_refs.add(k)
                    nc.append(obj)
            else:
                nc.append(obj)
        slim["cited"] = nc
    return len(json.dumps(slim, ensure_ascii=False, indent=1).encode("utf-8")) + 64


def _chunk(items, max_count, max_bytes=0, min_count=8):
    """按条数切批；给了 max_bytes 时，再加一条就会超且本批已有 min_count 条，也收批。
    同批重复出现的段落/表格会抽到 shared_refs，按增量字节估算避免提前拆批。"""
    batches, cur, cur_bytes, seen_refs = [], [], 0, set()
    for it in items:
        probe = set(seen_refs)
        n = _item_effective_bytes(it, probe)
        if cur and (len(cur) >= max_count or (max_bytes and len(cur) >= min_count and cur_bytes + n > max_bytes)):
            batches.append(cur)
            cur, cur_bytes, seen_refs = [], 0, set()
            n = _item_effective_bytes(it, seen_refs)
        else:
            seen_refs = probe
        cur.append(it)
        cur_bytes += n
    if cur:
        batches.append(cur)
    return batches


def collect_packets(run: Path, files=None, min_confidence: float = 0.0):
    """把 S4 候选（以及强条、计算命题按回收器口径转成的候选）逐条配上证据。files 给了只读这些产出文件。
    min_confidence > 0 时，置信度低于阈值的候选不打包进 S5（回收时直接列为低置信补充建议），返回
    (packets, skipped, low_conf)——为兼容旧调用，默认 min_confidence=0.0 时仍返回 2 元组。"""
    doc = sc.load(run / 'extract' / 'doc.json', {}) or {}
    docidx = sc.doc_index(doc)
    calc_checks = sc.load(run / 'calc' / 'calc_checks.json', None)
    if calc_checks is None:
        calc_checks = sc.load(run / 'calc_checks.json', []) or []
    calc_by_id = {str(c.get('id')): c for c in calc_checks if isinstance(c, dict)}
    reqs = sc.load(sc.ROOT / 'references' / 'requirements.json', []) or []
    req_names = {str(r.get('id')): str(r.get('name') or '') for r in reqs if isinstance(r, dict)}

    out_dir = run / 'tasks' / 'out'
    paths = [Path(f) if Path(f).is_absolute() else run / f for f in files] if files else sorted(out_dir.glob('*.json'))
    packets, skipped, low_conf = [], [], []
    for p in paths:
        low = p.stem.lower()
        if low.startswith(('s5', 's6', 's6b')):
            continue
        data = sc.load(p, None)
        if not isinstance(data, dict):
            continue
        task_id = str(data.get('task_id') or p.stem)
        if isinstance(data.get('candidates'), list):
            rows = data['candidates']
        elif isinstance(data.get('rows'), list):
            rows = sc._adapt_calc_rows(data['rows'], calc_by_id)
        elif isinstance(data.get('results'), list):
            rows, _ = sc._adapt_strong_results(data['results'], req_names)
        else:
            continue
        for i, c in enumerate(rows or []):
            ck = f'{task_id}#{i}'
            reasons, locs, quote = sc.validate_candidate(c, i, docidx)
            if reasons:
                skipped.append({'candidate_key': ck, 'reasons': reasons})
                continue
            if min_confidence and float(c.get('confidence') or 0) < float(min_confidence):
                low_conf.append(ck)
                continue
            loc0 = locs[0]
            ev = (_para_evidence(doc, docidx, loc0, quote) if loc0.startswith('P')
                  else _table_evidence(doc, loc0, quote))
            detail = c.get('detail') or ''
            suggest = c.get('suggest') or ''
            cited = cited_evidence(doc, docidx, detail, suggest, {loc0}, _para_evidence, _table_evidence)
            refs_hits = prefetch_refs(f'{detail}\n{suggest}')
            search_prev = prefetch_missing_search(doc, detail, quote, c.get('search_terms'))
            pkt = {
                'candidate_key': ck, 'task': task_id,
                'sev': c.get('sev'), 'evi': c.get('evi'), 'confidence': c.get('confidence'),
                'req': c.get('req') or '',
                'req_name': c.get('req_name') or '',
                'loc': locs, 'quote': quote,
                'detail': detail, 'suggest': suggest,
                'evidence': ev,
                # 引文不在可见范围（多格拼接、跨行等）：复核者必须读完整表格/段落，不能据残表下结论
                'quote_outside_evidence': not _quote_visible(ev, quote),
            }
            if cited:
                pkt['cited'] = cited
            if refs_hits:
                pkt['refs_hits'] = refs_hits
            if search_prev:
                pkt['search_preview'] = search_prev
            packets.append(pkt)
    if min_confidence:
        return packets, skipped, low_conf
    return packets, skipped


def existing_keys(pdir: Path) -> set:
    idx = sc.load(pdir / 'index.json', {}) or {}
    return {str(k) for b in idx.get('batches') or [] for k in b.get('keys') or []}


def build(run: Path, batch_size: int = 32, max_bytes: int = S5_MAX_BYTES, incremental: bool = False, files=None,
          keep_tail: bool = True, min_confidence: float = 0.0):
    """keep_tail=False（派单板流水时用）：末尾那个不到半批的零头先不打包，留给后面的候选凑成一批——
    反正最后一批都要等最后一组 S4 交卷才发得出去，零头早发只会多出两个任务、各担一份固定开销。
    min_confidence > 0 时，置信度低于阈值的候选跳过 S5 并记入 index.json 的 skipped_low_confidence。"""
    run = Path(run)
    if min_confidence:
        packets, skipped, low_conf = collect_packets(run, files, min_confidence=min_confidence)
    else:
        packets, skipped = collect_packets(run, files)
        low_conf = []
    pdir = run / 'tasks' / 's5_packets'
    pdir.mkdir(parents=True, exist_ok=True)
    idx = sc.load(pdir / 'index.json', {}) or {}
    old_batches = list(idx.get('batches') or []) if incremental else []
    if not incremental:
        for old in pdir.glob('batch*.json'):
            old.unlink()
    else:
        have = {k for b in old_batches for k in b.get('keys') or []}
        packets = [x for x in packets if x['candidate_key'] not in have]
        skipped = list(idx.get('skipped_invalid') or []) + skipped
        low_conf = list(dict.fromkeys(list(idx.get('skipped_low_confidence') or []) + low_conf))
        low_conf = [k for k in low_conf if k not in have]
    # 增量模式下同一份产出会被看多次：没过校验的、引文不在可见范围的，按 key 去重
    skipped = list({s['candidate_key']: s for s in skipped}.values())
    batches = list(old_batches)
    chunks = _chunk(packets, batch_size, max_bytes)
    held = 0
    if not keep_tail and len(chunks) > 1 and len(chunks[-1]) * 2 < batch_size:
        held = len(chunks.pop())
    for b, chunk in enumerate(chunks, len(old_batches) + 1):
        name = f'batch{b:02d}.json'
        slim_chunk, shared = dedupe_batch_refs(chunk)
        payload = {'batch': b, **({'shared_refs': shared} if shared else {}), 'candidates': slim_chunk}
        (pdir / name).write_text(json.dumps(payload, ensure_ascii=False, indent=1),
                                 encoding='utf-8')
        batches.append({'file': f'tasks/s5_packets/{name}', 'count': len(chunk),
                        'keys': [x['candidate_key'] for x in chunk]})
    total = sum(x['count'] for x in batches)
    outside = list(dict.fromkeys((list(idx.get('quote_outside_evidence') or []) if incremental else []) +
                                 [x['candidate_key'] for x in packets if x.get('quote_outside_evidence')]))
    index = {'schema': 'dr-dr/s5-packets@1', 'total': total, 'batch_size': batch_size, 'max_bytes': max_bytes,
             'min_confidence': min_confidence,
             'batches': batches, 'skipped_invalid': skipped, 'skipped_low_confidence': low_conf,
             'quote_outside_evidence': outside, 'held_tail': held}
    (pdir / 'index.json').write_text(json.dumps(index, ensure_ascii=False, indent=1), encoding='utf-8')
    n_out = len(index['quote_outside_evidence'])
    added = f'；本次新增 {sum(x["count"] for x in batches[len(old_batches):])} 条' if incremental else ''
    low_note = f'；置信度 < {min_confidence} 跳过 S5 共 {len(low_conf)} 条' if low_conf else ''
    print(f'[build_s5_packets] 候选 {total} 条 → {len(batches)} 批（每批 ≤{batch_size}'
          + (f' 且 ≤{max_bytes // 1024}KB' if max_bytes else '') + f'{added}）；'
          + f'基础校验未通过 {len(skipped)} 条（不会进入 S5）{low_note}；'
          + f'引文不在证据可见范围 {n_out} 条（已标 quote_outside_evidence，复核须读完整表/段）')
    for b in batches[len(old_batches):]:
        print(f"   {b['file']}: {b['count']} 条")
    return index


def main():
    ap = argparse.ArgumentParser(description='为 S5 交叉验证生成证据包')
    ap.add_argument('--run', required=True)
    ap.add_argument('--batch-size', type=int, default=32)
    ap.add_argument('--max-bytes', type=int, default=S5_MAX_BYTES, help='一批的字节数上限（0 表示不限）')
    ap.add_argument('--min-confidence', type=float, default=0.0,
                    help='低于该置信度的候选跳过 S5（直接列为低置信补充建议）')
    ap.add_argument('--incremental', action='store_true', help='保留已有批次，只为还没打包的候选追加新批')
    a = ap.parse_args()
    build(Path(a.run).resolve(), max(1, a.batch_size), max(0, a.max_bytes), a.incremental,
          min_confidence=max(0.0, a.min_confidence))
    return 0


if __name__ == '__main__':
    sys.exit(main())
