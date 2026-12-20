# -*- coding: utf-8 -*-
"""
merge_findings.py — 合并 _group_A..G.json 为 findings.json，并校验42条全覆盖。
用法：python merge_findings.py <run_dir>
"""
import json, os, sys, glob

def main(run_dir):
    here = os.path.dirname(os.path.abspath(__file__))
    reqs = json.load(open(os.path.join(here, "..", "..", "references", "requirements.json"), encoding="utf-8"))
    need = {r["id"] for r in reqs}

    files = sorted(glob.glob(os.path.join(run_dir, "_group_*.json")))
    groups = []
    got = {}
    for f in files:
        try:
            d = json.load(open(f, encoding="utf-8"))
        except Exception as e:
            print(f"[merge] WARN 无法解析 {f}: {e}")
            continue
        if isinstance(d, dict) and "results" in d:
            groups.append(d)
            for r in d["results"]:
                got[r["id"]] = f
        elif isinstance(d, list):
            groups.extend(d)
            for g in d:
                for r in g.get("results", []):
                    got[r["id"]] = f

    missing = sorted(need - set(got))
    extra = sorted(set(got) - need)
    print(f"[merge] 读入 {len(files)} 个分组文件，覆盖 {len(got)}/{len(need)} 条")
    if missing:
        print(f"[merge] ⚠ 缺失检查项 ({len(missing)}): {missing}")
    if extra:
        print(f"[merge] ℹ 多余id (将忽略): {extra}")

    # 规范化：确保每条有 evidence(list)/issues(list[dict])
    for g in groups:
        for r in g.get("results", []):
            if not isinstance(r.get("evidence"), list):
                r["evidence"] = []
            if not isinstance(r.get("issues"), list):
                r["issues"] = []
            r["issues"] = [i for i in r["issues"] if isinstance(i, dict)]
            r.setdefault("name", "")
            r.setdefault("conclusion", "")
            r.setdefault("verdict", "未检出")

    out = os.path.join(run_dir, "findings.json")
    json.dump(groups, open(out, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print(f"[merge] 已写入 {out}")

    # 分布
    dist = {}
    for r in reqs:
        rid = r["id"]
        v = next((x.get("verdict") for g in groups for x in g.get("results", []) if x.get("id") == rid), "未检出")
        dist[v] = dist.get(v, 0) + 1
    print("[merge] verdict 分布:", dist)
    return missing

if __name__ == "__main__":
    rd = sys.argv[1]
    m = main(rd)
    sys.exit(1 if m else 0)
