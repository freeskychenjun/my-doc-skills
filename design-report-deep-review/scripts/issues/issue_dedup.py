# -*- coding: utf-8 -*-
"""issue_dedup.py — 问题级同根因归并（确定性，可审计）。

候选级去重（semantic_collect.find_duplicate）要求同 loc 且引文/描述高度相似，
因此同一根因换一种说法、或多个位置各自被不同 reviewer 发现时，仍会各占一个
issue、各写一条批注。本模块在候选回收完成后做第二道“问题级”归并：

  * 只合并 fix=comment 的条目，不碰自动修订（revise）；
  * 至少满足一条高置信规则（见 _pair_rules），规则与数值全部写入报告；
  * 保留证据更充分的主条目，被并条目的原文、定位、陈述与建议完整存入
    merged_duplicates，主条目追加 related_locs（关联位置）；
  * 报告给出独立问题数、被并重复数、涉及位置数与每组归并依据。

保留全部被并条目而不是丢弃，是为了让“少写重复批注”和“证据可追溯”同时成立。
"""
from __future__ import annotations

import difflib
import re
import unicodedata
from collections import defaultdict

SCHEMA = "dr-dr/issue-dedup@1"
SEV_RANK = {"A": 4, "B": 3, "C": 2, "D": 1}
EVI_RANK = {"E1": 5, "E2": 4, "E3": 3, "E4": 2}

# 规则阈值集中写在这里，测试与报告共用同一组数字。
EXACT_SIM = 0.90
PARAPHRASE_SIM = 0.50
SAME_REQ_SIM = 0.40
NUM_OVERLAP = 0.50
NUM_OVERLAP_MIN_SIM = 0.18
# 归一化后的骨架太短（占位符/“d1”“d6 s6”之类）不具判别力，不能靠高相似度归并。
MIN_SIGNATURE_LEN = 6

_LOC_RE = re.compile(r"(?<![A-Za-z0-9])[PT]\d{2,4}(?!\d)")
_NUM_RE = re.compile(r"\d+(?:\.\d+)?%?")
_CITE_RE = re.compile(r"(?<![A-Za-z0-9])([PT])(\d{1,4})(?!\d)")
_PUNCT_RE = re.compile(r"[^0-9a-z\u4e00-\u9fff#]+")


def _norm(text) -> str:
    t = unicodedata.normalize("NFKC", str(text or "")).lower()
    t = _LOC_RE.sub(" ", t)
    t = _NUM_RE.sub(" # ", t)
    return _PUNCT_RE.sub("", t)


def _numbers(*texts) -> set[str]:
    """带小数/百分数或至少两位的整数；忽略常见年份与单个数字编号。"""
    out: set[str] = set()
    for text in texts:
        t = unicodedata.normalize("NFKC", str(text or ""))
        for m in _NUM_RE.finditer(t):
            s = m.group(0)
            if "." not in s and len(s) < 2:
                continue
            if "." not in s and s.isdigit() and len(s) == 4 and 1900 <= int(s) <= 2100:
                continue
            out.add(s)
    return out


def _anchors(item: dict) -> set[str]:
    """显式定位 + 陈述里引用的定位/表号（补零归一）。"""
    out = set(str(x) for x in (item.get("loc") or []))
    for m in _CITE_RE.finditer(str(item.get("detail") or "")):
        out.add(f"P{int(m.group(2)):04d}" if m.group(1) == "P" else f"T{int(m.group(2)):03d}")
    return out


def _jaccard(a: set[str], b: set[str]) -> float:
    return len(a & b) / max(1, len(a | b))


def _feature(item: dict) -> dict:
    detail = str(item.get("detail") or "")
    suggest = str(item.get("suggest") or "")
    return {
        "sig": _norm(f"{detail}；{suggest}"),
        "anchors": _anchors(item),
        "nums": _numbers(detail, suggest),
        "req": str(item.get("req_name") or item.get("req") or "").strip(),
    }


def _pair_rules(a: dict, fa: dict, b: dict, fb: dict) -> tuple[list[str], float, float]:
    """返回命中的规则名、骨架相似度、数值重合度。无命中返回空规则。"""
    if str(a.get("fix") or "comment") != "comment" or str(b.get("fix") or "comment") != "comment":
        return [], 0.0, 0.0
    sim = difflib.SequenceMatcher(None, fa["sig"], fb["sig"]).ratio()
    nj = _jaccard(fa["nums"], fb["nums"])
    if min(len(fa["sig"]), len(fb["sig"])) < MIN_SIGNATURE_LEN:
        return [], round(sim, 3), round(nj, 3)
    # 双方都写了数值时必须确有重合（防止“同句模板、不同数值”被骨架相似误并）；
    # 一方只是补充了数值引用时不算冲突。
    num_compat = 1.0 if (not fa["nums"] or not fb["nums"]) else nj
    same_req = bool(fa["req"] and fa["req"] == fb["req"])
    shared_anchor = bool(fa["anchors"] & fb["anchors"])
    rules: list[str] = []
    if sim >= EXACT_SIM and num_compat >= NUM_OVERLAP:
        rules.append(f"near_exact:sim>={EXACT_SIM},num>={NUM_OVERLAP}")
    elif shared_anchor and same_req and sim >= SAME_REQ_SIM and num_compat >= NUM_OVERLAP:
        rules.append(f"same_req_anchor_paraphrase:sim>={SAME_REQ_SIM},num>={NUM_OVERLAP}")
    elif shared_anchor and same_req and nj >= NUM_OVERLAP and sim >= NUM_OVERLAP_MIN_SIM:
        rules.append(f"same_req_anchor_numbers:num>={NUM_OVERLAP},sim>={NUM_OVERLAP_MIN_SIM}")
    elif shared_anchor and (not same_req) and sim >= PARAPHRASE_SIM:
        rules.append(f"cross_req_anchor_paraphrase:sim>={PARAPHRASE_SIM}")
    return rules, round(sim, 3), round(nj, 3)


