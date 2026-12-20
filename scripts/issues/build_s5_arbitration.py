# -*- coding: utf-8 -*-
"""build_s5_arbitration.py — 找出 S5 两遍判定不一致的候选，生成仲裁包（2026-12-19 溪山实测新增）。

用法:
  python scripts/issues/build_s5_arbitration.py --run _run/xishan
输入: <run>/tasks/out/S5-*.json（各遍判定）与 <run>/tasks/s5_packets/batch*.json（候选证据）
输出: <run>/tasks/s5_packets/arbitration.json（逐条列出两遍结论与理由、候选原文证据）
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path


def load(p, default=None):
    try:
        return json.loads(Path(p).read_text(encoding='utf-8'))
    except Exception:
        return default


def build(run: Path):
    out_dir = run / 'tasks' / 'out'
    votes = defaultdict(list)   # key -> [(voter, decision, reason, new_sev)]
    for p in sorted(out_dir.glob('S5-*.json')):
        if 'arbitration' in p.stem.lower():
            continue
        data = load(p, {}) or {}
        passes = data.get('passes') or {}
        for pname, lst in passes.items():
            for e in lst or []:
                k = e.get('candidate_key')
                if not k:
                    continue
                votes[k].append({'voter': f'{p.name}:{pname}', 'decision': str(e.get('decision') or '').lower(),
                                 'reason': str(e.get('reason') or ''), 'new_sev': e.get('new_sev')})
    packets = {}
    pdir = run / 'tasks' / 's5_packets'
    for p in sorted(pdir.glob('batch*.json')):
        for c in (load(p, {}) or {}).get('candidates', []):
            packets[c.get('candidate_key')] = c
    agree, conflict, single = [], [], []
    for k, vs in votes.items():
        decs = {v['decision'] for v in vs}
        if len(vs) < 2:
            single.append(k)
        elif len(decs) == 1:
            agree.append(k)
        else:
            c = packets.get(k, {})
            ev = c.get('evidence') or {}
            conflict.append({
                'candidate_key': k, 'loc': c.get('loc'), 'quote': c.get('quote'),
                'detail': c.get('detail'), 'suggest': c.get('suggest'),
                'sev': c.get('sev'), 'confidence': c.get('confidence'),
                'evidence': ev,
                'votes': vs,
            })
    res = {'schema': 'dr-dr/s5-arbitration@1',
           'summary': {'total': len(votes), 'agree': len(agree), 'conflict': len(conflict), 'single_pass': len(single)},
           'agree': agree, 'single_pass': single, 'conflicts': conflict}
    (pdir / 'arbitration.json').write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding='utf-8')
    print('[build_s5_arbitration]', res['summary'])
    for c in conflict[:10]:
        print('   ', c['candidate_key'], ' | '.join(f"{v['voter']}={v['decision']}" for v in c['votes']))
    return res


def main():
    ap = argparse.ArgumentParser(description='生成 S5 仲裁包')
    ap.add_argument('--run', required=True)
    a = ap.parse_args()
    build(Path(a.run).resolve())
    return 0


if __name__ == '__main__':
    sys.exit(main())
