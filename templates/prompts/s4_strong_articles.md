# S4 强制性条文逐条对照任务书 · {{TASK_ID}}

> 本任务书只在启动确认选择 `--strong-articles yes` 时生成；默认否。

## 输入
- 报告：{{DOC_NAME}}
- 证据切片：{{SOURCES}}
- 11 条强制性条文（`references/requirements.json` 中 category=强制性条文检查）：
  {{REQUIREMENT_IDS}}
- 旧 findings 对照（仅参考）：`<out>/findings.json`

## 要求
1. 逐条列出该强条原文（按 references 中的口径，不改写），再对照报告正文/表格找出对应的计算、参数或论证。
2. 对每一条给出结论：`符合` / `部分符合` / `不符合` / `不适用` / `未能判断`；给出可回查的 `loc`、引文和理由；不得凭印象。
3. 只有报告确实缺少某项必要论证时才判“不符合/部分符合”，并说明缺什么。
4. 强条对照工作量大且需专业判断，**不得为了数量硬凑问题**；无把握的写“未能判断”并说明需要补充的资料。

## 输出
写到 `{{OUTPUT_FILE}}`，每个 requirement 一条：

```json
{"task_id": "{{TASK_ID}}", "results": [
  {"id": "mp_001", "verdict": "部分符合", "loc": "P0508",
   "quote": "逐字原文", "conclusion": "……", "suggest": "……"}
]}
```
