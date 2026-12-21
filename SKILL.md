---
name: design-report-deep-review
description: 对水利工程设计报告（.docx）做深度校审：统一抽取、旧 42 条口径回归、23 张事实卡与跨章一致性、计算复核、语义提案回收、Word 修订与批注、HTML/Markdown 校审报告、质量门禁与 S4/S5/S6 任务书。当用户要“深度校审/审查报告/查跨章矛盾/核对报告数字与事实/要带修订和批注的校审稿”时使用；区别于只做清单快审的 design-report-review、只做段落润色的 docx-paragraph-polish。一期只覆盖 core+hydro 两个包，不自动调用模型。
---

# design-report-deep-review（一期 · 返工版）

全新、自包含的深度校审 skill。只读本目录 `scripts/`、`packages/`、`references/`、`templates/` 和命令行传入的源文档（旧金标准仅用于回归）；不 import、不读取、不修改两个旧 skill。所有运行产物放 `_run/<slug>/`，源 docx 只读。完整口径见 [README.md](README.md)，可复跑证据见 [tests/SELF_TEST.md](tests/SELF_TEST.md)。

## 适用与边界

- 输入：中文水利工程设计报告 `.docx`。安徽样例 1650 段/98 表；七星样例 417 段/41 表，均可跑。
- 适用：深度校审、跨章事实一致性、计算复核、带 Word 修订/批注的校审稿。
- 不做：纯排版、纯润色；完整规范条文库、core/hydro 之外的检查包、整改闭环表（方案 §1.3，一期不做）。
- **不自动调用 LLM**：脚本负责抽取/复算/回扫/合并/门禁；S4/S5/S6 的语义候选由使用本 skill 的 agent 或人写文件产生，再用 `--semantic-collect` 回收。没有执行任务书时不能宣称语义审查完成。

## 运行前检查

1. 工作目录为 skill 根目录（或把脚本换成绝对路径）。`python -c "import docx; print(docx.__version__)"` 应为 **1.2.0**；缺依赖 `python -m pip install -r requirements.txt`。
2. `tests/golden/` 是只读回归基线；不要为运行结果改它。
3. 山西山许只有冻结产物、无源 docx：只跑 `python tests/shanxu_product_regression.py`，不能冒充全链路测试。

## 一条命令

```powershell
# 安徽验收主测：fast + 旧 42 条 findings 重放 + 真实执行润色阶段
python -X utf8 scripts/run.py "D:\Claude Code\报告智能检查skill\安徽两湖涝区项建第2、3、5章.docx" `
  --out _run/anhui-rework --yes --golden tests/golden/anhui `
  --legacy-findings tests/golden/anhui/findings_golden.json --polish yes

# 七星第二样例（无金标准：N/A 不算通过）
python -X utf8 scripts/run.py "D:\Claude Code\报告智能检查skill\0七星水库放空评估报告（审定稿）.docx" `
  --out _run/qixing-rework --yes --polish yes

# 深度档：27 块章级任务书 + 11 条强制条文任务书
python -X utf8 scripts/run.py "<安徽源docx>" --out _run/anhui-deep-rework --yes `
  --golden tests/golden/anhui --legacy-findings tests/golden/anhui/findings_golden.json `
  --mode deep --strong-articles yes

