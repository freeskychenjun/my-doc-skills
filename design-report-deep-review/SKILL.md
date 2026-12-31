---
name: design-report-deep-review
description: 对中文水利工程设计报告（.docx）做深度校审、跨章事实与数字核对、计算复核，生成校审报告和带修订或批注的 Word 副本。适用于需要追溯原文证据的审查。仅做清单快审、排版或段落润色时选用对应专项技能。
---

# design-report-deep-review（深度校审）

自包含的深度校审 skill：统一抽取 → 确定性检查 → 事实卡与计算复核 → 语义提案回收 → Word 修订与批注 → HTML/Markdown 校审报告 → 质量门禁，以及 S4/S5/S6 任务书与 S8 开放审查。只读本目录 `scripts/`、`packages/`、`references/`、`templates/` 和命令行传入的源文档（旧金标准仅用于回归）；不 import、不读取、不修改两个旧 skill。所有运行产物放 `_run/<slug>/`，源 docx 只读。

- 口径、产物清单、参数详解、调度与失败恢复、S8 定论、基线维护：见 [README.md](README.md)（§2 参数、§3 产物、§4 语义流程、§12–§18 开放审查、§19.2 派单板、§27–§33 历轮优化）。
- 可复跑证据与各轮实测：见 [tests/SELF_TEST.md](tests/SELF_TEST.md)。

## 适用与边界

- 输入：中文水利工程设计报告 `.docx`（如可研、初设、评估报告）。
- 适用：深度校审、跨章事实与数字核对、计算复核、带修订/批注的校审稿。用户限定范围（如“只核对跨章水位”“要带批注的深审稿”）时进入深审并保留该范围。
- 不做：纯排版、纯润色（转 `docx-paragraph-polish`）；只做清单快审（转 `design-report-review`）；完整规范条文库、`core/hydro/reservoir` 之外的专业检查包、整改闭环表。
- **不自动调用 LLM**：脚本负责抽取/复算/回扫/合并/门禁；S4/S5/S6/S7 的语义内容由使用本 skill 的 agent 或人按任务书写文件产生，再用 `--semantic-collect` 回收。没有执行任务书时不能宣称语义审查完成。

## 运行前检查

1. 工作目录为 skill 根目录（或把脚本换成绝对路径）。`python -c "import docx; print(docx.__version__)"` 应为 **1.2.0**；缺依赖 `python -m pip install -r requirements.txt`。
2. `tests/golden/` 是只读回归基线；不要为运行结果改它。
3. 山西山许只有冻结产物、无源 docx：只跑 `python tests/shanxu_product_regression.py`，不能冒充全链路测试。

## 启动前必做：先向用户确认选项（硬性）

**运行 `run.py` 之前，必须先把下面这些选择列给用户、等用户确认；用户答复前不得执行，也不得直接加 `--yes` 跳过询问。** 有默认值也要问（默认值只是推荐，不是替用户拍板的理由）：

| 项 | 选项 | 默认/推荐 |
|---|---|---|
| ① 校审深度 | `--mode fast` 常规（按旧证据切片）/ `--mode deep` 整章深度（按二/三级标题切整章出任务书） | 推荐 `fast`（时间短）或 `deep`（更细） |
| ② 逐段润色 | `--polish yes/no`（两遍改写+仲裁+查证，工作量大） | 默认 `yes` |
| ③ 强制性条文逐条对照 | `--strong-articles yes/no`（只生成 11 条对照任务书，不自动判合规） | 默认 `no` |
| ④ 检查包 | `--packages core,hydro,reservoir`（按报告内容推荐 hydro / reservoir） | 脚本先推荐，推荐值给用户确认 |
| ⑤ 开放审查及档位 | `--open yes/no`；选是再选 `--open-tier`：`fast` 速审约 1 小时 / `full` 完整约 8 小时 / `deep` 深度约 12 小时 | 默认开 + 速审 |

**不问的两项**：开放审查写回 Word 批注默认开（`--open-writeback no` 可关）；事实卡对象名 `--area` 由 agent 按报告内容指定（默认“两湖”只适用安徽样例）。**对象选择**：换报告必须给对象名（如 `--area 瓦埠湖`、`--area 七星水库`），多水库/梯级电站报告必须传主对象名；对象名决定 hydro 数值卡的作用域和水库包 16 张卡的事实归属，变了要换新运行目录。

