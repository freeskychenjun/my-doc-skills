# -*- coding: utf-8 -*-
"""shanxu_product_regression.py — 山许「仅冻结产物」的产物级回归

背景：tests/golden/shanxu 只有冻结产物（artifacts + slices + findings_golden），
没有源 docx，因此不能重跑 extract_docx.py，也无法重放模型/规则 findings。
本脚本只做**产物级**回归：把冻结 artifacts 复制到 _run/shanxu-product/extract，
重跑不依赖 docx 的三支确定性流水线，与冻结产物逐字段比较。

用法（在 skill 根目录）：
    python tests/shanxu_product_regression.py [--out _run/shanxu-product]

退出码：0=PASS（完全相同，或仅有已登记的 references_index 序号偏移）
        1=FAIL（出现其他差异或缺失文件）

已登记差异（冻结时 references_index 为旧版；新 skill 携带的索引表更新后序号改变）：
  - det_citations.json: citations[*].matched[*] 中的索引序号，新 = 旧 - 1（3 处）
  - _slices/groupD.json: references_index_hits.*[*].序号，新 = 旧 - 1（4 处）
这两类只影响「指向 references_index 的序号」，引用判定/命中文本/切片其余字段完全一致；
脚本会断言这条关系，而不是简单忽略这两个文件。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
GOLDEN = os.path.join(HERE, "golden", "shanxu")
EXTRACT_SCRIPTS = [
    ("deterministic_checks.py", "deterministic_checks.py"),
    ("slice_artifacts.py", "slice_artifacts.py"),
    ("det_findings.py", "det_findings.py"),
]
# 冻结产物中可由确定性脚本重算的文件（不含 extract 阶段产物）
ART_FILES = ["det_table.json", "det_citations.json", "det_numbers.json",
             "det_numbering.json", "det_suspects.json"]
SLICE_FILES = ["groupA1.json", "groupA2.json", "groupB.json", "groupC.json", "groupD.json"]


def sha256(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def diff_paths(old, new, path=""):
    """递归返回叶子差异 [(path, old, new)]。"""
    out = []
    if type(old) is not type(new):
        return [(path, old, new)]
    if isinstance(old, dict):
        for k in old.keys() | new.keys():
            p = path + "/" + str(k)
            if k not in old or k not in new:
                out.append((p, old.get(k), new.get(k)))
            else:
                out += diff_paths(old[k], new[k], p)
        return out
    if isinstance(old, list):
        if len(old) != len(new):
            return [(path + "/<len>", len(old), len(new))]
        for i, (a, b) in enumerate(zip(old, new)):
            out += diff_paths(a, b, path + "[%d]" % i)
        return out
    if old != new:
        out.append((path, old, new))
    return out


def _is_index_number_path(rel, p):
    """判断差异是否属于已登记的 references_index 序号召回差异。"""
    if rel == "det_citations.json" and p.startswith("/citations") and "/matched[" in p:
        return True
    if rel == "_slices/groupD.json" and p.startswith("/references_index_hits") and p.endswith("/序号"):
        return True
    return False


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="_run/shanxu-product")
    ap.add_argument("--golden", default=GOLDEN)
    a = ap.parse_args()
    out = os.path.abspath(a.out)
    ext = os.path.join(out, "extract")
    golden = os.path.abspath(a.golden)
    if not os.path.isdir(os.path.join(golden, "artifacts")):
        print("找不到冻结产物目录:", golden)
        return 1
    if os.path.isdir(out):
        run_root = os.path.abspath(os.path.join(ROOT, "_run"))
        if os.path.commonpath([out, run_root]) != run_root or out == run_root:
            print("拒绝清理：--out 必须是 _run/ 下的子目录:", out)
            return 1
        shutil.rmtree(out)
    os.makedirs(out)
    shutil.copytree(os.path.join(golden, "artifacts"), ext,
                    copy_function=shutil.copyfile)
    # 清掉 _slices 里的冻结文件，确保切片是本次重算的
    sl = os.path.join(ext, "_slices")
    if os.path.isdir(sl):
        shutil.rmtree(sl)

    log = []
    for label, script in EXTRACT_SCRIPTS:
        cmd = [sys.executable, os.path.join(ROOT, "scripts", "evidence", script), ext]
        r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
        log.append({"script": script, "exit": r.returncode,
                    "stdout_tail": (r.stdout or "").strip().splitlines()[-4:]})
        print("[run] %-26s exit=%s" % (script, r.returncode))
        if r.returncode != 0:
            print(r.stderr[-1000:])
            return 1

    files = ART_FILES + ["_slices/" + x for x in SLICE_FILES]
    results, fails, allowed = [], [], []
    for rel in files:
        gp = os.path.join(golden, "artifacts", rel)
        np = os.path.join(ext, rel)
        item = {"file": rel, "exists": os.path.exists(np)}
        if not os.path.exists(np):
            fails.append("%s 缺失" % rel)
            results.append(item)
            continue
        item["golden_sha256_12"] = sha256(gp)[:12]
        item["new_sha256_12"] = sha256(np)[:12]
        g = json.load(open(gp, encoding="utf-8"))
        n = json.load(open(np, encoding="utf-8"))
        ds = diff_paths(g, n)
        item["diff_count"] = len(ds)
        item["status"] = "identical" if not ds else "diff"
        unexpected = []
        for p, ov, nv in ds:
            ok = _is_index_number_path(rel, p) and str(ov).isdigit() and str(nv).isdigit() and int(nv) == int(ov) - 1
            if not ok:
                unexpected.append({"path": p, "golden": ov, "new": nv})
            else:
                allowed.append({"file": rel, "path": p, "golden": ov, "new": nv})
        item["unexpected_diffs"] = unexpected[:20]
        if unexpected:
            fails.append("%s 存在 %d 处未登记差异" % (rel, len(unexpected)))
        results.append(item)

    # 冻结 findings 的只读一致性（不重跑规则，仅用原 five-item gate 的产物检查部分）
    fg = os.path.join(golden, "findings_golden.json")
    frozen = {"exists": os.path.exists(fg)}
    if frozen["exists"]:
        data = json.load(open(fg, encoding="utf-8"))
        res = [r for grp in data for r in grp.get("results", [])]
        frozen["requirement_count"] = len(res)
        frozen["issue_count"] = sum(len(r.get("issues", []) or []) for r in res)

    report = {
        "kind": "shanxu-artifact-product-regression",
        "when": datetime.now().isoformat(timespec="seconds"),
        "golden": golden,
        "workspace": out,
        "note": "山许无源 docx：只重跑确定性检查+切片+det_findings，不跑 extract_docx/facts/calc/写回/报告",
        "steps": log,
        "files": results,
        "allowed_reference_index_number_shifts": allowed,
        "frozen_findings_readonly": frozen,
        "fails": fails,
        "passed": not fails,
    }
    rp = os.path.join(out, "shanxu_product_regression.json")
    with open(rp, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=1)

    print("\n=== 山许产物级回归（无源 docx）===")
    for it in results:
        print("  %-24s %-9s diff=%s" % (it["file"], it.get("status", "MISSING"), it.get("diff_count", "-")))
    print("  已登记序号偏移 %d 处（均断言 新=旧-1）；未登记差异 %d 处" % (len(allowed), len(fails)))
    print("  冻结 findings：%s 条要求，%s 条 issue（只读计数，不重跑）" %
          (frozen.get("requirement_count"), frozen.get("issue_count")))
    print("  PASS" if report["passed"] else "  FAIL: " + "; ".join(fails))
    print("  report:", rp)
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
