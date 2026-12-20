# S4 事实卡冲突复核任务书 · {{TASK_ID}}

## 输入
- 事实卡：`<out>/facts/facts.json`
- 冲突字段摘要：`<out>/facts/facts_conflicts.json`
- 文档模型：`<out>/extract/doc.json`

## 需要你做的
对本任务书列出的每一个 `status` 为 `conflict_*` 的字段，逐条看所有 `mentions` 的上下文（`loc`、`snippet`），判断：
- 是否只是口径不同但被错误聚类（例如“治理面积”与“易涝面积”、不同片区、不同水平年）？
- 哪个值有更权威的上下文依据（如合计表、正文主题定义、后文统一口径）？
- 该冲突应当 `comment`（只批注，不自动改）还是证据充足可以 `revise`（三期前默认只批注）？

注意：一期 `revise_if_majority` 仅用于“耕地面积”这类高置信同口径字段（4:1 且已人工验收）；新发现的冲突默认只批注。**不得凭票数自行改写其他字段。**

## 输出
写到 `{{OUTPUT_FILE}}`：

```json
{"task_id": "{{TASK_ID}}", "fields": [
  {"key": "工程总投资", "judgement": "同口径不同值/口径不同/证据不足", "recommend_fix": "comment",
   "rationale": "……", "evidence_locs": ["P0092", "P1124"]}
]}
```
