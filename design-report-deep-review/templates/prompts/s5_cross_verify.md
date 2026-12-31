# S5 交叉验证任务书 · {{TASK_ID}}

## 目的
对 S4 产出的候选做**独立复核**，只保留证据站得住的条目，压低误报。你的职责是挑毛病：每一条都先假定它可能不成立，再回到原文去证。

## 怎么干活
1. **证据包就是你的主要材料**：`<out>/tasks/s5_packets/batchNN.json`（`candidates` 数组），每条已预打包定位处原文 `evidence`、被引用段落/表格 `cited`、标准/法规清单命中 `refs_hits`、缺失类预检索 `search_preview`。同批多次出现的段落或表格抽在顶层 `shared_refs` 中，候选里用 `{"ref": "P0123"}` 指向它，直接对照即可。**绝大多数条目无需再调任何查证工具**。
2. **不要读 skill 自己的源码和说明**：`scripts/` 下的 `.py`、`README.md`、`SKILL.md` 都不用读。判定规则下面写全了，写完跑文末的校验命令即可。
3. 证据包确实不够时（如 `quote_outside_evidence=true`、要查长表后段或复算），**先通读整批攒齐需要补查的条目，用 `batch` 一次查完**，不要逐条来回调用，也不要自己写 python 解析文档模型。

## 查证工具

在项目根目录 `{{ROOT}}` 下执行（先 cd 进去），命令整条照抄：

`{{TOOL}} <命令>`

| 命令 | 用途 |
|---|---|
| `batch` | **推荐（最省轮次）**：stdin 传 JSON 数组一次执行多条查询，如 `[{"tool":"table","tid":"T012"},{"tool":"calc","formula":"Q/F","inputs":{"Q":82.05,"F":104.04},"stated":0.79}]` |
| `search 词1 词2` | 全文检索（含表格），返回段落号或表号和上下文；`--regex` 用正则，`--max N` 限制条数 |
| `read P0120 P0126` | 读一段区间；只读一段写 `read P0120 P0120` |
| `table T012` | 读表格；长表用 `--from N --rows N` 读一段；也认表号，如 `table 5.5.1` |
| `evidence --loc P0123` | 脚本在这一处已查出的东西：问题单、事实卡取值、计算复核、带单位的数 |
| `calc --formula "Q/F" --inputs '{"Q":82.05,"F":104.04}' --stated 0.79` | 复算，不要心算 |
| `refs 词1 词2` | 在标准、法规清单里按编号或名称找（清单只有编号和名称，没有条文全文） |

## 步骤
1. 逐条看候选的 `loc`、`quote`、`detail`。
2. 对照证据包里的原文确认 `quote` 不是改写、拼接，或把不同段落的文字接到一起。`quote_outside_evidence=true` 的（多格拼接、跨行），必须读完整表格或段落，不能据残表下结论。
3. 复核 `detail` 是否真的成立：回到上下文（同段、同章、相关表格）；涉及计算的用 `calc` 再算一次；候选说“未给出”“通篇未出现”的，用 `search` 查一遍。
4. 判定：`keep`（保留）、`downgrade`（降级：严重度该降，或只有较弱版本的陈述站得住）、`drop`（证据不成立）。写明理由。
5. 对被 `drop` 的条目写清缺的是什么证据；不要用“可能／大概”保留。

## 输出
写到 `{{OUTPUT_FILE}}`：

```json
{
  "task_id": "{{TASK_ID}}",
  "passes": {
    "pass1": [
      {"candidate_key": "S4-group01#0", "decision": "keep", "reason": "……", "verified_quote": "……",
       "new_sev": "C", "restated_detail": ""},
      {"candidate_key": "S4-group01#1", "decision": "downgrade", "reason": "原文只说明未注明系列，不构成数据错误",
       "verified_quote": "……", "new_sev": "C", "restated_detail": "未注明资料系列起止年份，建议补充说明"}
    ]
  }
}
```

字段规则（文末校验命令查的就是这些）：
- `candidate_key`：照抄证据包里的，一条不许漏、不许多。
- `decision`：`keep` / `downgrade` / `drop`，只有这三个值；`reason` 不能为空。
- `new_sev`（可选）：你认定的严重度（A/B/C）。回收器在 `keep` 时采纳“较低者”（不上调），在 `downgrade` 时直接采用；不给则 `downgrade` 机械降一级。
- `restated_detail`：`downgrade` 时**必填**——降级后仍然成立的问题陈述。回收器用它**取代**原陈述写进批注；不填，批注里就还是候选原来偏重的说法。
- `duplicate_of`（可选）：本条与另一候选是同一问题（同一矛盾的两端、同一缺项的另一处）时，填那条的 `candidate_key`；回收器把本条记为重复，不重复列批注。

## 两遍与仲裁
- 两遍是**两个独立上下文、两个文件**：`S5-pass1-bNN.json`（`passes.pass1`）与 `S5-pass2-bNN.json`（`passes.pass2`）。你只做任务书开头指定的那一遍，不要读写另一遍的产出。同一文件里写两遍只算一票。
- 两遍结论不一致的，由仲裁者另行裁决；无仲裁的冲突不进问题单。
- **增量写盘（不要整体重写）**：每复核 6–8 条调用 `{{WRITER}} append` 只传入新增条目数组，脚本自动原子合并并刷新进度心跳，中断可续。

S5 判定 `drop` 的候选只进 `suggestions.json`。回收器对所有语义候选一律 `fix=comment`（不自动改字）；S6 查证不通过的候选会被拒。

## 写完后自检并自动写完成标记（必做）

`{{VALIDATE}}`

全部通过（最后一行是 `OK`）时会自动写入完成标记，无需再手动写 done；有问题就改到通过。