def _id_key(item: dict) -> tuple[int, str]:
    m = re.match(r"^I(\d+)$", str(item.get("id") or ""))
    return (int(m.group(1)) if m else 10**9, str(item.get("id") or ""))


def _primary_key(item: dict) -> tuple:
    """主条目优先：严重度 > 证据等级 > 定位数量 > 信息量 > 小 ID。"""
    return (
        SEV_RANK.get(str(item.get("sev") or ""), 0),
        EVI_RANK.get(str(item.get("evi") or ""), 0),
        len(item.get("loc") or []),
        len(str(item.get("detail") or "")) + len(str(item.get("suggest") or "")),
        -_id_key(item)[0],
    )


def _snapshot(item: dict) -> dict:
    return {k: item.get(k) for k in ("id", "loc", "quote", "sev", "evi", "source", "req", "req_name", "fix",
                                     "detail", "suggest") if item.get(k) not in (None, "")}


def dedupe_issues(issues: list[dict]) -> tuple[list[dict], dict]:
    """问题级同根因归并；不修改入参里的字典（返回主条目的浅拷贝副本）。"""
    parent = list(range(len(issues)))

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[max(ra, rb)] = min(ra, rb)

    feats = [_feature(it) for it in issues]
    edges: dict[tuple[int, int], dict] = {}
    for i in range(len(issues)):
        for j in range(i + 1, len(issues)):
            rules, sim, nj = _pair_rules(issues[i], feats[i], issues[j], feats[j])
            if rules:
                union(i, j)
                edges[(i, j)] = {"similarity": sim, "numeric_overlap": nj, "rules": rules}

    comps: dict[int, list[int]] = defaultdict(list)
    for i in range(len(issues)):
        comps[find(i)].append(i)

    replaced: dict[int, dict] = {}
    groups: list[dict] = []
    for members in comps.values():
        if len(members) < 2:
            continue
        # 主条目取证据最强者；其余按 ID 顺序完整归档为 merged_duplicates。
        primary_idx = max(members, key=lambda i: _primary_key(issues[i]))
        primary = dict(issues[primary_idx])
        others = sorted((i for i in members if i != primary_idx), key=lambda i: _id_key(issues[i]))
        already = list(primary.get("merged_duplicates") or [])
        new_dups = [_snapshot(issues[i]) for i in others]
        merged = already + new_dups
        primary["merged_duplicates"] = merged
        related = set()
        for d in merged:
            related.update(d.get("loc") or [])
        related.difference_update(primary.get("loc") or [])
        primary["related_locs"] = sorted(related, key=lambda x: (x[:1], int(re.sub(r"\D", "", x) or 0), x))
        group_rules = sorted({r for (a, b), e in edges.items() if a in members and b in members for r in e["rules"]})
        primary["dedup"] = {"merged_count": len(new_dups), "rules": group_rules}
        replaced[primary_idx] = primary
        others_ids = [issues[i].get("id") for i in others]
        groups.append({
            "primary_id": primary.get("id"),
            "primary_sev": primary.get("sev"),
            "merged_ids": others_ids,
            "all_ids": [primary.get("id")] + others_ids,
            "related_locs": primary["related_locs"],
            "rules": group_rules,
            "max_similarity": max((e["similarity"] for (a, b), e in edges.items() if a in members and b in members), default=0.0),
            "max_numeric_overlap": max((e["numeric_overlap"] for (a, b), e in edges.items() if a in members and b in members), default=0.0),
        })

    # 主条目保留在原位，被并条目删除；主条目在 replaced 中带完整归档。
    merged_away = {x for members in comps.values() if len(members) > 1
                   for x in members if x != max(members, key=lambda q: _primary_key(issues[q]))}
    kept = [replaced.get(i, issues[i]) for i in range(len(issues)) if i not in merged_away]

    groups.sort(key=lambda g: min((_id_key({"id": x}) for x in g["all_ids"]), default=(10**9, "")))
    all_locs = {str(x) for it in issues for x in (it.get("loc") or [])}
    loc_mentions = sum(len(it.get("loc") or []) for it in issues)
    report = {
        "schema": SCHEMA,
        "thresholds": {"exact_sim": EXACT_SIM, "paraphrase_sim": PARAPHRASE_SIM,
                       "same_req_sim": SAME_REQ_SIM, "numeric_overlap": NUM_OVERLAP,
                       "numeric_overlap_min_sim": NUM_OVERLAP_MIN_SIM},
        "raw_issues": len(issues),
        "independent_issues": len(kept),
        "merged_issues": len(issues) - len(kept),
        "merged_groups": len(groups),
        "location_mentions_raw": loc_mentions,
        "unique_locations_raw": len(all_locs),
        "groups": groups,
    }
    return kept, report
