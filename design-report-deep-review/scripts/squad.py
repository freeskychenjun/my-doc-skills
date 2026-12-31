# -*- coding: utf-8 -*-
"""squad.py — 统一 4 槽派单板：S4→S5→S6 与 S8 都走同一套认领/补位。

为什么要它：旧流程里主会话要自己从长清单里「扣掉在跑的」才能保持并发 ≤4；速审档还要
`sleep` 轮询 worker。本脚本把「谁在跑、谁刚交卷、下一个派谁、什么时候该收口」放进
`<run>/tasks/squad/board.json`，主会话只做：派派单、收完成通知、再 `next`。

子代理契约（与任务书内容无关）：
  1. 读分配里的 taskbook，产出写到 output；
  2. **全部做完并写完 output 后**，最后一步写完成标记 done（JSON: {"task_id": ..., "status": "done"}）；
  3. 不得只凭 outcome=finding / 部分条目 / 计划交差就写 done；没写完不写。

主会话每完成一个子代理只做一次 `squad complete <id>`（运行时通知路径）或 `squad next`
（等自己写了 done 标记的 worker）；不要再按批等、也不要 sleep 轮询。全局同时在跑 ≤ 槽位（默认 4），
S4/S5/S6/S8 共用同一本账。

常用（--run 建议写绝对路径；--scope/--json/--slots 是全局选项，写在子命令**之前**）：
  python scripts/squad.py --run <RUN> --json next [--limit N]
  python scripts/squad.py --run <RUN> --scope semantic --json next
  python scripts/squad.py --run <RUN> wait --timeout 900
  python scripts/squad.py --run <RUN> --json watch --timeout 1800   # 用后台 bash 启动；卡住/落盘进展就退出唤醒
  python scripts/squad.py --run <RUN> complete <普通任务id> [<普通任务id> ...]
  python scripts/squad.py --run <RUN> fail <任务id> --note "runtime..."
  python scripts/squad.py --run <RUN> retry <任务id> [--force]
  python scripts/squad.py --run <RUN> bind <任务id> <runtime_run_id>
  python scripts/squad.py --run <RUN> reconcile --failed-run <runtime_run_id> [--no-retry]
  python scripts/squad.py --run <RUN> --json runtime-sync --active-file <完整存活快照.json>
  python scripts/squad.py --run <RUN> --json status

2026-12-22 崩溃加固（实测四次子进程消失）：running 任务有租约（--lease-min 默认 25 分钟），
以 max(输出文件 mtime、进度心跳文件 mtime、claimed_at) 为最后活动时间；超时自动标 failed
（attempts < --max-attempts 默认 3 时自动回 pending 等下一次 next 重派，否则标 dead 等人工）。
worker prompt 要求开工先落盘 JSON 骨架、每完成 1–2 条整体重写一次输出文件并写进度心跳
<run>/tasks/squad/progress/<task_id>.json；重派时 prompt 会指出已有部分输出（保留续写）。

2026-12-22 复测追加：复测中一次真实子进程在写出空骨架后结束，运行时没推送失败通知。
因此不能只等通知：`watch` 由主会话放在后台，runner 超过 --stall-min（默认 5 分钟）没有
输出/心跳或写出 done 标记就退出；它只读告警，不自动重派仍可能存活的 worker。
拿到运行时活动任务快照后用 `runtime-sync --active-file ...` 对账：已绑定 run_id 却不在
完整存活快照里的 running 任务会按重试上限待重派；未绑定任务列入 unverified 交人排查。
每次重派/重新认领都 retire 旧 runtime_run_id：旧 run 的迟到通知不会误伤新尝试，新尝试
派出后必须重新 `bind`。

任务 id 用 assignments[].task_id 原值：语义包是 S4-facts / S5-pass1-b01 / S5-arb-b01 /
S6-verify-b01 等；速审读者是 L01…（s8_host 内是 line_id，不是 S8-line-L01 文件主名）。
完整/深度 S8 的 task_id 形如 S8-line-Lxx / S8-review-Lxx / S8-dispose-CHxx 等。

`next` 只认领当前空闲槽位，并把分配（含可直接交给子代理的 prompt）打在 assignments 里。
本脚本不调用任何模型，只做本地账本/脚本调度。
"""
from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import sys
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
for _p in (str(ROOT / "scripts"), str(ROOT / "scripts" / "issues"), str(ROOT / "scripts" / "open")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

SCHEMA = "dr-dr/squad-board@1"
DEFAULT_SLOTS = 4
MAX_SLOTS = 16            # --slots 允许的上限（2026-12-23 实测 8 路后放开；默认仍是 4）
SEMANTIC_STAGES = {"S4", "S5", "S6"}
ARB_CHUNK = 14
ARB_MIN = 6               # 攒够几条两遍冲突就出一片仲裁；S5 两遍都交齐后不论多少都出
ARB_EARLY_MIN = 3         # 出现空闲槽位时提前出仲裁片的下限
S5_BATCH = 32
S5_EARLY_MIN = 12         # 出现空闲槽位时提前冲刷 S5 的候选下限
S5_MAX_BYTES = 90 * 1024  # 一批 S5 证据包的字节数上限（到了就收批）
S6_BATCH = 24
S6_EARLY_MIN = 12         # 出现空闲槽位时提前冲刷 S6 的候选下限
S6_MAX_BYTES = 110 * 1024
MIN_CONFIDENCE = 0.7      # 与回收阈值一致：置信度低于它的候选不进 S6（只会进“低置信补充建议”）
LEASE_MIN = 25.0          # running 任务多久无输出/心跳更新判为超时（分钟）
MAX_ATTEMPTS = 3          # 自动重派次数上限（attempts 到上限后超时标 dead）
STALL_MIN = 15.0          # 未知阶段/无 --stall-min 时的软告警阈值（不自动重派）
STALL_MIN_BY_STAGE = {"S4": 15.0, "S5": 15.0, "S6": 15.0, "S8": 20.0}
WATCH_TIMEOUT = 1800.0    # watch 单次后台运行上限（秒）
WATCH_INTERVAL = 2.0      # watch / wait 默认轮询间隔（秒；本地 stat 几乎零开销，大幅降低唤醒延迟）
# 认领顺序：S4 → S5 两遍 → 仲裁 → S6 → S8 → S7 → 其他。前四个是一条链（后一步要等前一步的产出），链上的优先；
# S8 与这条链无关，排在后面填空槽；S7 批注提要在问题单定稿后并行跑。同级之内按权重从大到小派。
STAGE_RANK = {"S4": 0, "S5": 1, "S6": 3, "S8": 4, "S7": 5}
KIND_RANK = {"S5-arb": 2, "S6-verify": 3, "S7-brief": 5}
PROMPT_PREFIX = ("scripts/ 下的任何 .py、README.md、SKILL.md、开发方案.md 都不用读：任务书已经写全了你需要的规则和工具，"
                 "查原文只用任务书里的查证工具，不要自己写 python 去解析文档模型，也不要列目录摸索")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _load(p: Path, default=None):
    try:
        return json.loads(p.read_text(encoding="utf-8-sig"))
    except Exception:
        return default


def _dump(p: Path, obj) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, p)


def _abs(run: Path, rel: str) -> Path:
    p = Path(rel)
    return p if p.is_absolute() else (run / p)


def _rel(run: Path, p: Path) -> str:
    try:
        return p.resolve().relative_to(run.resolve()).as_posix()
    except Exception:
        return str(p).replace("\\", "/")


def _safe_name(task_id: str) -> str:
    return "".join(c if (c.isalnum() or c in "-_.") else "_" for c in task_id)


def board_path(run: Path) -> Path:
    return run / "tasks" / "squad" / "board.json"


def done_path(run: Path, task_id: str) -> Path:
    return run / "tasks" / "squad" / "done" / f"{_safe_name(task_id)}.json"


def progress_path(run: Path, task_id: str) -> Path:
    return run / "tasks" / "squad" / "progress" / f"{_safe_name(task_id)}.json"


def watch_path(run: Path) -> Path:
    return run / "tasks" / "squad" / "watch_result.json"


def _parse_ts(s: str | None) -> float:
    try:
        return datetime.fromisoformat(str(s).replace("Z", "+00:00")).timestamp()
    except Exception:
        return 0.0


def _mtime(p: Path) -> float:
    try:
        return p.stat().st_mtime if p.is_file() else 0.0
    except Exception:
        return 0.0


def _heartbeat_ts(run: Path, t: dict) -> float:
    """任务最后活动时间：输出文件/进度心跳文件 mtime 与 claimed_at 的较大者。"""
    return max(_mtime(_abs(run, t.get("output") or "")),
               _mtime(progress_path(run, str(t.get("id")))),
               _parse_ts(t.get("claimed_at")))


def _clear_done_marker(run: Path, tid: str) -> None:
    """把上一轮的 done 标记挪到 done_old，避免重派后立刻被当完成。"""
    mp = done_path(run, tid)
    if mp.exists():
        old = run / "tasks" / "squad" / "done_old"
        old.mkdir(parents=True, exist_ok=True)
        os.replace(mp, old / f"{_safe_name(tid)}.{int(time.time())}.json")


def _retire_runtime_binding(board: dict, t: dict) -> None:
    """retire 本次尝试的 runtime_run_id：旧通知不得误伤重派后的新尝试。"""
    rid = str(t.get("runtime_run_id") or "").strip()
    if rid:
        hist = t.setdefault("previous_runtime_run_ids", [])
        if rid not in hist:
            hist.append(rid)
        ids = board.setdefault("run_ids", {})
        if ids.get(rid) == t["id"]:
            ids.pop(rid, None)
    t.pop("runtime_run_id", None)
    t.pop("bound_at", None)
    t.pop("bound_attempts", None)


def _entry_count(data: dict) -> int:
    for k in ("candidates", "findings", "fields", "verified", "arbitration", "results", "rows"):
        v = data.get(k)
        if isinstance(v, list):
            return len(v)
    return 0


def _partial_info(run: Path, t: dict) -> dict | None:
    """重派时识别输出文件里的已有部分结果，供 prompt 提示保留续写。"""
    p = _abs(run, t.get("output") or "")
    if not t.get("output") or not p.is_file():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8-sig"))
    except Exception:
        return {"kind": "unreadable", "text": "已有输出文件但不是合法 JSON（可能写了一半）：请重读其中可用的部分，整体重写为合法 JSON。"}
    if not isinstance(data, dict):
        return None
    ex = t.get("expect")
    if isinstance(ex, dict):
        kind = ex.get("kind")
        want = [str(x) for x in (ex.get("keys") or [])]
        arr, label = None, ""
        if kind == "s5":
            passes = data.get("passes")
            if isinstance(passes, dict):
                arr = passes.get(ex.get("pass"))
            label = f"passes.{ex.get('pass')}"
        elif kind == "s5_arb":
            arr, label = data.get("arbitration"), "arbitration"
        elif kind == "s6":
            arr, label = data.get("verified"), "verified"
        if isinstance(arr, list) and want:
            have = {str(x.get("candidate_key")) for x in arr if isinstance(x, dict) and x.get("candidate_key")}
            missing = [k for k in want if k not in have]
            if missing:
                return {"kind": "keys", "have": len(want) - len(missing), "total": len(want),
                        "missing": missing, "label": label}
            return None
    n = _entry_count(data)
    if n > 0:
        return {"kind": "entries", "have": n}
    return None


