#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""run.py — design-report-deep-review 一期一键流水线（S1–S3 自动段 + 写回 + 门禁 + 报告 + 任务书）。

一条命令：
  python scripts/run.py "<报告.docx>" --out _run/<slug> --yes

默认：启动确认三项取默认（逐段润色 否、强制性条文逐条对照 否、检查包按标题自动推荐）；
--yes 表示接受这些默认 / 显式传入的选择，适合自动化与验收。

自动化覆盖：
  1) 统一抽取（doc.json） → 2) 确定性证据（det_*）→ 3) 事实卡 → 4) 计算复核 →
  5) 问题单 → 6) 修订/批注写回与终检 → 7) 质量门禁 → 8) 校审报告 → 9) 任务书（S4/S5/S6）
说明：S4 深度审查、S5 交叉验证、S6 查证是模型任务，run.py 只生成任务书与输入切片，不伪造语义结论。
若传入 --legacy-findings，会把该旧 42 条结论重放到 run/findings.json 作为回归基线。
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import os
import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PY = sys.executable
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

ANHUI_ALLOW = ["fulltext.md", "numbers.json", "det_citations.json",
               "groupA1", "groupA2", "groupC", "groupD"]
HYDRO_HINTS = ["水文", "水利", "水库", "泵站", "排涝", "涝区", "洪水", "大坝", "水闸", "堤防",
               "灌区", "水面线", "防洪", "径流", "暴雨", "电站", "圩"]


def load(p, default=None):
    p = Path(p)
    if not p.exists():
        return default
    return json.loads(p.read_text(encoding="utf-8"))


def as_bool(v):
    if isinstance(v, bool):
        return v
    return str(v).strip().lower() in ("1", "true", "yes", "y", "是")


def ask(prompt, default=False):
    """交互式确认；EOF / 非交互环境自动取默认。"""
    try:
        s = input(prompt + (" [Y/n] " if default else " [y/N] ") + "：").strip().lower()
    except (EOFError, OSError):
        return default
    if not s:
        return default
    return s in ("y", "yes", "是", "1", "true")


def resolve_open(a, interactive):
    """开放审查层（S8）开不开：默认关，`--open yes` 才开；交互时问一句（默认否）。
    2026-12-20 两份样例跑完后没有进默认——方案 §15.14 的止损条件是“与一期重复率过半就不上标准档”，
    溪山 0.477 压线过，瓦埠湖 0.571 过半。"""
    if a.open != "auto":
        return a.open == "yes"
    if interactive:
        return ask("4. 是否做开放审查（速审档：约 30 分钟，4 个读者各读一块、直接写结论，未经独立复核；默认只进报告）？", False)
    return False


OPEN_TIER_NOTE = {"fast": "速审档，约 30 分钟", "standard": "完整档，约 8 小时", "deep": "深度档，约 12 小时"}


def resolve_open_tier(a):
    """开放审查档位：不给就是速审档（一拨 4 个读者各读一块、直接写处置，脚本核对并合并，100 页约 30 分钟）。
    full 是原来的完整档（规划者+调查+独立复核+定论+归并），deep 是深度档（再加第二波与高后果第二复核者）——都要显式要。"""
    t = a.open_tier if a.open_tier != "auto" else "fast"
    return {"full": "standard"}.get(t, t)


class Runner:
    def __init__(self, run_dir):
        self.run = Path(run_dir)
        self.log_lines = []

    def log(self, s=""):
        self.log_lines.append(s)
        print(s)

    def step(self, name, cmd, cwd=ROOT):
        self.log("\n" + "=" * 70)
        self.log("▶ " + name)
        self.log("  $ " + " ".join(str(x) for x in cmd))
        env = dict(os.environ)
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONUTF8"] = "1"
        pr = subprocess.run([str(x) for x in cmd], cwd=str(cwd), env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            text=True, encoding="utf-8", errors="replace")
        out = pr.stdout or ""
        # 控制台逐行打印（避免超长单行爆炸）
        for line in out.splitlines():
            print("  " + line)
        self.log_lines.append(out.rstrip())
        self.log(f"  [exit {pr.returncode}] {name}")
        return pr.returncode

    def flush(self):
        (self.run / "run.log").write_text("\n".join(self.log_lines) + "\n", encoding="utf-8")


