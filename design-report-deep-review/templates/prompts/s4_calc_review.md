# S4 计算复核任务书 · {{TASK_ID}}

## 目的
两件事：解释机器复算**不通过**的条目；把机器因“句内缺输入”而跳过的计算关系**补全成命题并复算**。计算复核只认同一句里的输入，跨段的计算关系靠这一步接上。

## 输入
- **下方已内嵌所有 `fail` 原文、待复核计算命题及候选原文、可用公式库速查**，一般无需再翻 `calc_checks.json`、`pending_propositions.json`、`formulas.json` 或 `extract/doc.json`。
- 需要核对前后段口径或复算时，用下方查证工具（多个核对合并为一次 `batch`）：

在项目根目录 `{{ROOT}}` 下执行：`{{TOOL}} <命令>`
- `batch`：stdin 传 JSON 数组，一次执行多条 `read`/`table`/`search`/`calc`；
- `calc --formula "Q/F" --inputs '{"Q":82.05,"F":104.04}' --stated 0.79`：复算，不要心算；
- `read P0120 P0124` / `table T012` / `search 词`。

## 一、对每条 `fail`
1. 抄录 `rule`、`loc`、`stated`、`expected`、`diff`。
2. 用文中给出的原始数值按规则公式**独立重算一次**，写清算式（含单位）。
3. 判断差异是否在容差内；若不在，说明是文中数值错、单位换算错，还是口径/取整问题。
4. 给出处理建议：数值唯一可定且证据充分 → `revise`（说明旧值→新值）；否则 `comment`。

## 二、待复核计算命题
每条命题给出：本句已有的量（`have`）、公式还缺的输入（`missing`）、全文里可能补上的候选（`candidates`）。

**候选只是线索，不是结论。** 逐条做：
1. **同对象**：候选所在的句子说的是不是同一个片/圩/站（看片名、圩型、站名）。
2. **同口径**：现状还是规划、自排还是抽排、设计阶段、重现期是否一致。口径不同就不能配。
3. **并列值先配对**：`have` 里带 `values` 的是并列/区间值（“分别为3.2和4.4”），先把对象和数值一一对应，再逐项写命题。
4. 成立的：补全 `proposition_template`，**每个输入都要带 `loc` 和逐字 `quote`**，交 formula_lib 复算。
5. 全文确实没有、或口径不同的：写进 `unresolved` 并说明原因。**不要为了凑数硬配。**
6. 同一关系已在别处由句内规则复核过的（`calc_checks.json` 里有同对象同数值的 pass/fail 记录），在 `unresolved` 里注明“已由 Cxxxx 覆盖”。

## 命题格式（formula_lib）
```json
{"pending_id": "PP0005", "formula": "drainage_discharge",
 "inputs": {"q": {"value": 0.45, "unit": "m3/s/km2", "loc": "P0309", "quote": "……"},
            "F": {"value": 154.5, "unit": "km2", "loc": "P0309", "quote": "……"}},
 "stated": 143.4, "stated_unit": "m3/s", "loc": "P0221", "quote": "……", "subject": "寿西湖排片"}
```
- `formula` 可用公式库 id（`drainage_discharge`、`component_sum`、`unit_conversion` 等，见 `packages/hydro/formulas.json`）或自定义表达式（如 `N*P`）。
- `stated` 是文中给出的值；给了才比较，不给只留存复算结果。
- 单位写法与 `calc_checks.json` 里的 `inputs` 一致：`m3/s`、`m3/s/km2`、`km2`、`kW`、`万m3`。
- 命题必须能回扫：`loc` 的段落里要能逐字找到 `quote`；回扫不到的命题不进问题单。

## 输出
写到 `{{OUTPUT_FILE}}`：

```json
{"task_id": "{{TASK_ID}}",
 "rows": [
   {"id": "C0001", "verdict": "计算错误|容差内|口径问题|证据不足",
    "recalc": "算式与结果", "suggest_fix": "comment|revise", "note": "……"}
 ],
 "propositions": [ …上面格式的命题… ],
 "unresolved": [ {"pending_id": "PP0003", "reason": "总装机25200kW=6×4200kW 已由 C0009（P0768）句内复核通过"} ]}
```

- `rows` 对应每条 `fail`；`propositions` 与 `unresolved` 合起来应覆盖清单里的每一条待复核命题。
- **增量写盘**：每处理 5–8 条调用 `{{WRITER}} append`（只传新增条目），自动合并落盘并刷新心跳（短任务可一次写完）。
- 禁止在复核时改动脚本产物；如对规则本身有异议，写 `rule_dispute` 说明。

## 写完后自检并自动写完成标记（必做）

`{{VALIDATE}}`

全部通过（最后一行是 `OK`）时会自动写入完成标记；有问题就改到通过。