def load_board(run: Path, max_slots: int = DEFAULT_SLOTS) -> dict:
    run = Path(run)
    board = _load(board_path(run), None)
    if not isinstance(board, dict) or board.get("schema") != SCHEMA:
        board = {"schema": SCHEMA, "run": str(run), "created": _now(), "tasks": {},
                 "semantic": {"stage": "s4"}, "max_slots": max_slots}
    board.setdefault("tasks", {})
    board.setdefault("semantic", {"stage": "s4"})
    board.setdefault("max_slots", max_slots)
    if max_slots:
        board["max_slots"] = int(max_slots)
    return board


def save_board(run: Path, board: dict) -> None:
    board["updated"] = _now()
    _dump(board_path(Path(run)), board)


def counts(board: dict) -> dict:
    c = Counter(t.get("state") for t in board["tasks"].values())
    return {k: c.get(k, 0) for k in ("pending", "running", "complete", "failed", "dead")}


def _running_brief(run: Path, t: dict, now: float | None = None) -> dict:
    now = time.time() if now is None else now
    prog = _load(progress_path(run, str(t.get("id"))), None)
    if isinstance(prog, dict):
        progress = {"done": prog.get("done"), "total": prog.get("total")}
        if prog.get("note"):
            progress["note"] = str(prog.get("note"))[:200]
    else:
        progress = None
    return {"id": t["id"], "stage": t.get("stage"), "kind": t.get("kind"),
            "claimed_at": t.get("claimed_at"), "attempts": t.get("attempts", 0),
            "runtime_run_id": str(t.get("runtime_run_id") or ""),
            "progress": progress,
            "idle_min": round(max(0.0, now - _heartbeat_ts(run, t)) / 60.0, 1)}


def summary(board: dict, scope: str = "all", run: Path | None = None) -> dict:
    c = counts(board)
    tasks = list(board["tasks"].values())
    run_entries = [_running_brief(run, t) for t in tasks
                   if t.get("state") == "running"] if run is not None else []
    pend = [{"id": t["id"], "stage": t.get("stage"), "kind": t.get("kind"),
             "attempts": t.get("attempts", 0)}
            for t in tasks if t.get("state") == "pending"]
    fail = [{"id": t["id"], "note": t.get("last_note", "")} for t in tasks if t.get("state") == "failed"]
    dead = [{"id": t["id"], "note": t.get("last_note", "")} for t in tasks if t.get("state") == "dead"]
    return {"counts": c, "max_slots": board.get("max_slots", DEFAULT_SLOTS), "scope": scope,
            "running": run_entries, "pending": pend, "failed": fail, "dead": dead,
            "lease_min": board.get("lease_min", LEASE_MIN),
            "max_attempts": board.get("max_attempts", MAX_ATTEMPTS),
            "semantic_phase": (board.get("semantic") or {}).get("stage", "s4"),
            "semantic_error": (board.get("semantic") or {}).get("last_error", "")}


def _prompt(run: Path, t: dict) -> str:
    out = _abs(run, t["output"])
    book = _abs(run, t["taskbook"])
    done = done_path(run, t["id"])
    prog = progress_path(run, t["id"])
    wcmd = _writer_cmd(run, t["id"], t["output"])
    vcmd = _validate_cmd(run, t["id"], t["output"])
    lines = [
        f"你是任务 {t['id']} 的子代理（{t.get('kind', '')}）。",
        f"请先完整阅读任务书：{book.as_posix()}",
        "按任务书执行，只把约定产出写到：",
        f"  {out.as_posix()}",
        "相对路径以本次运行目录为根：",
        f"  {run.as_posix()}",
        "要求：",
        f"- **{PROMPT_PREFIX}**。不要修改其它任务产出、不要改动 skill 脚本。",
        f"- **开工第一件事（硬要求）**：先看输出文件是否已存在有效内容；长任务先用 `{wcmd} init` 建骨架（已有内容不会覆盖），再做阅读/核对。不要长时间只调工具不落盘。",
        f"- **增量追加落盘（不要每条整体重写整个文件）**：每完成 5–8 条（短任务可一次写完）调用 `{wcmd} append` 只传入新增条目，脚本会原子合并落盘并**自动刷新进度心跳文件**（`{prog.as_posix()}`），无需再单独写心跳文件，避免 O(N²) 重复输出。超过租约时间无进展会被判超时并自动重派。",
        f"- **校验并自动写完成标记（必做，一步到位）**：全部写完后直接跑：`{vcmd}`；校验全部通过（最后一行 `OK`）时脚本会**自动写入完成标记**（`{done.as_posix()}`），不必再多花一轮手动写 done；有问题就改到通过。",
        "- 必须实际完成并写完输出文件，不能以“计划/准备开始/先报进度”当作完成；中途停、失败、被工具限制时不要写 done，并在回复里说明卡在哪。",
    ]
    part = _partial_info(run, t)
    if part:
        if part.get("kind") == "keys":
            miss = part.get("missing") or []
            lines.append(f"- ⚠ 输出文件已有部分结果：已覆盖 {part['have']}/{part['total']} 个 key（{part['label']}）。"
                         f"**保留已有条目，只补剩余的 {len(miss)} 个 key：{', '.join(miss[:8])}"
                         f"{' …' if len(miss) > 8 else ''}**；不要重做已完成条目。")
        elif part.get("kind") == "entries":
            lines.append(f"- ⚠ 输出文件已有 {part['have']} 条记录。**保留已有条目并在此基础上续写，不要重做。**")
        else:
            lines.append(f"- ⚠ {part.get('text', '')}")
    return "\n".join(lines)


def _taskbook_text(run: Path, t: dict) -> str:
    try:
        return _abs(run, t["taskbook"]).read_text(encoding="utf-8-sig")
    except Exception:
        return ""


def prompt_file(run: Path, t: dict) -> Path:
    return run / "tasks" / "squad" / "prompts" / f"{_safe_name(t['id'])}.full.md"


def write_full_prompt(run: Path, t: dict) -> Path:
    """把“契约 + 任务书”合成一个文件。精简模式下主会话只把文件路径交给 worker（--lean），
    worker 一次 Read 就拿到全部指令：主会话每派一个任务少输出一千多字，worker 少一轮。"""
    p = prompt_file(run, t)
    body = _taskbook_text(run, t)
    text = _prompt(run, t) + ("\n\n---\n\n以下是你的任务书全文。\n\n" + body if body else "")
    _write_text(p, text)
    return p


def _pointer_prompt(run: Path, t: dict, p: Path) -> str:
    return (f"你是任务 {t['id']} 的子代理（{t.get('kind', '')}）。你的全部执行指令——任务书全文、产出路径、"
            f"落盘与完成标记的要求——都在下面这个文件里。第一步先用 Read 把它完整读完，然后严格照做，"
            f"不要再读别的说明文件，不要列目录：\n  {p.as_posix()}")


def _rank(t: dict) -> tuple:
    kind = str(t.get("kind") or "")
    r = KIND_RANK.get(kind, STAGE_RANK.get(t.get("stage"), 5))
    return (r, -float(t.get("weight") or 0))


def _assignment(run: Path, t: dict, prompt: str | None = None, prompt_file: str = "") -> dict:
    a = {"task_id": t["id"], "kind": t.get("kind"), "stage": t.get("stage"),
         "attempts": t.get("attempts", 0),
         "taskbook": _abs(run, t["taskbook"]).as_posix(),
         "output": _abs(run, t["output"]).as_posix(),
         "done": done_path(run, t["id"]).as_posix(),
         "progress": progress_path(run, t["id"]).as_posix(),
         "prompt": prompt if prompt is not None else _prompt(run, t)}
    if prompt_file:
        a["prompt_file"] = prompt_file
    return a


def _expectation_problem(t: dict, data) -> str:
    """生成型任务（S5/S6/仲裁/S7）有明确 key 覆盖要求；输出空壳不能算完成。"""
    ex = t.get("expect")
    if not isinstance(ex, dict):
        return ""
    kind = ex.get("kind")
    if kind == "s7":
        arr = data.get("briefs") if isinstance(data, dict) else data
        label = "briefs"
        if not isinstance(arr, list):
            return "提要文件应为数组或 {'briefs': [...]}"
        got = {str(x.get("id")) for x in arr if isinstance(x, dict) and x.get("id")}
        want = {str(x) for x in (ex.get("keys") or [])}
        missing = sorted(want - got)
        extra = sorted(got - want)
        if missing:
            return f"{label} 漏 {len(missing)} 个 id：{', '.join(missing[:3])}"
        if extra:
            return f"{label} 多出 {len(extra)} 个不属于本片的 id：{', '.join(extra[:3])}"
        return ""
    if not isinstance(data, dict):
        return "输出 JSON 顶层不是对象"
    if kind == "s5":
        passes = data.get("passes")
        arr = passes.get(ex.get("pass", "")) if isinstance(passes, dict) else None
        label = f"passes.{ex.get('pass')}"
    elif kind == "s5_arb":
        arr = data.get("arbitration")
        label = "arbitration"
    elif kind == "s6":
        arr = data.get("verified")
        label = "verified"
    else:
        return ""
    if not isinstance(arr, list):
        return f"缺少 {label} 数组"
    got = {str(x.get("candidate_key")) for x in arr if isinstance(x, dict) and x.get("candidate_key")}
    want = {str(x) for x in (ex.get("keys") or [])}
    missing = sorted(want - got)
    extra = sorted(got - want)
    if missing:
        return f"{label} 漏 {len(missing)} 个 candidate_key：{', '.join(missing[:3])}"
    if extra:
        return f"{label} 多出 {len(extra)} 个不属于本批的 candidate_key：{', '.join(extra[:3])}"
    return ""


def _valid_output(run: Path, t: dict) -> tuple[bool, str]:
    p = _abs(run, t["output"])
    if not p.is_file():
        return False, "输出文件不存在"
    try:
        data = json.loads(p.read_text(encoding="utf-8-sig"))
    except Exception as e:
        return False, f"输出不是合法 JSON：{e}"
    is_s7 = (t.get("stage") == "S7") or ((t.get("expect") or {}).get("kind") == "s7")
    if is_s7:
        if not isinstance(data, (list, dict)):
            return False, "S7 输出必须是 JSON 数组或对象"
    elif not isinstance(data, dict):
        return False, "输出 JSON 顶层不是对象"
    why = _expectation_problem(t, data)
    if why:
        return False, why
    return True, ""


