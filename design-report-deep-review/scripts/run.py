#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""run.py — design-report-deep-review 一期一键流水线（S1–S3 自动段 + 写回 + 门禁 + 报告 + 任务书）。

一条命令：
  python scripts/run.py "<报告.docx>" --out _run/<slug> --yes

默认：逐段润色 开（2026-12-23 起）、强制性条文逐条对照交互时询问（默认否）、检查包按标题自动推荐；
开放审查（S8）开、过了复核的开放发现写 Word 批注也开（2026-12-22 起）；
交互时第 4 项之后要选档（1 速审 / 2 完整 / 3 深度；回车速审），--open-tier 可直接指定；
非交互或 --yes 未指定 --open-tier 时用速审档。
--open no 关闭开放审查，--open-writeback no 让开放发现只进报告；--yes 接受默认，适合自动化与验收。

续跑（收尾、回收）沿用已确认的配置（2026-12-24）：同一个运行目录里，命令行没给的字段继承上一轮的
生效值（五项启动确认，以及对象名、开放写回、回归输入、回收阈值），不会再按默认值重算——首轮选了
整章深审、关了润色和开放审查，收尾只传 --semantic-collect 时不会悄悄变回常规档并把两项打开。
显式传入且与已确认配置不同的字段先列差异，带 --yes（或交互确认）才执行；对象名或检查包变了、
源稿内容变了则拒绝复用这个目录（退出码 3），--yes 也不能越过。run_config.json 记录源稿规范路径、
内容摘要、配置版本与最终生效值；参数、检查包、输入和确认全部通过之后才清理旧的门禁/终检报告。

自动化覆盖：
  1) 统一抽取（doc.json） → 2) 确定性证据（det_*）→ 3) 事实卡 → 4) 计算复核 →
  5) 问题单 → 6) 修订/批注写回与终检 → 7) 质量门禁 → 8) 校审报告 → 9) 任务书（S4/S5/S6）
