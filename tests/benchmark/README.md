# 人工标注基准（优化方案 §4）

目的：用一小批**经确认的报告片段**，量出深度校审的漏报、误报、错误自动修订和耗时，而不是只看门禁 PASS 或防回退快照。当前仓库有**计分脚本 + 18 条片段**：2026-12-24 先由 agent 依据 `_run/` 真实运行与原文摘录起草，随后**按用户要求由 Claude 对照 7 份报告原文逐条复核并改为 `review_status: "confirmed"`**（这是 agent 复核，不是领域专家签字；复核改动记在 `clips.json` 的 `note` 里）。小样本（每类 5～8 条）只报告观察值，不作为大样本验收结论。

## 1. 片段怎么选

- 三类片段：**排涝**（`drainage`）、**单水库**（`single_reservoir`）、**多水库**（`multi_reservoir`）。
- 每类覆盖三种情况：**真实冲突**（`expected: flag_conflict`）、**条件不同但数值合理**（`expected: no_conflict`）、**证据不足**（`expected: pending_verify`）。
- 当前 18 条：多水库 8 / 单水库 5 / 排涝 5；真实冲突 2（MR-04、DR-01）、条件不同但数值合理 14、证据不足 2（MR-05、SR-05）。
- 按报告分开发集和保留集，复核争议样例后再计分。建议每类补到 10 条左右。

`clips.json` 每条片段：

| 字段 | 含义 |
|---|---|
| `id` | 片段编号（`MR-*` 多水库、`SR-*` 单水库、`DR-*` 排涝） |
| `category` | `multi_reservoir` / `single_reservoir` / `drainage` |
| `report` | 对应的运行目录名（`_run/<report>`） |
| `object` / `indicator` / `condition` | 对象、指标、工况/口径——计分和复核的核对项 |
| `locs` | 原文位置（`P####` 段落、`T###` 表格），一对一匹配的证据位置 |
| `label` | 中文标注结论：`真实冲突` / `条件不同但数值合理` / `证据不足` |
| `expected` | 机读预期：`flag_conflict` / `no_conflict` / `pending_verify` |
| `allow_auto_revise` | 是否允许系统自动修订；首批验收样本要求全部为 `false` |
| `match_sources` | 只对这些 `issues.json` 来源计命中（事实卡冲突用 `["facts"]`） |
| `match_keywords` | 问题文本（`req_name/detail/suggest/quote`）里出现的指标关键词 |
| `evidence_note` | 为什么这样标（原文依据） |
| `review_status` | `confirmed`（已对照原文复核；当前 18 条全部为 confirmed）/ `draft`（草稿，只有显式 `--include-draft` 才计） |

## 2. 怎么计分

```powershell
# 用现有运行目录（只计 confirmed 片段）
python -X utf8 tests/benchmark/score.py --run _run/<run>
python -X utf8 tests/benchmark/score.py --run _run/_benchmark/xishan --report xishan
python -X utf8 tests/benchmark/score.py --runs-root _run                     # 多报告按片段里的 report 找目录
python -X utf8 tests/benchmark/score.py --run _run/<run> --json              # 机读
```

- 默认只统计 `review_status=confirmed` 的片段；若新增或改回 `draft` 片段，须显式 `--include-draft`，输出会标“仅观察值”。
- **问题准确率与召回率**：按对象、指标、条件和证据位置一对一匹配（`loc` 有交集 + 关键词命中 + 来源在 `match_sources` 内）。准确率 = 命中数 ÷ 基准片段范围内已提交问题数；召回率 = 命中数 ÷ 标注为真实冲突的问题数。分母为零记 **N/A**，同时打印原始计数。片段范围之外的问题不计入分母（它们属于别的评审范围）。
- **错误自动修订数**：片段范围内容 `fix=revise` 的 issue（片段 `allow_auto_revise=false`），加上 `writeback/rewrites.json` 里的 issue 修订（非 `POL-*`）。首批验收样本要求为零。
- **跨对象误报与待核实数**：`expected=no_conflict` 的片段却命中了 issue → 记误报（按类别分组）；同时报 `facts/fact_attribution.json` 的待核实条数（全量与片段范围内分开列），两项并列，用来发现“靠大量转待核实压低误报”。
- **完成时间和返工量**：`run_config.json` 最后一次 `run.py` 的耗时（不含语义子代理阶段）、派单板 `board.json` 的重试次数（`attempts-1` 之和）与失败任务数、issue 修订写入数。端到端墙钟用 `--elapsed-seconds` 传入；回收后需重做的任务数须人工记录，脚本不推算。

## 3. 当前观察值（2026-12-24，confirmed 18 条小样本）

现版本（HEAD `8071fbd`）在 `_run/_benchmark/<报告>` 重新跑确定性层（`--mode fast --polish no --open no`，参数同原运行）后计分：

| 报告 | 片段 | 命中/范围内提交 | 跨对象/条件误报 | 待核实 | 备注 |
|---|---|---|---|---|---|
| 骆驼湾（多水库） | 2 | N/A（0/0） | 0 | 0 | 骆驼湾自己的 1300 保留，上游 4 座水库与水文站的值不再成冲突 |
| 七星（多水库） | 1 | N/A（0/0） | 0 | 0 | 七星自己的 219 保留、别家 350 与水文站 311 排除 |
| 乐平（多水库） | 5 | 1/5（20%） | 3 | 12（全量 17） | 正常蓄水位 152.0（真实冲突）命中；校核洪水位、最大坝高、设计灌溉面积按结构/分项混在同一张事实卡 → 误报；设计洪水位（MR-05，证据不足）被报为冲突 issue，其中 32.09/31.76 两处确需核实 |
| 胜利（单水库） | 2 | 0/2 | 2 | 6（全量 14） | 原设计 46.14/46.51 与本次复核 46.22/46.76 被报冲突（P0199 已说明） |
| 溪山（单水库） | 3 | N/A（0/0） | 0 | 14（全量 14） | 特性表“除险加固设计/本次改造后”14 条按待核实列；汛限水位未给数值（证据不足）未报 |
| 安徽（排涝） | 4 | 1/4（25%） | 3 | 0 | 耕地 127/100 命中；总投资、新建/改扩建泵站是不同阶段/版本成果，仍报冲突 |
| 进贤（排涝） | 1 | 0/1 | 1 | 0 | 人口 64.79 = 城镇 34.23 + 乡村 30.56 被报冲突 |

结论（观察值）：多水库跨对象假冲突在 §3.2 后已消除；剩余 9 条误报集中在**口径/工况/部位/分项**——事实卡仍按“同字段名即同口径”比对，只在水库包记录了 `condition` 与特性表待核实，尚未按工况分组或排除分项；错误自动修订 0 条。这是下一轮优先处理的方向（补规则或让 S4-facts 复核把这些口径差异撤下）。小样本只报告观察结果，不外推。

## 4. 待办（需要人）

1. ~~逐条复核 18 条草稿~~：已按用户要求由 Claude 对照原文复核并确认（2026-12-24）；其中 MR-05 由“条件不同但数值合理”改标为“证据不足”，MR-01 补入骆驼湾自身 1300km2，详见 `clips.json` 的 `note`。如需领域专家终审，可复核后把不同意的条目改回 `draft` 并写明理由。
2. 按“排涝 / 单水库 / 多水库各约 10 条、含三类情况”补齐片段，按报告划分开发集与保留集。
3. 固定保留集后对同一保留集复测；`tests/test_benchmark.py` 只测计分脚本本身（合成目录，不读 `_run/`）。