# 新报告：默认交互确认三项；--yes 接受默认（不润色、不强条、按内容推荐包）
python -X utf8 scripts/run.py "D:\path\to\报告.docx" --out _run/<slug> --yes
```

- 退出码 0 = 门禁 PASS（有 N/A 时其余 PASS）；1 = 某步失败或门禁 FAIL。日志 `<out>/run.log`；配置/退出码 `<out>/run_config.json`；机读门禁 `<out>/gate/gate_report.json`。**门禁 FAIL 不得交付**；`--skip-gate`/`--no-writeback` 仅调试。
- 主要开关：`--polish auto/no/yes`（默认 no；yes 才执行润色阶段）、`--strong-articles auto/no/yes`（默认 no；只生成任务书）、`--packages core,hydro`、`--mode fast/deep`、`--golden <dir>`、`--legacy-findings <json>`、`--allow <csv>`、`--deep-baseline <json>`、`--semantic-collect`。全部见 `python scripts/run.py --help`。

### 启动确认（方案 §4）

① 逐段润色？默认否；② 强制性条文逐条对照？默认否；③ 检查包？默认 core，依标题/内容推荐 hydro。选择写入 `run_config.json`。一期只认 `core/hydro`，其他包会报错。

## 流水线与产物
## 语义阶段怎么跑（S4 → S5 → S6 → 回收）

1. **S4**：按 `tasks/index.json` 逐份任务书产出 `tasks/out/<task_id>.json`，每条候选带 `candidate_key`（`<task_id>#<下标>`）。章节多时可分组，一组一个输出文件（`task_id` 自定）。
2. **S5 证据包**：`python scripts/issues/build_s5_packets.py --run <out> [--batch-size 32]` → `tasks/s5_packets/batchNN.json`（每条候选定位处的原文段落、前后段、表格网格）。**不要让复核者自己逐条回查 doc.json**——128 条候选实测 40 多分钟无输出。长表始终带表头与引文所在行前后各 6 行；`quote_outside_evidence=true` 的（多格拼接、跨行）必须读完整表格，不能据残表下结论。
3. **S5 两遍**：每批各做一遍独立复核，写 `tasks/out/S5-pass1-bNN.json` 与 `S5-pass2-bNN.json`（`passes.pass1` / `passes.pass2`）。**两个文件、两个独立上下文才算两票**，同一文件里写两遍记 `single_pass`。条目带 `decision`/`reason`/`new_sev`/`restated_detail`：`downgrade` 必须给 `restated_detail`（降级后仍成立的陈述），回收器用它取代原陈述；`new_sev` 在 keep 时取较低者、downgrade 时直接采用。
4. **仲裁**：`python scripts/issues/build_s5_arbitration.py --run <out>` → `tasks/s5_packets/arbitration.json`；对 `conflicts` 逐条裁决，写 `tasks/out/S5-arbitration.json`（`arbitration` 数组；条目多时拆成分片 `S5-arb-bNN.json`，每片不超过 14 条、两个仲裁者并行）。两遍一致或经仲裁的才进入下一步。
5. **S6 证据包**：`python scripts/issues/build_s6_packets.py --run <out> [--min-confidence 0.7] [--only-keys 文件]` → `tasks/s6_packets/batchNN.json`，每条带定位处原文和**问题陈述里引用到的每个段落/表格原文**（`cited`），查证者不必回查；`--min-confidence` 与回收阈值一致可省掉必被阈值拦下的条目；仲裁后新增的条目用 `--only-keys` 只打包这些。逐批查证，写 `tasks/out/S6-verify-bNN.json`（`verified` 数组；`ok=false` 被拒收；`ok=true` 且给 `source` 才把 `evi` 从 E4 升到 E2/E3——全判 ok 却不给出处，这一遍等于白做）。陈述只是节号、段落号写错而实质成立的，查证者给 `restated_detail`（更正后的完整陈述）并判 `ok=true`，回收器用它取代原陈述；S6 判不通过的条目交回重议后，主审人可写 `S6-manual-*.json` 覆盖（回收结果标 `manual_override`）。回收报告会汇总 S6，出现“全部通过且零出处”时告警。
6. **回收**：`python -X utf8 scripts/run.py "<docx>" --out <out> --yes --semantic-collect [--semantic-min-confidence 0.6] [--area <对象名>]`

**派子代理的纪律**：同时在跑的不超过 4 个（两份报告实测时 15 个以上并发把运行时内存耗尽，后台任务全部中断且没写出结果）；每个子代理只读一个文件、只写一个文件；要求它每完成 3–4 条就把已有结果整体重写进输出文件。

回收器口径：语义候选一律 `fix=comment`；S5 须两遍一致或经仲裁，单遍判定不进问题单；`human_verified` 只对 manual-/human-/三审 文件生效；语义条目 `evi` 一律 E4，只有 S6 通过且给出证据出处时升级；跨定位的同源判重从严——一方陈述引用了另一方的定位，且两份陈述的数值集合重合度 ≥0.6 才判同源（节号、年份、概数不算特征数值；溪山实测首版规则只要求“引用了对方定位＋共有数值”，128 条里 25 条被误判，等于悄悄丢掉真问题）；其余重复由复核/查证者在条目里写 `duplicate_of`（另一候选的 `candidate_key`）指明，回收器照办并留痕；解析失败与未识别的 schema 记入 `semantic_report.json`；回收后 `issues_stats.json` 同步刷新。

**低置信补充建议**：置信度低于 `--semantic-min-confidence`（默认 0.70）、但去重、S5 两遍一致（或经仲裁）、S6 查证都通过的候选，**不进问题单、不写批注**，写 `supplements.json` 并在报告“低置信补充建议”一节单列（溪山 28 条、瓦埠湖 17 条）。没过复核的低置信候选保留真实状态（`pending_s5` / `pass_conflict` …），不再笼统记 `low_confidence`。主清单候选与补充建议同源时由主清单候选承载，补充建议让位并在 `suggestions.json` 记 `duplicate`（溪山实测：置信 0.85、人工复核过的那条曾被先到的低置信候选吸收）。要把补充建议并入主清单，降低阈值重跑。


`scripts/run.py`：启动确认 → 抽取 → 确定性证据/切片 → facts+calc → 合并问题/数字三检验 →（加 `--semantic-collect` 才）回收提案 →（polish yes）润色准备与定稿 → 写回计划/修订/批注/独立验证 → 任务书 → 门禁 → 报告。关键文件：