def _scan_done(run: Path, board: dict, notes: list[str]) -> list[str]:
    """运行中的任务只在“写出了合法 output + 终态 done 标记”后转 complete。"""
    completed = []
    for t in board["tasks"].values():
        if t.get("state") != "running":
            continue
        mp = done_path(run, t["id"])
        if not mp.is_file():
            continue
        try:
            mark = json.loads(mp.read_text(encoding="utf-8-sig"))
        except Exception as e:
            notes.append(f"{t['id']}：done 标记不是合法 JSON，未收（{e}）")
            continue
        if not isinstance(mark, dict) or str(mark.get("status") or "").lower() != "done":
            notes.append(f"{t['id']}：done 标记 status 不是 done，未收")
            continue
        if mark.get("task_id") and str(mark.get("task_id")) != t["id"]:
            notes.append(f"{t['id']}：done 标记 task_id 不一致，未收")
            continue
        ok, why = _valid_output(run, t)
        if not ok:
            notes.append(f"{t['id']}：有 done 标记但{why}，未收")
            continue
        t["state"] = "complete"
        t["completed_at"] = _now()
        t["completed_by"] = "done-marker"
        t["last_note"] = ""
        completed.append(t["id"])
    return completed


def _reap_stale(run: Path, board: dict, notes: list[str],
                lease_min: float = LEASE_MIN, max_attempts: int = MAX_ATTEMPTS) -> list[str]:
    """租约回收：running 任务太久没输出/心跳 → 超时标 failed，attempts 未到上限则自动回 pending。

    实测（2026-12-22 luotuowan 四次子进程消失）：状态不会自己回到账本，旧行为下任务永久占槽。
    最后活动时间 = max(输出文件 mtime, 进度心跳 mtime, claimed_at)。
    """
    if not lease_min or lease_min <= 0:
        return []
    now = time.time()
    reaped = []
    for t in board["tasks"].values():
        if t.get("state") != "running":
            continue
        idle = now - _heartbeat_ts(run, t)
        if idle < float(lease_min) * 60.0:
            continue
        tid = t["id"]
        attempts = int(t.get("attempts") or 0)
        t["state"] = "failed"
        t["failed_at"] = _now()
        t["last_note"] = f"lease_expired：{int(idle // 60)} 分钟无进度（输出/心跳未更新）"
        t["failure_kind"] = "lease_expired"
        _retire_runtime_binding(board, t)
        reaped.append(tid)
        if attempts < int(max_attempts):
            _clear_done_marker(run, tid)
            t["state"] = "pending"
            t["auto_retried"] = int(t.get("auto_retried") or 0) + 1
            t["retry_requested_at"] = _now()
            notes.append(f"{tid}：租约超时（{int(idle // 60)} 分钟无进度），已自动重派"
                         f"（已尝试 {attempts}/{max_attempts} 次）；下次 next 会重新认领")
        else:
            t["state"] = "dead"
            notes.append(f"{tid}：租约超时且已达重试上限 {max_attempts} 次，标记 dead；"
                         f"请人工检查后用 `squad.py retry {tid} --force` 重新派发")
    return reaped


def _merge_specs(run: Path, board: dict, specs: list[dict], notes: list[str]) -> list[str]:
    """把脚本发现的可派任务合入账本。已有输出的新任务 adoption 为 complete。"""
    added = []
    for s in specs:
        tid = str(s["id"])
        if tid in board["tasks"]:
            t = board["tasks"][tid]
            # 只更新路径元数据，不改已有状态。S8 宿主说“上版不合约需重交”的，交给 retry。
            if s.get("weight"):
                t.setdefault("weight", s["weight"])
            if s.get("retry") and t.get("state") == "complete":
                notes.append(f"{tid}：S8 宿主标记需重交；确认后执行 `squad.py retry {tid}`")
            continue
        out = _abs(run, s["output"])
        state = "complete" if out.is_file() else "pending"
        if s.get("retry"):
            state = "pending"
        t = {"id": tid, "kind": s.get("kind", ""), "stage": s.get("stage", ""),
             "taskbook": str(s.get("taskbook", "")).replace("\\", "/"),
             "output": str(s.get("output", "")).replace("\\", "/"),
             "state": state, "attempts": 0, "adopted": state == "complete"}
        if s.get("input"):
            t["input"] = s["input"]
        if s.get("weight"):
            t["weight"] = s["weight"]
        if s.get("expect"):
            t["expect"] = s["expect"]
        if state == "complete":
            ok, why = _valid_output(run, t)
            if not ok:
                # 旧运行目录里可能留着一份空壳/半成品。没有 done 标记也不能白捡成完成。
                t["state"] = "pending"
                t["adopted"] = False
                notes.append(f"{tid}：已有输出但{why}，没有按完成采纳；留在 pending")
            else:
                t["completed_at"] = _now()
                t["completed_by"] = "existing-output"
        board["tasks"][tid] = t
        added.append(tid)
    return added


def _write_text(p: Path, text: str) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8", newline="\n")


def _done_tail(run: Path, task_id: str) -> str:
    return ("\n\n---\n\n## 完成标记（校验通过时自动写入）\n\n"
            f"全部条目写完并落盘后，运行上面的校验命令（带 `--mark-done`）：全部通过（最后一行 `OK`）时脚本会自动写入 "
            f"`{done_path(run, task_id).as_posix()}`（`{{\"task_id\": \"{task_id}\", \"status\": \"done\"}}`），无需再单独写文件。\n"
            "不要把 `outcome: finding`、计划、进度当作完成；没全写完不要写 done。\n")


def _shown_run(run: Path) -> str:
    """运行目录在命令行里的写法：带引号（项目路径里有空格，裸写进命令行就报错）。与 build_taskbooks 同一口径。"""
    try:
        return '"' + run.resolve().relative_to(ROOT).as_posix() + '"'
    except ValueError:
        return '"' + run.resolve().as_posix() + '"'


def _validate_cmd(run: Path, task_id: str, rel_out: str) -> str:
    return f"python -X utf8 scripts/issues/validate_out.py --run {_shown_run(run)} {rel_out} --task {task_id} --mark-done"


def _writer_cmd(run: Path, task_id: str, rel_out: str) -> str:
    return f"python -X utf8 scripts/issues/out_writer.py --run {_shown_run(run)} {rel_out} --task {task_id}"


def _fill(run: Path, task_id: str, rel_out: str, txt: str) -> str:
    """填模板的公共占位：项目根目录、查证命令、写盘助手、校验命令。任务书自带这些命令，worker 不必再去翻说明。"""
    import doctools as dt
    return (txt.replace("{{ROOT}}", ROOT.as_posix())
                .replace("{{TOOL}}", dt.tool_base(run, task_id))
                .replace("{{WRITER}}", _writer_cmd(run, task_id, rel_out))
                .replace("{{VALIDATE}}", _validate_cmd(run, task_id, rel_out))
                .replace("{{TASK_ID}}", task_id)
                .replace("{{OUTPUT_FILE}}", rel_out))


def _insert_head(txt: str, head: list[str]) -> str:
    """把本次子任务的说明插在模板标题行之后，模板其余内容原样保留。"""
    head = "\n".join(head)
    lines = txt.splitlines()
    if lines and lines[0].startswith("#"):
        return "\n".join([lines[0], "", head.rstrip(), ""] + lines[1:])
    return head + txt


def _s5_prompt(run: Path, task_id: str, pass_name: str, batch: dict) -> str:
    tpl = (ROOT / "templates" / "prompts" / "s5_cross_verify.md").read_text(encoding="utf-8")
    rel_out = f"tasks/out/{task_id}.json"
    txt = _fill(run, task_id, rel_out, tpl)
    if pass_name == "pass2":
        txt = txt.replace('"passes": {\n    "pass1": [', '"passes": {\n    "pass2": [')
    keys = list(batch.get("keys") or [])
    head = [
        f"> 本次子任务：**{task_id}**（S5 {pass_name}，第 {batch.get('batch_no', '?')} 批）。",
        f"> 运行目录（相对路径都相对它）：`{run.as_posix()}`",
        f"> 证据包：`{batch.get('file')}`（{batch.get('count', len(keys))} 条候选，`candidates` 数组）。",
        f"> 你只做 **{pass_name}**：把结果写进 `{rel_out}` 的根键 `passes.{pass_name}`，"
        f"必须覆盖本包全部 {len(keys)} 个 candidate_key（每条一个 `decision`: keep|downgrade|drop、`reason`）。",
        f"> 不要读写另一个 pass 的产出/上下文；本任务独立性比速度重要。完整 keys：",
        f"> `{'`, `'.join(keys)}`",
    ]
    return _insert_head(txt, head) + _done_tail(run, task_id)


def _arb_prompt(run: Path, task_id: str, n_total: int, n_chunk: int) -> str:
    import doctools as dt
    rel_out = f"tasks/out/{task_id}.json"
    return "\n".join([
        f"# S5 仲裁任务书 · {task_id}",
        "",
        f"运行目录（相对路径都相对它）：`{run.as_posix()}`",
        "",
        "两遍独立复核对 `decision` 不一致的候选集中在本派单的输入文件：",
        f"  `tasks/squad/inputs/{task_id}.json`",
        f"共 {n_total} 条冲突，本片处理其中 {n_chunk} 条（`conflicts` 数组，每条的 `votes` 是两遍意见和理由）。",
        "",
        f"逐条裁决并写输出 `{rel_out}`：",
        "```json",
        '{"task_id": "' + task_id + '", "arbitration": [{"candidate_key": "S4-xxx#0", '
        '"decision": "keep|downgrade|drop", "reason": "依据哪个 loc/原文/计算", '
        '"new_sev": "A|B|C", "restated_detail": "可选，仅改措辞时", "duplicate_of": "可选"}]}',
        "```",
        "要求：",
        f"- `arbitration` 必须**恰好覆盖**输入文件 conflicts 的全部 {n_chunk} 个 candidate_key，不能漏、不能多；",
        "- 只看证据与原文，不按两遍谁票多；`keep` 要有可复核的原文/标准/计算依据，"
        "`downgrade` 说明降级理由，`drop` 说明为什么站不住。不要留空或写 `verify`/`uncertain`；",
        "- 输入文件每条已带定位处原文。要确证（读整段、整张表、别处的同名数值）只用下面的查证工具，"
        "不要自己写 python 解析 `extract/doc.json`；",
        f"- `reason` 写具体理由（引用 loc 或原文），不能只写“同第一遍/证据不足”。",
        "",
        "## 查证工具",
        "",
        f"在项目根目录 `{ROOT.as_posix()}` 下执行，命令整条照抄：`{dt.tool_base(run, task_id)} <命令>`",
        "`search 词1 词2` 全文检索；`read P0120 P0126` 读一段区间；`table T012` 读表格（长表加 `--from N --rows N`，也认表号）；"
        "`evidence --loc P0123` 看脚本在这一处已查出的东西；"
        "`calc --formula \"Q/F\" --inputs '{\"Q\":82.05,\"F\":104.04}' --stated 0.79` 复算；`refs 词` 找标准、法规；"
        "**多个核对请合并为一条 `batch`**：`echo '[{\"tool\":\"read\",\"from\":\"P0120\",\"to\":\"P0126\"},{\"tool\":\"refs\",\"terms\":[\"SL\",\"252\"]}]' | "
        f"{dt.tool_base(run, task_id)} batch`。",
        "",
        "## 写完后自检并自动写完成标记（必做）",
        "",
        f"`{_validate_cmd(run, task_id, rel_out)}`",
        "",
        "全部通过（最后一行是 `OK`）时会自动写入完成标记；有问题就改到通过。",
        "",
    ]) + _done_tail(run, task_id)


