# S5 交叉验证任务书 · {{TASK_ID}}

## 目的
对 S4 产出的候选问题做**独立第二遍**复核，只保留证据站得住的条目，压低误报。

## 输入
- 证据包：`<out>/tasks/s5_packets/batchNN.json`（`scripts/issues/build_s5_packets.py` 生成；每条候选带定位处原文、前后段、表格网格）。**优先用证据包，不要逐条回查 doc.json**——128 条候选让模型自己回查，实测 40 多分钟无输出。
- 需要更多上下文时：`<out>/extract/doc.json`、`<out>/extract/tables.json`
- 事实卡：`<out>/facts/facts.json`；计算复核：`<out>/calc/calc_checks.json`

`<out>` 指本次运行目录。

## 步骤
1. 逐条看候选的 `loc`、`quote`、`detail`。
2. 对照证据包里的原文确认 `quote` 不是改写、拼接或摘要把不同段落接起来的文字。`quote_outside_evidence=true` 的（多格拼接、跨行），必须读完整表格或段落，不能据残表下结论。
3. 复核 `detail` 是否真的成立：回到上下文（同段、同章、相关表格），必要时引用证据再计算一次。
4. 判定：`keep`（保留）、`downgrade`（降级：降低严重度，或只有较弱版本的陈述站得住）、`drop`（证据不成立）。写明理由。
5. 对被 `drop` 的条目写清缺的是什么证据；不要用“可能/大概”保留。

## 输出
写到 `{{OUTPUT_FILE}}`：

```json
{
  "task_id": "{{TASK_ID}}",
  "passes": {
    "pass1": [
      {"candidate_key": "S4-group01#0", "decision": "keep", "reason": "……", "verified_quote": "……",
       "new_sev": "C", "restated_detail": ""}
    ]
  }
}
```

- `decision`：`keep` / `downgrade` / `drop`。
- `new_sev`（可选）：你认定的严重度（A/B/C）。回收器在 `keep` 时采纳“较低者”（不上调），在 `downgrade` 时直接采用；不给则 `downgrade` 机械降一级。
- `restated_detail`：`downgrade` 时**必填**——降级后仍然成立的问题陈述。回收器用它**取代**原陈述写进批注；不填，批注里就还是候选原来偏重的说法。
- **定位**：写 `candidate_key`（= S4 输出的 `task_id` + `#` + 该候选在 `candidates` 数组里的下标）。
- `duplicate_of`（可选）：本条与另一候选是同一问题（同一矛盾的两端、同一缺项的另一处）时，填那条的 `candidate_key`；回收器把本条记为重复，不重复列批注。

## 两遍与仲裁
- 两遍必须是**两个独立上下文、两个文件**：`S5-pass1-bNN.json`（`passes.pass1`）与 `S5-pass2-bNN.json`（`passes.pass2`）。同一文件里写两遍只算一票，回收器记 `single_pass`，不进问题单。
- 两遍结论不一致的，由 `scripts/issues/build_s5_arbitration.py` 汇成 `tasks/s5_packets/arbitration.json`；逐条裁决写到 `tasks/out/S5-arbitration.json`（或分片 `S5-arb-bNN.json`），条目格式 `{"candidate_key", "decision", "new_sev", "reason", "restated_detail"}`。无仲裁的冲突只进 `suggestions.json`。
- **增量写盘**：每复核 3–4 条，就把已完成的条目整体重写进输出文件，中断可续。

S5 判定 `drop` 的候选只进 `suggestions.json`。回收器对所有语义候选一律 `fix=comment`（不自动改字）；
S6 存在且 `ok=false` 的候选会被拒。`new_fix=revise` 仅作作者参考，回收器不会据此改字。
