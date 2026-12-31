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

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
from packet_helpers import expand_batch_refs  # noqa: E402


def load(p, default=None):
    try:
        return json.loads(Path(p).read_text(encoding='utf-8-sig'))
    except Exception:
        return default


def _paths(run: Path, files=None) -> list:
    if not files:
        return sorted((run / 'tasks' / 'out').glob('S5-*.json'))
    return [Path(f) if Path(f).is_absolute() else run / f for f in files]


def read_votes(run: Path, files=None) -> dict:
    """key -> [{'voter', 'decision', 'reason', 'new_sev'}]，只收 passes 里的票。files 给了只读这些产出。"""
    votes = defaultdict(list)
    for p in _paths(run, files):
        if 'arbitration' in p.stem.lower():
            continue
        data = load(p, {}) or {}
        for pname, lst in (data.get('passes') or {}).items():
            for e in lst or []:
                k = e.get('candidate_key')
                if not k:
                    continue
                votes[k].append({'voter': f'{p.name}:{pname}', 'decision': str(e.get('decision') or '').lower(),
                                 'reason': str(e.get('reason') or ''), 'new_sev': e.get('new_sev')})
    return votes


def read_packets(run: Path) -> dict:
    packets = {}
    for p in sorted((run / 'tasks' / 's5_packets').glob('batch*.json')):
        for c in expand_batch_refs(load(p, {}) or {}):
            packets[c.get('candidate_key')] = c
    return packets


def read_arbitrated(run: Path, files=None) -> set:
    """已经有仲裁结论的 candidate_key（分片 S5-arb-bNN.json 或合成的 S5-arbitration.json 都算）。"""
    done = set()
    for p in _paths(run, files):
        data = load(p, {}) or {}
        if not isinstance(data, dict):
            continue
        for k in ("arbitration", "arbitrated", "final"):
            for e in (data.get(k) or []) if isinstance(data.get(k), list) else []:
                if isinstance(e, dict) and e.get('candidate_key') and str(e.get('decision') or '').lower() in ('keep', 'downgrade', 'drop'):
                    done.add(e['candidate_key'])
    return done


def needs_arbitration(decs: set, sev: str = "") -> bool:
    """两遍结论不一致时是否真的需要第 3 个仲裁者：
    - 涉及 drop（keep/drop 或 downgrade/drop）：存在是否成立的根本分歧，必须仲裁；
    - 仅 keep vs downgrade（两遍均认定问题成立）：A 级重大问题仍仲裁；非 A 级由规则保守取 downgrade，免去无效仲裁。"""
    if len(decs) <= 1:
        return False
    if "drop" in decs:
        return True
    return str(sev or "").upper() == "A"


def conflicts(run: Path, files=None, arbitrated=None) -> list:
    """两遍都投了票、需仲裁且还没有仲裁结论的候选（带两遍意见和候选证据）。
    派单板流水用（2026-12-23）：某一批两遍交齐就能出仲裁片，不必等全部 S5 交齐。
    files 给了只读这些产出——没交卷的 worker 还在整体重写输出文件，读它会读到半截票。"""
    votes = read_votes(run, files)
    packets = read_packets(run)
    done = read_arbitrated(run) if arbitrated is None else set(arbitrated)
    out = []
    for k, vs in votes.items():
        if len(vs) < 2 or k in done:
            continue
        decs = {v['decision'] for v in vs}
        c = packets.get(k, {})
        if not needs_arbitration(decs, c.get('sev')):
            continue
        item = {
            'candidate_key': k, 'loc': c.get('loc'), 'quote': c.get('quote'),
            'detail': c.get('detail'), 'suggest': c.get('suggest'),
            'sev': c.get('sev'), 'confidence': c.get('confidence'),
            'evidence': c.get('evidence') or {},
            'votes': vs,
        }
        if c.get('cited'):
            item['cited'] = c['cited']
        if c.get('refs_hits'):
            item['refs_hits'] = c['refs_hits']
        if c.get('search_preview'):
            item['search_preview'] = c['search_preview']
        out.append(item)
    return out


def build(run: Path):
    votes = read_votes(run)   # key -> [(voter, decision, reason, new_sev)]
    packets = read_packets(run)
    pdir = run / 'tasks' / 's5_packets'
    agree, auto_downgrade, conflict, single = [], [], [], []
    for k, vs in votes.items():
        decs = {v['decision'] for v in vs}
        c = packets.get(k, {})
        if len(vs) < 2:
            single.append(k)
        elif len(decs) == 1:
            agree.append(k)
        elif not needs_arbitration(decs, c.get('sev')):
            auto_downgrade.append(k)
        else:
            ev = c.get('evidence') or {}
            conflict.append({
                'candidate_key': k, 'loc': c.get('loc'), 'quote': c.get('quote'),
                'detail': c.get('detail'), 'suggest': c.get('suggest'),
                'sev': c.get('sev'), 'confidence': c.get('confidence'),
                'evidence': ev,
                'votes': vs,
            })
    res = {'schema': 'dr-dr/s5-arbitration@1',
           'summary': {'total': len(votes), 'agree': len(agree), 'auto_downgrade': len(auto_downgrade),
                       'conflict': len(conflict), 'single_pass': len(single)},
           'agree': agree, 'auto_downgrade': auto_downgrade, 'single_pass': single, 'conflicts': conflict}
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