def _s6_prompt(run: Path, task_id: str, batch: dict) -> str:
    tpl = (ROOT / "templates" / "prompts" / "s6_verify.md").read_text(encoding="utf-8")
    rel_out = f"tasks/out/{task_id}.json"
    txt = _fill(run, task_id, rel_out, tpl)
    keys = list(batch.get("keys") or [])
    head = [
        f"> 本次子任务：**{task_id}**（S6 查证，第 {batch.get('batch_no', '?')} 批）。",
        f"> 运行目录（相对路径都相对它）：`{run.as_posix()}`",
        f"> 证据包：`{batch.get('file')}`（{batch.get('count', len(keys))} 条，`candidates` 数组）。",
        f"> 你只查第 {batch.get('batch_no', '?')} 批：`verified` 必须覆盖本包全部 {len(keys)} 个 candidate_key；"
        f"每条 `ok`（布尔）、`evi`、`source`、`note`，出处属实/计算复核等按任务书。",
        f"> 完整 keys：`{'`, `'.join(keys)}`",
    ]
    return _insert_head(txt, head) + _done_tail(run, task_id)


S5_PASSES = ("S5-pass1", "S5-pass2")
S5_ARBITERS = ("S5-arb",)


def _file_bytes(p: Path) -> int:
    try:
        return int(p.stat().st_size)
    except Exception:
        return 0


def _stage_tasks(board: dict, stage: str | None = None, kinds: tuple | None = None) -> list[dict]:
    return [t for t in board["tasks"].values()
            if (stage is None or t.get("stage") == stage) and (not kinds or t.get("kind") in kinds)]


def _all_done(board: dict, stage: str | None = None, kinds: tuple | None = None) -> bool:
    return all(t.get("state") == "complete" for t in _stage_tasks(board, stage, kinds))


def _complete_outputs(board: dict, stage: str | None = None, kinds: tuple | None = None) -> list[str]:
    """这几类任务里已交卷的产出（相对运行目录）。只认交卷的：没交卷的 worker 还在整体重写输出文件，
    读它会读到半截票。"""
    return [t["output"] for t in _stage_tasks(board, stage, kinds)
            if t.get("state") == "complete" and t.get("output")]


def _changed(sem: dict, key: str, files: list) -> bool:
    """自上次以来这一步的输入（已交卷产出 + 是否到收口）有没有变。没变就不重算：wait 每 15 秒轮询一次。"""
    seen = sem.get(key)
    sem[key] = list(files)
    return seen != list(files)


def _s5_specs(run: Path, idx: dict, built: int) -> list[dict]:
    """第 built 批之后的新批 → 两遍复核任务（每批 pass1、pass2 各一个）。权重是证据包字节数。"""
    new = []
    for bi, b in enumerate(idx.get("batches") or [], 1):
        if bi <= built:
            continue
        size = _file_bytes(run / str(b.get("file") or ""))
        for pn in ("pass1", "pass2"):
            tid = f"S5-{pn}-b{bi:02d}"
            tp = run / "tasks" / "squad" / "prompts" / f"{tid}.md"
            _write_text(tp, _s5_prompt(run, tid, pn, {**b, "batch_no": bi, "keys": b.get("keys") or []}))
            new.append({"id": tid, "kind": f"S5-{pn}", "stage": "S5",
                        "taskbook": _rel(run, tp), "output": f"tasks/out/{tid}.json",
                        "input": b.get("file"), "weight": size,
                        "expect": {"kind": "s5", "pass": pn, "keys": list(b.get("keys") or [])}})
    return new


def _s6_specs(run: Path, idx: dict, built: int) -> list[dict]:
    new = []
    for bi, b in enumerate(idx.get("batches") or [], 1):
        if bi <= built:
            continue
        tid = f"S6-verify-b{bi:02d}"
        tp = run / "tasks" / "squad" / "prompts" / f"{tid}.md"
        _write_text(tp, _s6_prompt(run, tid, {**b, "batch_no": bi, "keys": b.get("keys") or []}))
        new.append({"id": tid, "kind": "S6-verify", "stage": "S6",
                    "taskbook": _rel(run, tp), "output": f"tasks/out/{tid}.json",
                    "input": b.get("file"), "weight": _file_bytes(run / str(b.get("file") or "")),
                    "expect": {"kind": "s6", "keys": list(b.get("keys") or [])}})
    return new


def _idle_slots(board: dict) -> int:
    """认领完当前全部 pending 后仍会闲置的槽位数（>0 时触发空槽驱动提前冲刷）。"""
    c = counts(board)
    return max(0, int(board.get("max_slots", DEFAULT_SLOTS)) - c["running"] - c["pending"])


def _sync_semantic(run: Path, board: dict, notes: list[str]) -> list[dict]:
    """S4→S5 两遍→仲裁→S6→semantic_collect 的确定性推进，按批流水；返回本轮新发现/生成的 specs。

    2026-12-23 流水化。进贤实测（54 页，157.5 分钟）：四个阶段各等上一步全部交齐，槽位空闲折合 24 分钟
    墙钟，S6 最后一批独自跑了 7 分钟。现在链上每一步都不等上一步全部交齐：
      * S4 交一组就把它产出的候选打一包；没打包的攒够 S5_BATCH 条（或 S4 全交卷）就发一批两遍复核；
      * 某一批两遍都交了，票齐且结论不同的候选攒够 ARB_MIN 条（或两遍都交齐）就出仲裁片；
      * 定了（两遍一致或经仲裁）、置信度不低于 MIN_CONFIDENCE 的候选攒够 S6_BATCH 条
        （或两遍与仲裁都交齐）就进 S6——置信度低的只会进报告的“低置信补充建议”，不值得查证；
      * 三步都只读**已交卷**的产出。
    认领顺序见 _rank：S4 → S5 → 仲裁 → S6，后一步只填前一步让出来的槽。"""
    import build_s5_arbitration
    import build_s5_packets
    import build_s6_packets
    import semantic_collect as sc

    sem = board.setdefault("semantic", {"stage": "s4"})
    if sem.get("stage") == "collected":
        return []
    specs: list[dict] = []
    index = _load(run / "tasks" / "index.json", None)
    if not isinstance(index, dict) or not isinstance(index.get("tasks"), list):
        return []
    s4, s4_ids = [], set()
    for e in index["tasks"]:
        if not isinstance(e, dict):
            continue
        tid = str(e.get("task_id") or "")
        if not tid.startswith("S4-"):
            continue                      # 索引里的 S5-cross-verify / S6-verify 是通用静态模板，不用
        if not e.get("path") or not e.get("output"):
            continue
        s4_ids.add(tid)
        s4.append({"id": tid, "kind": e.get("template") or "S4", "stage": "S4",
                   "taskbook": e["path"], "output": e["output"], "input": e.get("path"),
                   "weight": e.get("json_bytes") or 0})
    # 任务划分变了（比如重新并过组）：账本里的 S4 任务与索引对不上，新旧两套产出混在一起回收会把同一个
    # 问题算两遍。不替人做主，报清楚让人处理。
    stale = [t["id"] for t in _stage_tasks(board, "S4") if t["id"] not in s4_ids]
    if stale:
        sem["last_error"] = ("账本里的 S4 任务与 tasks/index.json 对不上（任务划分变了）："
                             + ", ".join(stale[:5]) + "。请换新的运行目录，或删掉 tasks/squad/board.json 后重跑；本次不推进。")
        notes.append(sem["last_error"])
        return []
    specs += _merge_specs(run, board, s4, notes)

    # ---- S5 两遍复核：S4 交一组就打一包，攒够一批或槽位即将空闲就发；低于 MIN_CONFIDENCE 的直接跳过 S5 ----
    s4_done = _all_done(board, "S4")
    files_s4 = _complete_outputs(board, "S4")
    idle_for_s5 = _idle_slots(board) > 0
    if files_s4 and not sem.get("s5_flushed") and _changed(sem, "s5_seen", files_s4 + [str(s4_done), f"idle:{int(idle_for_s5)}"]):
        try:
            pick = None if s4_done else files_s4      # 收口那一次扫全部产出，别处（非派单）产出的候选也收进来
            packets, _sk, _low_s5 = build_s5_packets.collect_packets(run, pick, min_confidence=MIN_CONFIDENCE)
            have = build_s5_packets.existing_keys(run / "tasks" / "s5_packets")
            n_new = sum(1 for x in packets if x["candidate_key"] not in have)
            sem["s5_low_conf"] = len(_low_s5)
            early_s5 = (not s4_done) and idle_for_s5 and (n_new < S5_BATCH) and (n_new >= S5_EARLY_MIN)
            if n_new >= S5_BATCH or (s4_done and (n_new or _low_s5)) or early_s5:
                idx = build_s5_packets.build(run, batch_size=S5_BATCH, max_bytes=S5_MAX_BYTES,
                                             incremental=True, files=pick, keep_tail=bool(s4_done or early_s5),
                                             min_confidence=MIN_CONFIDENCE)
                specs += _merge_specs(run, board, _s5_specs(run, idx, int(sem.get("s5_built") or 0)), notes)
                sem["s5_built"] = len(idx.get("batches") or [])
                sem["s5_batches"] = sem["s5_built"]
                sem["s5_held"] = int(idx.get("held_tail") or 0)
                sem["s5_low_conf"] = len(idx.get("skipped_low_confidence") or [])
            sem["s5_pending"] = n_new
            if s4_done:
                sem["s5_flushed"] = True
            sem["last_error"] = ""
        except Exception as e:
            sem["last_error"] = f"build_s5_packets: {e}"
            notes.append(sem["last_error"])
            return specs

    # ---- 仲裁：某一批两遍都交了就能出片；槽位即将空闲时提前出 ----
    passes_done = bool(sem.get("s5_flushed")) and _all_done(board, "S5", S5_PASSES)
    files_votes = _complete_outputs(board, "S5", S5_PASSES)
    idle_for_arb = _idle_slots(board) > 0
    if files_votes and _changed(sem, "arb_seen", files_votes + [str(passes_done), f"idle:{int(idle_for_arb)}"]):
        try:
            conf = build_s5_arbitration.conflicts(run, files=files_votes)
            assigned = set(sem.get("arb_assigned") or [])
            todo = [c for c in conf if c["candidate_key"] not in assigned]
            sem["arb_conflicts"] = len(conf)
            early_arb = idle_for_arb and (len(todo) >= ARB_EARLY_MIN)
            if todo and (len(todo) >= ARB_MIN or passes_done or early_arb):
                new, made = [], 0
                for ci in range(0, len(todo), ARB_CHUNK):
                    chunk = todo[ci:ci + ARB_CHUNK]
                    made += 1
                    n = int(sem.get("arb_task_count") or 0) + made
                    tid = f"S5-arb-b{n:02d}"
                    inp = run / "tasks" / "squad" / "inputs" / f"{tid}.json"
                    _dump(inp, {"task_id": tid, "conflicts": chunk})
                    tp = run / "tasks" / "squad" / "prompts" / f"{tid}.md"
                    _write_text(tp, _arb_prompt(run, tid, len(todo), len(chunk)))
                    new.append({"id": tid, "kind": "S5-arb", "stage": "S5",
                                "taskbook": _rel(run, tp), "output": f"tasks/out/{tid}.json",
                                "input": _rel(run, inp), "weight": _file_bytes(inp),
                                "expect": {"kind": "s5_arb",
                                           "keys": [c["candidate_key"] for c in chunk]}})
                    assigned.update(c["candidate_key"] for c in chunk)
                specs += _merge_specs(run, board, new, notes)
                sem["arb_task_count"] = int(sem.get("arb_task_count") or 0) + made
                sem["arb_assigned"] = sorted(assigned)
                todo = []
            sem["arb_pending"] = len(todo)
            if passes_done and not sem.get("arb_recorded"):
                arb = build_s5_arbitration.build(run)      # arbitration.json：两遍对照的完整记录（审计用）
                sem["arb_recorded"] = True
                sem["arb_conflicts"] = len(arb.get("conflicts") or [])
            sem["last_error"] = ""
        except Exception as e:
            sem["last_error"] = f"build_s5_arbitration: {e}"
            notes.append(sem["last_error"])
            return specs

    # ---- S6 查证：某一批定了的候选攒够一批或槽位即将空闲就发；置信度低于 MIN_CONFIDENCE 的不进 ----
    arb_done = _all_done(board, "S5", S5_ARBITERS)      # 要在上面并入仲裁片之后再算
    settled = bool(sem.get("s5_flushed")) and _all_done(board, "S5", S5_PASSES) and arb_done
    files_v = _complete_outputs(board, "S5", S5_PASSES + S5_ARBITERS)
    todo = int(sem.get("s6_pending") or 0)
    idle_for_s6 = _idle_slots(board) > 0
    if files_v and _changed(sem, "s6_seen", files_v + [str(settled), f"idle:{int(idle_for_s6)}"]):
        try:
            items, _unres, _low, _skip_int = build_s6_packets.collect_items(
                run, min_confidence=MIN_CONFIDENCE, files=files_v, skip_internal=True, return_internal=True)
            s6_idx = build_s6_packets.load(run / "tasks" / "s6_packets" / "index.json", {}) or {}
            have = {str(k) for b in s6_idx.get("batches") or [] for k in b.get("keys") or []}
            have_int = {str(k) for k in s6_idx.get("skipped_internal_verified") or []}
            todo = [x for x in items if x["candidate_key"] not in have]
            new_int = [k for k in _skip_int if k not in have_int]
            sem["s6_low_conf"] = len(_low)
            sem["s6_unresolved"] = len(_unres)
            sem["s6_internal_skipped"] = len(have_int | set(_skip_int))
            early_s6 = (not settled) and idle_for_s6 and (len(todo) < S6_BATCH) and (len(todo) >= S6_EARLY_MIN)
            if len(todo) >= S6_BATCH or (settled and (todo or new_int)) or early_s6:
                idx = build_s6_packets.build(run, batch_size=S6_BATCH, min_confidence=MIN_CONFIDENCE,
                                             max_bytes=S6_MAX_BYTES, incremental=True, files=files_v,
                                             keep_tail=bool(settled or early_s6), skip_internal=True)
                specs += _merge_specs(run, board, _s6_specs(run, idx, int(sem.get("s6_built") or 0)), notes)
                sem["s6_built"] = len(idx.get("batches") or [])
                sem["s6_batches"] = sem["s6_built"]
                sem["s6_held"] = int(idx.get("held_tail") or 0)     # 零头没打包：下次轮询仍算在待打包里
                sem["s6_internal_skipped"] = len(idx.get("skipped_internal_verified") or [])
                todo = []
            sem["s6_pending"] = len(todo)
            sem["last_error"] = ""
        except Exception as e:
            sem["last_error"] = f"build_s6_packets: {e}"
            notes.append(sem["last_error"])
            sem["s6_pending"] = 0
            return specs

    # 阶段标签：链上最早还没收口的一步（流水时几步同时在跑，标签只报最靠前的那步）
    if not s4_done:
        stage = "s4"
    elif not passes_done:
        stage = "s5"
    elif not arb_done:
        stage = "s5_arb"
    else:
        stage = "s6"
    if stage == "s6" and _all_done(board, "S6") and not sem.get("s6_pending"):
        # 链上全部交卷。把语义候选并入问题单（确定性回收，默认阈值 0.7）。
        try:
            sc.collect(run)
        except SystemExit as e:     # collect 的输入缺失用 SystemExit 报
            sem["last_error"] = f"semantic_collect: {e}"
            notes.append(sem["last_error"])
        except Exception as e:
            sem["last_error"] = f"semantic_collect: {e}"
            notes.append(sem["last_error"])
        else:
            stage = "collected"
            sem["collected_at"] = _now()
            sem["last_error"] = ""
    sem["stage"] = stage
    return specs