拿到答复后带**显式参数**（可加 `--yes` 表示用户已确认）执行；用户明确说“都用默认 / 你定”才可以只带 `--yes`。脚本交互确认（仅 TTY 且未传 `--yes` 时）逐项询问 0–④ 并写入 `run_config.json`。

**脚本护栏**：非交互（agent 在 shell 里跑）、未传 `--yes`、且该运行目录此前未经确认（`run_config.json` 没有 `confirmed=true`）时，`run.py` 打印待确认清单（含每项默认值）并以**退出码 2** 退出，不执行流水线。已确认过的运行目录重跑（如收尾 `--semantic-collect`）可省略 `--yes`；强制重新确认就换新运行目录或删 `run_config.json`。`--yes` 下的新目录取值：校审深度按 `--mode`（默认 fast）、润色开、强条否、自动推荐包、开放审查开并写回（未指定 `--open-tier` 用速审档）。

**续跑沿用已确认的配置（2026-12-24）**：同一份报告从启动到回收用同一个运行目录，命令行没给的字段继承上一轮生效值——五项确认，以及 `--area`、开放写回、`--golden/--legacy-findings/--allow/--deep-baseline`、`--semantic-min-confidence`；`--skip-gate`、`--no-writeback`、`--semantic-collect` 只对本次生效。`run_config.json`（`config_version=2`）记录源稿规范路径、sha256 内容摘要、最终生效值、运行状态与配置变化 `history`。

| 情形 | 结果 |
|---|---|
| 原稿、原目录，只带收尾参数（如 `--semantic-collect`） | 沿用首轮配置，不按默认值重算（首轮深度档、关闭项、对象名都保持） |
| 显式传入字段与已确认配置不同（如首轮 deep，续跑传 `--mode fast`） | 先列差异，**退出码 2**；用户确认后带 `--yes` 才执行，变化记入 `history` |
| `--area` 或检查包与首轮不同 | **退出码 3**，换新的运行目录 |
| 源稿内容与首轮不同（同路径换稿、同名异稿） | **退出码 3**，旧目录原封不动；`--yes` 不能越过。要审新稿换新目录，要回收旧任务用首轮那份源稿 |
| 升级前建的旧目录（配置里没有源稿摘要） | **退出码 3**；向用户核实当前文件就是原稿后，加 `--adopt-source` 登记后续跑 |

被拒绝或待确认时运行目录一个字节都不动；参数、检查包、输入和确认全部通过之后才清理旧门禁/终检报告。

## 首次运行

```powershell
# 先按「启动前必做」向用户确认 5 项，再带显式参数执行（以下为示意值）
python -X utf8 scripts/run.py "<报告.docx>" --out _run/<slug> --yes `
  --mode fast --polish yes --strong-articles no --packages core,hydro,reservoir `
  --open yes --open-tier fast --area "<对象名>"
```

- 退出码：**0** = 门禁 PASS（有 N/A 时其余 PASS）；**1** = 某步失败或门禁 FAIL；**2** = 启动选项未经确认，或显式参数与已确认配置不同（已打印待确认清单/差异，未执行流水线）；**3** = 拒绝复用运行目录（源稿换了、对象名或检查包变了、旧目录没有源稿摘要）。
- `run.py` 本身不调模型：它跑完确定性层并出好任务书就结束；语义审查按下一节派子代理。
- 全部参数见 `python scripts/run.py --help` 与 README §2.1。`--skip-gate`、`--no-writeback` 仅调试，不能作为交付依据；`--golden`/`--legacy-findings` 只给回归样例，不要传给全新的正式报告。

## 语义阶段怎么跑（S4 → S5 → S6 → 回收 → S7）

**派活统一走 `scripts/squad.py` 的四槽派单板**（S4/S5/S6/S8 共用全局 4 个槽，`--slots` 可调到 16）。完整步骤、证据包、两遍/仲裁、任务书 schema 见 README §4.4、§19.2 与 `tasks/out/README.md`。