说明：S4 深度审查、S5 交叉验证、S6 查证是模型任务，run.py 只生成任务书与输入切片，不伪造语义结论。
若传入 --legacy-findings，会把该旧 42 条结论重放到 run/findings.json 作为回归基线。
"""
from __future__ import annotations

import argparse
import datetime as _dt
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path
from types import SimpleNamespace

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


def resolve_polish(a, interactive):
    """逐段润色（两遍改写+仲裁+查证）：2026-12-23 起默认开。
    交互时确认一句（默认是）；非交互 / --yes 取是；--polish no 关闭。"""
    if a.polish != "auto":
        return a.polish == "yes"
    if interactive:
        return ask("1. 是否启用逐段润色（两遍改写+仲裁+查证）？", True)
    return True


def resolve_strong(a, interactive):
    """强制性条文逐条对照：仍默认否，交互时询问；非交互 / --yes 取否；
    --strong-articles yes 开启（只生成任务书，不自动判合规）。"""
    if a.strong_articles != "auto":
        return a.strong_articles == "yes"
    if interactive:
        return ask("2. 是否启用强制性条文逐条对照（工作量大）？", False)
    return False


def resolve_open(a, interactive):
    """开放审查层（S8）开不开：默认开，`--open no` 才关；交互时问一句（默认是），随后应选档位。
    2026-12-22 用户把开放审查改为默认。2026-12-20 两份样例的重复率曾把它列为可选层，
    那段历史口径已被这次用户决定覆盖（见 README §20）。"""
    if a.open != "auto":
        return a.open == "yes"
    if interactive:
        return ask("4. 是否做开放审查（模型自主追线、脚本把关；下一步选档位；过了复核的发现默认写入 Word 批注）？", True)
    return True


def resolve_open_writeback(a, open_on, interactive):
    """开放审查过了复核的发现是否写入 Word 批注（仅批注，不改字）：2026-12-22 起默认写。
    `--open no` 时恒为 False；`--open-writeback no` 只进报告；默认写、不在启动确认里询问（用户口径）。"""
    if not open_on:
        return False
    if a.open_writeback != "auto":
        return a.open_writeback == "yes"
    return True


OPEN_TIER_NOTE = {"fast": "速审档，约 1 小时", "standard": "完整档，约 8 小时", "deep": "深度档，约 12 小时"}
OPEN_TIER_ASK = (
    "4b. 开放审查选哪一档？\n"
    "    1 速审档：约 1 小时（4 个读者各读一块、直接写处置，未经独立复核）\n"
    "    2 完整档：约 8 小时（规划者+调查+独立复核+定论+归并）\n"
    "    3 深度档：约 12 小时（完整档再加第二波与高后果第二复核者）\n"
    "    请输入 1/2/3 [1]："
)


def ask_open_tier():
    """交互选开放审查档位：回车速审档；输入不合要求会重问。"""
    while True:
        try:
            s = input(OPEN_TIER_ASK).strip().lower()
        except (EOFError, OSError):
            return "fast"
        if s in ("", "1", "fast"):
            return "fast"
        if s in ("2", "full", "standard"):
            return "standard"
        if s in ("3", "deep"):
            return "deep"
        print("请输入 1、2 或 3。")


def resolve_open_tier(a, interactive=False):
    """开放审查档位：显式 --open-tier 优先；否则交互时问用户（1 速审/2 完整/3 深度，回车速审）。
    非交互或 --yes 未指定时用速审档。full 即原来的完整档（内部记作 standard），deep 是深度档。"""
    t = a.open_tier
    if t == "auto":
        t = ask_open_tier() if interactive else "fast"
    return {"full": "standard"}.get(t, t)


def stdin_is_tty():
    """stdin 是否真的是交互终端。Windows 下 NUL(DEVNULL) 的 isatty() 也会返回 True，
    用 GetConsoleMode 区分真正的控制台句柄（agent 在 shell 里跑、重定向 NUL 都算非交互）。"""
    try:
        if not sys.stdin or not sys.stdin.isatty():
            return False
    except Exception:
        return False
    if os.name == "nt":
        try:
            import ctypes
            import msvcrt
            h = msvcrt.get_osfhandle(sys.stdin.fileno())
            mode = ctypes.c_uint32()
            return bool(ctypes.windll.kernel32.GetConsoleMode(h, ctypes.byref(mode)))
        except Exception:
            return False
    return True


MODE_ASK = "0. 是否用整章深度档（--mode deep，按二/三级标题切整章出任务书）？"


def resolve_mode(a, interactive):
    """校审深度：fast=常规（按旧证据切片），deep=整章深度；交互时必问（默认取当前值），非交互按当前值。
    当前值 = 命令行给的 --mode；没给时是已确认配置里沿用下来的值（调用方已放进 a.mode），都没有按 fast。"""
    cur = a.mode or "fast"
    if interactive:
        return "deep" if ask(MODE_ASK, cur == "deep") else "fast"
    return cur


def needs_startup_confirmation(a, interactive, saved_cfg):
    """非交互且未 --yes、且这个运行目录还没确认过 → 返回 True（不静默按默认值开跑）。
    交互启动会逐项询问；--yes 表示已获用户确认、接受这些选择/默认；
    已经确认过并跑过的运行目录（run_config.json 里 confirmed=true），重跑沿用确认。
    已确认目录里“显式参数与确认过的配置不同”是另一道闸，见 config_changes()。"""
    if interactive or getattr(a, "yes", False):
        return False
    return not bool((saved_cfg or {}).get("confirmed"))


# ---------------------------------------------------------------- 续跑：确认绑定到源稿与有效配置
CONFIG_VERSION = 2
DEFAULT_AREA = "两湖"
DEFAULT_MIN_CONFIDENCE = 0.70
EXIT_UNCONFIRMED = 2      # 启动选项未经确认（沿用）
EXIT_REFUSED = 3          # 拒绝复用运行目录：源稿换了，或对象名/检查包变了
# 五项启动确认（开放审查档位随第 ⑤ 项），以及不询问但续跑必须保持口径的几项
CHOICE_FIELDS = ("mode", "polish", "strong_articles", "packages", "open", "open_tier")
INHERIT_FIELDS = ("fact_area", "open_writeback", "golden", "legacy_findings", "artifacts_allow",
                  "deep_baseline", "semantic_min_confidence")
# 对象名与检查包决定任务书和证据的口径：与首轮不同就不能和旧任务混用，只能换新的运行目录
NEW_DIR_FIELDS = ("packages", "fact_area")
FIELD_LABEL = {
    "mode": "校审深度 --mode", "polish": "逐段润色 --polish",
    "strong_articles": "强制性条文逐条对照 --strong-articles", "packages": "检查包 --packages",
    "open": "开放审查 --open", "open_tier": "开放审查档位 --open-tier",
    "fact_area": "事实卡对象名 --area", "open_writeback": "开放审查写回 Word 批注 --open-writeback",
    "golden": "金标准目录 --golden", "legacy_findings": "旧结论重放 --legacy-findings",
    "artifacts_allow": "产物回归豁免 --allow", "deep_baseline": "快照基线 --deep-baseline",
    "semantic_min_confidence": "语义回收阈值 --semantic-min-confidence",
}
_YES_NO = ("polish", "strong_articles", "open", "open_writeback")
_PATH_LIKE = ("golden", "legacy_findings", "deep_baseline")


def source_identity(docx: Path) -> dict:
    """源稿的身份：规范路径 + 内容摘要（sha256）。续跑靠它判断“是不是生成任务时用的那一份”。"""
    h, size = hashlib.sha256(), 0
    with open(docx, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
            size += len(chunk)
    return {"path": str(docx), "sha256": h.hexdigest(), "size": size}


def _same_path(a, b) -> bool:
    try:
        return bool(a) and bool(b) and Path(str(a)).resolve() == Path(str(b)).resolve()
    except Exception:
        return str(a) == str(b)


def _pkgs(s) -> list:
    return [x.strip() for x in str(s or "").split(",") if x.strip()]


def _tier(t):
    return None if (not t or t == "auto") else {"full": "standard"}.get(t, t)


def cli_values(a) -> dict:
    """命令行**显式**给出的值；没给的统一记 None，与“显式选了默认值”区分开。"""
    area = str(getattr(a, "area", "") or "").strip()
    return {
        "mode": getattr(a, "mode", None) or None,
        "polish": None if a.polish == "auto" else a.polish,
        "strong_articles": None if a.strong_articles == "auto" else a.strong_articles,
        "packages": _pkgs(a.packages) or None,
        "open": None if a.open == "auto" else a.open,
        "open_tier": _tier(a.open_tier),
        "open_writeback": None if a.open_writeback == "auto" else a.open_writeback,
        "fact_area": area or None,
        "golden": a.golden or None,
        "legacy_findings": a.legacy_findings or None,
        "artifacts_allow": _pkgs(a.allow) or None,
        "deep_baseline": a.deep_baseline or None,
        "semantic_min_confidence": a.semantic_min_confidence,
    }


def _yn(v):
    """显示/提问用的三态：显式或沿用的是 yes/no，未定的是 auto。"""
    if v is None:
        return "auto"
    if isinstance(v, bool):
        return "yes" if v else "no"
    return v


def _show(v):
    if isinstance(v, bool):
        return "开" if v else "关"
    if isinstance(v, list):
        return ",".join(str(x) for x in v) or "（空）"
    if v is None or v == "":
        return "—"
    return str(v)


def _norm_opt(k, v):
    if k in _PATH_LIKE and v:
        p = Path(str(v))
        return str((p if p.is_absolute() else ROOT / p).resolve()).replace("\\", "/").lower()
    if isinstance(v, list):
        return [str(x) for x in v]
    if isinstance(v, float):
        return round(v, 6)
    return v


def _banner(tag, title, lines):
    return "\n".join(["=" * 70, f"[{tag}] {title}", *("  " + x for x in lines), "=" * 70])


def plan_startup(a, saved, src, rec_packages):
    """动运行目录之前先定两件事：这份源稿能不能用这个目录；命令行没给的字段沿用什么。

    只读内存和命令行，不读终端、不写盘；被拒绝时运行目录原封不动。
    返回 {"code": "ok"|"reject", "lines": [...], "cur": {...}, "notes": [...], "inherit": bool}。
    cur 里每个字段是命令行显式值、沿用的旧值或 None（稍后取默认 / 交互询问）。
    """
    cli = cli_values(a)
    adopt = bool(getattr(a, "adopt_source", False))
    cur, notes, inherit = dict(cli), [], False
    if saved:
        old_src = saved.get("source") if isinstance(saved.get("source"), dict) else {}
        old_sha = str(old_src.get("sha256") or "")
        old_docx = str(saved.get("docx") or "")
        if saved.get("config_version") != CONFIG_VERSION or not old_sha:
            # 升级前建的旧目录没有源稿摘要：无法确认当前文件就是生成任务时用的那一份
            if not adopt:
                return {"code": "reject", "cur": cur, "notes": notes, "inherit": False, "lines": _banner(
                    "拒绝", "这个运行目录的配置是升级前建的，里面没有源稿摘要，无法确认当前文件就是生成任务时用的原稿；"
                            "未执行，旧目录原封不动（--yes 也不能越过）。",
                    [f"运行目录：{saved.get('out') or ''}",
                     f"首轮源稿：{old_docx or '（未记录）'}",
                     f"本次源稿：{src['path']}  sha256 {src['sha256'][:16]}…",
                     "要审这份稿子：换一个新的运行目录重跑。",
                     "确实只是接着做这个目录的旧任务：先向用户核实当前文件就是当时那一份，再加 --adopt-source 登记摘要后续跑。"])}
            inherit = True
            notes.append(f"[提示] 这个运行目录是升级前建的，已按 --adopt-source 把当前源稿登记为原稿"
                         f"（sha256 {src['sha256'][:16]}…）；请确认它就是生成任务时用的那一份。")
        elif old_sha != src["sha256"]:
            if _same_path(old_docx, src["path"]):
                why = "同一路径的文件内容变了（同路径换稿）"
            elif Path(old_docx).name == Path(src["path"]).name:
                why = "文件名相同但内容不同（同名异稿）"
            else:
                why = "与首轮登记的源稿内容不同"
            return {"code": "reject", "cur": cur, "notes": notes, "inherit": False, "lines": _banner(
                "拒绝", f"源稿与这个运行目录首轮登记的不是同一份（{why}），不能复用；未执行，旧目录原封不动（--yes 也不能越过）。",
                [f"运行目录：{saved.get('out') or ''}",
                 f"首轮源稿：{old_docx or '（未记录）'}  sha256 {old_sha[:16]}…",
                 f"本次源稿：{src['path']}  sha256 {src['sha256'][:16]}…",
                 "旧目录里的任务书、候选和证据都是按首轮源稿生成的，不能当作这份稿子的证据。",
                 f"要审这份稿子：换一个新的运行目录重跑，例如 --out _run/{Path(src['path']).stem}-v2。",
                 "只想回收旧任务：改用首轮的那份源稿重跑本目录（路径见上）。"])}
        else:
            inherit = True
            if not _same_path(old_docx, src["path"]):
                notes.append("[提示] 源稿路径与首轮不同，但内容摘要一致，按同一份源稿续跑。")
    if inherit:
        for k, v in cli.items():
            if v is not None or saved.get(k) is None:
                continue
            if k == "open_writeback" and not saved.get("open"):
                continue          # 首轮开放审查是关的，写回跟着为关，不是用户对写回的选择；开放一开按默认写
            cur[k] = saved[k]
    if cur.get("packages") is None:
        cur["packages"] = list(rec_packages)
    if "core" not in cur["packages"]:
        cur["packages"] = ["core"] + cur["packages"]
        notes.append("[启动确认] core 为必装包，已自动加入。")
    return {"code": "ok", "cur": cur, "notes": notes, "inherit": inherit, "lines": []}


def confirmed_values(saved):
    """已确认配置的规范值；只有带源稿摘要的新版配置才算，旧格式返回 None（不与它比差异）。"""
    if not saved or saved.get("config_version") != CONFIG_VERSION or not isinstance(saved.get("source"), dict):
        return None
    return {k: saved.get(k) for k in CHOICE_FIELDS + INHERIT_FIELDS}


def config_changes(values: dict, saved) -> dict:
    """本次生效值与已确认配置不同的字段：{字段: (已确认值, 本次值)}。开放审查两轮都关时，档位与写回不算差异。"""
    old = confirmed_values(saved)
    if old is None:
        return {}
    changes = {}
    for k in CHOICE_FIELDS + INHERIT_FIELDS:
        if k in ("open_tier", "open_writeback") and not values.get("open") and not old.get("open"):
            continue
        if _norm_opt(k, old.get(k)) != _norm_opt(k, values.get(k)):
            changes[k] = (old.get(k), values.get(k))
    return changes


def config_diff_text(out, changes, docx):
    rows = [f"  {FIELD_LABEL.get(k, k):<38}{'已确认 ' + _show(o):<22}本次 {_show(n)}" for k, (o, n) in changes.items()]
    return _banner("待确认", "本次参数与这个运行目录已确认的配置不同；未确认前不执行，运行目录原封不动。", [
        f"运行目录：{out}", f"源稿：{docx}", "  字段                                   已确认                 本次", *rows,
        "请先把上面的差异交给用户确认：接受变化就带 --yes 重跑（变化记入 run_config.json 的 history）；",
        "不想变化就去掉对应参数，或改回已确认的值。"])


def new_dir_text(out, changes, docx):
    rows = [f"  {FIELD_LABEL.get(k, k)}：{_show(o)} → {_show(n)}" for k, (o, n) in changes.items() if k in NEW_DIR_FIELDS]
    return _banner("拒绝", "对象名或检查包与首轮不同：任务书和证据的口径变了，不能与旧任务混用一个目录；未执行，旧目录原封不动。",
                   [f"运行目录：{out}", f"源稿：{docx}", *rows,
                    f"请换一个新的运行目录重跑，例如 --out _run/{Path(docx).stem}-v2。"])


def write_config(cfg_path: Path, cfg: dict):
    """原子写入：先写临时文件再替换，读的一方不会读到半截配置。"""
    tmp = cfg_path.with_name(cfg_path.name + ".tmp")
    tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, cfg_path)


def startup_checklist(docx, out, a, rec_packages):
    """非交互启动且尚未确认时打印的待确认清单：由用户拍板，脚本不替他决定。"""
    cur = lambda v: "未指定" if v is None else str(v)   # noqa: E731
    lines = [
        "=" * 70,
        "[待确认] 当前不是交互终端，也没有传 --yes：不会按默认值静默开跑。",
        "请先把下面这些选项（含默认值/推荐值）给用户确认，得到答复后再带对应显式参数和 --yes 重跑（或让用户在交互终端里跑）：",
        "",
        f"  1. 校审深度 --mode：fast（常规，按旧证据切片）/ deep（整章深度，按章切块）   [默认 fast，当前 {cur(a.mode)}]",
        f"  2. 逐段润色 --polish：yes / no                                            [默认 yes，当前 {cur(a.polish)}]",
        f"  3. 强制性条文逐条对照 --strong-articles：yes / no（只生成任务书）          [默认 no，当前 {cur(a.strong_articles)}]",
        f"  4. 检查包 --packages：core,hydro,reservoir                                [推荐 {','.join(rec_packages)}，当前 {a.packages or '自动推荐'}]",
        f"  5. 开放审查 --open：yes / no；档位 --open-tier：fast 速审约1小时 / full 完整约8小时 / deep 深度约12小时  [默认 yes + 速审，当前 open={cur(a.open)} tier={cur(a.open_tier)}]",
        "",
        "确认后示例：",
        f'  python -X utf8 scripts/run.py "{docx}" --out "{out}" --mode <fast|deep> --polish <yes|no> --strong-articles <yes|no> --packages <...> --open <yes|no> --open-tier <...> --yes',
        "（--yes 表示已获用户确认、接受以上选择/默认；已经确认过并跑过的运行目录，重跑沿用已确认的配置，可省略 --yes）",
        "=" * 70,
    ]
    return "\n".join(lines)


def s8_stage_for(open_tier, out):
    """重跑 run.py 时 S8 走哪一步：速审档首次（还没发线）只 prepare，发过线之后走 auto 收卷并重新并单。

    build_issues 每次都用 findings.json 重建 issues.json；而 fast 档由派单板发线、产出由 s8_host.py
    收卷并单（source=open）。若重跑 run.py 仍只 prepare，上一轮并入的开放发现会被重建冲掉——
    进贤 v2 实测：49 → 44 条，开放发现全丢。"""
    out = Path(out)
    return "prepare" if (open_tier == "fast" and not (out / "open" / "lines_wave1.json").exists()) else "auto"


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


def build_parser() -> argparse.ArgumentParser:
    """命令行定义。单独成函数，测试用 parse_args([]) 取真实默认值，不必手抄。"""
    ap = argparse.ArgumentParser(description="design-report-deep-review 一期一键流水线")
    ap.add_argument("docx", help="待校审的 .docx")
    ap.add_argument("--out", default="", help="运行目录（默认 _run/<文档名>）")
    ap.add_argument("--golden", default="", help="金标准目录（如 tests/golden/anhui），用于五项与 artifacts 回归")
    ap.add_argument("--legacy-findings", default="", help="重放旧 42 条 findings.json（回归用；不给则复用 run/findings.json 或 det_findings）")
    ap.add_argument("--allow", default="", help="artifacts 回归预期变更，逗号分隔（覆盖 run_config 的 artifacts_allow）")
    ap.add_argument("--deep-baseline", default="", help="事实卡/计算快照基线 json（默认取 golden 目录下 deep_snapshot.json）")
    ap.add_argument("--area", default=None,
                    help="事实卡绑定的对象名（替换字段作用域里的 {area}；水库包 object_bind 字段也用它）；"
                         "不给时沿用这个运行目录已确认的值，新目录默认“两湖”即安徽样例，如 --area 瓦埠湖 / --area 七星水库。"
                         "与首轮不同会被拒绝：对象变了要换新的运行目录")
    ap.add_argument("--mode", choices=["fast", "deep"], default=None,
                    help="快速档=按旧证据切片生成 S4 任务书；深度档=按整章切出 tasks/chapters/CHxx.json 并逐章生成任务书"
                         "（事实卡/计算复核两档都跑）；不给时沿用已确认的值或默认 fast；交互启动时必问")
    ap.add_argument("--polish", choices=["auto", "no", "yes"], default="auto",
                    help="启动确认 1：逐段润色（2026-12-23 起默认开；auto=交互时确认默认是；非交互或 --yes 取是；--polish no 关闭）")
    ap.add_argument("--strong-articles", choices=["auto", "no", "yes"], default="auto",
                    help="启动确认 2：强制性条文逐条对照（默认否；交互时询问）")
    ap.add_argument("--packages", default="", help="启动确认 3：检查包（默认按标题自动推荐）")
    ap.add_argument("--yes", "-y", action="store_true",
                    help="表示已获用户确认、接受这些选择/默认，不交互确认；非交互且未 --yes 时脚本会打印待确认清单并退出（exit 2），不静默按默认值开跑")
    ap.add_argument("--no-writeback", action="store_true", help="只跑到问题单，不写回 docx（调试；只对本次生效，不沿用）")
    ap.add_argument("--writeback-min-sev", choices=["A", "B", "C", "D"], default="D",
                    help="写回 Word 批注的最低严重度（默认 D=全部写回；大报告批注过多时可设 B，只把 A/B 级写入 Word，C 级保留在 HTML/MD 报告）")
    ap.add_argument("--skip-gate", action="store_true", help="跳过质量门禁（调试；只对本次生效，不沿用）")
    ap.add_argument("--semantic-min-confidence", type=float, default=None,
                    help="语义回收的置信度阈值（不给时沿用已确认的值，新目录默认 0.70；调低后 S5 保留的低置信候选也能进问题单）")
    ap.add_argument("--semantic-collect", action="store_true",
                    help="回收 tasks/out 的 S4/S5/S6（及人工三审）提案：回扫验真→去重→S5/S6→并入 issues/findings（其余进 suggestions）")
    ap.add_argument("--open", choices=["auto", "no", "yes"], default="auto",
                    help="开放审查层（S8，方案 §15）：模型自主追线、脚本把关；2026-12-22 起默认开，"
                         "auto=交互时询问（默认是），选是后再选档位；非交互或 --yes 取是；--open no 关闭")
    ap.add_argument("--open-writeback", choices=["auto", "no", "yes"], default="auto",
                    help="开放审查过了复核的发现是否写入 Word 批注（入单 source=open，evi=E4，只批注）；"
                         "2026-12-22 起默认开（auto 交互时默认是）；--open-writeback no 只进报告；--open no 时不写")
    ap.add_argument("--open-tier", choices=["auto", "fast", "full", "standard", "deep"], default="auto",
                    help="开放审查档位：auto=交互时选档（1 速审/2 完整/3 深度，回车速审），非交互或 --yes 未指定时用速审档；"
                         "fast=速审档（约 1 小时）；full（即 standard）=完整档（约 8 小时）；deep=深度档（约 12 小时）")
    ap.add_argument("--adopt-source", action="store_true",
                    help="只用于升级前建的旧运行目录（配置里没有源稿摘要）：把当前源稿登记为这个目录的原稿后续跑。"
                         "须先向用户核实它就是生成任务时用的那一份；源稿内容与已登记摘要不同时本开关无效")
    ap.add_argument("--force-rerun", action="store_true",
                    help="续跑时强制重跑全部上游步骤（抽取/确定性检查/事实卡/计算/润色/任务书），不复用已有产物")
    return ap


def main(argv=None):
    parser = build_parser()
    a = parser.parse_args(argv)

    docx = Path(a.docx).resolve()
    if not docx.exists():
        parser.error(f"docx 不存在: {docx}")
    out = Path(a.out).resolve() if a.out else ROOT / "_run" / docx.stem
    # ---- 启动前：先定“能不能用这个目录、按什么配置跑”。这一段只读，不碰运行目录 ----
    _interactive = stdin_is_tty() and not a.yes
    rec = recommend_packages(docx)
    cfg_path = out / "run_config.json"
    raw_cfg = load(cfg_path, None)
    saved_cfg = raw_cfg if isinstance(raw_cfg, dict) else None
    src = source_identity(docx)
    plan = plan_startup(a, saved_cfg, src, rec)
    if plan["code"] == "reject":
        print(plan["lines"])
        return EXIT_REFUSED
    cur = plan["cur"]

    # 检查包先校验，再谈别的
    packages = [p for p in cur["packages"] if p]
    unknown = [p for p in packages if not (ROOT / "packages" / p / "package.json").exists()]
    if unknown:
        parser.error(f"未知检查包: {unknown}")
    explicit_pkgs = cli_values(a)["packages"] is not None or (plan["inherit"] and saved_cfg.get("packages") is not None)

    # ---------------- 启动确认（交互时问；非交互按当前值：显式 > 沿用 > 默认） ----------------
    ca = SimpleNamespace(
        mode=cur.get("mode") or "fast", polish=_yn(cur.get("polish")), strong_articles=_yn(cur.get("strong_articles")),
        packages=",".join(packages) if explicit_pkgs else "", open=_yn(cur.get("open")),
        open_tier=cur.get("open_tier") or "auto", open_writeback=_yn(cur.get("open_writeback")))
    mode = resolve_mode(ca, _interactive)
    polish = resolve_polish(ca, _interactive)
    strong = resolve_strong(ca, _interactive)
    if not ca.packages and _interactive:
        try:
            ans = input(f"3. 检查包自动推荐为 {','.join(packages)}；要修改请直接输入（如 core,hydro），回车接受：").strip()
        except (EOFError, OSError):
            ans = ""
        if ans:
            packages = [x.strip() for x in ans.split(",") if x.strip()]
            if "core" not in packages:
                packages = ["core"] + packages
            _unknown = [p for p in packages if not (ROOT / "packages" / p / "package.json").exists()]
            if _unknown:
                parser.error(f"未知检查包: {_unknown}")
    open_on = resolve_open(ca, _interactive)
    open_tier = resolve_open_tier(ca, interactive=_interactive and open_on)
    open_wb = resolve_open_writeback(ca, open_on, _interactive)

    # ---------------- 回归输入与回收阈值（显式 > 沿用 > 规则推导）；路径类先校验存在 ----------------
    golden = cur.get("golden") or ""
    gdir = None
    if golden:
        gdir = Path(golden) if Path(golden).is_absolute() else ROOT / golden
        if not gdir.exists():
            parser.error(f"golden 目录不存在: {gdir}")
    cli_allow = cli_values(a)["artifacts_allow"]
    if cli_allow is not None:
        allow_list, allow_source = cli_allow, "cli"
    elif plan["inherit"] and saved_cfg.get("artifacts_allow") is not None:
        allow_list = [str(x) for x in saved_cfg["artifacts_allow"]]
        allow_source = saved_cfg.get("artifacts_allow_source") or "config"
    elif gdir is not None and gdir.name.lower() == "anhui":
        allow_list = list(ANHUI_ALLOW)
        allow_source = "auto:anhui"     # 按金标准目录名自动豁免；门禁会把它显式列出来
    else:
        allow_list, allow_source = [], "none"
    deep_baseline = cur.get("deep_baseline") or ""
    if not deep_baseline and gdir is not None and (gdir / "deep_snapshot.json").exists():
        try:
            deep_baseline = str((gdir / "deep_snapshot.json").relative_to(ROOT)).replace("\\", "/")
        except ValueError:
            deep_baseline = str(gdir / "deep_snapshot.json")
    legacy_findings = cur.get("legacy_findings") or ""
    for label, val in (("deep-baseline", deep_baseline), ("--legacy-findings", legacy_findings)):
        if val and not (Path(val) if Path(val).is_absolute() else ROOT / val).exists():
            parser.error(f"{label} 不存在: {val}")
    min_conf = cur.get("semantic_min_confidence")
    if min_conf is None:
        min_conf = DEFAULT_MIN_CONFIDENCE
    if not (0.0 <= float(min_conf) <= 1.0):
        parser.error(f"--semantic-min-confidence 须在 0～1 之间: {min_conf}")
    fact_area = cur.get("fact_area") or DEFAULT_AREA

    values = {
        "mode": mode, "polish": bool(polish), "strong_articles": bool(strong), "packages": list(packages),
        "open": bool(open_on), "open_tier": open_tier, "open_writeback": bool(open_wb),
        "fact_area": fact_area, "golden": golden, "legacy_findings": legacy_findings,
        "artifacts_allow": list(allow_list), "deep_baseline": deep_baseline,
        "semantic_min_confidence": float(min_conf),
    }
    changes = config_changes(values, saved_cfg)
    confirmed_by = ("adopted" if (plan["inherit"] and getattr(a, "adopt_source", False)) else
                    "yes" if a.yes else ("interactive" if _interactive else "prior"))
    if changes and any(k in NEW_DIR_FIELDS for k in changes):
        print(new_dir_text(out, changes, docx))
        return EXIT_REFUSED
    if not (a.yes or _interactive):
        if changes:
            print(config_diff_text(out, changes, docx))
            return EXIT_UNCONFIRMED
        if needs_startup_confirmation(a, _interactive, saved_cfg or {}):
            print(startup_checklist(docx, out, ca, rec))
            return EXIT_UNCONFIRMED

    # ---------------- 到这里参数、检查包、输入和确认都已通过，才开始动运行目录 ----------------
    out.mkdir(parents=True, exist_ok=True)
    # 复用运行目录时清掉上一轮的门禁/终检报告，避免 --skip-gate 或 --no-writeback 时读到旧 PASS
    for _stale in ("gate/gate_report.json", "writeback/verify_report.json",
                   "writeback/attach_report.json", "writeback/postapply_report.json"):
        _p = out / _stale
        if _p.exists():
            _p.unlink()
    if saved_cfg and saved_cfg.get("config_version") != CONFIG_VERSION:
        _bak = out / "run_config.pre-v2.json"      # 升级前的配置原样留底
        if not _bak.exists() and cfg_path.exists():
            shutil.copyfile(cfg_path, _bak)
    ext = out / "extract"
    r = Runner(out)
    taskbooks_failed = False
    started = _dt.datetime.now().isoformat(timespec="seconds")

    r.log("=" * 70)
    r.log("design-report-deep-review · 一期一键流水线")
    r.log(f"文档: {docx}")
    r.log(f"运行目录: {out}")
    r.log("启动确认: " + json.dumps({"逐段润色": "是（默认）" if polish else "否",
                                    "强制性条文逐条对照": "是" if strong else "否（默认）",
                                     "检查包": packages, "开放审查（S8）": ("是（" + OPEN_TIER_NOTE.get(open_tier, open_tier) + "）" if open_on else "否"),
                                     "开放写回Word批注": "是" if open_wb else "否",
                                    "校审深度": mode, "自动接受": bool(a.yes)}, ensure_ascii=False))
    if plan["inherit"]:
        r.log(f"[续跑] 源稿内容摘要与首轮一致（sha256 {src['sha256'][:16]}…）；命令行没给的字段沿用已确认的配置。"
              + (f"本次与已确认配置不同并已确认（{'--yes' if a.yes else '交互'}）：" + "；".join(
                  f"{FIELD_LABEL.get(k, k)} {_show(o)} → {_show(n)}" for k, (o, n) in changes.items()) if changes else ""))
    for note in plan["notes"]:
        r.log(note)
    if "reservoir" in packages and fact_area == DEFAULT_AREA:
        r.log("[提示] 选了水库包：水库事实卡也按 --area 绑定对象；多水库/梯级电站报告请传 --area <对象名>"
              "（如 --area 七星水库），否则各水库的总库容、正常蓄水位等会被池进同一张卡。")
    if polish:
        r.log("[S6b] 已启用逐段润色：自动编排 prep → 两遍改写产物 → 合并/仲裁/查证 → finalize；"
              "未提供外部改写产物时使用确定性预改写（auto_fix，两遍相同）。")

    # ---------------- 配置（最终生效值 + 源稿身份；状态先记“运行中”，结束时原子更新） ----------------
    old_src = saved_cfg.get("source") if (plan["inherit"] and isinstance((saved_cfg or {}).get("source"), dict)) else {}
    cfg = dict(saved_cfg or {})                      # 旧字段只读保留，不删
    cfg.update({
        "config_version": CONFIG_VERSION,
        "docx": str(docx), "out": str(out), "golden": golden,
        "artifacts_allow": allow_list, "artifacts_allow_source": allow_source, "deep_baseline": deep_baseline,
        "packages": packages, "mode": mode, "polish": polish, "fact_area": fact_area,
        "strong_articles": strong, "legacy_findings": legacy_findings,
        "yes": bool(a.yes), "confirmed": True,
        "confirmed_source": confirmed_by,
        "confirmed_at": (saved_cfg or {}).get("confirmed_at") or started,
        "started_at": started,
        "open": open_on, "open_writeback": open_wb, "open_tier": open_tier,
        "semantic_min_confidence": float(min_conf),
        "writeback_min_sev": str(getattr(a, "writeback_min_sev", "D") or "D").upper(),
        "source": {"path": src["path"], "sha256": src["sha256"], "size": src["size"],
                   "bound_at": old_src.get("bound_at") or started},
        # 调试开关与本次动作只对本次生效，不沿用
        "last_run": {"semantic_collect": bool(a.semantic_collect), "skip_gate": bool(a.skip_gate),
                     "no_writeback": bool(a.no_writeback),
                     "writeback_min_sev": str(getattr(a, "writeback_min_sev", "D") or "D").upper(),
                     "started_at": started},
    })
    cfg.pop("finished_at", None)
    cfg.pop("exit_code", None)
    cfg["status"] = "running"
    cfg["history"] = list((saved_cfg or {}).get("history") or [])
    if changes:
        cfg["history"].append({"at": started, "by": confirmed_by,
                               "changes": {k: {"from": _show(o), "to": _show(n)} for k, (o, n) in changes.items()}})
    write_config(cfg_path, cfg)

    def finish(code, msg=""):
        cfg["status"] = "finished"
        cfg["finished_at"] = _dt.datetime.now().isoformat(timespec="seconds")
        cfg["exit_code"] = code
        write_config(cfg_path, cfg)
        r.flush()
        if msg:
            print("\n" + msg)
        return code

    # ---------------- 增量复用判定（Phase 2 E6） ----------------
    # 续跑时源稿 sha256 与上游配置（--area/--packages/mode 等）完全未变、且无 --golden/--force-rerun：
    # 复用已有 extract/det/facts/calc/polish/taskbooks，只重跑回收/开放收卷/写回/门禁/报告。
    can_reuse = (
        plan["inherit"]
        and not getattr(a, "force_rerun", False)
        and not changes
        and not golden
        and bool(a.semantic_collect or (out / "writeback" / "comment_briefs.json").is_file())
    )
    reused_steps: list[str] = []

    def _has_newer(target: Path, globs: list[Path]) -> bool:
        if not target.is_file():
            return True
        t_mt = target.stat().st_mtime
        return any(p.is_file() and p.stat().st_mtime > t_mt for p in globs)

    # ---------------- 1. 抽取 / 2. 确定性证据 ----------------
    ext_ready = (
        can_reuse
        and (ext / "doc.json").is_file()
        and (ext / "meta.json").is_file()
        and (ext / "det_findings.json").is_file()
        and (ext / "number_units.json").is_file()
        and (ext / "_slices").is_dir()
        and any((ext / "_slices").glob("group*.json"))
    )
    if ext_ready:
        reused_steps += ["extract", "deterministic"]
        r.log("[增量复用] 源稿未变且配置一致，复用已有 extract/ 与确定性证据（加 --force-rerun 可强制重跑）。")
    else:
        rc = r.step("1/8 统一抽取 (S1 extract_docx)", [PY, ROOT / "scripts/extract/extract_docx.py", docx, ext])
        if rc != 0:
            return finish(rc, "[FAIL] 抽取失败")
        meta = load(ext / "meta.json", {}) or {}
        doc = load(ext / "doc.json", {}) or {}
        r.log(f"  → 段落 {meta.get('paragraphs')}，表格 {meta.get('tables')}，doc.json {len(doc.get('paragraphs', []))} 段"
              f"（若数字不一致说明抽取结果异常）")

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
    calc_recomputed = False
    if has_hydro:
        facts_json = out / "facts" / "facts.json"
        if ext_ready and facts_json.is_file():
            reused_steps.append("facts")
            r.log("[增量复用] 复用已有 facts/facts.json。")
        else:
            fact_pkgs = [p for p in packages if (ROOT / "packages" / p / "fact_fields.json").exists()] or ["hydro"]
            rc = r.step("3/8 事实卡与跨章一致性 (S3 facts)", [PY, ROOT / "scripts/facts/facts.py",
                                                           "--extract", ext, "--pkg", ",".join(fact_pkgs),
                                                           "--out", out / "facts", "--area", fact_area])
            if rc != 0:
                return finish(rc, "[FAIL] 事实卡失败")
        # 对象归属：--area 没命中、或有的取值判断不了属于谁时，日志里要说清楚，不能让人以为事实卡比对是完整的
        _att = load(out / "facts" / "fact_attribution.json", None)
        if isinstance(_att, dict):
            if _att.get("notice"):
                r.log("[事实归属] " + _att["notice"])
            if _att.get("pending"):
                r.log(f"[事实归属] {len(_att['pending'])} 条取值判断不了属于哪个对象（或所在表格列的口径不明），"
                      "已列为待核实、未参与冲突判定与数字修订；见 facts/fact_attribution.json")
        calc_json = out / "calc" / "calc_checks.json"
        pend_json = out / "calc" / "pending_propositions.json"
        calc_inputs = (list((out / "tasks" / "out").glob("S4-calc*.json"))
                       + list((out / "tasks" / "out").glob("calc_propositions*.json")))
        if ext_ready and calc_json.is_file() and pend_json.is_file() and not _has_newer(calc_json, calc_inputs):
            reused_steps.append("calc")
            r.log("[增量复用] 复用已有 calc/calc_checks.json（无新增计算命题）。")
        else:
            calc_recomputed = True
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
    if legacy_findings:
        lf = Path(legacy_findings)
        if not lf.is_absolute():
            lf = ROOT / lf
        if not lf.exists():
            parser.error(f"--legacy-findings 不存在: {lf}")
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
                     "--min-confidence", str(min_conf)])
        if rc != 0:
            return finish(rc, "[FAIL] semantic_collect 失败")
    if open_on:
        # 开放审查层（S8）：一期产物冻结后才跑；每跑一次按现状往下推一步（规划→发线→收集→复核结论）。
        # 2026-12-22 起默认写入 Word（过了复核的发现才入单，source=open，只批注）；--open-writeback no 只进报告。
        # 速审档只准备、不发线（2026-12-23）：读者任务书由派单板在认领那一刻生成，截止时刻从那一刻起算——
        # 以前流水线里就发线，读者在派单板里排队（深度档要排在 S4 后面），轮到开工时截止时刻常常已经过了。
        # 但派单板发过线（open/lines_wave1.json 已存在）之后重跑本脚本，要走 auto 收卷并重新并入 issues：
        # 上面 build_issues 刚把 issues 从 findings.json 重建过，上一轮 s8_host 写进去的 source=open 条目不在了
        # （进贤 v2 实测：重跑后 49→44 条，开放发现 4 条全丢）。
        rc = r.step("5c/8 开放审查主持 (S8 s8_host)", [PY, ROOT / "scripts/open/s8_host.py", "--run", out,
                                                       "--stage", s8_stage_for(open_tier, out)])
        if rc != 0:
            return finish(rc, "[FAIL] 开放审查主持失败")
        if open_tier == "fast":
            r.log("[S8] 速审档：读者任务书由派单板发线。`python -X utf8 scripts/squad.py --run <out> --lean --json next` "
                  "会先让 s8_host 出正好一批读者任务书（tasks/S8-line-Lxx.md，任务 id 是 Lxx）并认领空槽，截止时刻按认领时间起算；"
                  "同一条消息把 assignments[].prompt 派出去。读者产出落到 tasks/out/ 后重跑本脚本（或 s8_host.py --stage auto）收卷出报告。"
                  "深度档（mode=deep）下读者等 S4 交齐再发线，任务书里附有 S4 在这一块已报的候选。")

    # ---------------- 5b. 逐段润色（S6b，两遍改写 → 合并/仲裁/查证 → finalize） ----------------
    if polish:
        pol_dir = out / "polish"
        pol_final = pol_dir / "final.json"
        pol_st = load(pol_dir / "polish_status.json", {}) or {}
        pol_inputs = (list(pol_dir.glob("pass*_part*.json")) + list(pol_dir.glob("arb*.json"))
                      + [p for p in pol_dir.glob("verify*.json") if p.name != "apply-verdicts.json"])
        has_revise_issue = any(it.get("fix") == "revise" for it in (load(out / "issues.json", []) or []))
        if (ext_ready and pol_st.get("status") == "complete" and pol_final.is_file()
                and (pol_dir / "protected_ids.json").is_file() and not has_revise_issue
                and not _has_newer(pol_final, pol_inputs)):
            reused_steps.append("polish")
            r.log("[增量复用] 复用已有 polish/final.json（状态 complete 且无新增外部润色产物）。")
        else:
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
        wb_min_sev = str(getattr(a, "writeback_min_sev", "D") or "D").upper()
        rc = r.step("6/8 挂批注 (attach_comments)", [PY, ROOT / "scripts/writeback/attach_comments.py",
                                                   "--run", out, "--in", stage, "--out", final,
                                                   "--min-sev", wb_min_sev])
        if rc != 0:
            return finish(rc, "[FAIL] attach_comments 失败")
        att = load(out / "writeback" / "attach_report.json", {}) or {}
        if att.get("briefs_fallback"):
            r.log(f"[警告] S7 批注提要未生效：{att.get('briefs_fallback')}/{att.get('comment_issues')} 条批注走确定性兜底"
                  f"（按字截断，常见半句结尾「…」）。先跑 comment_briefs.py --run <out> --prepare，把任务书交给子代理写 "
                  f"tasks/out/S7-comment-brief.json，--collect 后重跑本脚本（带 --semantic-collect）。")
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
    tb_ready = (
        ext_ready
        and not calc_recomputed
        and (out / "tasks" / "index.json").is_file()
        and (mode != "deep" or (out / "tasks" / "chapters" / "index.json").is_file())
    )
    if tb_ready:
        reused_steps.append("taskbooks")
        r.log("[增量复用] 复用已有 tasks/ 任务书与章节切片。")
    elif tb_script.exists():
        rc = r.step("生成任务书 (S4/S5/S6/S6b)", [PY, tb_script, "--run", out])
        if rc != 0:
            r.log("[FAIL] 任务书生成失败：任务书是声明的交付物，本次运行判失败。")
            taskbooks_failed = True
    if reused_steps:
        cfg["last_run"]["reused_steps"] = reused_steps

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
    # 最终回复与报告首页用同一份完成情况（build_report 落的 completion.json）：还剩哪些工作照着这里说
    comp = load(out / "completion.json", None)
    if isinstance(comp, dict) and comp.get("verdict"):
        sys.path.insert(0, str(ROOT / "scripts" / "report"))
        try:
            import completion
            print("\n" + completion.render_console(comp))
        except Exception as e:  # noqa: BLE001
            print(f"\n[审完了吗] {comp.get('verdict_label')}；逐阶段情况见 {out / 'completion.json'}"
                  f"（控制台摘要无法生成：{e}）")
        print("=" * 70)
    return finish(0 if ((a.skip_gate or gate_rc == 0) and not taskbooks_failed) else 1)


if __name__ == "__main__":
    sys.exit(main())