| 产物 | 作用 |
|---|---|
| `extract/doc.json` | 统一模型：`paragraphs`（P####，`pid/ix/kind/text`；**排除 w:txbxContent 文本框**）+ `tables`（T###）；安徽 1650/98 |
| `extract/meta.json` | 段数/表数/标题树；`text_view` 标明抽取按 python-docx 还是「接受全部修订」视图；源文档自带修订与批注的数量 |
| `facts.json`（另有 `facts/facts.json`） | **23 张事实卡**：五层、状态、值、全部提及定位；选了水库包再并入水库特征参数 12 张 + 水库水文成果 4 张（溪山 39 张） |
| `calc_checks.json`（另有 `calc/calc_checks.json`） | 脚本复算：43 条（安徽 pass19/fail3/skip21）；每项带公式/输入/期望/容差。`calc/pending_propositions.json` 列出因句内缺输入而跳过的关系与候选线索 |
| `issues.json` | 报告与 docx 唯一问题事实源；source=`legacy42/facts/calc/semantic`；fix 仅 `revise/comment` |
| `numeric_guard_report.json` | 三检验汇总；安徽 evaluated4/passed0/downgraded4 |
| `polish/polish_status.json`、`polish_summary.json` | 润色状态、来源、改动数；status=complete 才并入写回 |
| `writeback/rewrites.json`、`writeback/verify_report.json` | 修订计划（含 `POL-*`）与独立重开成品的接受/拒绝视图、数字/批注核对 |
| `校审报告.html`、`校审报告.md` | 同一 issues 生成，不手改 HTML/Word |
| `<报告名>-校审修订.docx` | Word 修订+批注；拒绝修订应严格还原源文本 |
| `tasks/index.json`、`tasks/S4-deep-CHxx`、`tasks/out/README.md` | S4/S5/S6 任务与候选文件约定；deep 本次 32 份 |
| `suggestions.json`、`semantic_report.json` | 回收审计、未采纳原因（去重/待复核/S5 冲突/S6 拒） |
| `supplements.json` | 低置信补充建议：两遍复核一致且查证通过、只差置信度；不进问题单、不写批注 |
| `open/summary.json`、`open/findings.json`、`open/trace.jsonl` | 开放审查（S8）：调查线统计、发现（后果 × 把握定级）、每次工具调用的轨迹；默认只进报告 |
| `calc/pending_propositions.json`、`calc_propositions.json` | 待复核计算命题（缺口与候选线索）；回收后的命题（来自 `tasks/out/S4-calc*.json`） |

## 开放审查层（S8）怎么跑（方案 §15、§15.18）

一期的注意力由检查清单决定；开放层反过来——看什么、问什么由读的人定，脚本只管过程与证据。**默认关，`run.py "<docx>" --out <out> --open yes` 才开**（交互时会问第四项，问话里写明代价）。开了默认是**速审档**：按“100 页的报告 1 小时出结果”设计（2026-12-20 定 30 分钟，2026-12-21 用户放宽到 1 小时），溪山、瓦埠湖实测从派出读者到出报告 13～15 分钟。原来的完整档（规划者 + 调查 + 独立复核 + 定论 + 归并，8 小时上下）保留为显式选项 `--open-tier full`，深度档 12 小时上下、要 `--open-tier deep`。只进报告、不写回 Word，写回要显式 `--open-writeback yes`。强模型才跑这一层。

### 速审档（默认）

**一拨 4 个读者各读全文的四分之一，直接在发现里写处置；核对、合并、出报告全由脚本做。** 没有规划者、独立复核、定论包、归并者——2026-12-20 从两份样例的轨迹量出来：调查线每个任务真正调工具只有 1～10 分钟，时间花在任务数（标准档 85 个）和派发节奏上；产出主要来自按章通读；复核推翻的只占 2%、削弱约 10%。

1. **发线**（流水线里自动跑）：`s8_host.py --run <out>` 把全文按文档顺序分成 4 块（`open/budget.json` 的 `units`；每块不超过 300 段、4 万字符，超了就多分一块；十几段的小文档就一块），每段只归一块，块界尽量落在章的起点上。每块一份读者任务书 `tasks/S8-line-Lxx.md`：附这一块的全文、一期在这一块已查出的问题（不重复报）、经过这一块的数值事实卡（同一个量在全文各处的取值与定位）、处置规则。读者从派出起 22 分钟（`deadline_min`）、25 步、最多 12 条（`max_findings`），截止时刻记在 `open/deadline.json`，到点工具返回 `time_up` 不再执行。
2. **派读者**：**一条消息同时派出 4 个子代理**（并发 ≤4；一条消息只派一个的话每 4～5 分钟才出一个，实际并发只有 1～2）。提示里写明任务书路径、截止时刻、“先写骨架、每写完 1 条整体重写”。派出后主会话在前台盯着（每 20～30 秒看一次 `tasks/out/S8-line-L*.json` 和 `open/trace.jsonl`），**别结束本轮**；读者把 `outcome` 写成 `finding` 之后常常还在往里加条，以子代理回报完成为准。实测 4 个读者 9～12 分钟全部交卷、各用 15～24 步、合计 370 万～400 万 tokens。
3. **收卷**：读者都回报后重跑 `s8_host.py --run <out>`（不到 1 秒）。引文逐条核对（必须逐字出自该段落或表格，核不过的不成立）；读者写的处置过**与定论者同一套核对**——原文唯一命中、新数值在报告别处有同值（表号图号条款号连字样找）、A 级改数字带连锁的退为需核实、整套改法有一处不过就整套退、陈述带“疑似/可能/请核实”的不算定论——没给处置或不合约的退为需核实并写明原因；两块各报一次的同一个问题由脚本并（定位有交集、处置相同、已确定的事实里有相同的数字或文字大半相同），处置不同的不并、互相标“同一处另见”。发现标“未经独立复核”，与一期的重复按定位相交判。结果在 `open/dispositions.json`，报告“七·补”按“直接改／需补充／需核实”三张表列出。
4. **续派**：这一拨都交卷了、时间预算（`minutes`，默认 60）里还放得下一拨（`wave_min`，默认 14）的，排队的块自动接着派（重跑时会打印“时间预算还够：排队的块接着派了第 N 拨”，再照第 2 步派）；放不下的留着，要查就 `--stage launch-queued`。60 分钟预算按实测一拨 12～13 分钟最多续派 4 拨、读完 16 块（约 4800 段）。
5. **抽查**（不能省）：`python -X utf8 scripts/open/s8_host.py --run <out> --stage spotcheck`——把“直接改”和 A 级条目连同改法、依据、原文段落摆成一页，主会话逐条回原文看。站不住的改判：`--stage audit --line O00xx --note '{"disposition": "verify", "what": …, "where": …, "why": …, "audit_reason": …}'`（改 `fix` 的可以带新的 `edits`），原定论留在 `prev` 里、报告标“抽查改判”，重收不会被原产出冲掉。实测两份样例 17 条“直接改”：14 条站得住，2 条是说法不同而事实相同（“裕度不足”对“不满足要求”），1 条改大了（资料年限只该改有正文依据的两格）。**数字只给结论和改法，不自动改**；入单一律 `fix=comment`。