def recommend_packages(docx_path: Path):
    """按文件名与正文关键词推荐检查包。docx 是压缩包，直接读前 200KB 字节解不出正文，
    改为读 word/document.xml 的前 2MB（2026-12-19 代码审查 P2-2）。"""
    name = docx_path.name
    text = ""
    try:
        if docx_path.exists() and docx_path.suffix.lower() == ".docx":
            with zipfile.ZipFile(docx_path) as z:
                with z.open("word/document.xml") as f:
                    xml = f.read(2_000_000).decode("utf-8", "ignore")
            text = re.sub(r"<[^>]+>", "", xml)
    except Exception:
        pass
    hydro = any(k in (name + " " + text) for k in HYDRO_HINTS)
    packages = ["core", "hydro"] if hydro else ["core"]
    # 水库包：文件名点明水库/大坝，或正文“水库”出现 ≥15 次且不少于“排涝”的两倍
    # （排涝报告里顺带提到的水库不算；安徽、瓦埠湖两份实测都不触发）。
    n_res = text.count("水库")
    if any(k in name for k in ("水库", "大坝")) or (n_res >= 15 and n_res >= 2 * text.count("排涝")):
        packages.append("reservoir")
    return packages


def main():
    ap = argparse.ArgumentParser(description="design-report-deep-review 一期一键流水线")
    ap.add_argument("docx", help="待校审的 .docx")
    ap.add_argument("--out", default="", help="运行目录（默认 _run/<文档名>）")
    ap.add_argument("--golden", default="", help="金标准目录（如 tests/golden/anhui），用于五项与 artifacts 回归")
    ap.add_argument("--legacy-findings", default="", help="重放旧 42 条 findings.json（回归用；不给则复用 run/findings.json 或 det_findings）")
    ap.add_argument("--allow", default="", help="artifacts 回归预期变更，逗号分隔（覆盖 run_config 的 artifacts_allow）")
    ap.add_argument("--deep-baseline", default="", help="事实卡/计算快照基线 json（默认取 golden 目录下 deep_snapshot.json）")
    ap.add_argument("--area", default="两湖",
                    help="事实卡绑定的对象名（替换字段作用域里的 {area}）；默认“两湖”即安徽样例，如 --area 瓦埠湖")
    ap.add_argument("--mode", choices=["fast", "deep"], default="fast",
                    help="快速档=按旧证据切片生成 S4 任务书；深度档=按整章切出 tasks/chapters/CHxx.json 并逐章生成任务书（事实卡/计算复核两档都跑）")
    ap.add_argument("--polish", choices=["auto", "no", "yes"], default="auto",
                    help="启动确认 1：逐段润色（auto=交互时询问；非交互或 --yes 时取否）")
    ap.add_argument("--strong-articles", choices=["auto", "no", "yes"], default="auto", help="启动确认 2：强制性条文逐条对照（默认否）")
    ap.add_argument("--packages", default="", help="启动确认 3：检查包（默认按标题自动推荐）")
    ap.add_argument("--yes", "-y", action="store_true", help="接受默认/显式选择，不交互确认")
    ap.add_argument("--no-writeback", action="store_true", help="只跑到问题单，不写回 docx（调试）")
    ap.add_argument("--skip-gate", action="store_true", help="跳过质量门禁（调试）")
    ap.add_argument("--semantic-min-confidence", type=float, default=0.70,
                    help="语义回收的置信度阈值（默认 0.70；调低后 S5 保留的低置信候选也能进问题单）")
    ap.add_argument("--semantic-collect", action="store_true",
                    help="回收 tasks/out 的 S4/S5/S6（及人工三审）提案：回扫验真→去重→S5/S6→并入 issues/findings（其余进 suggestions）")
    ap.add_argument("--open", choices=["auto", "no", "yes"], default="auto",
                    help="开放审查层（S8，方案 §15）：模型自主追线、脚本把关；默认关，--open yes 才开（auto=交互时询问，非交互或 --yes 时取否）")
    ap.add_argument("--open-writeback", choices=["auto", "no", "yes"], default="auto",
                    help="开放审查过了复核的发现是否写入 Word 批注（入单 source=open，evi=E4，只批注）；默认只进报告")
    ap.add_argument("--open-tier", choices=["auto", "fast", "full", "standard", "deep"], default="auto",
                    help="开放审查档位：fast=速审档（默认；一拨 4 个读者各读一块、直接写处置，约 30 分钟）；"
                         "full（即 standard）=完整档：规划者+调查+独立复核+定论+归并，约 8 小时；deep=深度档，再加第二波与第二复核者，约 12 小时")
    a = ap.parse_args()

    docx = Path(a.docx).resolve()
    if not docx.exists():
        ap.error(f"docx 不存在: {docx}")
    out = Path(a.out).resolve() if a.out else ROOT / "_run" / docx.stem
    out.mkdir(parents=True, exist_ok=True)
    # 复用运行目录时清掉上一轮的门禁/终检报告，避免 --skip-gate 或 --no-writeback 时读到旧 PASS
    for _stale in ("gate/gate_report.json", "writeback/verify_report.json",
                   "writeback/attach_report.json", "writeback/postapply_report.json"):
        _p = out / _stale
        if _p.exists():
            _p.unlink()
    ext = out / "extract"
    r = Runner(out)
    taskbooks_failed = False
    started = _dt.datetime.now().isoformat(timespec="seconds")

    # ---------------- 启动确认 ----------------
    rec = recommend_packages(docx)
    if a.packages:
        packages = [x.strip() for x in a.packages.split(",") if x.strip()]
    else:
        packages = rec
    if "core" not in packages:
        packages = ["core"] + packages
        r.log("[启动确认] core 为必装包，已自动加入。")
    unknown = [p for p in packages if not (ROOT / "packages" / p / "package.json").exists()]
    if unknown:
        ap.error(f"未知检查包: {unknown}")

    if a.polish == "auto":
        polish = False if a.yes or not sys.stdin.isatty() else ask("1. 是否启用逐段润色（两遍改写+仲裁+查证）？", False)
    else:
        polish = a.polish == "yes"
    if a.strong_articles == "auto":
        strong = False if a.yes or not sys.stdin.isatty() else ask("2. 是否启用强制性条文逐条对照（工作量大）？", False)
    else:
        strong = a.strong_articles == "yes"
    if not a.packages and not (a.yes or not sys.stdin.isatty()):
        ans = input(f"3. 检查包自动推荐为 {','.join(packages)}；要修改请直接输入（如 core,hydro），回车接受：").strip()
        if ans:
            packages = [x.strip() for x in ans.split(",") if x.strip()]
            if "core" not in packages:
                packages = ["core"] + packages
            _unknown = [p for p in packages if not (ROOT / "packages" / p / "package.json").exists()]
            if _unknown:
                ap.error(f"未知检查包: {_unknown}")

    open_on = resolve_open(a, bool(sys.stdin.isatty()) and not a.yes)
    if open_on and a.open_writeback == "auto":
        open_wb = False if a.yes or not sys.stdin.isatty() else ask("   开放审查过了复核的发现是否写入 Word 批注？", False)
    else:
        open_wb = open_on and a.open_writeback == "yes"
    open_tier = resolve_open_tier(a)

    r.log("=" * 70)
    r.log("design-report-deep-review · 一期一键流水线")
    r.log(f"文档: {docx}")
    r.log(f"运行目录: {out}")
    r.log("启动确认: " + json.dumps({"逐段润色": "是" if polish else "否（默认）",
                                    "强制性条文逐条对照": "是" if strong else "否（默认）",
                                     "检查包": packages, "开放审查（S8）": ("是（" + OPEN_TIER_NOTE.get(open_tier, open_tier) + "）" if open_on else "否（默认）"),
                                    "档位": a.mode, "自动接受": bool(a.yes)}, ensure_ascii=False))
    if polish:
        r.log("[S6b] 已启用逐段润色：自动编排 prep → 两遍改写产物 → 合并/仲裁/查证 → finalize；"
              "未提供外部改写产物时使用确定性预改写（auto_fix，两遍相同）。")

    # ---------------- 配置 ----------------
    golden = a.golden or ""
    gdir = None
    if golden:
        gdir = Path(golden) if Path(golden).is_absolute() else ROOT / golden
        if not gdir.exists():
            ap.error(f"golden 目录不存在: {gdir}")
    allow = a.allow or ""
    allow_source = "cli" if a.allow else "none"
    if not allow and gdir is not None and gdir.name.lower() == "anhui":
        allow = ",".join(ANHUI_ALLOW)
        allow_source = "auto:anhui"     # 按金标准目录名自动豁免；门禁会把它显式列出来
    allow_list = [x.strip() for x in allow.split(",") if x.strip()]
    deep_baseline = a.deep_baseline or ""
    if not deep_baseline and gdir is not None and (gdir / "deep_snapshot.json").exists():
        try:
            deep_baseline = str((gdir / "deep_snapshot.json").relative_to(ROOT)).replace("\\", "/")
        except ValueError:
            deep_baseline = str(gdir / "deep_snapshot.json")
    cfg_path = out / "run_config.json"
    cfg = load(cfg_path, {}) or {}
    cfg.update({
        "docx": str(docx), "out": str(out), "golden": golden,
        "artifacts_allow": allow_list, "artifacts_allow_source": allow_source, "deep_baseline": deep_baseline,
        "packages": packages, "mode": a.mode, "polish": polish, "fact_area": a.area,
        "strong_articles": strong, "legacy_findings": a.legacy_findings,
        "yes": bool(a.yes), "started_at": started,
        "open": open_on, "open_writeback": open_wb, "open_tier": open_tier,
    })
    cfg_path.write_text(json.dumps(cfg, ensure_ascii=False, indent=1), encoding="utf-8")

    def finish(code, msg=""):
        cfg["finished_at"] = _dt.datetime.now().isoformat(timespec="seconds")
        cfg["exit_code"] = code
        cfg_path.write_text(json.dumps(cfg, ensure_ascii=False, indent=1), encoding="utf-8")
        r.flush()
        if msg:
            print("\n" + msg)
        return code

    # ---------------- 1. 抽取 ----------------
    rc = r.step("1/8 统一抽取 (S1 extract_docx)", [PY, ROOT / "scripts/extract/extract_docx.py", docx, ext])
    if rc != 0:
        return finish(rc, "[FAIL] 抽取失败")
    meta = load(ext / "meta.json", {}) or {}
    doc = load(ext / "doc.json", {}) or {}
    r.log(f"  → 段落 {meta.get('paragraphs')}，表格 {meta.get('tables')}，doc.json {len(doc.get('paragraphs', []))} 段"
          f"（若数字不一致说明抽取结果异常）")

    # ---------------- 2. 确定性证据 ----------------
    for label, script in (("2/8 确定性检查 deterministic_checks", "scripts/evidence/deterministic_checks.py"),
                          ("2/8 分组切片 slice_artifacts", "scripts/evidence/slice_artifacts.py"),
                          ("2/8 确定性直出结论 det_findings", "scripts/evidence/det_findings.py")):
        rc = r.step(label, [PY, ROOT / script, ext])
        if rc != 0:
            return finish(rc, f"[FAIL] {label} 失败")
    # 数值单位层：附加在旧 numbers.json 之外的新产物，不给旧口径引入回归风险。
    rc = r.step("2/8 数值单位三元组 numeric_units", [PY, ROOT / "scripts/evidence/numeric_units.py", ext])
    if rc != 0:
        return finish(rc, "[FAIL] 数值单位层失败")

    # ---------------- 3. 事实卡 / 4. 计算复核 ----------------
    has_hydro = "hydro" in packages
    if has_hydro:
        fact_pkgs = [p for p in packages if (ROOT / "packages" / p / "fact_fields.json").exists()] or ["hydro"]
        rc = r.step("3/8 事实卡与跨章一致性 (S3 facts)", [PY, ROOT / "scripts/facts/facts.py",
                                                       "--extract", ext, "--pkg", ",".join(fact_pkgs),
                                                       "--out", out / "facts", "--area", a.area])
        if rc != 0:
            return finish(rc, "[FAIL] 事实卡失败")
        # 先把上一轮 S4 计算复核写出的命题收进 calc_propositions.json，calc_review 才会复算它们
        r.step("4/8 计算命题回收 (pending_props --collect)", [PY, ROOT / "scripts/calc/pending_props.py",
                                                           "--extract", ext, "--out", out / "calc", "--collect"])
        rc = r.step("4/8 计算复核 (calc_review)", [PY, ROOT / "scripts/calc/calc_review.py",
                                                 "--extract", ext, "--out", out / "calc"])
        if rc != 0:
            return finish(rc, "[FAIL] 计算复核失败")
        rc = r.step("4/8 待复核计算命题 (pending_props)", [PY, ROOT / "scripts/calc/pending_props.py",
                                                         "--extract", ext, "--out", out / "calc"])
        if rc != 0:
            return finish(rc, "[FAIL] 待复核计算命题生成失败")
    else:
        r.log("[跳过] 未选 hydro 包：不运行事实卡字段回扫与水文计算复核。")

    # ---------------- findings (旧 42 条) ----------------
    fpath = out / "findings.json"
    if a.legacy_findings:
        lf = Path(a.legacy_findings)
        if not lf.is_absolute():
            lf = ROOT / lf
        if not lf.exists():
            ap.error(f"--legacy-findings 不存在: {lf}")
        shutil.copyfile(lf, fpath)
        r.log(f"\n[findings] 已重放旧 42 条 findings: {lf.name} -> run/findings.json")
    elif not fpath.exists():
        det_f = ext / "det_findings.json"
        if det_f.exists():
            shutil.copyfile(det_f, fpath)
            r.log("\n[findings] 未提供旧 findings：findings.json 初始化为 det_findings（仅确定性直出条目）。"
                  " 其余语义条目请按 tasks/ 任务书产出后重跑 build_issues / run.py。")
        else:
            fpath.write_text("[]", encoding="utf-8")

    # ---------------- 5. 问题单 ----------------
    rc = r.step("5/8 问题单 (build_issues)", [PY, ROOT / "scripts/issues/build_issues.py", "--run", out])
    if rc != 0:
        return finish(rc, "[FAIL] 问题单失败")
    if a.semantic_collect:
        rc = r.step("5/8 语义提案回收 (semantic_collect)",
                    [PY, ROOT / "scripts/issues/semantic_collect.py", "--run", out,
                     "--min-confidence", str(a.semantic_min_confidence)])
        if rc != 0:
            return finish(rc, "[FAIL] semantic_collect 失败")
    if open_on:
        # 开放审查层（S8）：一期产物冻结后才跑；每跑一次按现状往下推一步（规划→发线→收集→复核结论）。
        # 默认只进报告；--open-writeback yes 时过了复核的发现才入单（source=open，只批注）。
        rc = r.step("5c/8 开放审查主持 (S8 s8_host)", [PY, ROOT / "scripts/open/s8_host.py", "--run", out])
        if rc != 0:
            return finish(rc, "[FAIL] 开放审查主持失败")
        if open_tier == "fast":
            # 速审档只跑脚本这一步不产出发现：读者是子代理，要主会话一条消息同时派出，到点再收卷（§15.18）
            _dl = load(out / "open" / "deadline.json", {}) or {}
            r.log("[S8] 速审档：读者任务书 tasks/S8-line-L*.md（每块附全文），**一条消息同时派出**"
                  + (f"，截止 {max(_dl.values())[11:16]}" if _dl else "") +
                  "；读者产出落到 tasks/out/ 后重跑本脚本（或 s8_host.py --stage auto）收卷出报告。"
                  "没排进这一拨的块在 open/lines_wave1.json 的 queued 里，要查就 s8_host.py --stage launch-queued。")

    # ---------------- 5b. 逐段润色（S6b，两遍改写 → 合并/仲裁/查证 → finalize） ----------------
    if polish:
        pol_script = ROOT / "scripts/polish/polish_stage.py"
        rc = r.step("5b/8 逐段润色准备 (S6b polish prepare)",
                    [PY, pol_script, "prepare", "--run", out, "--docx", docx])
        if rc != 0:
            return finish(rc, "[FAIL] polish prepare 失败")
        rc = r.step("5b/8 逐段润色收口 (S6b polish finalize)",
                    [PY, pol_script, "finalize", "--run", out, "--docx", docx, "--report", docx.stem])
        if rc != 0:
            return finish(rc, "[FAIL] polish finalize 失败")
        pst = load(out / "polish" / "polish_status.json", {}) or {}
        r.log(f"[S6b] 逐段润色状态: {pst.get('status')}")
        if pst.get("status") != "complete":
            r.log("[提示] 逐段润色尚未 complete（等待外部改写/仲裁/查证产物）；本次不把润色结果并入写回，"
                  "可用 --polish no 重跑或补齐产物后重跑。")

    # ---------------- 6. 写回 ----------------
    if not a.no_writeback:
        wb = out / "writeback"
        wb.mkdir(parents=True, exist_ok=True)
        rc = r.step("6/8 修订计划 (build_rewrites)", [PY, ROOT / "scripts/writeback/build_rewrites.py", "--run", out])
        if rc != 0:
            return finish(rc, "[FAIL] build_rewrites 失败")
        issues = load(out / "issues.json", []) or []
        n_rev = sum(1 for it in issues if it.get("fix") == "revise")
        rewrites = load(wb / "rewrites.json", []) or []
        stage = wb / "tracked_stage.docx"
        if len(rewrites) > 0:
            _cmd = [PY, ROOT / "scripts/writeback/apply_track_changes.py",
                    docx, wb / "rewrites.json", "polish", stage, "--numeric-guard"]
            _protect = out / "polish" / "protected_ids.json"
            if _protect.exists():
                _cmd += ["--protect", _protect]
            rc = r.step("6/8 写回修订 (apply_track_changes)", _cmd)
            if rc != 0:
                return finish(rc, "[FAIL] apply_track_changes 失败")
            # 独立终检：包体完整、双视图、修订段数、批注、书签/公式/域/图片前后一致
            rc = r.step("6/8 写回独立终检 (postapply_check)",
                        [PY, ROOT / "scripts/writeback/postapply_check.py", stage, wb / "rewrites.json",
                         "--src", docx, "--summary", wb / "tracked_stage.summary.json",
                         "-o", wb / "postapply_report.json", "--quiet"])
            if rc != 0:
                return finish(rc, "[FAIL] postapply_check 失败（详见 writeback/postapply_report.json）")
        else:
            r.log("\n[写回] 本次无自动修订（issue revise 0 条、润色改写 0 段），直接复制原文进入批注阶段。")
            shutil.copyfile(docx, stage)
            (wb / "tracked_stage.summary.json").write_text(json.dumps(
                {"mode": "polish", "total": 0, "written": 0, "skipped": 0, "flagged": 0,
                 "output": str(stage)}, ensure_ascii=False, indent=1), encoding="utf-8")
        final = out / f"{docx.stem}-校审修订.docx"
        rc = r.step("6/8 挂批注 (attach_comments)", [PY, ROOT / "scripts/writeback/attach_comments.py",
                                                   "--run", out, "--in", stage, "--out", final])
        if rc != 0:
            return finish(rc, "[FAIL] attach_comments 失败")
        rc = r.step("6/8 写回终检 (verify_revisions)", [PY, ROOT / "scripts/writeback/verify_revisions.py",
                                                    "--run", out, "--docx", final])
        if rc != 0:
            return finish(rc, "[FAIL] verify_revisions 失败")
        r.log(f"[写回] 带修订和批注的 Word: {final}")
    else:
        r.log("\n[跳过] --no-writeback：未生成带修订/批注的 docx。")

    # ---------------- 任务书 (S4/S5/S6) ----------------
    # 先于门禁生成：deep 档的质量门禁要核对章节切片文件（≤400 段 / ≤120 KB）是否真的落盘。
    tb_script = ROOT / "scripts/issues/build_taskbooks.py"
    if tb_script.exists():
        rc = r.step("生成任务书 (S4/S5/S6/S6b)", [PY, tb_script, "--run", out])
        if rc != 0:
            r.log("[FAIL] 任务书生成失败：任务书是声明的交付物，本次运行判失败。")
            taskbooks_failed = True

    # ---------------- 7. 门禁 ----------------
    gate_rc = 0
    if not a.skip_gate:
        cmd = [PY, ROOT / "scripts/quality_gate.py", "--run", out]
        if golden:
            cmd += ["--golden", golden]
        gate_rc = r.step("7/8 质量门禁 (quality_gate)", cmd)
        r.log(f"[门禁] {'PASS' if gate_rc == 0 else 'FAIL'}（详见 {out / 'gate' / 'gate_report.json'}）")
    else:
        r.log("\n[跳过] --skip-gate：未运行质量门禁。")

    # ---------------- 8. 报告 ----------------
    rc = r.step("8/8 校审报告 (build_report)", [PY, ROOT / "scripts/report/build_report.py", "--run", out])
    if rc != 0:
        return finish(rc, "[FAIL] 报告生成失败")

    # ---------------- 汇总 ----------------
    gate = load(out / "gate" / "gate_report.json", {}) or {}
    print("\n" + "=" * 70)
    print("运行完成：", "门禁 PASS" if gate.get("passed") else ("门禁 FAIL" if gate else "门禁未运行"))
    print("产物：")
    for rel in ("issues.json", "facts.json", "校审报告.html", "校审报告.md",
                f"{docx.stem}-校审修订.docx", "gate/gate_report.json"):
        p = out / rel
        print(f"  {'✓' if p.exists() else '·'} {p}")
    print("=" * 70)
    return finish(0 if ((a.skip_gate or gate_rc == 0) and not taskbooks_failed) else 1)


if __name__ == "__main__":
    sys.exit(main())
