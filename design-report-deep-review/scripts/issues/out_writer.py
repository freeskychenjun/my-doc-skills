# -*- coding: utf-8 -*-
"""out_writer.py — worker 增量写盘助手（统一支持 S4 / S4-facts / S4-calc / S4-strong / S5 / 仲裁 / S6 / S8）。

为什么要它（2026-12-31 Phase 1 提速）：
  * 旧纪律要求每完成 1–2 条就整体重写整个输出 JSON、再单独写 progress 心跳文件：
    对 24–32 条的 S5/S6 批次，整文件重写导致输出 token 呈 O(N²) 膨胀，并多出十余轮固定开销。
  * 本助手每次只接收**新增/更新的若干条**（建议每 5–8 条调用一次，短任务可一次写完），
    原子合并写盘（UTF-8 无 BOM），并**自动刷新** `tasks/squad/progress/<task_id>.json` 心跳。
  * 崩溃中断时已写条目全部保留；重复写入同一个 key（candidate_key / key / id / pending_id）时原地更新不重复。

用法（相对路径以 --run 运行目录为根）：
  # 1) 初始化骨架（可选；若已有有效内容拒绝覆盖，直接报告已有条数）
  python -X utf8 scripts/issues/out_writer.py --run <RUN> tasks/out/S5-pass1-b01.json --task S5-pass1-b01 init

  # 2) 增量追加若干条（从 stdin 或 --file 读入 JSON：单条对象 / 数组 / 带顶层键的对象均可）
  python -X utf8 scripts/issues/out_writer.py --run <RUN> tasks/out/S5-pass1-b01.json --task S5-pass1-b01 append <<'EOF'
  [{"candidate_key": "S4-deep-G01#0", "decision": "keep", "reason": "…"}]
  EOF

  # 或 --file（Windows PowerShell 避免引号转义问题时尤佳）
  python -X utf8 scripts/issues/out_writer.py --run <RUN> tasks/out/S5-pass1-b01.json --task S5-pass1-b01 append --file chunk.json
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import validate_out as vo  # noqa: E402


def _now() -> str:
    return _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds")


def _safe_name(task_id: str) -> str:
    return "".join(c if (c.isalnum() or c in "-_.") else "_" for c in str(task_id))


def _atomic_dump(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding="utf-8", newline="\n")
    os.replace(tmp, path)


def _load(path: Path, default=None):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception:
        return default


def _infer_task_id(out_path: Path, kind: str, task_id: str = "") -> str:
    if task_id:
        return str(task_id).strip()
    if kind == "s8line":
        return re.sub(r"^S8[-_]line[-_]", "", out_path.stem, flags=re.I)
    return out_path.stem


def _pass_name(stem: str) -> str:
    return "pass2" if "pass2" in stem.lower() else "pass1"


def _skeleton(kind: str, tid: str, stem: str) -> dict:
    if kind == "s4":
        return {"task_id": tid, "candidates": [], "disputes": []}
    if kind == "s4_facts":
        return {"task_id": tid, "fields": []}
    if kind == "s4_calc":
        return {"task_id": tid, "rows": [], "propositions": [], "unresolved": []}
    if kind == "s4_strong":
        return {"task_id": tid, "results": []}
    if kind == "s5":
        return {"task_id": tid, "passes": {_pass_name(stem): []}}
    if kind == "arb":
        return {"task_id": tid, "arbitration": []}
    if kind == "s6":
        return {"task_id": tid, "verified": []}
    if kind == "s8line":
        lid = re.sub(r"^S8[-_]line[-_]", "", tid, flags=re.I)
        return {"line_id": lid, "outcome": "unfinished", "read_until": "",
                "findings": [], "doubts": [], "checked": []}
    return {"task_id": tid, "candidates": []}


def _count_entries(kind: str, data: dict, stem: str) -> int:
    if not isinstance(data, dict):
        return 0
    if kind == "s4":
        return len(data.get("candidates") or [])
    if kind == "s4_facts":
        return len(data.get("fields") or [])
    if kind == "s4_calc":
        return (len(data.get("rows") or []) + len(data.get("propositions") or [])
                + len(data.get("unresolved") or []))
    if kind == "s4_strong":
        return len(data.get("results") or [])
    if kind == "s5":
        passes = data.get("passes") if isinstance(data.get("passes"), dict) else {}
        return len(passes.get(_pass_name(stem)) or [])
    if kind == "arb":
        return len(data.get("arbitration") or [])
    if kind == "s6":
        return len(data.get("verified") or [])
    if kind == "s8line":
        return len(data.get("findings") or [])
    return 0


def _expected_total(run: Path, tid: str, stem: str, kind: str, explicit_total: int | None) -> int | None:
    if explicit_total is not None:
        return int(explicit_total)
    keys = vo.expected_keys(run, stem, kind, tid)
    if keys:
        return len(keys)
    return None


def _write_progress(run: Path, tid: str, done: int, total: int | None, note: str = "") -> Path:
    p = run / "tasks" / "squad" / "progress" / f"{_safe_name(tid)}.json"
    obj: dict[str, Any] = {"task_id": tid, "done": int(done), "updated_at": _now()}
    if total is not None:
        obj["total"] = int(total)
    if note:
        obj["note"] = str(note)[:200]
    _atomic_dump(p, obj)
    return p


def _upsert_list(target: list, items: list, key_field: str | None) -> tuple[int, int]:
    """按 key_field 原地更新或追加，返回 (added, updated)。"""
    added = updated = 0
    idx = {}
    if key_field:
        for i, row in enumerate(target):
            if isinstance(row, dict) and row.get(key_field) not in (None, ""):
                idx[str(row[key_field])] = i
    for item in items:
        if key_field and isinstance(item, dict) and item.get(key_field) not in (None, ""):
            k = str(item[key_field])
            if k in idx:
                target[idx[k]] = item
                updated += 1
                continue
            idx[k] = len(target)
        target.append(item)
        added += 1
    return added, updated


def _normalize_list(payload: Any) -> list:
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        return [payload]
    raise ValueError("输入 JSON 必须是对象或数组")


def init_file(run: Path, out_rel: str, task_id: str = "", kind: str = "",
              total: int | None = None, note: str = "") -> dict:
    run = Path(run).resolve()
    out_path = Path(out_rel) if Path(out_rel).is_absolute() else (run / out_rel)
    k = kind or vo.kind_of(out_path.stem)
    tid = _infer_task_id(out_path, k, task_id)
    existed = out_path.is_file()
    if existed:
        data = _load(out_path, None)
        if not isinstance(data, dict):
            raise ValueError(f"{out_path} 已存在但不是合法 JSON 对象，拒绝覆盖")
    else:
        data = _skeleton(k, tid, out_path.stem)
        _atomic_dump(out_path, data)
    done = _count_entries(k, data, out_path.stem)
    tot = _expected_total(run, tid, out_path.stem, k, total)
    prog = _write_progress(run, tid, done, tot, note or ("init(existing)" if existed else "init"))
    return {"ok": True, "action": "init", "existed": existed, "kind": k, "task_id": tid,
            "output": out_path.as_posix(), "done": done, "total": tot, "progress": prog.as_posix()}


def append_file(run: Path, out_rel: str, payload: Any, task_id: str = "", kind: str = "",
                total: int | None = None, note: str = "") -> dict:
    run = Path(run).resolve()
    out_path = Path(out_rel) if Path(out_rel).is_absolute() else (run / out_rel)
    k = kind or vo.kind_of(out_path.stem)
    tid = _infer_task_id(out_path, k, task_id)
    if out_path.is_file():
        data = _load(out_path, None)
        if not isinstance(data, dict):
            raise ValueError(f"{out_path} 不是合法 JSON 对象，无法增量追加")
    else:
        data = _skeleton(k, tid, out_path.stem)

    added = updated = 0
    if k == "s4":
        cands = data.setdefault("candidates", [])
        if not isinstance(cands, list):
            raise ValueError("目标文件 candidates 不是数组")
        if isinstance(payload, dict) and ("candidates" in payload or "disputes" in payload):
            if isinstance(payload.get("candidates"), list):
                items = payload["candidates"]
            else:
                items = []
            if isinstance(payload.get("disputes"), list) and payload["disputes"]:
                data.setdefault("disputes", []).extend(payload["disputes"])
        else:
            items = _normalize_list(payload)
        for it in items:
            if isinstance(it, dict) and not it.get("candidate_key"):
                it = dict(it)
                it["candidate_key"] = f"{tid}#{len(cands)}"
            a, u = _upsert_list(cands, [it], "candidate_key")
            added, updated = added + a, updated + u
    elif k == "s4_facts":
        arr = data.setdefault("fields", [])
        items = payload["fields"] if (isinstance(payload, dict) and isinstance(payload.get("fields"), list)) else _normalize_list(payload)
        added, updated = _upsert_list(arr, items, "key")
    elif k == "s4_calc":
        data.setdefault("rows", [])
        data.setdefault("propositions", [])
        data.setdefault("unresolved", [])
        if isinstance(payload, dict) and any(x in payload for x in ("rows", "propositions", "unresolved", "rule_dispute")):
            if isinstance(payload.get("rows"), list):
                a, u = _upsert_list(data["rows"], payload["rows"], "id")
                added, updated = added + a, updated + u
            if isinstance(payload.get("propositions"), list):
                a, u = _upsert_list(data["propositions"], payload["propositions"], "pending_id")
                added, updated = added + a, updated + u
            if isinstance(payload.get("unresolved"), list):
                a, u = _upsert_list(data["unresolved"], payload["unresolved"], "pending_id")
                added, updated = added + a, updated + u
            if isinstance(payload.get("rule_dispute"), list):
                data.setdefault("rule_dispute", []).extend(payload["rule_dispute"])
        else:
            for it in _normalize_list(payload):
                if not isinstance(it, dict):
                    continue
                if "verdict" in it and "id" in it:
                    a, u = _upsert_list(data["rows"], [it], "id")
                elif "formula" in it or "expr" in it or "inputs" in it:
                    a, u = _upsert_list(data["propositions"], [it], "pending_id")
                else:
                    a, u = _upsert_list(data["unresolved"], [it], "pending_id")
                added, updated = added + a, updated + u
    elif k == "s4_strong":
        arr = data.setdefault("results", [])
        items = payload["results"] if (isinstance(payload, dict) and isinstance(payload.get("results"), list)) else _normalize_list(payload)
        added, updated = _upsert_list(arr, items, "id")
    elif k == "s5":
        pname = _pass_name(out_path.stem)
        passes = data.setdefault("passes", {})
        if not isinstance(passes, dict):
            raise ValueError("目标文件 passes 不是对象")
        arr = passes.setdefault(pname, [])
        if isinstance(payload, dict) and isinstance(payload.get("passes"), dict) and isinstance(payload["passes"].get(pname), list):
            items = payload["passes"][pname]
        elif isinstance(payload, dict) and isinstance(payload.get(pname), list):
            items = payload[pname]
        else:
            items = _normalize_list(payload)
        added, updated = _upsert_list(arr, items, "candidate_key")
    elif k == "arb":
        arr = data.setdefault("arbitration", [])
        items = payload["arbitration"] if (isinstance(payload, dict) and isinstance(payload.get("arbitration"), list)) else _normalize_list(payload)
        added, updated = _upsert_list(arr, items, "candidate_key")
    elif k == "s6":
        arr = data.setdefault("verified", [])
        items = payload["verified"] if (isinstance(payload, dict) and isinstance(payload.get("verified"), list)) else _normalize_list(payload)
        added, updated = _upsert_list(arr, items, "candidate_key")
    elif k == "s8line":
        data.setdefault("findings", [])
        data.setdefault("doubts", [])
        data.setdefault("checked", [])
        if isinstance(payload, dict) and any(x in payload for x in ("findings", "doubts", "checked", "outcome", "read_until", "reason")):
            for meta_k in ("outcome", "read_until", "reason"):
                if meta_k in payload and payload[meta_k] not in (None, ""):
                    data[meta_k] = payload[meta_k]
            if isinstance(payload.get("findings"), list):
                a, u = _upsert_list(data["findings"], payload["findings"], None)
                added, updated = added + a, updated + u
            if isinstance(payload.get("doubts"), list):
                data["doubts"].extend(payload["doubts"])
            if isinstance(payload.get("checked"), list):
                seen = set(data["checked"])
                for x in payload["checked"]:
                    if x not in seen:
                        data["checked"].append(x)
                        seen.add(x)
        else:
            a, u = _upsert_list(data["findings"], _normalize_list(payload), None)
            added, updated = added + a, updated + u
    else:
        raise ValueError(f"不支持的输出类型：{k}")

    _atomic_dump(out_path, data)
    done = _count_entries(k, data, out_path.stem)
    tot = _expected_total(run, tid, out_path.stem, k, total)
    prog = _write_progress(run, tid, done, tot, note)
    return {"ok": True, "action": "append", "kind": k, "task_id": tid,
            "output": out_path.as_posix(), "added": added, "updated": updated,
            "done": done, "total": tot, "progress": prog.as_posix()}


def main(argv=None) -> int:
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    ap = argparse.ArgumentParser(description="worker 增量写盘助手（原子合并 + 自动刷新进度心跳）")
    ap.add_argument("--run", required=True, help="运行目录")
    ap.add_argument("output", help="输出文件路径（相对运行目录或绝对路径）")
    ap.add_argument("--task", default="", help="派单板任务 id（用于进度心跳与 expect.keys 推断）")
    ap.add_argument("--kind", default="", choices=("", "s4", "s4_facts", "s4_calc", "s4_strong", "s5", "arb", "s6", "s8line"),
                    help="显式指定输出类型（默认按文件名推断）")
    ap.add_argument("--total", type=int, default=None, help="应写总条数（默认自动读 board.json / 索引）")
    ap.add_argument("--note", default="", help="写入进度心跳的可选备注")
    ap.add_argument("--json", action="store_true", dest="as_json", help="输出 JSON")
    sub = ap.add_subparsers(dest="action", required=True)
    sub.add_parser("init", help="创建合法骨架（已有文件不覆盖）")
    sp = sub.add_parser("append", help="从 stdin 或 --file 增量追加/更新条目")
    sp.add_argument("--file", default="", help="包含要追加 JSON 的临时文件（不给则读 stdin）")
    a = ap.parse_args(argv)

    run = Path(a.run).resolve()
    try:
        if a.action == "init":
            res = init_file(run, a.output, a.task, a.kind, a.total, a.note)
        else:
            raw = (Path(a.file).read_text(encoding="utf-8-sig") if a.file else sys.stdin.read()).strip()
            if not raw:
                raise ValueError("输入为空：请通过 stdin 或 --file 传入要追加的 JSON")
            payload = json.loads(raw)
            res = append_file(run, a.output, payload, a.task, a.kind, a.total, a.note)
    except Exception as e:
        if a.as_json:
            print(json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False))
        else:
            print(f"[out_writer] 错误：{e}", file=sys.stderr)
        return 1

    if a.as_json:
        print(json.dumps(res, ensure_ascii=False))
    else:
        tot_s = f"/{res['total']}" if res.get("total") is not None else ""
        if a.action == "init":
            tag = "已存在保留" if res.get("existed") else "骨架已建"
            print(f"[out_writer] {Path(res['output']).name}（{tag}）：当前 {res['done']}{tot_s} 条；心跳已刷新")
        else:
            print(f"[out_writer] {Path(res['output']).name}：+{res['added']} 新增、{res['updated']} 更新 → "
                  f"累计 {res['done']}{tot_s} 条；心跳已刷新")
    return 0


if __name__ == "__main__":
    sys.exit(main())