1. **认领与派出**：`python -X utf8 scripts/squad.py --run <out> --lean --json next`（加 `--with-s7` 可在收口后自动衔接 S7 分片）→ 把返回的 `assignments[].prompt` **一条消息同时派出**（每个任务读自己的 `prompt_file` 任务书）→ 立刻用运行时 run id 绑定并启动后台看门狗：`squad.py --run <out> --json watch --timeout 1800 --bind <task_id>=<runtime_run_id>`（若漏绑其他在跑任务会输出 `unbound_running` 告警）。收到完成通知可用 `next --complete <task_id>` 一次完成收卷与补槽，或下一次 `next` 自动收完成标记并补槽。**不要**自己从清单里扣“在跑的”，**不要**写固定次数 `sleep` 轮询，**不要**等整批交完。
2. **worker 纪律**（写进派出消息或由任务书给出）：只读任务书、只写自己的输出文件；长任务开工用 `scripts/issues/out_writer.py` 建骨架，每完成 5–8 条调用 `out_writer.py append` 增量追加（自动刷新进度心跳，无需整文件重写），查证多条时合并为 `doctools.py batch`；全部写完跑任务书末尾的校验命令（`scripts/issues/validate_out.py … --mark-done`），通过（最后一行 `OK`）时自动写入 `tasks/squad/done/<task_id>.json`。worker 不必、也不该读 `scripts/`、README、SKILL.md。同时在跑不超过槽位上限（默认 4）。
3. **流水线**：S4 交一组就把它产出的候选打进 S5 证据包（超大文档 >200KB 正文自动按正文字节并组）→ S5 两遍独立复核（两个文件、两个独立上下文才算两票；低于 `--semantic-min-confidence` 默认 0.70 的候选在 S5 入口直接旁路进 `supplements.json`，不进 S5/S6）→ 仲裁（仅涉 `drop` 或 A 级分歧启动仲裁；非 A 级的 `keep/downgrade` 分歧由规则保守取 `downgrade`）→ S6 查证（A 级、外部标准/法规/计算复核、缺失类及无互证条目走 S6；非 A 级文内双端互证条目跳过 S6 并按 S5 两遍核实升为 `E3`）→ S4/S5/仲裁/S6 交齐后自动回收。卡住或失败时：先向运行时确认 worker 存活（活着就 steer 要求立刻落盘已有结论；确认已退出才 `reconcile --failed-run <id>` / `retry --force`）；能拿到完整存活 run-id 快照时用 `runtime-sync --active-file <snapshot.json>` 对账。这些机制与 `--lean`、`status` 的用法见 README §19.2、§33。
4. **S7 批注提要（写回前必做）**：问题单定稿后跑 `python -X utf8 scripts/writeback/comment_briefs.py --run <out> --prepare`（自动按条数拆成 1–4 个分片任务书 `tasks/S7-brief-pNN.md`），可直接走派单板 `squad.py --run <out> --scope s7 --lean --json next` 并行派发并自动合并 `--collect` 落 `writeback/comment_briefs.json`（也可按 `tasks/S7-comment-brief.md` 写汇总 `tasks/out/S7-comment-brief.json` 后 `--collect`）。每条 `[{"id":"I0001","title":"…","detail":"…","advice":"…"}]`，`title` 要点 ≤22 字、`detail` **必填**（问题是什么 + 依据是什么，1～3 句，≤150 字）、`advice` 建议 ≤50 字；不写段落号/问题编号/证据等级/检查包。没有提要时确定性压缩兜底会把话截成半句（读者会当成问题没进 Word）；`run.py` 与 `attach_comments` 会打印 `[警告] S7 批注提要未生效`，交付前确认 `writeback/attach_report.json` 的 `briefs_fallback == 0`。`issues.json` 重跑后 id 变了要重新 prepare/collect。
5. **收尾**：`python -X utf8 scripts/run.py "<docx>" --out <out> --yes --semantic-collect`（**必须带 `--semantic-collect`**，否则 `build_issues` 会把语义问题冲掉；续跑沿用首轮配置并自动增量复用未变的抽取/确定性/事实/计算/润色/任务书产物，加 `--force-rerun` 可强制全量重算；大报告 Word 批注过多时可加 `--writeback-min-sev B` 仅将 A/B 级写入 Word，C 级保留在 HTML/MD 报告）。重跑会重建 `issues.json`、报告与 Word。

## 开放审查层（S8）

