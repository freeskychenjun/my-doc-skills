# -*- coding: utf-8 -*-
"""completion.py — 完成情况：回答“用户委托的审查还剩哪些工作”。

报告首页（build_report.py）、汇总脚本（assemble_report.py）和 run.py 的收尾输出共用这一份，
所以 HTML、Markdown 与最终回复是同一个结果。collect() 只读运行目录；write() 只写 completion.json。

三件事分开看：
  质量门禁       门禁 FAIL、被跳过或没跑时阻止正式交付，列出失败项 / 待执行的检查；
  委托范围完成度  按阶段列出已交 / 未交的任务 ID、失败原因和续跑动作。手工执行任务书的产出只要输出有效、
                并已回收，同样计入。没有派单板时不默认全部完成；动态生成的 S5/S6 要等上游交齐才算数。
  证据限制       语义条目的证据等级、未查证的低置信补充建议、N/A 的门禁项、旧 42 条是重放而不是重审等。

判定只有三种：
  deliverable  可交付       —— 门禁通过，已选任务全部交卷并回收，Word 已写回并终检；
  partial      阶段性结果   —— 门禁通过，但已选任务还有没做完的；
  blocked      阻止正式交付 —— 门禁 FAIL、被跳过或没跑，或本次是 --no-writeback 的调试运行。

用法：
  python -X utf8 scripts/report/completion.py --run _run/<slug>      # 打印完成情况（Markdown）并写 completion.json
  退出码：0 = 可交付；2 = 阶段性结果；1 = 阻止正式交付
"""
from __future__ import annotations