### 完整档（`--open-tier full`）与深度档（`--open-tier deep`）

完整档是 2026-12-20 两份样例跑通的那一套，按方案 §15.14 的止损条件**没有进默认**：与一期重复率溪山 0.477（压线过）、瓦埠湖 0.571（过半）。完整档与深度档保留为显式选项，速审档验证过之后再定去留。

1. **准备**：`python -X utf8 scripts/open/s8_host.py --run <out>`（流水线里自动跑）生成 `open/map.json`（章节地图）、`open/phase1_summary.json`（一期问题单按章）、`open/scope.json` 与主审查人任务书 `tasks/S8-plan.md`。
2. **规划**（主审查人）：略读标题、表题、结论段，看一期已查出什么，把怀疑写成调查线（一期追深／全局重点／章节覆盖三路来源），写 `tasks/out/S8-plan.json`。线里写的是怀疑，不是结论；不凑数。
3. **发线**：重跑 → 没被规划线点到的“阅读单元”各补一名带工具的读者，生成 `tasks/S8-line-Lxx.md`。单元的划法：每个段落只归包含它的最深一级章，自己名下不足 6 段又没有表的章并进相邻的章，所以父章和子章不会把同一段落各读一遍（瓦埠湖 89 个章并成 43 个单元）；规划线点到某一章时，它里面的子章一并算已覆盖。**标准档一次发完；深度档第一波只发 60%**，其余留给第二波。完整档用 `--open-tier full` 指定（运行目录里记作 `standard`），深度档 `--open-tier deep`；旧的运行目录没记档位的按运行档位算（deep 运行即深度档）。
4. **调查**（调查员，每线一个独立上下文）：只用工具看原文——`python -X utf8 scripts/open/doctools.py --run <out> --line L01 <search|read|table|calc|evidence|map>`。每线最多 25 步，子线 `L01.1` 占同一预算、只允许一层；每次调用记入 `open/trace.jsonl`，超预算的工具调用不执行。产出 `tasks/out/S8-line-L01.json`，每 3–4 步整体重写一次。
5. **收集**：重跑 → 脚本逐条核对引文（必须逐字出自该段落或表格）、预聚类、发号，按章出复核任务书 `tasks/S8-review-W1-bxx.md`。
6. **复核**（复核者，与调查员不共享上下文，只拿到发现和证据）：职责是推翻。三态——推翻（必须带定位和逐字反证，没有反证的推翻不成立）／削弱（给更正后的陈述）／未推翻（不等于成立，交定论环节逐条落定）。产出 `tasks/out/S8-review-W1-bxx.json`。
7. **收口**：重跑 → 两根轴定级（后果 × 把握 → A–D），写 `open/findings.json`、`open/summary.json`，报告“七·补”一节。深度档再出第二波规划任务书（`tasks/S8-plan-wave2.md`），并对高后果发现加第二复核者（`tasks/S8-second-*.md`）。**第二波任务书在第一波收口后才生成**，第一波没收口就不会出现。第二复核者看的是调查员的原陈述：推翻须带反证；它说削弱而第一票没削时，取它的更正并把把握降一级；第一票已削过的，第二票的削弱只算支持（两票削的是同一句原陈述，不重复降级）。
8. **定论**：复核过一条就收一条，重跑 → 已复核保留的发现按章出定论任务书 `tasks/S8-dispose-bNN.md`（未复核的发现、深度档高后果还在等第二复核票的不提前定论；复核全部收口后自动补齐剩余定论包）（每包 ≤10 条，同一位置的排在一起，小章的余头并成跨章包；线号 `DISPnn`，每包 25 步）。**定论者**（与调查员、复核者不共享上下文）回原文，先把同一个问题的几条并成一条，再给每条一个结局：`fix` **直接改**（改法由报告自身唯一确定——错别字、漏单位、表号条款号引错、前后不一且报告里有能分主次的依据；给逐字的 `before→after` 和依据）／`supply` **需补充**（缺什么已确定、内容只有作者能写；写明补什么、补在哪）／`verify` **需核实**（哪个对取决于报告之外的资料；写明核实什么、去哪核实、为什么报告内定不了、核实后怎么改）／`reject` **不成立**（须带定位和逐字反证）。产出 `tasks/out/S8-dispose-bNN.json`。脚本把关：改法在原文里落不到唯一一处、新数值在报告别处没有同值、陈述带“疑似/可能/请核实”的，都不算定论，退成“需核实”并写明原因；整包不合约的不入库，等重交。放量后补的规则：由报告自身推出来的新值（表号顺延的最后一个新号、按报告自己的分项相加得到的新合计）要定论者在该处改法里写 `why_new`，保留并在报告里标出“报告内无同值”；**A 级发现改数字又带连锁修正的不进“直接改”**，建议改法留着、退为需核实；挪表题、拆行这类结构性改动写不成逐字替换，退为需补充；**表号、图号、条款号的同值要连前面的字样一起找**（顺延出来的“表4.1.1”不能拿章节号“4.1.1”作证）；**一条改法有多处时，有一处没过核对，整套改法都退为需核实**（摘掉那一处、剩下几处照用，会改出新的矛盾，如表号新的重号）。**数字只给结论和改法，不自动改**（自动改数字仍只走一期的三检验）。结果在 `open/dispositions.json`；报告“七·补”按“直接改／需补充／需核实”三张表列出。**抽查改判**：入库之后终审回原文抽查“直接改”，发现改法其实不是报告自身唯一确定的（溪山实测：“转弯角为62.30。”被定成补“°”，也可能是 62°30′），用 `--stage audit --line O0041 --note '{"disposition": "verify", "what": …, "why": …, "audit_reason": …}'` 改判，原定论留在 `prev` 里、报告标“抽查改判”，重收也不会被原产出冲掉。全部包收齐后再出一份**归并任务书** `tasks/S8-reconcile.md`（终审归并）：各包是分开定的，同一个问题常被两包各定一遍、结论还可能不同；归并者只看陈述清单（带每条的动作摘要）、不回原文，把确实是同一个问题、**处置也相同**的并成一条（一条能直接改、另一条要核实或要补充的，是同一处的两件事，不并，只在归并输出的 `related` 里列成对照，报告里互相标“同一处另见”；主条留结论更完整的那条，另一条多出的事实进 `addendum`），产出 `tasks/out/S8-reconcile.json`（`n` 必须等于清单条数，只写了骨架的不收），被并主条的原定论留在 `dispositions.json` 的 `prev` 里。
9. **原线重发量两遍重合度**：`python -X utf8 scripts/open/s8_host.py --run <out> --stage repeat --line L02`——把 L02 原样重发成新线号（如 L04），派独立调查员跑完后重跑即打印“两遍重合度 线 L02/L04：x/y 与 a/b，重合度 r”，明细在 `open/two_pass-L02.json`。重合度过低说明自主调查不稳定，不上标准档。**这个数按定位相交配对，量的是两遍注意力是否落在同一批段落和表上，偏宽**（溪山 L02：定位重合度 1.0，逐条对读约 7/11）；稳不稳要逐条对读，脚本不做这一步。
10. **排队线补发**：`python -X utf8 scripts/open/s8_host.py --run <out> --stage launch-queued [--wave N]`——把某一波排队没发的线发成下一波（线号续编，波次号跳过规划者已占的那一波），重跑即收集。不发的在原处留痕：别的波里同名线已发过的记 `other_wave`，兜底线的章节已被别的线读过的记 `chapter_read`，被更细的线取代、用 `--skip 关键字 --note 理由` 点名的记 `retired`。每波规划者各用一个线号（`PLAN`、`PLAN2`…），预算各算各的。