def _s4_pid_map(run: Path) -> dict[str, set[str]]:
    """deep 档每个 S4-deep-* 任务覆盖的段落 pid 集合（从 tasks/index.json + tasks/chapters/CH*.json 读取）。"""
    index = _load(run / "tasks" / "index.json", {}) or {}
    ch_cache: dict[str, set[str]] = {}
    out: dict[str, set[str]] = {}
    for e in index.get("tasks") or []:
        if not isinstance(e, dict):
            continue
        tid = str(e.get("task_id") or "")
        chs = e.get("chapters") or []
        if not tid.startswith("S4-deep-") or not chs:
            continue
        pids: set[str] = set()
        for cid in chs:
            cid = str(cid)
            if cid not in ch_cache:
                ch_doc = _load(run / "tasks" / "chapters" / f"{cid}.json", {}) or {}
                ch_cache[cid] = {str(p.get("pid")) for p in (ch_doc.get("paragraphs") or []) if isinstance(p, dict) and p.get("pid")}
            pids |= ch_cache[cid]
        if pids:
            out[tid] = pids
    return out


def _s8_ready_units(run: Path, board: dict, H) -> tuple[str, list[int]]:
    """深度档速审读者解锁判定（Phase 2 E5 按块解锁）：
      * 非 deep 或非 fast → ("all", [])；
      * 若没有章节映射（如单测 mock S4-alpha）→ 回退全量等 S4：有在跑/待跑 S4 返回 ("hold", [])；
      * 有章节映射时，对每个尚未发出的速审块，只要覆盖该块段落的所有 S4 组都已交卷（或无活跃依赖），立刻解锁该块！
        全部 S4 交齐后返回 ("all", []) 走常规 auto_fast 收口与续波。"""
    if not H.fast or str((H.cfg or {}).get("mode") or "") != "deep":
        return "all", []
    active = [t for t in _stage_tasks(board, "S4") if t.get("state") in ("pending", "running")]
    if not active:
        return "all", []
    pid_map = _s4_pid_map(run)
    if not pid_map:
        if (H.odir / "lines_wave1.json").exists():
            return "all", []
        return "hold", []
    issued = {ln.get("unit") for f in H.odir.glob("lines_wave*.json")
              for ln in (_load(f, {}) or {}).get("lines") or []}
    ready = []
    for no, u in enumerate(H.fast_units(), 1):
        if no in issued:
            continue
        upids = set(u.get("pids") or [])
        deps = [tid for tid, spids in pid_map.items() if spids & upids]
        if deps and all((board["tasks"].get(tid) or {}).get("state") not in ("pending", "running") for tid in deps):
            ready.append(no)
    if ready:
        return "partial", ready
    if (H.odir / "lines_wave1.json").exists():
        return "partial", []
    return "hold", []


def _s8_hold(run: Path, board: dict, H) -> bool:
    """兼容旧调用：返回 True 表示这一轮完全不发线。"""
    mode, _ = _s8_ready_units(run, board, H)
    return mode == "hold"


def _sync_s8(run: Path, board: dict, notes: list[str], held: list[str] | None = None) -> list[dict]:
    """调 s8_host 自己推进（产生/回收/发包），再把 ready_tasks 接进统一账本。"""
    cfg = _load(run / "run_config.json", {}) or {}
    if not (cfg.get("open") or (run / "open").is_dir()):
        return []
    try:
        import s8_host
        H = s8_host.Host(str(run))
        H.prepare()
        if H.fast:
            mode, ready_nos = _s8_ready_units(run, board, H)
            if mode == "hold":
                if held is not None:
                    held.append("S8 读者等 S4 交齐再发线（深度档）")
                return []
            if mode == "partial":
                if ready_nos:
                    H.launch_fast_units(ready_nos, wave=1)
                if held is not None:
                    held.append("S8 速审按块解锁中：其余块等对应章节 S4 交卷")
            else:
                # 若第 1 拨曾按块部分解锁（行数 < concurrency），全部 S4 交齐后立刻补齐第 1 拨其余块，不等已跑块收口
                w1 = _load(H.odir / "lines_wave1.json", None)
                if isinstance(w1, dict):
                    per = max(1, int(H.budget().get("concurrency", 4)))
                    issued = {ln.get("unit") for ln in w1.get("lines") or [] if ln.get("unit")}
                    n_units = len(H.fast_units())
                    rem = [no for no in range(1, min(per, n_units) + 1) if no not in issued]
                    if rem:
                        H.launch_fast_units(rem, wave=1)
                H.auto_fast()
        else:
            H.advance_full()
        tasks = H.ready_tasks()
    except Exception as e:     # 不让 S8 的失败拖垮 S4-S6 账本
        notes.append(f"S8 推进失败：{type(e).__name__}: {e}")
        return []
    specs = []
    for t in tasks:
        if not t.get("taskbook") or not t.get("output"):
            continue
        specs.append({"id": str(t["id"]), "kind": f"S8-{t.get('kind', 'task')}",
                      "stage": "S8", "taskbook": t["taskbook"], "output": t["output"],
                      "retry": bool(t.get("retry")), "label": t.get("label", "")})
    _merge_specs(run, board, specs, notes)
    return specs