默认开（`--open no` 关闭）：`--open-tier fast` 速审约 1 小时、`full` 完整约 8 小时、`deep` 深度约 12 小时；过了复核和定论的发现默认入单 `source=open`、`evi=E4`、只写 Word 批注（`--open-writeback no` 只进报告）。S8 任务由同一派单板认领（`--scope s8` 可只跑开放层），任务书由 `s8_host` 生成，读者/定论者同样只读任务书、只写输出并写 done 标记。

- **速审档**（默认）：全文按文档顺序分 4 块、4 个读者各读一块，直接在发现里写处置（直接改／需补充／需核实）；收卷时脚本用与定论者同一套守卫核对、合并、出报告，与一期的判重须同时满足定位与内容重合（带严重度保护，不让同段 C 级问题或已落选/低置信 S4 候选吞掉独立发现）。读者交齐后重跑 `run.py`（同参数）或 `s8_host.py --run <out> --stage auto` 收卷；时间预算内自动续派排队的块。**抽查不能省**：`s8_host.py --run <out> --stage spotcheck`，把“直接改”和 A 级条目回原文逐条看，站不住的用 `--stage audit --line O00xx --note '{…}'` 改判。详见 README §17、§33。
- **完整档/深度档**：规划 → 调查线 → 独立复核 → 定论（逐条落 直接改／需补充／需核实／不成立，脚本核对改法唯一、新数值有同值）→ 归并；深度档另有第二波与第二复核者。定论守卫、抽查改判与已知局限见 README §15；调度见 §18；速审档的四个入口在 `--stage status/spotcheck/audit`。
- **规则口径**：约束过程、放开内容。引文必须逐字可核对；缺失类发现要有检索轨迹；模型常识只能用来提问；**数字只给结论和改法，不自动改**（自动改数字只走一期三检验）；与一期重复的挂到对应条目作补充，不新开条目。

## 审完了吗（交付判定）

校审报告首页第一屏（HTML 与 Markdown）是“零、审完了吗”，`run.py` 收尾也打印同一段，机读在 `<out>/completion.json`；随时可查 `python -X utf8 scripts/report/completion.py --run <out>`（退出码 0 可交付 / 2 阶段性结果 / 1 阻止交付）。判定只有三种：

- **可交付**：门禁通过、已选任务全部交卷并回收、Word 已写回并终检；
- **阶段性结果**：门禁通过但还有没做完的，按阶段列出待交或失败的任务 ID、失败原因与续跑动作；
- **阻止正式交付**：门禁 FAIL、被跳过或没跑，列出失败项或待执行的检查（`--no-writeback` 调试运行同样不算可交付）。

另列证据限制（语义条目的证据等级、未查证的补充建议、速审档未经独立复核、N/A 的门禁项、旧 42 条是重放而不是重审）。它读本轮配置、任务书清单、派单板账本、实际产出与回收记录：手工执行的任务书按有效产出计入；没有派单板时不默认全部完成；动态生成的 S5/S6 要等上游交齐才算数。**最终回复照这一段说，不要只凭退出码 0 或门禁 PASS 说“审完了”。**

## 保护规则（硬规则）

- **先有原文定位再谈问题**：每条 issue 的 quote 必须能在 body/table/文本框保护清单中找到；报告/Word/门禁同源，只改 issues 输入后重跑，不手改 HTML/docx 正文。旧 236 条只增不丢。
- **数字不可擅改**：默认只批注；三检验（错数可唯一判定、复算值在合理性区间、修订后无新矛盾）全过才允许单点 revise。不得把“多数派”当设计依据，不得为过门放宽 guard、改基线或把 fact/calc 证据改小。
- **模型只是候选**：S4 输出不得直接当问题；需逐字回扫、去重、S5 两遍或仲裁、S6 查证；`--semantic-collect` 才合并，semantic 一律 comment。
- **事实归属（水库包，2026-12-24；多对象/分坝体加固，2026-12-31）**：水库包 16 张卡先逐个取值判对象（分句 → 同句 → 同段 → 章节补充；表格按表头列或行名），自动排除非水库设施、区域汇总与同级他对象子章节，分坝体（主坝/副坝）互斥取值记 `sub_object_multi` 不报假冲突；判断不了的转待核实（`facts/fact_attribution.json`），不进冲突判定与数字修订也不静默丢弃；`--area` 没命中且多对象分不出主次时全部转待核实、不池进同一张卡。多水库报告仍应给主对象名。
- **旧 42 条回归**：安徽验收必须带 `--golden tests/golden/anhui --legacy-findings tests/golden/anhui/findings_golden.json`。这是旧金标准重放+回归门禁，不是新脚本重做了 42 条语义审查；新报告未给旧 findings 时不得宣称旧 42 条通过。
- **快照基线**：`tests/golden/anhui/deep_snapshot.json` 是防回退快照；`--write-deep-baseline` 只在有意改字段/公式且评审 diff 后显式用，不要为过门改基线（历次决定见 README §11.6、§27）。
- **开放层**：过了复核和定论的发现默认入单并写回；“未推翻”不等于成立，推翻必须带定位与反证；定论者必须逐条落到直接改／需补充／需核实，不整批推给读者。
- **N/A 不是说通过**；**任务书只是待办**；**源稿只读**（回收修订稿是新文件；同目录续跑按源稿 sha256 核对原稿）。
- **文件纪律**：不改 `tests/golden/`、`references/` 或本 skill 内规则；`_run/` 的临时目录可清，默认单测只用 `_run/_selftest/`。