11. **连续补位（2026-12-21 调度提速）**：完整档/深度档不要整批等完再派。每有一个子代理交卷就重跑 `python -X utf8 scripts/open/s8_host.py --run <out>`（收卷、出复核/定论任务书），再跑 `python -X utf8 scripts/open/s8_host.py --run <out> --stage dispatch` 列出当前可派任务（任务书已出、产出未交；正在跑的自己从清单里扣掉）。保持并发 ≤4，空出一个槽就补下一个，不等整批交完。复核包一出来就可以和剩余调查线并行派；某章复核收口后重跑会自动出该章的定论包，与其余章的复核并行派；`S8-reconcile.md` 要等所有波次的线、复核（含深度档第二复核）都收口才出。交卷、重跑、补位，直到 dispatch 没有可派任务。

**规则口径**（两份报告实测后定的）：约束过程，放开内容。该写成规则的是——拿什么作证、遇到线索怎么追（调工具，不凭记忆下结论）、何时停、产出什么、谁判；不该写成规则的是——查哪些维度、按什么顺序、每章找出几条。自主度放开的每一步都必须产出一个可核对的东西：错在原文的发现必须引原文并过核对；缺失类发现（该做没做、正文没回答）的证据是检索轨迹和最近相关段落；钉不住证据的只记疑点；不指向具体段落的通用说教直接丢弃；模型的工程常识只能用来提问，不能单独作为结论。