def _sync_s7(run: Path, board: dict, notes: list[str], auto_prepare: bool = False) -> list[dict]:
    """S7 批注提要并入派单板（Phase 2 E5）：自动分片派发，全部交卷后自动合并并 --collect 落盘。"""
    s7_state = board.setdefault("s7", {})
    if s7_state.get("collected"):
        return []
    wb_dir = str(ROOT / "scripts" / "writeback")
    if wb_dir not in sys.path:
        sys.path.insert(0, wb_dir)
    idx_path = run / "tasks" / "s7_packets" / "index.json"
    if not idx_path.is_file():
        if not auto_prepare or not (run / "issues.json").is_file():
            return []
        try:
            import comment_briefs as cb
            cb.prepare(run)
        except Exception as e:
            notes.append(f"S7 分片准备失败：{e}")
            return []
    idx = _load(idx_path, None)
    if not isinstance(idx, dict) or not isinstance(idx.get("parts"), list):
        return []
    specs = []
    for p in idx["parts"]:
        tid = str(p.get("task_id") or "")
        if not tid or not p.get("taskbook") or not p.get("output"):
            continue
        specs.append({
            "id": tid, "kind": "S7-brief", "stage": "S7",
            "taskbook": p["taskbook"], "output": p["output"], "input": p.get("input", ""),
            "weight": int(p.get("count") or 0),
            "expect": {"kind": "s7", "keys": list(p.get("ids") or [])},
        })
    added = _merge_specs(run, board, specs, notes)
    s7_tasks = _stage_tasks(board, "S7")
    if s7_tasks and all(t.get("state") == "complete" for t in s7_tasks):
        try:
            import comment_briefs as cb
            rc = cb.collect(run)
            if rc == 0:
                s7_state["collected"] = True
                s7_state["collected_at"] = _now()
            else:
                notes.append("S7 批注提要 --collect 校验未通过，请查看上方错误")
        except Exception as e:
            notes.append(f"S7 批注提要回收失败：{e}")
    return added


def refresh(run: Path, board: dict, scope: str = "all", notes: list[str] | None = None,
            lease_min: float = LEASE_MIN, max_attempts: int = MAX_ATTEMPTS,
            held: list[str] | None = None, with_s7: bool = False) -> list[str]:
    """刷新账本：收 done→超时回收→推进/生成下一步→接新任务；不认领。held 收“暂时不发”的说明（深度档的速审读者等 S4）。"""
    notes = notes if notes is not None else []
    run = Path(run)
    board["lease_min"] = float(lease_min)
    board["max_attempts"] = int(max_attempts)
    _scan_done(run, board, notes)
    _reap_stale(run, board, notes, lease_min=lease_min, max_attempts=max_attempts)
    if scope in ("all", "semantic"):
        _sync_semantic(run, board, notes)
    if scope in ("all", "s8"):
        _sync_s8(run, board, notes, held)
    if scope == "s7":
        _sync_s7(run, board, notes, auto_prepare=True)
    elif scope == "all":
        sem_done = (board.get("semantic") or {}).get("stage") == "collected"
        s8_active = any(t.get("state") in ("pending", "running") for t in _stage_tasks(board, "S8"))
        auto_s7 = bool(with_s7) and sem_done and not s8_active and not (held or [])
        if auto_s7 or (run / "tasks" / "s7_packets" / "index.json").is_file():
            _sync_s7(run, board, notes, auto_prepare=auto_s7)
    _scan_done(run, board, notes)
    if notes:
        notes[:] = list(dict.fromkeys(notes))
    return notes


def _in_scope(t: dict, scope: str) -> bool:
    if scope == "all":
        return True
    if scope == "semantic":
        return t.get("stage") in SEMANTIC_STAGES
    if scope == "s8":
        return t.get("stage") == "S8"
    if scope == "s7":
        return t.get("stage") == "S7"
    return False


def claim(run: Path, board: dict, scope: str = "all", limit: int | None = None) -> list[dict]:
    """只按全局空槽认领 pending；返回新 running 的 task 对象。
    认领顺序见 _rank：链上的优先（S4 → S5 → 仲裁 → S6），同级里证据包长的先开工（LPT：收尾时尾部短）。"""
    run = Path(run)
    c = counts(board)
    free = max(0, int(board.get("max_slots", DEFAULT_SLOTS)) - c["running"])
    if limit is not None:
        free = min(free, max(0, int(limit)))
    picked = []
    if free:
        pend = [t for t in board["tasks"].values()
                if t.get("state") == "pending" and _in_scope(t, scope)]
        for t in sorted(pend, key=_rank):          # 稳定排序：同级保持入账顺序
            if len(picked) >= free:
                break
            _retire_runtime_binding(board, t)
            t["state"] = "running"
            t["attempts"] = int(t.get("attempts", 0)) + 1
            t["claimed_at"] = _now()
            t["last_note"] = ""
            picked.append(t)
    return picked


def _arm_s8(run: Path, picked: list[dict], notes: list[str]) -> dict:
    """速审读者被认领的那一刻才起算截止时刻（任务书里的时间和 open/deadline.json 一起重写）。"""
    lids = [t["id"] for t in picked if t.get("kind") == "S8-line"]
    if not lids:
        return {}
    try:
        import s8_host
        return s8_host.Host(str(run)).arm_deadline(lids)
    except Exception as e:                       # 截止时刻没刷成不该挡住派发；记下来让人看见
        notes.append(f"速审读者 {', '.join(lids)} 的截止时刻没刷新：{type(e).__name__}: {e}")
        return {}


def next_step(run: Path, scope: str = "all", claim_more: bool = True,
              limit: int | None = None, max_slots: int = DEFAULT_SLOTS,
              lease_min: float = LEASE_MIN, max_attempts: int = MAX_ATTEMPTS,
              lean: bool = False, with_s7: bool = False,
              complete_ids: list[str] | None = None) -> dict:
    """主入口：可选先收 complete → 刷新（含租约回收）→ 认领当前空槽 → 返回分配。

    lean（--lean）：每个认领的任务把“契约 + 任务书”合成一个文件（prompt_file），prompt 只留一句指向它的话。
    主会话每派一个任务少输出一千多字，worker 一次 Read 拿到全部指令、少一轮。"""
    run = Path(run).resolve()
    comp_res = complete(run, list(complete_ids)) if complete_ids else None
    board = load_board(run, max_slots)
    notes: list[str] = []
    held: list[str] = []
    logs = io.StringIO()
    armed: dict = {}
    with contextlib.redirect_stdout(logs):
        refresh(run, board, scope, notes, lease_min=lease_min, max_attempts=max_attempts,
                held=held, with_s7=with_s7)
        picked = claim(run, board, scope, limit) if claim_more else []
        armed = _arm_s8(run, picked, notes)
    save_board(run, board)
    out = summary(board, scope, run)
    out["notes"] = notes
    out["logs"] = [ln for ln in logs.getvalue().splitlines() if ln.strip()][-30:]
    if comp_res is not None:
        out["completed_before_next"] = comp_res.get("completed") or []
        if comp_res.get("not_found_or_invalid"):
            out["notes"].append("complete 未收：" + "；".join(comp_res["not_found_or_invalid"]))
    if lean:
        assign = []
        for t in picked:
            p = write_full_prompt(run, t)
            assign.append(_assignment(run, t, _pointer_prompt(run, t, p), p.as_posix()))
    else:
        assign = [_assignment(run, t) for t in picked]
    out["assignments"] = assign
    out["lean"] = bool(lean)
    out["s8_held"] = held
    if armed:
        out["s8_deadline"] = armed
    return _lean(out) if lean else out


def complete(run: Path, ids: list[str], note: str = "") -> dict:
    run = Path(run).resolve()
    board = load_board(run)
    notes: list[str] = []
    _scan_done(run, board, notes)
    done, missing = [], []
    for tid in ids:
        t = board["tasks"].get(tid)
        if not t:
            missing.append(tid)
            continue
        ok, why = _valid_output(run, t)
        if not ok:
            missing.append(f"{tid}（{why}）")
            continue
        t["state"] = "complete"
        t["completed_at"] = _now()
        t["completed_by"] = "notification"
        if note:
            t["last_note"] = note
        done.append(tid)
    save_board(run, board)
    return {"ok": not missing, "completed": done, "not_found_or_invalid": missing,
            "board": summary(board, "all", run)}


def fail(run: Path, tid: str, note: str = "") -> dict:
    run = Path(run).resolve()
    board = load_board(run)
    notes: list[str] = []
    _scan_done(run, board, notes)
    t = board["tasks"].get(tid)
    if not t:
        return {"ok": False, "error": f"未知任务 {tid}"}
    t["state"] = "failed"
    t["last_note"] = note or "子代理报告失败"
    t["failed_at"] = _now()
    save_board(run, board)
    return {"ok": True, "failed": tid, "note": t["last_note"], "board": summary(board, "all", run)}


def retry(run: Path, tid: str, force: bool = False) -> dict:
    run = Path(run).resolve()
    board = load_board(run)
    t = board["tasks"].get(tid)
    if not t:
        return {"ok": False, "error": f"未知任务 {tid}"}
    if t.get("state") == "running" and not force:
        return {"ok": False, "error": "还在 running，不能 retry；先确认旧 worker 状态，或确认已死后用 --force"}
    _clear_done_marker(run, tid)
    _retire_runtime_binding(board, t)
    if t.get("state") == "running":
        t["last_note"] = f"force retry（原 claimed_at={t.get('claimed_at')}）"
    else:
        t["last_note"] = ""
    t["state"] = "pending"
    t["retry_requested_at"] = _now()
    save_board(run, board)
    return {"ok": True, "retried": tid, "board": summary(board, "all", run)}


def bind(run: Path, tid: str, run_id: str) -> dict:
    """把本次尝试的运行时 run_id 记到任务上，供 reconcile / runtime-sync 对回。"""
    run = Path(run).resolve()
    board = load_board(run)
    t = board["tasks"].get(tid)
    if not t:
        return {"ok": False, "error": f"未知任务 {tid}"}
    rid = str(run_id).strip()
    if t.get("runtime_run_id") and str(t.get("runtime_run_id")) != rid:
        _retire_runtime_binding(board, t)
    t["runtime_run_id"] = rid
    t["bound_at"] = _now()
    t["bound_attempts"] = int(t.get("attempts") or 0)
    if rid:
        board.setdefault("run_ids", {})[rid] = tid
    save_board(run, board)
    return {"ok": True, "bound": {tid: rid}, "board": summary(board, "all", run)}


def _recover_runtime_loss(run: Path, board: dict, targets: list[str], *,
                          label: str, failure_kind: str, note: str = "",
                          auto_retry: bool, max_attempts: int, notes: list[str]) -> list[str]:
    """只处理仍 running 的指定任务：标失败；未到上限则待重派。"""
    affected = []
    for x in targets:
        t = board.get("tasks", {}).get(x)
        if not t or t.get("state") != "running":
            continue
        attempts = int(t.get("attempts") or 0)
        t["state"] = "failed"
        t["failed_at"] = _now()
        t["failure_kind"] = failure_kind
        t["last_note"] = note or label
        _retire_runtime_binding(board, t)
        if auto_retry and attempts < int(max_attempts):
            _clear_done_marker(run, x)
            t["state"] = "pending"
            t["auto_retried"] = int(t.get("auto_retried") or 0) + 1
            t["retry_requested_at"] = _now()
            notes.append(f"{x}：{label}，自动重派（已尝试 {attempts}/{max_attempts} 次）")
        elif auto_retry:
            t["state"] = "dead"
            notes.append(f"{x}：{label} 且已达重试上限 {max_attempts} 次，标记 dead")
        affected.append(x)
    return affected