## 校验与维护命令

```powershell
# 默认单测：只用仓库内小样本与临时目录，不读历史运行目录，任何机器都能跑
python -X utf8 -m unittest discover -s tests -p "test_*.py"
# 真实源稿集成套件（显式运行）：缺件逐条报“未验证”，--require-all 时返回非零
python -X utf8 tests/integration_real.py --list
python -X utf8 tests/integration_real.py --anhui-docx "<安徽源docx>" --qixing-docx "<七星源docx>" [--require-all]
python tests/shanxu_product_regression.py                      # 山许：只有冻结产物，仅产物级回归（不是全链路）
# 门禁与报告单跑
python -X utf8 scripts/quality_gate.py --run _run/<run> [--golden tests/golden/anhui]
python -X utf8 scripts/report/completion.py --run _run/<run>   # 审完了吗（0 可交付 / 2 阶段性 / 1 阻止交付）
```

集成套件会在独立目录 `_run/_integration/<样例>` 重跑流水线后断言；不读写历史运行目录。真实源稿路径也可用环境变量 `DRDR_ANHUI_DOCX` / `DRDR_QIXING_DOCX`。详见 README §27。基线维护与回滚规则见 README §8「维护/回滚」。

## 回归样例（只用于回归，不要套到新报告）

```powershell
# 安徽验收主测：fast + 旧 42 条 findings 重放 + 润色
python -X utf8 scripts/run.py "D:\Claude Code\报告智能检查skill\安徽两湖涝区项建第2、3、5章.docx" `
  --out _run/anhui-rework --yes --golden tests/golden/anhui `
  --legacy-findings tests/golden/anhui/findings_golden.json --polish yes

# 七星第二样例（无金标准：N/A 不算通过）
python -X utf8 scripts/run.py "D:\Claude Code\报告智能检查skill\0七星水库放空评估报告（审定稿）.docx" `
  --out _run/qixing-rework --yes --polish yes --area 七星水库
```

## 已知缺口速览（最终交付也要如实说）

- 不自动调 LLM；语义审查靠文件任务书；无外部输出时 polish auto 是确定性 lint 改写，不是语义两遍。
- 旧 42 条验收是重放+回归，不是自动重审；新文档旧语义结论需 agent 走任务书。
- 事实卡仍以确定性正则/表格为主：hydro 数值字段按安徽排涝样例定制、reservoir 按对象绑定（多水库报告必须给主对象名）；判断不了的转待核实，不自动裁决；两遍模型入口需外部候选文件；无通用全域一致性器。
- 水库包只有事实卡、没有公式；待复核命题只覆盖排涝模数与装机容量两类关系，候选排序是启发式。
- 计算自动覆盖仅 5 个规则族；通用公式为命题式；排涝模数是唯一有明确合理性区间的指标。
- 没有大样本人工标注的深度金标准（不能给验收用 precision/recall）：只有防回退快照；`tests/benchmark/` 有计分脚本与 18 条已由 agent 对照原文确认的片段（小样本，只报观察值；见 `tests/benchmark/README.md`）。
- 强条只任务书；山许无源 docx 只产物级；完整条文库/其他包/整改闭环表为不做项。

更完整说明、逐项差异和运行数字见 [README.md](README.md) 与 [tests/SELF_TEST.md](tests/SELF_TEST.md)。