**交付隔离**：默认只进报告，不写回 docx；`--open-writeback yes` 才把过了复核和定论的发现入单（`source=open`、要求编号为空、`evi=E4`、只批注，批注文字按定论写：已确定的事实 + 要做的事），与一期重复的挂到对应条目作补充，不新开条目。两个零成本判定：与一期重复率（过半就不上标准档）、两遍重合度（`s8_host.py --overlap a.json b.json`）。溪山实测写回通道：开启后 11 条新增入单（只批注、E4）、8 条挂到一期条目作补充，Word 批注 105→116，门禁 PASS；关掉重跑即回到原状，不留残余。

## 本轮返工后的核心口径

### 1. 数字自动修订三检验（P0，最高优先）

`scripts/issues/numeric_guard.py` 给每个 `fix=revise` 候选计算三项，**三者同时通过才保留 revise**，否则改 `comment` 并在 `suggest` 写三种修法（改文中值/改输入 A/改输入 B 及依据）；`quality_gate.py` 的 `revision_semantic_guard` 独立复算，不信任 issue 自报。

1. **错数可唯一判定**：复算值在别处有同值佐证；或文中值仅此一处且公式两个输入各自别处有佐证。事实多数派需 ≥2 处且过半且 ≥2 定位。
2. **复算值在合理性区间**：只有排涝模数有明确检查要求依据（`ci_drainage_001`：5 年农田 0.50–0.65、10 年农田 0.70–0.90、10 年城镇 0.80–1.00、20 年城镇 1.00–1.40）；其他指标或事实多数派没有来源即视为不满足。
3. **修订后无新矛盾**：对通过前两项的候选联合模拟写回，重跑事实卡/同值扫描，原值仍在别处出现即不过。

- 安徽四条候选 `100→127`（P0112）、`0.33→0.24`（P0235）、`0.88→1.66`（P0285）、`1280→1260`（P0993）**全部降级为 comment**：100→127 仅 ①③ 过、② 因“事实多数派无区间来源”不过；其余唯一性/合理性/后矛盾均不过。详细依据在 `issues.json` 每条的 `numeric_guard.checks` 与 `suggest`（含三种修法数值与定位）。
- 结果 `fix=revise` 为 **0**、comment 243。这是安全设计，不允许为凑修订数强行改 fix 或放宽护栏。旧机械护栏（单点替换、依据批注、终检数字清单、接受/拒绝视图）仍在，但只是必要条件。`numeric_extra=[]`、`zero_new=0` 保证无任何数字误改/误写 0。

### 2. 事实卡 23 张与两遍候选（P1.2）

- `packages/hydro/fact_fields.json`：规模参数 5（治理面积/易涝面积/耕地面积/人口/省境流域面积）、投资 1、建设内容 6；**新增项目身份 5**（工程名称/位置/流域/河流/参证站，文本 identity 卡）与**水文成果 6**（重现期标准/设计洪峰/设计洪量/径流深/排涝模数/设计水位，mentions 或 no_mention）。事实卡只做文内一致性证据，不是设计依据。
- 数值冲突多数派也只是候选，仍须三检验；事实多数派当前因无区间来源只批注。文本/成果层不做冲突裁决。
- 两遍模型候选入口：`facts.py --candidates pass1.json pass2.json`（`{field,loc,quote,value,unit}`）。必须逐字回扫命中才采纳；两遍取并集，但同字段+定位+同值（含确定性正则已抽到的同一处）只计一次。日志 `fact_candidate_log.json`：`accepted/appended/reason/file/pass`；重复为 `confirmed_already_present`，新增为 `confirmed_by_rescan`+`appended=true`。不会自动调模型生成候选文件。
- **事实卡绑定具名对象**：字段作用域里的 `{area}` 由 `run.py --area` 给出（默认“两湖”，即安徽样例）。换报告必须指定该工程的对象名（如 `--area 瓦埠湖`），否则 hydro 的数值字段多数“未提及”——瓦埠湖实测给了对象名后，治理面积 182.6km² 两处一致、耕地面积约 60 万亩四处一致，原来整张卡抽不到。不能用“涝区”这类泛词代替对象名：安徽实测把“涝区”加进作用域后，各排片、各水位带的耕地全被抽进同一张卡，127 万亩的多数信号被 8 种取值淹没。
- **约数与子口径**：“近/约/约为/大约”的取值标 `approx`，只当证据、不作为改数依据（多数派全是约数时三检验 ① 不过）；全部提及都是约数的卡标 `approx_only`，报告显示“约××”。`near_exclude`：匹配点前紧邻窗口内出现“以下/以上/其中/圩内”等分项标记的不计入。
- **“万km²”不并入本次治理面积**：“治理面积6万km2”是省级/流域规划尺度，与“本次治理面积 781km²”不是一个口径，并进去只会造出假冲突。
- **水库包 `reservoir`**（一期，只有事实卡）：文件名含水库/大坝，或正文“水库”≥15 次且不少于“排涝”的两倍时自动推荐；`facts.py --pkg hydro,reservoir` 合并回扫。12 张特征参数卡（集雨面积、总库容、正常/死/汛限/设计/校核洪水位、坝顶高程、最大坝高、溢洪道堰顶高程、设计/实际灌溉面积）做冲突判定、只批注，并排除历史阶段值（原设计/原校核/初步设计）与要求值（“设计所需坝顶高程”）；洪峰流量、洪水标准、径流量只罗列——同一报告常有原设计与本次复核两套成果。溪山实测 11/12 张有值且全部一致，“汛限水位”未提及与 S4 的发现互相印证。