def reconcile(run: Path, failed_run: str | None = None, note: str = "",
              auto_retry: bool = True, max_attempts: int = MAX_ATTEMPTS) -> dict:
    """收到运行时失败事件后对回任务：标 failed；未到上限则自动回 pending。

    只认当前尝试绑定的 run_id；重派后旧 run 的重复/迟到通知不会误伤新尝试。
    """
    run = Path(run).resolve()
    board = load_board(run)
    notes: list[str] = []
    _scan_done(run, board, notes)
    tid = None
    if failed_run:
        tid = (board.get("run_ids") or {}).get(str(failed_run))
        if not tid:
            tid = next((k for k, t in board["tasks"].items()
                        if str(t.get("runtime_run_id") or "") == str(failed_run)), None)
    targets = [tid] if tid else []
    if not failed_run:
        targets = [k for k, t in board["tasks"].items() if t.get("state") == "running"]
    affected = _recover_runtime_loss(
        run, board, targets,
        label=f"运行时失败事件已对回（run_id={failed_run or '?'}）",
        failure_kind="runtime_failure", note=note,
        auto_retry=auto_retry, max_attempts=max_attempts, notes=notes)
    if failed_run and not tid:
        notes.append(f"没有任务绑定过 runtime_run_id={failed_run}；可先 `squad.py bind <task_id> <run_id>`")
    save_board(run, board)
    return {"ok": True, "reconciled": affected, "run_id": failed_run or "",
            "notes": notes, "board": summary(board, "all", run)}


def runtime_sync(run: Path, active_run_ids: list[str], *,
                 scope: str = "all", note: str = "", auto_retry: bool = True,
                 max_attempts: int = MAX_ATTEMPTS) -> dict:
    """用运行时的**完整存活快照**对账，补上“失败通知根本没送达”的缺口。

    只检查 running 且已 bind(runtime_run_id) 的任务：若其 run_id 不在 active_run_ids，
    判为其运行时任务已消失，按 reconcile 同一套上限重排。未 bind 的任务不猜，列入
    unverified 交人排查。active 必须是调用当下所有仍存活的运行时任务（含正在写 done
    但运行时尚未收尾的）；不完整的 active 会误伤，所以调用前不要同时再派出新 worker。
    """
    run = Path(run).resolve()
    board = load_board(run)
    notes: list[str] = []
    _scan_done(run, board, notes)
    active = {str(x).strip() for x in active_run_ids if str(x).strip()}
    targets, absent_runs, unverified = [], [], []
    for tid, t in board["tasks"].items():
        if t.get("state") != "running" or not _in_scope(t, scope):
            continue
        rid = str(t.get("runtime_run_id") or "").strip()
        if not rid:
            unverified.append(tid)
        elif rid not in active:
            targets.append(tid)
            absent_runs.append(rid)
    affected = _recover_runtime_loss(
        run, board, targets,
        label="存活快照中缺失（不在 active_run_ids）",
        failure_kind="runtime_missing", note=note,
        auto_retry=auto_retry, max_attempts=max_attempts, notes=notes)
    if unverified:
        notes.append("有 running 任务未绑定本次 runtime_run_id，无法用存活快照对账："
                     + ", ".join(unverified[:8]) + (" …" if len(unverified) > 8 else ""))
    board["last_runtime_sync"] = {"at": _now(), "active_count": len(active),
                                  "absent_runs": absent_runs, "unverified": unverified}
    save_board(run, board)
    return {"ok": True, "reconciled": affected, "absent_run_ids": absent_runs,
            "unverified": unverified, "active_count": len(active),
            "notes": notes, "board": summary(board, scope, run)}


def _stall_minutes(t: dict, stall_min: float | None = None) -> float:
    """本任务的空闲告警阈值：显式 --stall-min 优先；否则按阶段宽限（速审档 S8 20 分钟，其余 15）。

    2026-12-24 实测 S4 worker 从绑定到交卷 7–13 分钟、S8 读者 20 分钟以上，旧默认 5 分钟会在
    正常模型思考阶段误报。这里只确定“何时提醒主会话核对存活”，不重派、不杀进程。
    """
    if stall_min is not None:
        return float(stall_min)
    return float(STALL_MIN_BY_STAGE.get(str(t.get("stage") or "").upper(), STALL_MIN))


def watch(run: Path, scope: str = "all", timeout: float = WATCH_TIMEOUT,
          interval: float = WATCH_INTERVAL, stall_min: float | None = None, binds: list[str] | None = None) -> dict:
    """只读观察 running 任务；有落盘进展/卡住迹象就唤醒主会话。

    与 wait 不同：不认领、不收卷、不重派、不改 board（--bind 除外：先把刚派出的任务绑定 run_id，再守候——
    主会话补槽后本来就要做这两步，合成一条后台命令少一轮）；适合由主会话用后台 bash
    启动，命令退出时得到运行时通知。它只报“该看了”，不擅自杀正在工作的 worker。
    binds：["任务id=runtime_run_id", ...]。若传入了 binds 但仍有其他 running 任务未绑定 runtime_run_id，
    会在结果里返回 unbound_running 警告，及时发现漏派。
    """
    run = Path(run).resolve()
    bound = {}
    for item in binds or []:
        tid, _, rid = str(item).partition("=")
        if tid.strip() and rid.strip():
            bound.update(bind(run, tid.strip(), rid.strip()).get("bound") or {})
    unbound_warn = []
    if binds:
        b0 = load_board(run)
        unbound_warn = sorted(t["id"] for t in b0["tasks"].values()
                              if t.get("state") == "running" and _in_scope(t, scope)
                              and not str(t.get("runtime_run_id") or "").strip())
    started = time.monotonic()
    deadline = started + max(0.0, float(timeout))
    interval = max(0.05, float(interval))
    while True:
        board = load_board(run)
        now = time.time()
        done_events, stalled_events = [], []
        scoped = [t for t in board["tasks"].values()
                  if t.get("state") == "running" and _in_scope(t, scope)]
        for t in scoped:
            brief = _running_brief(run, t, now)
            if done_path(run, t["id"]).is_file():
                ev = {"event": "done_marker", **brief,
                      "advice": "调用 `squad.py next` 收卷并补派（只信合法 output；done 标记不一定有效）。"}
                done_events.append(ev)
            limit = _stall_minutes(t, stall_min)
            if limit > 0 and brief["idle_min"] >= limit:
                ev = {"event": "stalled", **brief,
                      "stall_min": limit,
                      "advice": "先核对运行时该 worker 是否仍存活：仍存活就向它发 steer，要求立刻把已有结果写盘；"
                                "若运行记录显示已退出/失败，才 bind+reconcile 或确认无误后 retry --force；"
                                "watch 未自动重派，避免与仍存活的 worker 并发写同一文件。"}
                stalled_events.append(ev)
        events = done_events + stalled_events
        if events or not scoped:
            if events:
                reason = "done_marker" if done_events else "stalled"
            else:
                reason = "no_running"
            res = summary(board, scope, run)
            res.update({"ok": True, "scope": scope, "wake": bool(events), "reason": reason,
                        "events": events,
                        "stall_min": float(stall_min) if stall_min is not None else STALL_MIN,
                        "stall_min_by_stage": dict(STALL_MIN_BY_STAGE),
                        "timed_out": False, "elapsed_sec": round(time.monotonic() - started, 2)})
            if bound:
                res["bound"] = bound
            if unbound_warn:
                res["unbound_running"] = unbound_warn
            _dump(watch_path(run), res)
            return res
        if time.monotonic() >= deadline:
            res = summary(board, scope, run)
            res.update({"ok": True, "scope": scope, "wake": False, "reason": "timeout",
                        "events": [],
                        "stall_min": float(stall_min) if stall_min is not None else STALL_MIN,
                        "stall_min_by_stage": dict(STALL_MIN_BY_STAGE),
                        "timed_out": True, "elapsed_sec": round(time.monotonic() - started, 2)})
            if bound:
                res["bound"] = bound
            if unbound_warn:
                res["unbound_running"] = unbound_warn
            _dump(watch_path(run), res)
            return res
        step = min(interval, max(0.0, deadline - time.monotonic()))
        if step <= 0:
            continue
        time.sleep(step)


def _active_snapshot(active_file: str = "", active_inline: list[str] | None = None) -> list[str]:
    """读 runtime-sync 的存活快照：JSON 数组或 {"active_run_ids": [...]}；"-" 读 stdin。"""
    if active_file:
        raw = sys.stdin.read() if active_file == "-" else Path(active_file).read_text(encoding="utf-8-sig")
        data = json.loads(raw)
        if isinstance(data, dict):
            data = data.get("active_run_ids")
        if not isinstance(data, list):
            raise ValueError('快照须为 run_id 数组或 {"active_run_ids": [...]}')
        return [str(x).strip() for x in data if str(x).strip()]
    if active_inline:
        return [str(x).strip() for x in active_inline if str(x).strip()]
    raise ValueError("需要 --active-file（空集请写 []）或至少一个 --active <runtime_run_id>")


def wait(run: Path, scope: str = "all", timeout: float = 1800.0, interval: float = WATCH_INTERVAL,
         limit: int | None = None, max_slots: int = DEFAULT_SLOTS,
         lease_min: float = LEASE_MIN, max_attempts: int = MAX_ATTEMPTS, lean: bool = False,
         with_s7: bool = False) -> dict:
    """阻塞等待“有槽空出且能认领到新任务”，或超时。

    这里是在**一次 bash 调用内**等待，不产生 LLM 轮次，也不是模型自己写的 sleep 循环；
    worker 正常写出 done 后最多 interval 秒被看到。若用运行时完成通知，改用 complete。
    """
    run = Path(run).resolve()
    deadline = time.monotonic() + max(0.0, float(timeout))
    interval = max(0.05, float(interval))
    slept = 0.0
    while True:
        r = next_step(run, scope=scope, claim_more=True, limit=limit, max_slots=max_slots,
                      lease_min=lease_min, max_attempts=max_attempts, lean=lean, with_s7=with_s7)
        if r["assignments"]:
            r["timed_out"] = False
            return r
        # 没人在跑、本 scope 也没有可认领任务：再等也不会变，立即返回（不再空睡到超时）
        pending_in_scope = any(
            _in_scope(p, scope) for p in r.get("pending", []))
        if r.get("counts", {}).get("running", 0) == 0 and not pending_in_scope:
            r["timed_out"] = False
            r["no_work"] = True
            return r
        if time.monotonic() >= deadline:
            r["timed_out"] = True
            r["ok"] = False
            return r
        step = min(interval, max(0.0, deadline - time.monotonic()))
        if step <= 0:
            continue
        time.sleep(step)
        slept += step