import argparse
import datetime as _dt
import html
import json
import sys
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parents[2]
for _p in (str(SKILL_ROOT / "scripts"), str(SKILL_ROOT / "scripts" / "open")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

SCHEMA = "dr-dr/completion@1"
DELIVERABLE, PARTIAL, BLOCKED = "deliverable", "partial", "blocked"
VERDICT_LABEL = {DELIVERABLE: "可交付", PARTIAL: "阶段性结果", BLOCKED: "阻止正式交付"}
VERDICT_CLS = {DELIVERABLE: "ok", PARTIAL: "warn", BLOCKED: "bad"}
STATE_LABEL = {"done": "已完成", "partial": "部分完成", "pending": "未完成", "running": "进行中",
               "failed": "有失败", "skipped": "已跳过", "na": "N/A", "off": "未启用", "limited": "证据受限"}
STATE_CLS = {"done": "ok", "partial": "warn", "pending": "warn", "running": "acc",
             "failed": "bad", "skipped": "bad", "na": "muted", "off": "muted", "limited": "muted"}
STAGE_NAMES = {
    "deterministic": "确定性阶段（抽取 / 证据 / 事实卡 / 计算复核 / 问题单）",
    "s4": "S4 整章深度审查",
    "s4_facts": "S4 事实卡冲突复核",
    "s4_calc": "S4 计算命题复核",
    "s4_strong": "S4 强制性条文逐条对照",
    "s5": "S5 两遍独立复核与仲裁",
    "s6": "S6 查证",
    "collect": "语义回收",
    "polish": "S6b 逐段润色",
    "briefs": "S7 批注提要",
    "s8": "S8 开放审查",
    "writeback": "写回 Word 与独立终检",
    "gate": "质量门禁",
}
STAGE_ORDER = ("deterministic", "s4", "s4_facts", "s4_calc", "s4_strong", "s5", "s6", "collect",
               "polish", "briefs", "s8", "writeback", "gate")
TASKBOOK_STAGES = ("s4", "s4_facts", "s4_calc", "s4_strong")      # run.py 生成任务书，产出靠人工或子代理交卷
CHAIN_STAGES = ("s4", "s5", "s6")                                  # 语义链；回收另算
STATIC_TEMPLATES = ("S5-cross-verify", "S6-verify")                # 索引里的通用静态模板：没人写产出就不算待办
SEM_KEY_ORDER = ("candidates", "rows", "fields", "results", "findings", "verified", "arbitration", "passes", "reviews")


def _load(p: Path, default=None):
    try:
        return json.loads(Path(p).read_text(encoding="utf-8-sig"))
    except Exception:
        return default


def _mtime(p: Path) -> float:
    try:
        return Path(p).stat().st_mtime
    except Exception:
        return 0.0


def classify(task_id, kind="") -> str | None:
    """任务 id / 模板名 → 所属阶段；认不出的返回 None。"""
    t, k = str(task_id or "").strip(), str(kind or "")
    if t.startswith("S5-pass") or t.startswith("S5-arb") or t.startswith("S5-arbitration") or t.startswith("S5-cross"):
        return "s5"
    if t.startswith("S6-verify") or t.startswith("S6-manual"):
        return "s6"
    if k == "s4_strong_articles" or t.startswith("S4-strong"):
        return "s4_strong"
    if k == "s4_fact_review" or t.startswith("S4-facts"):
        return "s4_facts"
    if k == "s4_calc_review" or t.startswith("S4-calc"):
        return "s4_calc"
    if t.startswith("S4-") or k == "s4_deep_review":
        return "s4"
    if t.startswith("S8") or k.startswith("S8"):
        return "s8"
    if t.startswith("S7"):
        return "briefs"
    return None


def output_ok(run: Path, output: str, expect=None) -> tuple[bool, str]:
    """产出是否有效：文件在、是合法 JSON 对象、关键数组在；派单板带 expect 的按它的 key 覆盖要求核。
    候选为零但结构合法的产出算有效（“查了、没发现问题”也是交卷）。"""
    p = Path(output) if Path(output).is_absolute() else run / output
    if not p.is_file():
        return False, "没有输出文件"
    if expect:
        import squad
        return squad._valid_output(run, {"output": output, "expect": expect})
    try:
        data = json.loads(p.read_text(encoding="utf-8-sig"))
    except Exception as e:
        return False, f"输出不是合法 JSON：{e}"
    if not isinstance(data, dict):
        return False, "输出 JSON 顶层不是对象"
    for k in SEM_KEY_ORDER:
        if k in data:
            v = data[k]
            ok = (isinstance(v, dict) and any(isinstance(x, list) for x in v.values())) if k == "passes" else isinstance(v, list)
            return (True, "") if ok else (False, f"{k} 不是数组")
    return True, ""          # 人工三审等其他合法对象：不设硬性结构要求，由回收器把关


def _candidates_in(run: Path, tasks: dict) -> int:
    """S4 产出里一共有多少条候选（判断 S5/S6 是否需要做）。"""
    n = 0
    for t in tasks.values():
        if t["stage"] != "s4" or not t["ok"]:
            continue
        data = _load(run / t["output"], {}) or {}
        if isinstance(data, dict):
            c = data.get("candidates")
            if isinstance(c, list):
                n += len(c)
    return n


def _calc_evidence_limits(run: Path) -> list:
    """本轮确定性计算复核是否全部“因句内证据不足按规则跳过”。

    只有 calc_checks.json 非空、每一条状态都是 skip/na 且写明原因时才成立。
    这类阶段不是“还有任务没交”：同一句里缺输入/口径无法唯一配对，规则已排除自动复算，
    结论标“证据受限”，不计未完成、不要求重跑。
    """
    checks = _load(run / "calc_checks.json", []) or []
    if not isinstance(checks, list) or not checks:
        return []
    out = []
    for c in checks:
        if not isinstance(c, dict) or str(c.get("status") or "").strip().lower() not in ("skip", "na"):
            return []
        reason = str(c.get("reason") or c.get("note") or "").strip()
        if not reason:
            return []
        out.append({"id": str(c.get("id") or ""), "rule": str(c.get("rule") or ""),
                    "rule_name": str(c.get("rule_name") or c.get("rule") or "计算复核"),
                    "loc": c.get("loc") or [], "status": str(c.get("status") or "").strip().lower(),
                    "reason": reason})
    return out


def inventory(run: Path, index: dict, board: dict | None) -> dict:
    """任务清单的并集：任务书索引 + 派单板账本 + tasks/out 里实际的产出文件（手工执行的任务书也计入）。
    每项带 ok（输出有效）与 state（派单板状态，不在板上的为 None）。"""
    tasks: dict = {}

    def add(tid, stage, output, kind=""):
        t = tasks.setdefault(tid, {"id": tid, "stage": stage, "output": "", "state": None,
                                   "note": "", "expect": None, "on_board": False})
        if output and not t["output"]:
            t["output"] = str(output).replace("\\", "/")
        return t

    for e in (index or {}).get("tasks", []) or []:
        if not isinstance(e, dict):
            continue
        tid = str(e.get("task_id") or "")
        if not tid or not e.get("output"):
            continue
        stage = classify(tid, e.get("template"))
        if not stage:
            continue
        if tid in STATIC_TEMPLATES and not (run / e["output"]).is_file():
            continue
        add(tid, stage, e["output"], e.get("template"))
    if board:
        import squad
        squad._scan_done(run, board, [])          # 只在内存里收 done 标记，不写回账本
        for tid, b in board.get("tasks", {}).items():
            stage = classify(tid, b.get("kind"))
            if not stage:
                continue
            t = add(str(tid), stage, b.get("output"), b.get("kind"))
            t.update(state=b.get("state"), note=str(b.get("last_note") or ""), expect=b.get("expect"), on_board=True)
    outdir = run / "tasks" / "out"
    if outdir.is_dir():
        for p in sorted(outdir.glob("*.json")):
            stage = classify(p.stem)
            if stage and p.stem not in tasks:
                add(p.stem, stage, f"tasks/out/{p.name}")
    for t in tasks.values():
        t["ok"], t["why"] = output_ok(run, t["output"], t["expect"]) if t["output"] else (False, "没有输出路径")
    return tasks


def _stage(key, state, items=None, note="", action="", total=None, done=None):
    """一个阶段的结果。续跑动作只在还没完成时才有意义（已完成 / N/A / 未启用的不给）。"""
    items = items or []
    if state in ("done", "na", "off", "limited"):
        action = ""
    failed = [{"id": t["id"], "note": t.get("note") or t.get("why") or ""} for t in items
              if not t["ok"] and t.get("state") in ("failed", "dead")]
    running = [t["id"] for t in items if not t["ok"] and t.get("state") == "running"]
    pending = [t["id"] for t in items if not t["ok"] and t.get("state") not in ("failed", "dead", "running")]
    return {"key": key, "name": STAGE_NAMES[key], "state": state, "label": STATE_LABEL[state],
            "total": len(items) if total is None else total,
            "done": sum(1 for t in items if t["ok"]) if done is None else done,
            "pending": pending, "failed": failed, "running": running, "note": note, "action": action}


def _from_items(key, items, empty_state, empty_note="", note_done="", action=""):
    """按一组任务的交卷情况定阶段状态。empty_state / empty_note：这组任务一个都没有时的状态与说明。"""
    if not items:
        return _stage(key, empty_state, note=empty_note, action=action)
    bad = [t for t in items if not t["ok"]]
    state = "done" if not bad else ("failed" if any(t.get("state") in ("failed", "dead") for t in bad)
                                     else "running" if any(t.get("state") == "running" for t in bad) else "partial")
    return _stage(key, state, items, note=note_done if state == "done" else "", action=action)


def _run_actions(key):
    return {
        "s4": "python -X utf8 scripts/squad.py --run <out> --lean --json next   # 派出待办；失败的用 squad retry <id>",
        "s4_facts": "按 tasks/S4-facts.md 逐条裁决后写 tasks/out/S4-facts.json，再带 --semantic-collect 重跑 run.py",
        "s4_calc": "按 tasks/S4-calc.md 复核命题后写 tasks/out/S4-calc.json，再重跑 run.py",
        "s4_strong": "按 tasks/S4-strong-articles.md 逐条对照后写 tasks/out/S4-strong-articles.json，再带 --semantic-collect 重跑 run.py",
        "s5": "python -X utf8 scripts/squad.py --run <out> --lean --json next   # 两遍复核 / 仲裁按批派出",
        "s6": "python -X utf8 scripts/squad.py --run <out> --lean --json next   # 查证按批派出",
    }.get(key, "")


def gate_stage(run: Path, cfg: dict, gate: dict | None) -> dict:
    last = cfg.get("last_run") or {}
    if last.get("skip_gate"):
        return _stage("gate", "skipped", note="本次带 --skip-gate，质量门禁没有运行", action="去掉 --skip-gate 重跑 run.py")
    if not gate:
        return _stage("gate", "pending", note="没有 gate/gate_report.json：质量门禁没有运行",
                      action="重跑 run.py（不带 --skip-gate），或单独跑 scripts/quality_gate.py --run <out>")
    checks = gate.get("checks") or []
    failing = [f"{c.get('id')}（{c.get('name', '')}）" for c in checks if c.get("status") == "FAIL"]
    na = [f"{c.get('id')}（{c.get('name', '')}）" for c in checks if c.get("status") == "N/A"]
    st = _stage("gate", "done" if gate.get("passed") else "failed",
                note=("；".join(f"失败：{x}" for x in failing) if failing else "全部检查通过"), total=len(checks),
                done=sum(1 for c in checks if c.get("status") == "PASS"))
    st.update(failing=failing, na=na, action="处理上面列出的失败项后重跑 run.py" if failing else "")
    return st


def collect(run) -> dict:
    """算出一份完成情况。只读运行目录。"""
    run = Path(run)
    cfg = _load(run / "run_config.json", {}) or {}
    index = _load(run / "tasks" / "index.json", {}) or {}
    gate = _load(run / "gate" / "gate_report.json", None)
    board = None
    try:
        import squad
        if squad.board_path(run).is_file():
            board = squad.load_board(run)
    except Exception:
        board = None
    sem = (board or {}).get("semantic") or {}
    tasks = inventory(run, index, board)
    of = [k for k in TASKBOOK_STAGES if any(t["stage"] == k for t in tasks.values())]
    has_taskbooks = bool(of) or bool(index.get("tasks"))
    stages = []

    # ---- 确定性阶段
    if (run / "issues.json").is_file():
        note = f"问题单 {len(_load(run / 'issues.json', []) or [])} 条"
        stages.append(_stage("deterministic", "done", note=note))
    else:
        stages.append(_stage("deterministic", "pending", note="还没有 issues.json（问题单未生成）",
                             action="重跑 run.py"))

    # ---- S4 各类任务书
    def items_of(k):
        return [t for t in tasks.values() if t["stage"] == k]

    s4 = _from_items("s4", items_of("s4"), "pending",
                     empty_note="任务书尚未生成" if not has_taskbooks else "本轮没有需要整章审查的章节块",
                     action=_run_actions("s4"))
    if s4["state"] == "done":
        s4["note"] = "候选 %d 条" % _candidates_in(run, tasks)
    stages.append(s4)
    calc_limits = _calc_evidence_limits(run) if cfg.get("packages") is None or "hydro" in (cfg.get("packages") or []) else []
    for k in ("s4_facts", "s4_calc"):
        st = _from_items(k, items_of(k), "na",
                         empty_note={"s4_facts": "本轮没有事实卡冲突，未生成复核任务书",
                                     "s4_calc": "本轮没有待复核的计算命题"}[k], action=_run_actions(k))
        if k == "s4_calc" and calc_limits and st["state"] in ("partial", "pending", "na"):
            reason_txt = "；".join(f"{x['id']} {x['rule_name']}：{x['reason']}" for x in calc_limits)
            st = _stage("s4_calc", "limited", total=len(calc_limits), done=0,
                        note=f"{len(calc_limits)} 条计算命题均无法自动复算（{reason_txt}）；列为证据限制，不要求重跑")
            st["evidence"] = calc_limits
        stages.append(st)
    strong = items_of("s4_strong")
    if not cfg.get("strong_articles") and not strong:
        stages.append(_stage("s4_strong", "off", note="未启用（启动确认第 ③ 项选否）"))
    else:
        st = _from_items("s4_strong", strong, "pending", empty_note="已启用，但任务书尚未生成", action=_run_actions("s4_strong"))
        if st["state"] == "done":
            st["note"] = "逐条结论已给出；合规判断来自模型或人，脚本不自动判"
        elif st["state"] in ("pending", "partial", "failed", "running"):
            st["note"] = "只有任务书，尚无逐条结论（不自动判合规）"
        stages.append(st)

    # ---- S5 / S6：动态生成，要看上游交没交齐
    n_cand = _candidates_in(run, tasks)
    zero = s4["state"] == "done" and n_cand == 0
    s5_items, s6_items = items_of("s5"), items_of("s6")
    if zero and not s5_items and not s6_items:
        stages.append(_stage("s5", "na", note="S4 零候选，无需两遍复核"))
        stages.append(_stage("s6", "na", note="S4 零候选，无需查证"))
    else:
        s5 = _from_items("s5", s5_items, "pending", empty_note="", action=_run_actions("s5"))
        if s5["state"] == "done":
            if s4["state"] != "done":
                s5.update(state="running", label=STATE_LABEL["running"], note="S4 还没交齐：S5 按批跟进，已交的批次都已复核")
            elif sem and not sem.get("s5_flushed"):
                s5.update(state="pending", label=STATE_LABEL["pending"],
                          note="已交的批次都已复核，但派单板还没把剩余候选打包", action=_run_actions("s5"))
            elif sem and int(sem.get("arb_pending") or 0) > 0:
                s5.update(state="pending", label=STATE_LABEL["pending"],
                          note=f"两遍结论不同的候选还有 {int(sem['arb_pending'])} 条没出仲裁片", action=_run_actions("s5"))
            else:
                low_s5 = int(sem.get("s5_low_conf") or 0) if sem else 0
                s5["note"] = "两遍复核与仲裁都已交卷" + (f"；置信度低于阈值的 {low_s5} 条跳过 S5，只列补充建议" if low_s5 else "")
        elif not s5_items:
            if s4["state"] == "done" and sem and sem.get("s5_flushed") and int(sem.get("s5_low_conf") or 0) > 0:
                s5.update(state="done", label=STATE_LABEL["done"], action="",
                          note=f"全部候选均低于置信度阈值（{int(sem['s5_low_conf'])} 条），跳过 S5，只列补充建议")
            else:
                s5["note"] = ("S4 还没交齐，候选尚未打包复核" if s4["state"] != "done" else
                              "S4 已交卷，候选尚未打包复核" + ("" if sem else "（没有派单板，无法确认是否都已派发）"))
        stages.append(s5)
        s6 = _from_items("s6", s6_items, "pending", empty_note="", action=_run_actions("s6"))
        if s6["state"] == "done":
            if s5["state"] != "done":
                s6.update(state="running", label=STATE_LABEL["running"], note="复核还没收口：S6 按批跟进，已定的候选都已查证")
            elif sem and int(sem.get("s6_pending") or 0) > 0:
                s6.update(state="pending", label=STATE_LABEL["pending"],
                          note=f"已定、置信度达标的候选还有 {int(sem['s6_pending'])} 条没打包查证", action=_run_actions("s6"))
            else:
                extra = []
                if sem and sem.get("s6_internal_skipped"):
                    extra.append(f"文内互证跳过 {int(sem['s6_internal_skipped'])} 条")
                if sem and sem.get("s6_low_conf"):
                    extra.append(f"置信度低于阈值的 {int(sem['s6_low_conf'])} 条不进 S6，只列补充建议")
                s6["note"] = "查证都已交卷" + ("；" + "；".join(extra) if extra else "")
        elif not s6_items:
            if sem and int(sem.get("s6_pending") or 0) > 0 and s5["state"] == "done":
                s6.update(note=f"已定、置信度达标的候选还有 {int(sem['s6_pending'])} 条没打包查证", action=_run_actions("s6"))
            elif s5["state"] == "done" and sem and int(sem.get("s6_pending") or 0) == 0 and (
                    int(sem.get("s6_internal_skipped") or 0) > 0 or int(sem.get("s5_low_conf") or 0) > 0):
                n_int = int(sem.get("s6_internal_skipped") or 0)
                s6.update(state="done", label=STATE_LABEL["done"], action="",
                          note=(f"文内互证条目（{n_int} 条）已跳过 S6 重复查证，无需额外查证任务"
                                if n_int else "无达到查证阈值的候选，无需 S6 查证"))
            else:
                s6["note"] = ("等两遍复核与仲裁收口后才生成查证任务" if s5["state"] != "done" else
                              "查证任务尚未生成" + ("" if sem else "（没有派单板，无法确认是否都已派发）"))
        stages.append(s6)

    # ---- 回收：产出交齐了还要回收进问题单才算完
    chain_keys = [s for s in stages if s["key"] in CHAIN_STAGES]
    chain_done = all(s["state"] in ("done", "na") for s in chain_keys)
    any_output = any(t["stage"] in CHAIN_STAGES for t in tasks.values())
    sr_path = run / "semantic_report.json"
    sr = _load(sr_path, None)
    newest = max((_mtime(run / t["output"]) for t in tasks.values() if t["stage"] in CHAIN_STAGES and t["output"]), default=0.0)
    fresh = bool(sr) and _mtime(sr_path) + 1.0 >= newest
    if not any_output:
        st = _stage("collect", "pending", note="S4–S6 还没有任何产出，没有可回收的内容",
                    action="任务交卷后带 --semantic-collect 重跑 run.py")
    elif fresh:
        c = (sr or {}).get("counts") or {}
        st = _stage("collect", "done", note=f"候选 {c.get('candidates', 0)} 条：采纳 {c.get('accepted', 0)}、"
                                           f"未采纳 {c.get('suggestions', 0)}、低置信补充 {c.get('supplements', 0)}")
    else:
        st = _stage("collect", "pending",
                    note=("产出已交卷但尚未回收" if chain_done else "等 S4–S6 交卷后回收（派单板会自动回收）") +
                         ("" if not sr else "；回收之后又有新产出，需要重新回收"),
                    action="带 --semantic-collect 重跑 run.py（与启动同配置）")
    stages.append(st)

    # ---- 润色
    ps = _load(run / "polish" / "polish_status.json", None)
    psum = _load(run / "polish" / "polish_summary.json", {}) or {}
    if not cfg.get("polish"):
        stages.append(_stage("polish", "off", note="未启用（启动确认第 ② 项选否）"))
    elif ps and ps.get("status") == "complete":
        stages.append(_stage("polish", "done", note=f"改动 {ps.get('changed', 0)} 段；来源 "
                                                   f"{psum.get('pass_engine') or ps.get('pass_engine') or '—'}"))
    else:
        why = (f"润色尚未收口（{(ps or {}).get('status') or '未运行'}）：等待外部改写 / 仲裁 / 查证产物"
               if ps else "润色阶段未运行")
        stages.append(_stage("polish", "pending", note=why,
                             action="补齐外部产物后重跑 run.py；改用 --polish no 须先向用户确认"))

    # ---- 写回与终检
    last = cfg.get("last_run") or {}
    word = next((p for p in run.glob("*校审修订*.docx")), None)
    verify = _load(run / "writeback" / "verify_report.json", None)
    if last.get("no_writeback"):
        wb = _stage("writeback", "skipped", note="本次带 --no-writeback：只跑到问题单，没有写回 Word（调试运行）",
                    action="去掉 --no-writeback 重跑 run.py")
    elif not verify:
        wb = _stage("writeback", "pending", note="没有 writeback/verify_report.json：写回终检没有运行", action="重跑 run.py")
    elif verify.get("ok") is True and word is not None:
        wb = _stage("writeback", "done", note=f"修订 {verify.get('revisions_written', 0)} 处、批注 {verify.get('comments_written', 0)} 条；接受/拒绝视图核对通过")
    elif verify.get("ok") is True:
        wb = _stage("writeback", "failed", note="写回终检通过，但运行目录里找不到带修订的 Word 文件",
                    action="重跑 run.py 重新写回")
    else:
        wb = _stage("writeback", "failed", note=f"写回终检未通过（ok={verify.get('ok')}）", action="按终检报告修正后重跑 run.py")
    stages.append(wb)

    # ---- S7 批注提要
    att = _load(run / "writeback" / "attach_report.json", None)
    n_comment = int((att or {}).get("comment_issues") or 0)
    fallback = int((att or {}).get("briefs_fallback") or 0)
    cb = _load(run / "writeback" / "comment_briefs.json", None)
    if wb["state"] == "skipped":
        stages.append(_stage("briefs", "na", note="没有写回，无批注提要"))
    elif not att:
        stages.append(_stage("briefs", "pending", note="还没有批注记录", action="重跑 run.py"))
    elif n_comment == 0:
        stages.append(_stage("briefs", "done", note="本轮没有需要写批注的问题"))
    elif (cb or {}).get("briefs") and not fallback and not (att or {}).get("briefs_stale"):
        stages.append(_stage("briefs", "done", note=f"{n_comment} 条批注都用了三行提要"))
    else:
        why = (f"{fallback}/{n_comment} 条批注没有提要，按字截断到半句" if fallback else
               f"没有 S7 批注提要，{n_comment} 条批注是脚本按字压缩生成的（常见半句结尾）")
        if (att or {}).get("briefs_stale"):
            why += "；提要与问题单对不上（issues 重排后要重写）"
        stages.append(_stage("briefs", "partial", note=why,
                             action="comment_briefs.py --run <out> --prepare → 写 tasks/out/S7-comment-brief.json → --collect → 带 --semantic-collect 重跑 run.py"))

    # ---- S8 开放审查
    if not cfg.get("open"):
        stages.append(_stage("s8", "off", note="未启用（启动确认第 ⑤ 项选否）"))
    else:
        osum = _load(run / "open" / "summary.json", None)
        if not osum:
            stages.append(_stage("s8", "pending", note="开放审查尚未发线",
                                 action="python -X utf8 scripts/squad.py --run <out> --lean --json next"))
        elif osum.get("tier") == "fast":
            u = osum.get("units") or {}
            total, launched = int(u.get("total") or 0), int(u.get("launched") or 0)
            queued, unfinished = int(u.get("queued") or 0), int(u.get("unfinished") or 0)
            if total and launched >= total and not queued and not unfinished:
                stages.append(_stage("s8", "done", total=total, done=total, note=f"{total} 块都已读完并收卷"))
            else:
                stages.append(_stage("s8", "partial", total=total, done=max(0, launched - unfinished),
                                     note=f"全文 {total} 块：已读 {launched} 块，其中 {unfinished} 块没读完，{queued} 块还在排队",
                                     action=("python -X utf8 scripts/squad.py --run <out> --lean --json next   # 续派排队的块" if queued else
                                             "没读完的块要人工决定是否重读；交付说明里写明哪些块没读完")))
        else:
            ol, fm = osum.get("lines") or {}, osum.get("findings") or {}
            unrev = int(fm.get("unreviewed") or 0)
            undecided = int((fm.get("by_disposition") or {}).get("undecided") or 0)
            rec_book = (run / "tasks" / "S8-reconcile.md").is_file()
            rec_out = output_ok(run, "tasks/out/S8-reconcile.json")[0] if rec_book else True
            unfinished_lines = sum(1 for x in (ol.get("detail") or []) if x.get("outcome") == "unfinished")
            pending_bits = []
            if int(ol.get("queued") or 0) or unfinished_lines:
                pending_bits.append(f"调查线排队 {int(ol.get('queued') or 0)} 条、未查完 {unfinished_lines} 条")
            if unrev:
                pending_bits.append(f"待复核 {unrev} 条")
            if undecided:
                pending_bits.append(f"未定论 {undecided} 条")
            if rec_book and not rec_out:
                pending_bits.append("归并任务书未交卷")
            if pending_bits:
                stages.append(_stage("s8", "partial", total=int(ol.get("total") or 0), done=int(ol.get("launched") or 0),
                                     note="；".join(pending_bits),
                                     action="python -X utf8 scripts/squad.py --run <out> --lean --json next   # 复核 / 定论 / 归并按章推进"))
            else:
                stages.append(_stage("s8", "done", note=f"调查线 {ol.get('launched', 0)} 条都已收口，发现全部定论"))

    # ---- 质量门禁
    stages.append(gate_stage(run, cfg, gate))

    by_key = {s["key"]: s for s in stages}
    ordered = [by_key[k] for k in STAGE_ORDER if k in by_key]
    open_tasks = [t for t in tasks.values() if t["stage"] in TASKBOOK_STAGES + CHAIN_STAGES[1:]]
    limits = evidence_limits(run, cfg, gate, by_key, osum=_load(run / "open" / "summary.json", None) or {})

    gate_state = by_key["gate"]["state"]
    wb_state = by_key["writeback"]["state"]
    if gate_state != "done":
        verdict = BLOCKED
    elif wb_state == "skipped":
        verdict = BLOCKED
    elif all(s["state"] in ("done", "na", "off", "limited") for s in ordered):
        verdict = DELIVERABLE
    else:
        verdict = PARTIAL
    reasons = []
    if gate_state == "failed":
        reasons.append("质量门禁 FAIL：" + "；".join(by_key["gate"].get("failing") or []))
    elif gate_state == "skipped":
        reasons.append("质量门禁被跳过（--skip-gate）")
    elif gate_state == "pending":
        reasons.append("质量门禁没有运行")
    if wb_state == "skipped":
        reasons.append("未写回 Word（--no-writeback 调试运行）")
    return {
        "schema": SCHEMA,
        "generated_at": _dt.datetime.now().isoformat(timespec="seconds"),
        "run": str(run),
        "verdict": verdict, "verdict_label": VERDICT_LABEL[verdict],
        "reasons": reasons,
        "summary": summary_text(ordered, verdict, reasons),
        "stages": ordered,
        "limits": limits,
        "counts": {"delegated_tasks": len(tasks),               # 有任务书或在账本里的全部任务（含 S8）
                   "delivered": sum(1 for t in tasks.values() if t["ok"]),
                   "semantic_tasks": len(open_tasks),            # 其中 S4–S6 的
                   "failed": sum(len(s["failed"]) for s in ordered),
                   "n_a": len(by_key["gate"].get("na") or [])},
        "scope": {
            "executed": [s["name"] for s in ordered if s["state"] == "done"],
            "evidence_limited": [s["name"] for s in ordered if s["state"] == "limited"],
            "not_enabled": [s["name"] for s in ordered if s["state"] == "off"],
            "n_a": [f"{s['name']}：{s['note']}" for s in ordered if s["state"] == "na"],
        },
        "board": bool(board),
        "semantic_stage": sem.get("stage"),
        "config": {k: cfg.get(k) for k in ("mode", "packages", "polish", "strong_articles", "open", "open_tier",
                                           "open_writeback", "fact_area", "golden", "legacy_findings", "status")},
    }


def summary_text(stages, verdict, reasons) -> str:
    """一句话说清审到哪了（与方案 §3.1 的示例同一口径）。"""
    if verdict == BLOCKED:
        head = "产物检查未通过或未执行，不能正式交付：" + "；".join(reasons) + "。"
    else:
        head = "产物检查通过。"
    by = {s["key"]: s for s in stages}
    bits = []

    def short(ids, n=6):
        ids = list(ids)
        return "、".join(str(x) for x in ids[:n]) + (f" 等 {len(ids)} 个" if len(ids) > n else "")

    s4 = by.get("s4")
    if s4 is not None:
        if s4["state"] == "done":
            bits.append(f"整章审查已全部完成（{s4['total']} 组）")
        elif s4["total"]:
            left = s4["total"] - s4["done"]
            bits.append(f"整章审查已完成 {s4['done']}/{s4['total']}，另有 {left} 个任务待提交"
                        + (f"（{short([x['id'] for x in s4['failed']])} 失败）" if s4["failed"] else ""))
        else:
            bits.append("整章审查任务书尚未生成")
    for k, label in (("s4_facts", "事实卡冲突复核"), ("s4_calc", "计算命题复核")):
        s = by.get(k)
        if s is None or s["state"] in ("na", "done"):
            continue
        if s["state"] == "limited":
            bits.append(f"{label}证据受限（{s['total']} 条命题均无法自动复算，原因已列）")
        else:
            bits.append(f"{label}完成 {s['done']}/{s['total']}" if s["total"] else f"{label}任务书未生成")
    s = by.get("s4_strong")
    if s is not None:
        if s["state"] == "off":
            bits.append("强条对照未启用")
        elif s["state"] == "done":
            bits.append("强制性条文逐条对照已给出结论")
        elif s["total"]:
            bits.append(f"强条已生成 {s['total']} 份任务书，逐条结论已交 {s['done']} 份" if s["done"]
                        else f"强条已生成 {s['total']} 份任务书，尚无逐条结论")
        else:
            bits.append("强条对照已启用，任务书未生成")
    left = []
    for k, label in (("s5", "两遍复核与仲裁"), ("s6", "查证")):
        s = by.get(k)
        if s is None or s["state"] in ("na", "done"):
            continue
        if s["total"]:
            left.append(f"{label} {s['total'] - s['done']} 份待交")
        else:
            left.append(f"{label}尚未开始" if s["state"] == "pending" else f"{label}进行中")
    c = by.get("collect")
    if c is not None and c["state"] != "done":
        left.append("语义产出尚未回收")
    if left:
        bits.append("；".join(left))
    p = by.get("polish")
    if p is not None:
        bits.append({"off": "润色未启用", "done": "逐段润色已收口"}.get(p["state"], "逐段润色尚未收口"))
    s8 = by.get("s8")
    if s8 is not None:
        if s8["state"] == "off":
            bits.append("开放审查已关闭")
        elif s8["state"] == "done":
            bits.append(f"开放审查 {s8['total']} 块都已读完")
        elif s8["total"]:
            bits.append(f"开放审查已读 {s8['done']}/{s8['total']} 块")
        else:
            bits.append("开放审查尚未发线")
    wb = by.get("writeback")
    if wb is not None and wb["state"] == "done":
        bits.append("Word 修订与批注已写回并通过终检")
    return head + "。".join(b for b in bits if b) + ("。" if any(bits) else "")


def evidence_limits(run: Path, cfg: dict, gate, by_key: dict, osum: dict | None = None) -> list:
    """证据限制：读的人要知道哪些结论不是“查实”的。"""
    run = Path(run)
    out = []
    issues = _load(run / "issues.json", []) or []
    sem_issues = [i for i in issues if isinstance(i, dict) and i.get("source") == "semantic"]
    if sem_issues:
        e4 = sum(1 for i in sem_issues if i.get("evi") == "E4")
        out.append(f"深度语义问题 {len(sem_issues)} 条中 {e4} 条是模型判断（E4），{len(sem_issues) - e4} 条经 S6 查证给出处"
                   "（E2/E3）；全部只批注、不改字")
    open_issues = [i for i in issues if isinstance(i, dict) and i.get("source") == "open"]
    osum = osum or {}
    if open_issues or osum:
        tier = osum.get("tier_label") or osum.get("tier") or ""
        if osum.get("tier") == "fast":
            out.append(f"开放审查（{tier or '速审档'}）由读者通读后直接写处置，未经独立复核；"
                       "“直接改”的条目交付前须主会话回原文抽查（s8_host.py --stage spotcheck），脚本无法判断抽查是否做过")
        else:
            out.append("开放审查发现过了复核与定论才入单；模型判断只批注，数字只给改法不自动改")
    sup = _load(run / "supplements.json", []) or []
    if sup:
        unverified = sum(1 for s in sup if (s.get("s6") or {}).get("state") not in ("ok", "failed"))
        out.append(f"低置信补充建议 {len(sup)} 条只列不并、不写批注（其中 {unverified} 条未做 S6 查证）")
    if cfg.get("legacy_findings"):
        out.append("旧 42 条：本次是把金标准里的旧结论重放进来做回归，不是重新审查；不能据此说旧 42 条“通过”")
    else:
        out.append("未提供旧 42 条结论：问题单里只有确定性规则直出的条目，旧的语义条目要靠任务书产出")
    ps = _load(run / "polish" / "polish_summary.json", {}) or {}
    if cfg.get("polish") and ps.get("pass_engine") == "lint_auto_fix_deterministic":
        out.append("逐段润色这次只做了确定性规则检查（标点体例），不是两遍语义改写")
    elif cfg.get("polish") and by_key.get("polish", {}).get("state") == "done":
        out.append("逐段润色结论来自模型改写，须经作者确认")
    for x in (by_key.get("gate") or {}).get("na") or []:
        out.append(f"门禁 {x} 为 N/A，不算通过")
    calc = by_key.get("s4_calc") or {}
    if calc.get("state") == "limited":
        ev = calc.get("evidence") or []
        detail = "；".join(f"{x.get('id', '')}（{x.get('rule_name', '计算复核')}）：{x.get('reason', '')}" for x in ev)
        out.append(f"计算命题复核证据受限：{len(ev)} 条均因同一句内输入缺失或口径无法唯一配对，规则已排除自动复算"
                   f"（{detail}）；已列待复核命题 calc/pending_propositions.json，不是任务未完成，不要求重跑")
    if cfg.get("open") and not cfg.get("open_writeback"):
        out.append("开放发现只进报告，没有写入 Word 批注（--open-writeback no）")
    if not (run / "tasks" / "squad" / "board.json").is_file() and (run / "tasks" / "index.json").is_file():
        out.append("没有派单板（tasks/squad/board.json）：无法确认两遍复核、查证是否全部派发与交齐，只按已有产出计")
    return out


def render_console(c: dict) -> str:
    """最终回复用的纯文本：与报告首页同一个结果（判定、摘要、未完成的阶段与续跑动作、证据限制）。"""
    lines = [f"[审完了吗] {c['verdict_label']}　{c['summary']}"]
    for x in c.get("reasons") or []:
        if c["verdict"] == BLOCKED:
            lines.append(f"  · 阻塞：{x}")
    for s in c["stages"]:
        if s["state"] in ("done", "off", "na"):
            continue
        cnt = f"（{s['done']}/{s['total']}）" if s["total"] else ""
        lines.append(f"  · {s['name']}{cnt}：{s['label']}" + (f"——{s['note']}" if s.get("note") else ""))
        ids = ([x if isinstance(x, str) else x["id"] for x in s.get("pending") or []] + [x["id"] for x in s.get("failed") or []]
               + list(s.get("running") or []))
        if ids:
            lines.append(f"      待交/失败：{_join(ids)}")
        if s.get("action"):
            lines.append(f"      下一步：{s['action']}")
    lines.append("  证据限制：")
    lines += [f"      - {x}" for x in c["limits"]]
    return "\n".join(lines)


def render_markdown(c: dict) -> str:
    lines = [f"## 审完了吗　**{c['verdict_label']}**", "", f"> {c['summary']}", ""]
    if c.get("reasons") and c["verdict"] == BLOCKED:
        lines += [f"- {x}" for x in c["reasons"]]
        lines.append("")
    lines += ["| 阶段 | 状态 | 已交 / 应交 | 说明 | 缺失或失败 | 续跑动作 |", "|---|---|---|---|---|---|"]
    for s in c["stages"]:
        cnt = f"{s['done']} / {s['total']}" if s["total"] else "—"
        miss = []
        if s.get("pending"):
            miss.append("待交：" + _join([x if isinstance(x, str) else x["id"] for x in s["pending"]]))
        for f in s.get("failed") or []:
            miss.append(f"失败 {f['id']}：{f.get('note') or '—'}")
        if s.get("running"):
            miss.append("进行中：" + _join(s["running"]))
        lines.append("| " + " | ".join(_md(x) for x in (
            s["name"], s["label"], cnt, s.get("note") or "", "；".join(miss), s.get("action") or "")) + " |")
    lines.append("")
    if c["scope"]["executed"]:
        lines.append("**实际执行范围**：" + "；".join(c["scope"]["executed"]))
    if c["scope"].get("evidence_limited"):
        lines.append("**证据受限（不算未完成）**：" + "；".join(c["scope"]["evidence_limited"]))
    if c["scope"]["not_enabled"]:
        lines.append("**未启用**：" + "；".join(c["scope"]["not_enabled"]))
    if c["scope"]["n_a"]:
        lines.append("**N/A**：" + "；".join(c["scope"]["n_a"]))
    lines += ["", "**证据限制**", ""] + [f"- {x}" for x in c["limits"]]
    return "\n".join(lines) + "\n"


def render_html(c: dict) -> str:
    esc = lambda x: html.escape("" if x is None else str(x), quote=True)   # noqa: E731

    def chip(text, cls="muted"):
        return f'<span class="chip {cls}">{esc(text)}</span>'

    rows = []
    for s in c["stages"]:
        miss = []
        if s.get("pending"):
            miss.append("待交：" + esc(_join([x if isinstance(x, str) else x["id"] for x in s["pending"]])))
        for f in s.get("failed") or []:
            miss.append(f"失败 {esc(f['id'])}：{esc(f.get('note') or '—')}")
        if s.get("running"):
            miss.append("进行中：" + esc(_join(s["running"])))
        rows.append("<tr>" + "".join(f"<td>{x}</td>" for x in (
            f"<b>{esc(s['name'])}</b>", chip(s["label"], STATE_CLS.get(s["state"], "muted")),
            esc(f"{s['done']} / {s['total']}" if s["total"] else "—"), esc(s.get("note") or ""),
            "<br>".join(miss) or "—",
            f"<code>{esc(s['action'])}</code>" if s.get("action") else "")) + "</tr>")
    reasons = "".join(f'<li>{esc(x)}</li>' for x in (c.get("reasons") or [])) if c["verdict"] == BLOCKED else ""
    scope = "".join(
        f'<p class="small"><b>{esc(k)}</b>：{esc("；".join(v))}</p>' for k, v in
        (("实际执行范围", c["scope"]["executed"]), ("证据受限（不算未完成）", c["scope"].get("evidence_limited") or []),
         ("未启用", c["scope"]["not_enabled"]), ("N/A", c["scope"]["n_a"])) if v)
    vcls = VERDICT_CLS.get(c["verdict"], "muted")
    return f"""
<section id="completion">
<h2>零、审完了吗　{chip(c['verdict_label'], vcls)}</h2>
<p class="lead">{esc(c['summary'])}</p>
{('<ul class="tight">' + reasons + '</ul>') if reasons else ''}
<div class="table-wrap"><table><thead><tr><th>阶段</th><th>状态</th><th>已交 / 应交</th><th>说明</th><th>缺失或失败</th><th>续跑动作</th></tr></thead><tbody>{''.join(rows)}</tbody></table></div>
{scope}
<h3>证据限制</h3>
<ul class="tight">{''.join(f'<li>{esc(x)}</li>' for x in c['limits'])}</ul>
<p class="small">机器可读：<a href="completion.json">completion.json</a>。没有派单板时不默认全部完成；手工执行的任务书按有效产出与回收记录计入。</p>
</section>"""


def _join(xs, n=8) -> str:
    xs = [str(x) for x in xs]
    return "、".join(xs[:n]) + (f" 等 {len(xs)} 个" if len(xs) > n else "")


def _md(x) -> str:
    return str(x if x is not None else "").replace("|", "\\|").replace("\n", " ")


def write(run, c: dict) -> Path:
    run = Path(run)
    p = run / "completion.json"
    tmp = run / "completion.json.tmp"
    tmp.write_text(json.dumps(c, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(p)
    return p


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="完成情况：用户委托的审查还剩哪些工作")
    ap.add_argument("--run", required=True)
    ap.add_argument("--no-write", action="store_true", help="只打印，不写 completion.json")
    a = ap.parse_args(argv)
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    c = collect(a.run)
    if not a.no_write:
        write(a.run, c)
    print(render_markdown(c))
    return 0 if c["verdict"] == DELIVERABLE else (1 if c["verdict"] == BLOCKED else 2)


if __name__ == "__main__":
    sys.exit(main())