### 3. 计算复核与命题公式（P2.4）

- 自动规则族：`drainage_modulus`、`installed_capacity_uniform/groups`、`component_sum_areas`、`table_totals`；安徽 43 条。3 条 fail 也仅批注（被 P0 降级）。
- `packages/hydro/formulas.json` 共 15 条规则元数据。新增通用命题：Q=qF、W=QT、R=W/F、α=R/P、Q/F、P=1/T、分项求和、占比、单位换算（万/亿m³、km²↔万亩×1/0.15、m³/s↔L/s×1000）、`custom_expression`（E1-自定义：只允许数字/变量/四则/括号/一元正负，拒绝调用/属性/幂等）。
- 用法：`python scripts/calc/formula_eval.py --list`；`--formula "W=Q*T" --inputs '{"Q":100,"T":24}' --stated 864 --unit "万m³"`；`--expr "(W-V)/8.64" ... --quote "原文"`；批量命题放 `<run>/calc_propositions.json` 或 `calc_review.py --extract ... --out ... --propositions <json>`。模型只给命题，脚本算；不是自然语言自动发现公式。
- **待复核计算命题**（`scripts/calc/pending_props.py`，流水线第 4 步自动跑）：计算复核只认同一句里的输入，跨段关系全靠这一步接上。把“句内缺输入”而跳过的关系做成半成品命题——本句已有的量、还缺什么、全文里可能补上的候选（同段共现 > 同对象 > 同章 > 距离）——写 `calc/pending_propositions.json`；没有 fail 但有待复核命题时也生成 `S4-calc` 任务书。复核者核实同对象同口径后把命题写进 `tasks/out/S4-calc*.json` 的 `propositions`（补不上的写 `unresolved`），重跑时先并入 `calc_propositions.json` 再由 formula_lib 复算，结果进 `calc_checks.json`（`source=calc_proposition`）。**候选只是线索，不是结论**。瓦埠湖实测：3 条待复核命题补出 7 条复算（计算复核 11→18 条）。
- **命题容差计入输入取整**：命题未指定容差时，取“文中值末位 ±1”与“各带小数输入按末位半个单位扰动的结果摆动”的较大者，记 `tolerance_source=输入取整`；整数输入不放宽。3.2×17.8=56.96 对 57.7 是排涝模数取了一位小数，不是报告算错。

### 4. 语义提案回收与深度切章（P1.1/P1.3）

1. 先跑一次生成 `<out>/tasks/`。按任务与 `templates/prompts/`，把 S4 候选写 `<out>/tasks/out/S4-*.json`（schema 见 `templates/taskbooks/proposal_schema.json`，每条 quote 必须原文可定位）；S5 写 `S5-cross-verify.json`（reviewed/passes/arbitration），S6 写 `S6-verify.json`（verified ok）。
2. 同一 `--out` 重跑并加 `--semantic-collect`：`semantic_collect.py` schema/引文/loc 回扫、与已有 issue 去重、应用 S5/S6；通过者并入 issues（`source=semantic`，一律 `fix=comment`），其余进 `suggestions.json`（duplicate/invalid/pending_s5/pass_conflict/rejected_by_s6 等）并写 `semantic_report.json`；低置信但复核与查证都通过的进 `supplements.json`（见“语义阶段怎么跑”）。之后报告/批注随 issues 重建。
3. 无 out 文件时无操作；不加此开关绝不读/合并模型结论。可以先用合成探针 fixtures 自测（`tests/test_rework.py`：8 候选→2 采纳/6 建议）。
4. deep：`split_chapters.py` 按二级标题（必要时三级/硬切），每块 ≤400 段且 ≤120KB（122880 字节）。安徽 27 块，最大 339 段/81379 字节，1650 段/98 表不重不漏；gate `deep_chapters` 检查。fast/deep 的 facts/calc/写回相同，档位只影响任务书组织。

### 5. 润色阶段（P2.5）

- `--polish yes` → `polish_stage.py prepare`（prep 6 片→scan_protect→make_prompts）→ finalize（check_parts/merge_passes/collect_flags/仲裁/verify/finalize）。只有 `polish_status.status=complete` 才并入写回。
- 若 `<out>/polish/` 没有外部模型 pass 文件：用 `lint_paragraphs.auto_fix` 生成**确定性**两遍相同改动（`pass_engine=lint_auto_fix_deterministic`；只改无歧义标点体例如半括号→全角、`~`→`～`），排除 issue revise 段/保护段/数字多重集改变段。有外部 `pass1_partN.json/pass2_partN.json` 就用外部；缺 pass 或 S5 冲突未 `arb*.json` 仲裁则等待，不冒充完成。flags 存疑只批注。
- 润色进 `rewrites.json` 为 `POL-*`（`polish_only=true`），与 issue 修订冲突时 issue 优先；`polish_extra_comments.json` 存仅标疑不改文的附加入口批注。verify 独立检查接受/拒绝视图与数字不变。安徽本次 1113 段→58 段体例修订（无 issue 修订）；七星 21 段。
- **auto 不是两遍独立语义润色**；如需语义改写，agent 必须按提示产外部 pass/arb/verify 文件。日志 `polish_summary.pass_engine` 如实标明来源。