LEAN_KEEP = ("ok", "timed_out", "no_work", "counts", "max_slots", "scope", "semantic_phase", "semantic_error",
             "assignments", "notes", "logs", "running", "pending", "failed", "dead", "reason", "events",
             "s8_held", "s8_deadline", "bound", "unbound_running", "completed_before_next", "wake", "elapsed_sec")
LEAN_ASSIGN = ("task_id", "kind", "stage", "attempts", "prompt_file", "prompt", "output")
LEAN_RUNNING = ("id", "stage", "kind", "progress", "idle_min")


def _lean(res: dict) -> dict:
    """精简一份结果：只留派单和判断要用的字段。主会话每轮读的 JSON 小了，轮次才快（实测每轮固定 7 秒起）。"""
    out = {k: res[k] for k in LEAN_KEEP if k in res}
    if "assignments" in out:
        out["assignments"] = [{k: a[k] for k in LEAN_ASSIGN if k in a} for a in out["assignments"]]
    if "running" in out:
        out["running"] = [{k: x[k] for k in LEAN_RUNNING if k in x} for x in out["running"]]
    if "pending" in out:
        out["pending"] = [{"id": x.get("id"), "stage": x.get("stage")} for x in out["pending"]]
    if "logs" in out:
        out["logs"] = out["logs"][-6:]
    return out


def print_result(res: dict, action: str, as_json: bool = False, lean: bool = False) -> None:
    if lean:
        res = _lean(res)
    if as_json:
        print(json.dumps(res, ensure_ascii=False, **({} if lean else {"indent": 1})))
        return
    if action in ("next", "wait"):
        if res.get("timed_out"):
            print(f"[squad] 等待超时：没有空槽/没有可认领任务（running {res.get('counts', {}).get('running', 0)}"
                  f"/{res.get('max_slots')}）。")
        elif res.get("no_work"):
            print(f"[squad] 没有可认领任务，也没有在跑的子代理；当前阶段 semantic={res.get('semantic_phase')}。")
        a = res.get("assignments") or []
        print(f"[squad] {action}：认领 {len(a)} 个；running {res.get('counts', {}).get('running', 0)}"
              f"/{res.get('max_slots')}；pending {res.get('counts', {}).get('pending', 0)}；"
              f"complete {res.get('counts', {}).get('complete', 0)}；semantic={res.get('semantic_phase')}")
        for x in a:
            print(f"- [{x['stage']}] {x['task_id']} → {x['output']}")
        if a:
            print("把下方 assignments[].prompt 一条消息同时派给这些子代理（不要再按批等）；"
                  "用 --json 取原文。" + ("精简模式：每条的 prompt 指向 prompt_file（契约 + 任务书全文），照 prompt 原文派出。"
                                      if lean else ""))
        if res.get("s8_deadline"):
            print("[s8] 速审读者截止时刻已按认领时间刷新：" + "；".join(f"{k} {v[11:16]}" for k, v in res["s8_deadline"].items()))
        if res.get("s8_held"):
            for h in res["s8_held"]:
                print("[s8]", h)
        if res.get("notes"):
            print("[squad] 提醒：")
            for n in res.get("notes", []):
                print("  -", n)
    elif action == "watch":
        if res.get("bound"):
            print("[squad] 已绑定：" + "，".join(f"{k}={v}" for k, v in res["bound"].items()))
        if res.get("unbound_running"):
            print("[squad] ⚠ 警告：以下 running 任务尚未绑定 runtime_run_id（请核对是否漏派）："
                  + "、".join(res["unbound_running"]))
        if res.get("timed_out"):
            print(f"[squad] watch 时限到：running {res.get('counts', {}).get('running', 0)} 个，"
                  f"没有 done 标记/卡住告警；需要时重开 watch。")
        elif res.get("reason") == "no_running":
            print(f"[squad] watch：scope 内没有 running 任务（semantic={res.get('semantic_phase')}）。")
        else:
            print(f"[squad] watch 唤醒：{res.get('reason')}；"
                  f"running {res.get('counts', {}).get('running', 0)} 个，事件 {len(res.get('events', []))} 条。")
        for ev in res.get("events", []):
            print(f"- {ev.get('event')} {ev.get('id')} [{ev.get('stage')}] "
                  f"attempts={ev.get('attempts')} idle={ev.get('idle_min')}min "
                  f"progress={ev.get('progress')} runtime_run_id={ev.get('runtime_run_id') or '未绑定'}")
            print("  ", ev.get("advice", ""))
    elif action == "status":
        print(f"[squad] counts={res.get('counts')} max_slots={res.get('max_slots')} semantic={res.get('semantic_phase')}")
        for x in res.get("running", []):
            extra = ""
            if x.get("idle_min") is not None:
                extra = f" attempts={x.get('attempts')} idle={x.get('idle_min')}min"
            if x.get("progress"):
                extra += f" progress={x.get('progress')}"
            extra += f" runtime_run_id={x.get('runtime_run_id') or '未绑定'}"
            print(f"- running [{x.get('stage')}] {x['id']} since {x.get('claimed_at')}{extra}")
        for x in res.get("pending", []):
            print(f"- pending [{x.get('stage')}] {x['id']}")
        for x in res.get("failed", []):
            print(f"- failed {x['id']} {x.get('note')}")
        for x in res.get("dead", []):
            print(f"- dead {x['id']} {x.get('note')}")
        if res.get("notes"):
            for n in res.get("notes", []):
                print("  -", n)
    else:
        print(json.dumps(res, ensure_ascii=False, indent=1))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="统一 4 槽派单板（S4/S5/S6/S8/S7）")
    ap.add_argument("--run", required=True)
    ap.add_argument("--scope", choices=("all", "semantic", "s8", "s7"), default="all")
    ap.add_argument("--with-s7", action="store_true",
                    help="在 semantic 回收且 S8 收口后，自动调用 comment_briefs --prepare 并把 S7 批注提要分片接入派单板")
    ap.add_argument("--json", action="store_true", dest="as_json")
    ap.add_argument("--slots", type=int, default=DEFAULT_SLOTS,
                    help="并发槽位上限（默认 4，上限 16；8 路重上下文实测见 README §23）")
    ap.add_argument("--lease-min", type=float, default=LEASE_MIN,
                    help="running 任务多久（分钟）无输出/心跳更新判为超时并回收（默认 25）")
    ap.add_argument("--max-attempts", type=int, default=MAX_ATTEMPTS,
                    help="自动重派次数上限，到上限后超时标 dead（默认 3）")
    ap.add_argument("--stall-min", type=float, default=None,
                    help="显式覆盖 watch 空闲告警阈值（分钟）；不给则按阶段宽限 S4/S5/S6 15、S8 20（只告警不重派）")
    ap.add_argument("--lean", action="store_true",
                    help="精简输出：assignments 只留派单必需的字段，prompt 换成指向合成文件（契约+任务书全文）的一句话；"
                         "running/pending/logs 只留要点。主会话每轮读得少，派得快")
    sub = ap.add_subparsers(dest="action", required=True)
    sp = sub.add_parser("next"); sp.add_argument("--limit", type=int, default=None)
    sp.add_argument("--complete", action="append", default=[], metavar="TASK_ID",
                    help="认领前先将指定任务标记完成（可多次），把 complete + next 合成一条命令")
    sp = sub.add_parser("status")
    sp = sub.add_parser("wait"); sp.add_argument("--timeout", type=float, default=1800.0)
    sp.add_argument("--interval", type=float, default=WATCH_INTERVAL); sp.add_argument("--limit", type=int, default=None)
    sp = sub.add_parser("watch"); sp.add_argument("--timeout", type=float, default=WATCH_TIMEOUT)
    sp.add_argument("--interval", type=float, default=WATCH_INTERVAL)
    sp.add_argument("--bind", action="append", default=[], metavar="TASK=RUN_ID",
                    help="守候前先绑定刚派出的任务（可多次）：任务id=runtime_run_id")
    sp = sub.add_parser("complete"); sp.add_argument("ids", nargs="+"); sp.add_argument("--note", default="")
    sp = sub.add_parser("fail"); sp.add_argument("id"); sp.add_argument("--note", default="")
    sp = sub.add_parser("retry"); sp.add_argument("id"); sp.add_argument("--force", action="store_true")
    sp = sub.add_parser("bind"); sp.add_argument("id"); sp.add_argument("run_id")
    sp = sub.add_parser("reconcile"); sp.add_argument("--failed-run", default="")
    sp.add_argument("--note", default=""); sp.add_argument("--no-retry", action="store_true")
    sp = sub.add_parser("runtime-sync"); sp.add_argument("--active-file", default="")
    sp.add_argument("--active", action="append", default=[])
    sp.add_argument("--note", default=""); sp.add_argument("--no-retry", action="store_true")
    a = ap.parse_args(argv)
    run = Path(a.run).resolve()
    max_slots = max(1, min(MAX_SLOTS, int(a.slots)))
    if a.action in ("next", "status", "wait"):
        board = load_board(run, max_slots)
        if a.action == "status":
            notes: list[str] = []
            held: list[str] = []
            logs = io.StringIO()
            with contextlib.redirect_stdout(logs):
                refresh(run, board, a.scope, notes, held=held,
                        lease_min=a.lease_min, max_attempts=a.max_attempts, with_s7=a.with_s7)
            save_board(run, board)
            r = summary(board, a.scope, run); r["notes"] = notes; r["s8_held"] = held
            r["logs"] = [ln for ln in logs.getvalue().splitlines() if ln.strip()][-30:]
        elif a.action == "next":
            r = next_step(run, a.scope, True, a.limit, max_slots,
                          lease_min=a.lease_min, max_attempts=a.max_attempts, lean=a.lean,
                          with_s7=a.with_s7, complete_ids=a.complete)
        else:
            r = wait(run, a.scope, a.timeout, a.interval, a.limit, max_slots,
                     lease_min=a.lease_min, max_attempts=a.max_attempts, lean=a.lean, with_s7=a.with_s7)
    elif a.action == "complete":
        r = complete(run, a.ids, a.note)
    elif a.action == "fail":
        r = fail(run, a.id, a.note)
    elif a.action == "retry":
        r = retry(run, a.id, force=a.force)
    elif a.action == "bind":
        r = bind(run, a.id, a.run_id)
    elif a.action == "watch":
        r = watch(run, a.scope, a.timeout, a.interval, a.stall_min, a.bind)
    elif a.action == "runtime-sync":
        try:
            active_ids = _active_snapshot(a.active_file, a.active)
        except Exception as e:
            print(f"[squad] 无法读取运行时存活快照：{e}", file=sys.stderr)
            return 1
        r = runtime_sync(run, active_ids, scope=a.scope, note=a.note,
                         auto_retry=not a.no_retry, max_attempts=a.max_attempts)
    else:
        r = reconcile(run, a.failed_run or None, a.note,
                      auto_retry=not a.no_retry, max_attempts=a.max_attempts)
    print_result(r, a.action, a.as_json, a.lean)
    return 0 if r.get("ok", True) else 1


if __name__ == "__main__":
    sys.exit(main())