## 硬规则

- **先有原文定位再谈问题**：每条 issue 的 quote 必须能在 body/table/文本框保护清单中找到；报告/Word/门禁同源，只改 issues 输入后重跑，不手改 HTML/docx 正文。旧 236 条只增不丢。
- **数字不可擅改**：默认只批注；只有三检验全过才允许单点 revise。不得把“多数派”当设计依据，不得为过门放宽 guard、改基线或把 fact/calc 证据改小。`fix=revise` 被门禁发现不过三检验即 FAIL。
- **模型只是候选**：S4 输出不得直接当问题；需原文回扫、去重、S5/S6；`--semantic-collect` 才合并，semantic 一律 comment，不进自动数字修订。
- **旧 42 条回归**：安徽验收必须带 `--golden tests/golden/anhui --legacy-findings tests/golden/anhui/findings_golden.json`。这是旧金标准重放+旧五项/产物/T一致门禁，不是新脚本自动重做了 42 条语义审查；新报告未给旧 findings 时不得宣称旧 42 条通过。
- **快照基线**：`tests/golden/anhui/deep_snapshot.json` 本次因 P1.2 扩层由 facts12→23（原 12 不变、calc43 不变），理由记 `golden_meta.json`。`--write-deep-baseline` 只在有意改字段/公式且评审 diff 后显式用；不要为过门改基线。2026-12-19 事实卡限定词补全、约数识别与 `{area}` 参数化后复核：安徽 23 张卡、43 条计算逐项不变，**未重冻结**（记在 `golden_meta.json` 的 `verify_log`）。
- **开放层默认隔离**：S8 发现只进报告；入单须显式 `--open-writeback yes`，且只限过了复核和定论的。“未推翻”不等于成立；推翻必须带定位与反证。**没推翻的发现不许整批标“待人工判断”推给读者**：定论者必须逐条落到直接改／需补充／需核实；说“直接改”的，改法要逐字落回原文且唯一、新数值在报告内有同值，否则脚本退成“需核实”。S8 的数字只给改法，不自动改。开放发现不混入 42 条覆盖统计。S8 默认不跑（`--open yes` 才开）。
- **N/A 不是说通过**：无 golden 的七星 `legacy_five/deep_snapshot=N/A`；山许仅产物回归，不是全链路。
- **任务书只是待办**：`run.py` 不自动调模型；`--strong-articles yes` 只是 11 条对照任务，合规判断由模型/人给。失败恢复：续跑→定点补判→拆小（deep 已切块）。

## 校验与维护命令

```powershell
# 安徽（7 项 fast）、七星（3 PASS + 2 N/A）；deep 用对应 run 目录（会多 deep_chapters）
python -X utf8 scripts/quality_gate.py --run _run/anhui-rework --golden tests/golden/anhui
python -X utf8 scripts/quality_gate.py --run _run/qixing-rework

# 旧 review 单跑（findings / artifacts）
python tests/regression_check.py findings _run/anhui-rework --golden tests/golden/anhui
python tests/regression_check.py artifacts _run/anhui-rework/extract --golden tests/golden/anhui --allow fulltext.md,numbers.json,det_citations.json,groupA1,groupA2,groupC,groupD
python tests/shanxu_product_regression.py
python -X utf8 tests/test_rework.py -v    # 14 项：guard/公式/回收/切章/候选去重/润色验证
python -X utf8 -m unittest discover -s tests -p "test_*.py"    # 93 项：test_fixes 23 + test_rework 14 + test_postreview 16 + test_open 40

# 仅显式维护快照（评审 diff 后）
python scripts/quality_gate.py --run _run/anhui-rework --golden tests/golden/anhui `
  --deep-baseline tests/golden/anhui/deep_snapshot.json --write-deep-baseline tests/golden/anhui/deep_snapshot.json
```

## 已知缺口速览（最终交付也要如实说）

- 不自动调 LLM；语义审查靠文件任务书；无外部输出时 polish auto 是确定性 lint 改写，不是语义两遍。
- 旧 42 条验收是重放+回归，不是自动重审；新文档旧语义结论需 agent 走任务书。
- 事实 23（hydro）+16（reservoir）字段仍以确定性正则/表格为主；hydro 数值字段按安徽排涝样例定制，换报告要给 `--area`；两遍模型入口需外部候选文件，身份/成果层不自动判冲突；无通用全域一致性器。
- 水库包一期只有事实卡、没有公式：库容曲线内插、调洪演算、坝顶超高等关系输入分散在表格与多段之间，交给待复核命题与 S4；待复核命题目前只覆盖排涝模数与装机容量两类关系，候选排序是启发式。
- 计算自动覆盖仅 5 个规则族；通用 10 类公式为命题式；排涝模数是唯一有明确合理性区间的指标；未做全量量纲/洪峰模数区间。
- 无人工标注深度金标准，只有防回退快照；无 precision/recall 数。
- 强条只任务书；山许无源 docx 只产物级（10 文件、7 序号偏移）；完整条文库/其他包/整改闭环表为 §1.3 不做项。

更完整说明、逐项差异和运行数字见 [README.md](README.md) 与 [tests/SELF_TEST.md](tests/SELF_TEST.md)。
