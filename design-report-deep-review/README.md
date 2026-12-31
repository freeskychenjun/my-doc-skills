# design-report-deep-review · 使用说明（一期 · 返工版）

把 `design-report-review`（审）与 `docx-paragraph-polish`（改）融合并加深的**自包含深度校审 skill**：一条命令完成统一抽取、旧证据/旧 42 条回归、事实卡、计算复核、问题单、带修订与批注的 Word、质量门禁、HTML/Markdown 校审报告，以及 S4/S5/S6 任务书与模型提案回收。一期只覆盖 `core`、`hydro` 两个检查包。

- 本目录运行时只读本目录内脚本/规则（以及命令行给的源 docx、旧 findings 金标准）；**不 import、不读取、不修改两个旧 skill**。
- 源 docx 始终只读；输出是新目录。验收/自测运行产物在 `_run/`（`anhui-rework`、`qixing-rework`、`anhui-deep-rework`、`anhui-semantic-smoke`）；`tests/golden/` 是回归基线。
- 本版是用户独立验收后的 P0+P1+P2 返工版。核心变化：**默认不再自动改数字**（三检验不过即降级为带三种修法的批注）、语义提案回收、23 张事实卡与两遍候选去重、深度章节切分、命题式公式库、真实接入的 `--polish yes` 阶段。

## 1. 环境与安装

- 实测：Windows + Python **3.14.0** + `python-docx` **1.2.0**（批注接口是方案 §2 已核实的结论，直接采用）。
- 依赖只有标准库 + `python-docx`（及其依赖 lxml）：
  ```powershell
  python -m pip install -r requirements.txt
  python -c "import docx,sys; print(sys.version.split()[0], docx.__version__)"   # 3.14.0 1.2.0
  ```
- 在 skill 根目录执行。下文 `python` 指装有 python-docx 的同一解释器。

## 2. 一条命令怎么跑

```powershell
# 安徽两湖验收主测（fast + 旧 42 条重放 + 真正执行润色阶段）
python -X utf8 scripts/run.py "D:\Claude Code\报告智能检查skill\安徽两湖涝区项建第2、3、5章.docx" `
  --out _run/anhui-rework --yes `
  --golden tests/golden/anhui `
  --legacy-findings tests/golden/anhui/findings_golden.json `
  --polish yes

# 第二份可跑样例（无金标准：旧五项/快照显式 N/A，不冒充回归通过）
python -X utf8 scripts/run.py "D:\Claude Code\报告智能检查skill\0七星水库放空评估报告（审定稿）.docx" `
  --out _run/qixing-rework --yes --polish yes

# 深度档（27 块整章任务书 + 强条任务书；抽取/事实/计算/写回/门禁相同）
python -X utf8 scripts/run.py "D:\Claude Code\报告智能检查skill\安徽两湖涝区项建第2、3、5章.docx" `
  --out _run/anhui-deep-rework --yes --mode deep --strong-articles yes `
  --golden tests/golden/anhui --legacy-findings tests/golden/anhui/findings_golden.json

# 一份全新报告：先向用户确认 5 项（深度 --mode、逐段润色、强条、检查包、开放审查及档位），再带显式参数 + --yes（表示用户已确认）执行；
# 写回批注默认开（--open-writeback no 可关）、--area 由 agent 按报告指定，这两项不询问；
# 交互终端里脚本会逐项询问；非交互且无 --yes（且该运行目录未确认过）会打印待确认清单并 exit 2，不静默按默认值开跑
python -X utf8 scripts/run.py "D:\path\to\报告.docx" --out _run/<slug> --mode fast --polish yes --strong-articles no --packages core,hydro --open yes --open-tier fast --yes
```

- 退出码 **0 = 全部门禁 PASS（或显式 N/A 后无可失败项）**；1 = 某步失败/门禁 FAIL；2 = 启动选项未经确认（非交互未传 `--yes`，或显式参数与已确认配置不同：脚本只打印待确认清单/差异并退出，不执行流水线）；3 = 拒绝复用运行目录（源稿换了、对象名或检查包变了、旧目录没有源稿摘要）。`--skip-gate`/`--no-writeback` 只用于调试，不能作为交付依据。**退出码 0 不等于“审完了”**，交付判定看报告首页与 `completion.json`（§29）。
- 日志 `<out>/run.log`、配置 `<out>/run_config.json`（含 `exit_code`、源稿摘要、最终生效值，见 §28）、门禁 `<out>/gate/gate_report.json`、完成情况 `<out>/completion.json`（§29）。**门禁 FAIL 不得交付**。`--skip-gate` 成功也返回 0，这是调试口子。
- `--golden tests/golden/anhui` 自动登记已评审的产物豁免（`fulltext.md,numbers.json,det_citations.json,groupA1,groupA2,groupC,groupD`）并取默认深度快照；不要把 golden 传给全新的正式报告。

### 2.1 CLI 参数

| 参数 | 默认 | 说明 |
|---|---|---|
| `docx`（位置参数） | 必填 | 待审报告 `.docx`；只读 |
| `--out` | `_run/<文档名>` | 运行目录；建议始终放 `_run/` 下 |
| `--yes/-y` | false | 表示已获用户确认、接受显式选择/默认，不交互确认；非交互且未传 `--yes` 且运行目录未经确认时，脚本打印待确认清单并 exit 2（不静默按默认值开跑） |
| `--polish {auto,no,yes}` | auto（即开） | 是否执行逐段润色阶段（见 §4.6）；2026-12-23 起默认开：交互时确认默认是，非交互 / `--yes` 取是，`--polish no` 才关闭 |
| `--strong-articles {auto,no,yes}` | no | 是否生成 11 条强制条文对照任务书（需 hydro 包；只生成任务，不自动判）；交互时必问，默认否 |
| `--packages` | 自动推荐 | `core` 必有；认 `core,hydro,reservoir`（水库包：文件名含水库/大坝，或正文“水库”≥15 次且不少于“排涝”的两倍时自动加），未知包报错 |
| `--area` | `两湖` | 事实卡绑定的对象名，替换字段作用域里的 `{area}`；换报告须给（如 `--area 瓦埠湖`），否则 hydro 数值字段多数“未提及” |
| `--mode {fast,deep}` | fast | fast=旧证据切片；deep=按二/三级标题切整章（≤400 段且≤120KB）并逐块生成 S4 任务书；交互启动时必问“是否用整章深度档” |
| `--golden <dir>` | 无 | 回归测试才传；启用旧五项/产物回归/快照等 |
| `--legacy-findings <json>` | 无 | 重放旧 42 条 findings（安徽验收必须带 `tests/golden/anhui/findings_golden.json`） |
| `--allow <csv>` | 空 | 显式覆盖产物回归豁免，只可对已评审的预期差异使用 |
| `--deep-baseline <json>` | golden 下的 `deep_snapshot.json`（如存在） | 事实卡/计算快照比对基线 |
| `--semantic-collect` | false | 回收 `<out>/tasks/out/*.json` 的 S4/S5/S6 提案（见 §4.4）；不加则只生成任务书 |
| `--open {auto,no,yes}` | auto（开） | 开放审查层（S8，§12–§14、§20）。2026-12-22 起**默认开启**；`auto` 交互问时默认是，选是后再选档；非交互或 `--yes` 也取是；`--open no` 关闭 |
| `--open-writeback {auto,no,yes}` | auto（开） | 开放审查过了复核的发现是否写入 Word 批注（`source=open`，`evi=E4`，只批注）。2026-12-22 起默认写；`--open-writeback no` 只进报告，`--open no` 时不写 |
| `--open-tier {auto,fast,full,standard,deep}` | auto | 开放审查档位：`auto` 交互时选档（1 速审 / 2 完整 / 3 深度，回车速审），非交互或 `--yes` 未指定时回退 `fast`；`fast` 速审档（约 1 小时）、`full`/`standard` 完整档（约 8 小时）、`deep` 深度档（约 12 小时） |
| `--semantic-min-confidence <x>` | 0.70（不给时沿用已确认值） | 语义回收置信度阈值；低于它的候选只进 `supplements.json` |
| `--adopt-source` | false | 只用于升级前建的旧运行目录（配置里没有源稿摘要）：先向用户核实当前文件就是原稿，再用它登记后续跑；`run_config.pre-v2.json` 留底旧配置 |
| `--writeback-min-sev {A,B,C,D}` | D（全部） | 写回 Word 批注的最低严重度（只对本次生效）；大报告批注过多时可设 `B`，Word 仅挂 A/B 级批注，C 级保留在 HTML/MD 报告；终检与门禁期望批注数自动对齐 |
| `--force-rerun` | false | 续跑时强制重跑全部上游步骤（抽取/确定性检查/事实卡/计算/润色/任务书），不复用已有产物 |
| `--no-writeback` | false | 调试：不生成 Word（只对本次生效，不沿用） |
| `--skip-gate` | false | 调试：不执行门禁（只对本次生效，不沿用） |

命令行没给的字段沿用该运行目录已确认的生效值（五项确认、`--area`、开放写回、回归输入、回收阈值）；`--semantic-collect`、`--skip-gate`、`--no-writeback` 只对本次生效。详见 §2.2 与 §28。

### 2.2 启动确认（方案 §4）

**agent 侧硬性前置**：在运行 `run.py` 前，必须先把选项列给用户确认（见 `SKILL.md` 的「启动前必做」），得到答复后再带显式参数 + `--yes` 执行；不得因为有默认值或非交互环境就跳过确认。

脚本在 TTY 交互启动时逐项询问并写入 `run_config.json`/`run.log`：0. 是否用整章深度档（`--mode deep`，默认按当前值）；① 逐段润色？默认是（2026-12-23 起；交互可回 n 关闭）；② 强制性条文逐条对照？必问，默认否（只加任务书，不自动判）；③ 检查包？默认 `core` + 按内容推荐 `hydro`/`reservoir`；④ 做开放审查？默认是；选是后接着选档（1 速审档约 1 小时 / 2 完整档约 8 小时 / 3 深度档约 12 小时，回车速审）。过了复核的发现默认写入 Word 批注（不询问；`--open-writeback no` 可关）；`--area` 也不询问，由 agent 按报告内容自行指定（默认“两湖”仅适用安徽样例）。`--yes` 接受显式参数/默认（逐段润色开、强条否；没有交互选档，未指定 `--open-tier` 时用速审档）。

**非交互护栏（2026-12-23 补）**：非 TTY、未传 `--yes`、且该运行目录没有 `confirmed=true` 的 `run_config.json` 时，`run.py` 不再静默按默认值开跑：打印待确认清单（含每项默认值/推荐值）并以退出码 2 退出，不执行流水线。确认后带显式参数 + `--yes` 重跑；已确认过的运行目录（`run_config.json` 已记录 `confirmed=true`）重跑时可省略 `--yes`。

**续跑沿用已确认配置（2026-12-24，§28）**：同一份报告从启动到回收用同一个运行目录，命令行没给的字段继承上一轮生效值，不再按本次默认值重算。`run_config.json` 升到 `config_version=2`，记录源稿规范路径、sha256 内容摘要、配置版本、最终生效值、运行状态与配置变化 `history`。

| 情形 | 结果 |
|---|---|
| 原稿、原目录，只带收尾参数（如 `--semantic-collect`） | 沿用首轮配置（深度档、关闭项、`--area` 都保持） |
| 显式参数与已确认配置不同（如首轮 deep，续跑传 `--mode fast`） | 先列差异，退出码 2；确认后带 `--yes` 才执行并记入 `history` |
| `--area` 或检查包与首轮不同 | 退出码 3，换新运行目录 |
| 源稿内容与首轮不同（同路径换稿、同名异稿） | 退出码 3，旧目录原封不动（`--yes` 也不能越过） |
| 升级前旧目录（无源稿摘要） | 退出码 3；核实当前文件就是原稿后加 `--adopt-source` 登记后续跑 |

参数、检查包、输入和确认全部通过后才建目录、清旧门禁/终检报告；被拒绝或待确认时运行目录一个字节都不动。

`--polish yes` 现在会真正执行本目录的 `polish_stage`（§4.6），不是只登记开关。若要让模型做语义级两遍改写，把对应片段/仲裁/查证结果放到 `<out>/polish/` 的约定位置后重跑 `run.py`；脚本本身不调用任何 LLM。

## 3. 产物清单（`<out>/`）

| 路径 | 内容 |
|---|---|
| `extract/doc.json`、`meta.json` | 统一文档模型：`paragraphs`（P####：`pid/ix/kind/text/...`，**排除 w:txbxContent 文本框**）+ `tables`（T###）；安徽 1650 段/98 表 |
| `extract/number_units.json`、`number_units_summary.json` | 正文+表格数值单位层，按类别归一；只做证据，不自行判错 |
| `extract/det_*.json`、`extract/_slices/group*.json` | 迁入的旧确定性检查/切片（旧口径不动） |
| `facts/facts.json`（根目录 `facts.json` 同内容） | 23 张事实卡（选了水库包再并入水库特征参数 12 + 水库水文成果 4）；状态/层/值/置信/提及定位见 §4.1 |
| `facts/fact_attribution.json`、`facts/fact_conflicts.json` | 水库包事实归属（§30）：逐取值的对象、归属依据、工况，`--area` 命中情况与提示，待核实清单（不参与冲突判定与数字修订，但不静默丢弃）；冲突键与取值簇 |
| `calc/calc_checks.json`（根目录 `calc_checks.json` 同内容） | 计算复核数组：`pass/fail/skip`、`inputs/formula/expression/stated/expected/unit/tolerance/deviation` |
| `calc/pending_propositions.json` | 待复核计算命题：计算复核因句内缺输入而跳过的关系、本句已有的量、缺的输入、全文候选线索（见 §11.3） |
| `calc_propositions.json` | 回收后的计算命题：流水线先把 `tasks/out/S4-calc*.json` 里的命题收进来，交给 `formula_lib` 复算，结果进 `calc_checks.json`；人工补写放 `tasks/out/calc_propositions-*.json` |
| `issues.json`、`issues_stats.json`、`issues_excluded.json` | **唯一问题事实源**。源：`legacy42/facts/calc/semantic`；`fix` 只有 revise/comment |
| `numeric_guard_report.json` | 数字自动修订三检验的汇总（evaluated/passed/downgraded/逐条理由） |
| `suggestions.json`、`semantic_report.json` | `--semantic-collect` 回收的未采纳/降级理由、计数与审计 |
| `supplements.json` | 低置信补充建议：两遍复核一致且查证通过、只差置信度；不进问题单、不写批注，报告单列一节 |
| `polish/polish_status.json`、`polish_summary.json`、`polish/final.json` | 润色阶段状态、来源、改动段数与最终文本 |
| `writeback/rewrites.json`、`tracked_stage.docx` | 写回计划（issue 修订 + 润色改动 `POL-*`）与中间稿 |
| `<报告名>-校审修订.docx` | 最终 Word：接受修订=新文本，拒绝修订=严格还原源文本；所有问题均有批注。**批注三行**（`scripts/writeback/comment_format.py`）：`【等级】要点`（≤22字，加粗）+ 问题描述（S7 提要 `detail`，≤150字）+ `建议：动作`（≤50字），不写“详情见校审报告”。S7 批注提要（`scripts/writeback/comment_briefs.py` + `templates/prompts/s7_comment_brief.md`）优先：`--prepare` 出任务书、`--collect` 校验进 `writeback/comment_briefs.json`；缺失时确定性压缩兜底（仍为两行）。不复述引文、不列位置/证据等级/复核过程，不暴露内部编号、检查包或段落号。乐平实测（两行时代）：平均 506.7 字 → **39.7 字**（-92%），最长 49 字；2026-12-23 用户反馈“问题描述过于简单”后扩为三行，见 §26 |
| `writeback/verify_report.json` | 独立重开成品的检查（接受/拒绝视图、批注数含源文档原有批注、数字清单、表格内容与书签/公式/域计数等） |
| `gate/gate_report.json` | 机器可读门禁（passed/checks/failures/summary） |
| `completion.json` | “审完了吗”完成情况（§29）：门禁、13 个阶段的交卷与回收状态、证据限制、三种判定之一；报告首页、收尾输出、`completion.py` 共用 |
| `校审报告.html`、`校审报告.md` | 同一 `issues.json` 驱动的仪表板与 Markdown 报告；首页第一屏是“零、审完了吗” |
| `tasks/index.json`、`tasks/S*.md`、`tasks/out/README.md` | S4/S5/S6 任务书与模型输出约定；fast 默认 9 份；deep 本次 32 份（27 S4-deep + facts/calc/strong + S5 + S6） |
| `tasks/chapters/CHxx.json`、`index.json` | 仅 deep：章节块、范围、校验摘要（本次 27 块） |
| `open/summary.json`、`open/findings.json`、`open/trace.jsonl` | 开放审查（S8，默认开，`--open no` 关闭）：调查线统计、发现（后果 × 把握定级，三态复核）、每次工具调用的轨迹 |
| `run.log`、`run_config.json` | 日志、启动确认/最终生效值/源稿摘要/配置变化历史/运行状态与 exit_code（§28） |

## 4. 核心口径

### 4.1 事实卡（23 张；文内一致性证据，不是设计依据）

- 字段在 `packages/hydro/fact_fields.json`，由 `scripts/facts/facts.py` 按带单位正则+表格规则回扫正文/表格，统一目标单位（`scripts/evidence/numeric_units.py` 的系数，如 km²↔万亩）后聚类。
- **水库包 16 张卡先判归属、再比数值（2026-12-24，§30）**：`object_bind` 字段逐个取值判属于哪座水库——同一分句点名 → 同句前文只点了一个对象 → 同段前文只点了一个对象 → 章节路径只作补充；表格按表头列或行名归属。判断不了的转**待核实**（`facts/fact_attribution.json`、报告事实卡一节、`run.log` 列出；保留原文、不参与冲突判定与数字修订）。`--area` 没命中时单对象/占绝对多数才按它归属并提示，分不出主次则全部转待核实、不池进同一张卡。模型候选（`--candidates`）同样过归属。
- 五类：
  - 规模参数：治理面积、易涝面积、耕地面积、人口、省境流域面积；
  - 投资：工程总投资；
  - 建设内容：新建泵站数量、改扩建泵站数量、排涝沟及渠系整治长度、加固治涝圩堤长度、涵闸整治数量、生产桥整治数量；
  - **项目身份（本次新增）**：工程名称、位置、流域、河流、参证站（文本卡，`status=identity`，只列聚类证据）；
  - **水文成果（本次新增）**：重现期标准、设计洪峰、设计洪量、径流深、排涝模数、设计水位（`status=reference_multi` 或 `no_mention`，列出提及，不做冲突裁决）。
- 数值卡状态：`consistent`（同值多处）、`single`（仅一处）、`conflict_majority`（有低于半数的异值）、`conflict_tie`（无明确多数）、`no_mention`。每处 mention 带 `loc/raw/snippet/source`。
- **修订条件（返工 P0）**：事实多数派也只是「候选」。必须同时过 `numeric_guard` 三检验才可以 `fix=revise`；当前合理性区间只对「排涝模数」有检查要求依据（`ci_drainage_001` 农田/城镇×重现期），**事实多数派没有明确区间来源，因此合理性检验判不通过 → 只批注**。不再以“多数派”直接改正文。安徽 127 vs 100 的耕地多数派即因此保留原文并批注。

#### 两遍模型候选入口（P1.2）

```powershell
python -X utf8 scripts/facts/facts.py --extract _run/<run>/extract --pkg hydro `
  --out _run/<run>/facts --candidates _run/<run>/facts_candidates_pass1.json _run/<run>/facts_candidates_pass2.json
```

- 两个文件都是 `{ "candidates": [{ "field": "位置", "loc": "P0123", "quote": "原文逐字片段", "value": "抽到的值", "unit": "" }, ...] }`。
- 脚本逐条**回扫确认**：字段存在、loc 存在、quote 逐字在段落、value 出现在 quote、数值可换算；否则 `unknown_field/loc_not_found/quote_not_found/value_not_in_quote/value_not_numeric/unit_invalid`，不采纳。
- 两遍取并集，但同字段+同定位+同值（数值按目标单位归一）只计一次；若确定性正则已抽到同一处，也记 `accepted=true, appended=false, reason=confirmed_already_present`，不重复增加 mention_count/多数派。审计写 `<out>/fact_candidate_log.json`（含 `file/pass/index/accepted/appended/reason`）。
- 边界：这是**文件入口**，`run.py` 不会自动调用模型生成这两个候选文件；默认运行只用确定性抽取。

#### 事实卡复核闭环（2026-12-22，云山实测后）

- **之前断在哪**：S4-facts 对云山 10 条 `conflict_*` 逐条复核，全部判“口径不同”，但结论只写进自建的 `fact_review_notes.json`，`build_issues` 从不读它——10 条仍以 B 级留在问题单和 Word 批注里，模型白做；门禁也不要求复核。
- **模型输出**：按 `templates/prompts/s4_fact_review.md`，把 `fields` 写进 `tasks/out/S4-facts*.json`（或同目录其他非 S5/S6 的含 `fields` JSON）。每条对 `facts/facts_conflicts.json` 的一个 `key`：`judgement` ∈ {`口径不同`,`不成立`,`同口径不同值`,`证据不足`}，`recommend_fix` ∈ {`drop`,`comment`}，`rationale`（≥8 字，写清对象/口径/时点），`evidence_locs`（≥1 个真实 `P####`/`T###`，且至少一处落在该冲突 `clusters[].locs`）。前两种 judgement 的动作是 `clear`（撤单），后两种是 `annotate`（保留批注并附复核意见）；`同口径不同值/证据不足` 不允许 `recommend_fix=drop`。
- **验真**（`scripts/issues/fact_review.py`）：`key` 必须在本次冲突清单，枚举/长度/定位存在性逐项验；同一 key 有多条合法备注，动作一致才采用；有非法备注或动作互相矛盾的 key 保守不采用，原 facts 问题保留。`review_conflicts` 产出 `decisions/clearances/annotations/invalid`，`audit_coverage` 逐 key 核对去向（clear 的不得再有 facts 问题，其余必须仍有一条 facts 问题）。
- **生效**（`scripts/issues/build_issues.py`）：合法 clear 的 facts 问题从问题单撤下，改记到 `fact_review_result.json` 的 `clearances`；报告正文新增“S4 事实卡复核口径说明”，逐条列 judgement、rationale 和定位。合法 annotate 的把 ` S4 事实卡复核（…）：…` 追加到 issue 的 `detail`，随原问题和 Word 批注一起呈现，`issue.fact_review` 保留结构化复核。没有复核文件时按旧行为（冲突全保留）。
- **门禁**（`scripts/quality_gate.py` 的 `facts_conflicts`）：不信 `fact_review_result.json` 缓存，直接用 `doc.json` + `tasks/out` 里的复核备注重判并核对 coverage；冲突存在但缺合法覆盖、非法枚举/证据、clear 后 facts 问题还在、annotate 却没有 facts 问题，全部 FAIL。
- **同时修的引文口径**：回收器 `semantic_collect.py` 与门禁原来各写一套 norm/表格拼接；现抽成 `scripts/doc_text.py`，两处共用 `norm_frag()` 与 `table_hay()`（题注+`grid` 各行，行内 `" | "` 连接，不再拼可能截断的表头）。云山 62 条语义引文里 10 条来自表格、因两套拼接对不上而误报 FAIL；修后 52 条（该副本未重跑 open 层）逐条过 `quotes`。

### 4.2 数字自动修订的三检验（P0，本轮重点）

`scripts/issues/numeric_guard.py` 在合并问题后处理所有 `fix=revise` 候选；`quality_gate.py` 的 `revision_semantic_guard` 独立重算，不信任 issue 自报。**同时满足**才保留 `revise`，否则改为 `comment`，`suggest` 写三种修法（改文中值 / 改输入 A / 改输入 B + 各自依据），原候选记录在 `revision_candidate`，降级记录在 `numeric_guard.downgraded_from="revise"`。

1. **错数可唯一判定**：复算值在文档别处有同值佐证；或文中值仅此一处且公式两个输入值各自在别处有佐证。事实多数派须 ≥2 处且过半且 ≥2 个不同定位。
2. **复算值落在合理性区间**：目前只有 `drainage_modulus` 能按原文的排涝重现期、农田/城镇类别推断并套 `references` 中的 `ci_drainage_001` 区间（5 年农田 0.50–0.65、10 年农田 0.70–0.90、10 年城镇 0.80–1.00、20 年城镇 1.00–1.40）。**其他指标/事实多数派没有明确区间来源时一律视为不满足**。
3. **修订后无新矛盾**：对通过前两项的候选做联合模拟写回，重跑事实卡/同值扫描；原值在别处仍出现即判新矛盾。

安徽四条候选全部降级（`numeric_guard_report`: evaluated 4 / passed 0 / downgraded 4）：

| 条目（位置） | 原候选 | ①唯一性 | ②合理性 | ③修订后无新矛盾 | 最终 |
|---|---|---|---|---|---|
| I0237 P0112 耕地 | 100→127（事实多数派 4:1） | 过 | 不过：事实多数派没有明确区间来源 | 过 | comment，带三修法 |
| I0241 P0235 排涝模数 | 0.33→0.24 | 不过：0.33 另见 P0238/P0310/P0940，0.24 无同值佐证 | 不过：无法确定几年一遇及农田/城镇 | 不过：原值仍在 P0238/P0310/P0940 | comment |
| I0242 P0285 排涝模数 | 0.88→1.66 | 不过：0.88 另见 P0315，1.66 无佐证 | 不过：同上 | 不过：原值仍在 P0315 | comment |
| I0243 P0993 装机分组 | 1280→1260 | 不过：1280 另见 P0293，1260 无佐证 | 不过：机组分组没有区间来源 | 不过：原值仍在 P0293 | comment |

- 所以最终 `issues.json` 中 `fix=revise` 为 **0**，`fix=comment` 243。这是**有意的安全结果**，不是“数字修订功能失效”：候选和证据保留，人可在三种修法中选；只有唯一、合理、无新矛盾的才自动改。
- 旧机械护栏（`number_revision`）仍检查单点替换/依据批注/终检数字清单/接受拒绝视图（不含“两遍一致”）；但数学一致不等于语义正确，因此新增上述独立语义门禁。四条被降级后没有数字写入，`numeric_removed/numeric_added={}`、`numeric_extra=[]`、`zero_new=0`（没有任何数字被误写成 0）。

### 4.3 计算复核与公式库（P2.4）

- 自动抽取引擎 `scripts/calc/calc_review.py` 当前规则族：`drainage_modulus`（q=Q/F）、`installed_capacity_uniform`（单机功率×台数）、`installed_capacity_groups`（分组装机求和）、`component_sum_areas`（分项面积和）；表格内合计沿用 `deterministic_checks.py` 的 `det_table.json`，不属 calc_review 规则族。安徽自动得 43 条：pass 19 / fail 3 / skip 21；3 个 fail 都因不过三检验而只批注。
- `packages/hydro/formulas.json` 现有 15 条规则元数据，除上述 5 类外，新增通用命题公式：`formula_drainage_discharge`（Q=q·F）、`formula_volume_flow_time`（W=Q·T，单位换算含×3600）、`formula_runoff_depth`（R=W/F）、`formula_runoff_coefficient`（α=R/P）、`formula_peak_modulus`（Q/F）、`formula_frequency_period`（P=1/T）、`formula_component_sum`、`formula_share`、`formula_unit_conversion`（万m³/亿m³、km²↔万亩×1/0.15、m³/s↔L/s×1000 等）、`custom_expression`（E1-自定义，安全 AST 只允许数字+变量+四则+括号+一元正负，拒绝函数调用/属性/幂/比较等）。
- 这些新公式通过**命题→脚本复算**使用（模型只提命题，数字结论由脚本算）：

```powershell
python -X utf8 scripts/calc/formula_eval.py --list
python -X utf8 scripts/calc/formula_eval.py --formula "W=Q*T" --inputs '{"Q":100,"T":24}' --stated 864 --unit "万m³"
python -X utf8 scripts/calc/formula_eval.py --expr "(W-V)/8.64" --inputs '{"W":153,"V":48}' --stated 12.2 --unit "m3/s" --quote "原文片段"
# 或把命题数组写到 <run>/calc_propositions.json（或任何路径）后：
python -X utf8 scripts/calc/calc_review.py --extract _run/<run>/extract --out _run/<run>/calc --propositions _run/<run>/calc_propositions.json
```

- 命题字段：`formula` 或 `expr`、`inputs`（数值或 `{value,unit,loc}`）、`stated`、`stated_unit`、`tolerance`/`tolerance_rel`、`quote`/`loc` 等。`--expr "__import__('os')..."` 会以“不支持的语法节点”被拒。**没有**自动把自然语言任意算式变成公式；这是接口而非全自动覆盖。

### 4.4 语义提案回收（P1.1）与章节切分（P1.3）

**回收**（`scripts/issues/semantic_collect.py`，仅 `--semantic-collect` 或手工调用时运行）：

1. 先有一次运行产生任务书；把模型/人按 `templates/prompts/` 写的 S4 候选写到 `<out>/tasks/out/S4-*.json`（会跳过 `s5*/s6*/s6b*` 文件）；再写 S5 交叉复核（例如 `S5-cross-verify.json` 的 `reviewed/passes/arbitration`）和 S6 查证（`S6-verify.json` 的 `verified: [{candidate_key, ok, note}]`）。
2. 用同一 `--out` 重跑并加 `--semantic-collect`。回收器校验候选 schema、quote 回扫、loc 存在、与现有条目去重、应用 S5/S6 结论；`accepted` 的并入 `issues.json`（`source="semantic"`，**一律 `fix="comment"`**）；其余写 `suggestions.json` 并记原因（`duplicate/invalid/low_confidence/pass_conflict/rejected_by_s6/...`），审计写 `semantic_report.json`。
3. 然后按同一 issues 重建报告与写回（批注数会随新增 issue 增加）；`build_issues` 每次会清掉旧 semantic 重新收，不会重复累加。S6 标记不通过的不采纳；S5 分歧未仲裁记冲突，不冒充确认。
4. 其证据见 `_run/anhui-semantic-smoke`（`--semantic-collect --polish no`，注入一条测试候选）：issues 243→244，多出 `I0244`（source semantic/comment），quotes 244 全可定位，comments 244，门禁 7/7 PASS。这是 **commit 级接入冒烟**，该测试条目不进正式 `anhui-rework`。无 `tasks/out` 时回收器是无操作。
5. **证据包流程（推荐）**：S5/S6 不让模型逐条回查 `doc.json`，而是用 `build_s5_packets.py` / `build_s6_packets.py` 预打包证据（定位处原文；S6 另带问题陈述里引用到的每个段落与表格原文），每批只读一个文件、只写一个文件，并要求增量写盘。文件命名与两遍/仲裁口径（两个文件才算两票、`S5-arbitration.json` 或分片 `S5-arb-bNN.json`、`S6-verify-bNN.json`）见 SKILL.md「语义阶段怎么跑」与 `tasks/out/README.md`。派子代理同时在跑的不超过 4 个。**2026-12-22 起派活/收卷改走 `scripts/squad.py` 的统一四槽账（§19.2）**，不再由主会话从清单里手工扣“正在跑”。

**章节切分**（`scripts/issues/split_chapters.py`）：deep 档以二级标题（过长用三级再切/硬切）分块，硬限 `MAX_PARAS=400`、`MAX_BYTES=122880`（120KB）。安徽 1650 段/98 表 → 27 块，块最大 339 段、81379 字节，段/表不重不漏（gate `deep_chapters`）。这替代了初版“CH03 一块 1245 段/202KB”的超大任务书；它只切任务书，不切整份事实/计算输入。

### 4.5 深度任务书（S4/S5/S6）

- fast：旧证据切片出 S4 任务（本次 9 份：groupA1/A2/B/C/D、facts、calc、S5、S6）。deep：27 个 `S4-deep-CHxx` + facts/calc/强条/S5/S6 共 32 份。候选 JSON 结构见 `templates/taskbooks/proposal_schema.json`，角色约束见 `templates/prompts/`。
- 任务书是**给模型/人的待办**，`run.py` 不自动调用 LLM。把候选写回 `tasks/out` 后需 `--semantic-collect`；未执行的任务书不等于已审。强条 (`--strong-articles yes`) 只增加 11 条摘录的对照任务书，不自动判合规。
- `tasks/out/README.md` 说明了回收的 `candidate_key`、quote 逐字、S5/S6 约定与结果文件。

### 4.6 润色阶段（P2.5）

- `--polish yes` → `run.py` 在语义回收后、写回前调用 `scripts/polish/polish_stage.py prepare`：迁入的 `prep.py`（6 片、宽松过滤）→ `scan_protect.py`（保护清单/格式扫描）→ `make_prompts.py pass`。
- 若 `<out>/polish/` 中已有外部模型写的 `pass1_partN.json`/`pass2_partN.json`，就用它们（缺 pass 则等待，不冒充完成）；若一个都没有，则用 `lint_paragraphs.auto_fix` 的**确定性规则**生成两遍相同的改动（`pass_engine="lint_auto_fix_deterministic"`）：只改无歧义的标点/体例（如半括号→全角、`~`→`～`），排除 issue 修订段、保护段、改变数字多重集的段。
- `finalize` 合并两遍、检查冲突（有冲突会要 `arb*.json`，未仲裁则等待不并入）、收集 flags（存疑仅批注不动原文）、`finalize.py` 统一括号体例与保护格式，写 `final.json`/`polish_summary.json`/`polish_status.json`。只有 `status=complete` 才把润色改动并入 `build_rewrites`。
- 合并规则：与 issue `revise` 冲突时 issue 优先；`POL-*` 在 `rewrites.json` 中 `polish_only=true`；若润色仅标疑（flag）不改文本，则进 `polish_extra_comments.json` 作为附加入口批注。`verify_revisions` 独立验证 `POL` 改写也可拒绝还原；数字 token 不得被润色改动。
- 安徽本次：1113 段进入润色，最终 58 段 changed（全是括号/字号类体例，`flagged=0`，`paren_mode=full`），因此有 **58 条 Word 修订**（`w:ins=91,w:del=101`，含跨 run 拆分），`polish_revisions=58`、`polish_flag_revisions=0`、`polish_flag_only_comments=0`；问题修订 0，所以总修订 58。七星本次 21 段 changed（最终 total 219），总修订 21、批注 2、接受/拒绝视图不一致 0。
- **如实说明**：无外部模型输出时的“auto”不是两遍独立语义润色，而是确定性 lint 预改写；真正两遍语义改写仍需 agent/模型按提示产文件。`polish_summary.pass_engine` 可直接识别来源。

## 5. 质量门禁

`python -X utf8 scripts/quality_gate.py --run _run/anhui-rework --golden tests/golden/anhui`（无金标准样例不要传 `--golden`）。

| id | 检查（fast/带 golden 时） |
|---|---|
| `legacy_five` | 旧 review 五项：42 条覆盖、判定不放宽、问题量下限、反幻觉/定位抽查、机器黑话零残留。无 golden → N/A |
| `artifacts` | 确定性旧产物/切片逐项比对；只有显式 allow 的预期差异放行（安徽 7 项，来源 auto:anhui 会在门禁里显式列出） |
| `quotes` | 每条 issue 的 quote 必须在 body/table/文本框保护清单找到；安徽 243 全过（body240,textbox2,table1；找不到0） |
| `number_revision` | 机械护栏：单点替换、依据批注（必填且落到 docx）、终检数字清单、接受/拒绝视图；不含“两遍一致” |
| `facts_conflicts` | 事实卡冲突全部落到问题单（定位在表格的冲突不丢）；计算命题未过回扫的条数一并列出 |
| `taskbooks` | S4/S5/S6 任务书已生成（`tasks/index.json` 存在且份数达标） |
| `revision_semantic_guard` | **新增**独立复算：fix=revise 必同时过三检验且无矛盾；降级批注必带三种修法证据；安徽 0 revise、4 降级、错误 0 |
| `deep_chapters` | **仅 deep**：块数/段表覆盖不重不漏/上限；本次 27 块 PASS |
| `deep_snapshot` | facts/calc 稳定快照对基线；无基线 N/A。安徽 facts 23 / calc 43 与 `tests/golden/anhui/deep_snapshot.json` 一致 |
| `legacy_issues_preserved` | legacy42 不丢：按（要求编号+引文）逐条比对，并列出改挂定位；旧 236 → 新 236 |

- 快照基线本次更新为 **facts 23**（原 12 无变化，新增项目身份 5 + 水文成果 6；calc 43 未变），原因已写 `tests/golden/anhui/golden_meta.json` 的 `refreeze_log`（P1.2 正当扩层，不是为过门改数）。只在有意改字段/公式且评审 diff 后才可显式维护：
  ```powershell
  python -X utf8 scripts/quality_gate.py --run _run/anhui-rework --golden tests/golden/anhui `
    --deep-baseline tests/golden/anhui/deep_snapshot.json `
    --write-deep-baseline tests/golden/anhui/deep_snapshot.json
  ```
- 没有 golden 的七星：`legacy_five=N/A`、`deep_snapshot=N/A`；quotes/number_revision/revision_semantic_guard 均 PASS。**N/A 不是通过**。

## 6. 已验证结果（2026-12-19，本机）

| 运行/测试 | 命令要点 | 退出/门禁 | 关键数字 |
|---|---|---|---|
| `_run/anhui-rework` 主测 | fast、golden+legacy、`--polish yes --yes` | run rc0；gate **7/7 PASS** | 243 issues（legacy236+facts4+calc3；A27/B39/C177）；comment243/revise0；facts23；calc43（19/3/21）；verify revisions58（全 POL），comments243，numeric_extra=[]、zero_new=0 |
| `_run/qixing-rework` 第二样例 | 无 golden/legacy、`--polish yes` | rc0；gate PASS（3 PASS + 2 N/A） | 417 段/41 表；issues2（均 comment）；facts23；calc2（全 skip）；revisions21（全 POL）；comments2 |
| `_run/anhui-deep-rework` | `--mode deep --strong-articles yes`（不润色） | rc0；gate **8/8 PASS** | 问题/facts/calc 同主测；tasks 32；27 章块、最大339段/81379字节；revisions0/comments243 |
| `_run/anhui-semantic-smoke` | 加 `--semantic-collect --polish no`，一条真实片段候选走 S4/S5/S6 | rc0；gate **7/7 PASS** | issues244（+I0244 source semantic/comment）；quotes244 找不到0；comments244 |
| `tests/test_rework.py` | unittest，13 项 | **13/13 OK** | numeric_guard、公式、语义回收（8候选/2采纳/6建议）、切章、两遍候选去重、润色验证、七星 gate |
| `tests/shanxu_product_regression.py` | 仅冻结产物、无源 docx | rc0 PASS | 10 个可重算文件中仅 7 处已登记序号偏移；未登记差异 0；126 旧 issues 只读 |

- 门禁**原始输出**已归档：`tests/selftest_gate_output.txt`（anhui 7 项）、`tests/selftest_gate_qixing_output.txt`、`tests/selftest_gate_deep_output.txt`、`tests/selftest_shanxu_output.txt`；完整步骤/命令/数字见 `tests/SELF_TEST.md`。
- 回归前提与口径：安徽“旧 42 条不回退”是 `--legacy-findings tests/golden/anhui/findings_golden.json` 重放旧金标准 236 条 + 旧五项/产物门禁；不是新脚本重新跑模型判了 42 条。七星没有旧 findings 金标准，其 2 条来自确定性旧检查直出，只做冒烟/通用门禁，不能宣称“旧 42 条回归通过”。
- 山许只有冻结产物；源 docx 不在本机，只做产物级回归（见 §7）。

## 7. 与方案的偏差、自行决定与已知缺口

**已照做**：旧 skill 零修改；新 skill 自包含；只在本项目写（运行产物在 `_run/`）；不做 §1.3（完整条文库、core/hydro/reservoir 之外的专业包、整改闭环表）；§2 三项已验证结论直接采信（段号一致、python-docx 1.2.0 批注接口、抽取排除文本框）；文案严格不复述旧目录依赖。P0 三检验与门禁、P1.1 回收、P1.2 身份/水文层+候选、P1.3 切章、P2.4 公式库、P2.5 润色接入、P2.6 SKILL 卡数均已落地。

**仍需明说的缺口/边界**：

1. **不自动调用 LLM**：本 skill 是脚本+任务书+文件协议。S4/S5/S6 的候选生成、S5 独立复核、S6 查证由使用该 skill 的 agent/人完成；`--semantic-collect` 只回扫/合并，不会凭空创造语义结论。没有外部输出时 `--polish yes` 走确定性 lint 预改写，不能宣称完成了两遍独立语义润色。
2. **旧 42 条语言模型语义审查未在本期由新脚本重跑**：验收是重放旧金标准 findings 并做回归/产物门禁，确保“旧问题不丢、判定不放宽”。全新报告不给 `--legacy-findings` 时只有确定性检查+事实+计算；其余语义结论需 S4–S6 产生并回收。“旧 42 条不回退”成立；不等于“新报告已自动完成 42 条逐条语义审查”。
3. **事实抽取仍以配置字段的确定性正则+表格规则为主**：23 字段只覆盖列出的 five layers，不是任意事实；项目身份是文本聚类信息卡，水文成果只列提及；没有通用的“计数/范围/名称变体/张冠李戴”全域一致性器。两遍模型入口需外部候选文件，且与确定性已抽证据去重（不会重复计数）；`run.py` 无自动两遍 LLM 抽取。
4. **计算自动覆盖面有限**：自动抽取仍是 5 个规则族（安徽 43 条）。通用 10 类公式/单位换算/占比/自定义四则是命题式（需模型/人给 formula/inputs/stated 或 expr），不是从任意自然语言自动发现算式；未做洪峰模数等更多量纲/区间规则；`E1-自定义` 只做四则安全求值。合理性区间目前只用于排涝模数；其他指标没有明确来源时按返工要求视为不满足 → 只批注。
5. **自动数字修订默认 0 条**是 P0 的直接后果（四条候选全降级），不应为追求修订数放宽三检验。候选/三种修法/依据完整保留供人工选择。`number_revision` 机械护栏仍在，但语义正确性由 `revision_semantic_guard` + 三检验负责。
6. **没有大样本人工标注的深度金标准**（不能给出验收用的准确率/误报率）：`deep_snapshot.json` 只是确定性防回退快照（本次按 P1.2 正当扩层 12→23 卡并记录原因）。2026-12-24 起 `tests/benchmark/` 提供计分脚本 `score.py` 与 18 条片段（`clips.json`，按用户要求由 Claude 对照原文逐条复核并标 `confirmed`；agent 复核的小样本，只报观察值，不是领域专家签字的大样本验收结论），详见 `tests/benchmark/README.md`。
7. **强制条文仅任务书**：`--strong-articles yes` 列出 11 条摘录供模型/人对照，不自动判合规；完整条文库是 §1.3 不做项。
8. **山许只有冻结产物、无源 docx**（本机未找到）：只做产物级回归 10 个文件（`det_table/citations/numbers/numbering/suspects` + `groupA1/A2/B/C/D`），差异均为已登记 `references_index` 序号前移，其余一致；未重抽、未重算 facts/calc/写回/报告。
9. **自行决定的细节**：`doc.json` 用 `paragraphs` 数组（每项 `pid/ix/kind/text`）而非方案示意 `paras`；根目录另存 `facts.json`/`calc_checks.json` 副本；数字 guard 的“合理性区间”只给排涝模数建表；事实多数派不得绕过第二条；润色默认不开启（2026-12-23 起改为默认开，见 §22）、外部模型文件缺失时用确定性 auto（日志标 engine）；`--semantic-collect` 默认关，回收一律 comment；`max_bytes` 取十进制 120KB=122880；两遍候选并集去重（同字段/定位/同值）避免多算 mention。
10. **未做 §1.3**：完整规范条文库、core/hydro/reservoir 之外的专业检查包、整改闭环表均未建，不冒充支持（2026-12-21 增补 `reservoir` 水库事实卡包，见 §11.6）。

## 8. 目录结构

```
SKILL.md                  触发与硬规则（给使用 skill 的 agent 的简版）
README.md                 本使用说明（最全）
requirements.txt          python-docx==1.2.0
scripts/run.py            一键编排：确认→抽取→证据→facts/calc→issues→semantic回收→polish→写回→门禁→报告
scripts/extract/          抽取（paragraphs/tables，排除文本框）
scripts/evidence/         旧确定性检查/切片、numeric_units、table_arithmetic（表算术）、unit_consistency（单位/数量级）
scripts/facts/            facts.py（23 卡、两遍模型候选回扫去重；水库包逐值事实归属，§30）
scripts/calc/             calc_review.py、formula_lib.py、formula_eval.py
scripts/issues/           build_issues、numeric_guard、semantic_collect、split_chapters、build_taskbooks 等
scripts/polish/           迁入并改路径的润色阶段（polish_stage.py + prep/finalize/merge 等）
scripts/writeback/        build_rewrites/apply_track_changes/attach_comments/verify_revisions/scan_protect
scripts/report/           build_report（HTML/MD）、completion.py（审完了吗，§29）
scripts/quality_gate.py   10 项门禁（deep 时再+deep_chapters）
scripts/squad.py          四槽统一派单板
scripts/maintain_legacy.py, prepare_legacy.py, page_map.py   迁移/维护辅助
packages/core, packages/hydro, packages/reservoir   package.json、fact_fields.json（hydro 23 字段 + reservoir 16 卡）、formulas.json（15 规则）
references/               旧检查要求/42 条/错字词典/引用索引/排涝模数区间等（6 文件）
templates/                6 个提示模板 + proposal_schema.json
tests/                    默认单测（只读仓库小样本与临时目录，不读历史运行目录）：test_rework.py、test_fixes.py、
                          test_attribution.py、test_completion.py、test_startup_confirm.py、test_suite_isolation.py 等；
                          integration_real.py（真实源稿集成套件，显式运行）、regression_check.py、
                          shanxu_product_regression.py、synth_report.py（合成小报告）、
                          fixtures/semantic_probe_inputs、golden/anhui（含 deep_snapshot.json、golden_meta.json）、
                          golden/shanxu（只产物）、benchmark/（人工标注片段草稿与 score.py，见 tests/benchmark/README.md）、
                          selftest_*_output.txt、SELF_TEST.md
_run/                     验收运行目录与证据（anhui-rework、qixing-rework、anhui-deep-rework、anhui-semantic-smoke 等）
.gitignore, .gitattributes  版本管理：_run 运行产物/测试报告样例/缓存不入库；* -text 关闭换行符转换（金标准按字节保存）
```

### 维护/回滚

- 版本管理：项目是 git 仓库（2026-12-21 初始化，分支 `main`；2026-12-24 优化分支 `opt/plan-20261224`）。`.gitattributes` 的 `* -text` 关闭换行符转换（本机全局 `core.autocrlf=true`），`tests/golden` 与 `tests/fixtures` 按字节保存。提交前跑 `python -X utf8 -m unittest discover -s tests -p "test_*.py"`（默认单测不依赖 `_run/`，全新检出也能跑）。`_run/` 与 `测试报告/` 不入库；依赖真实源稿的断言在 `tests/integration_real.py`，显式传源稿路径运行（§27）。
- 原 docx 只读；修订稿写为新 `<名>-校审修订.docx`。重跑 `run.py` 可用同 `--out`（会重算问题单/回收/润色/写回），但建议像本次验收一样用新目录或先确认再清空。
- `tests/golden/` 不是普通输出；`--write-deep-baseline` 是显式维护动作，只在评审 diff 后且记 `golden_meta.json` 原因。不要为了过门放宽三检验、伪造统计、改 allow。
- 门禁失败先修根因；数字自动修订不通过三检验就保留为 comment；`verify_report` 失败不得交付 Word。不要删除 `tests/golden`、`references` 或本 skill 内规则。

## 9. 2026-12-19 代码审查优化

依据一次独立代码审查（zcode / glm-5.4，32 条）做了以下修改；`tests/test_fixes.py`（合成数据）与 `tests/test_rework.py` 共 21 项通过，安徽样例全流程回归门禁 PASS。

- **润色自动修复不再误改合法词**：`auto_fix` 只保留无歧义错别字（座落在→坐落在、淘空→掏空）与标点/单位/空格规则；进人/注人/汇人/流人/排人/机率/汉道/湖汉 只进 lint 清单，由两遍改写投票决定。
- **公式库时间换算**：时间类统一以小时为基准（天=24h、年=8766h）；`P=1/T` 的 T 不是“年”时记 skip，不判 fail。
- **三检验同值扫描**：覆盖表头带单位的表格单元格；佐证与残留必须带指标关键词。
- **语义回收器**：识别 `rows`/`results`/`fields` 三类任务书输出；`human_verified` 只对人工文件生效；不做全局下标回落；S5 须两遍一致或仲裁；语义条目 evi 一律 E4（S6 通过且给出处才升级）；解析失败与未识别 schema 记入 `semantic_report.json`；严重度支持 D。
- **事实卡冲突不丢**：定位在表格的冲突降级为批注；冲突数与问题单条数由门禁 `facts_conflicts` 核对。
- **计算命题必须回扫**：`stated` 与输入值回扫不到的不入问题单（`issues_stats.json` 的 `calc_unverified`）。
- **写回护栏接线**：`run.py` 传 `--numeric-guard` 与保护清单；写回后跑 `postapply_check`（包体、双视图、修订段数、批注、书签/公式/域/图片前后一致）；`verify_revisions` 增查表格内容与附加元素计数，并按成品统计实际修订段数。
- **源文档自带修订与批注**：抽取按“接受全部修订”的文本（`meta.text_view=accept`），这些段不写新修订；批注计数以源文档原有条数为基准。写回独立终检 `postapply_check` 同一口径（要给 `--src`）：修订段 = 计划段 ∪ 源文件自带段、批注 = 计划数 + 自带数，逐一对应、不少不多；自带的那些写回后必须原样不动（两个视图、每处 `w:ins/w:del`、每条批注的作者/时间/正文都与源文件比），少了、被改了都判失败。
- **无标题样式文档**：全文没有标题样式时按编号模式识别标题（1 / 1.1 / 1.1.1 / 第一章）。
- **门禁可信度**：旧报告在重跑时先清掉；任务书缺失或生成失败即失败；artifacts 豁免来源显式列出；旧 42 条按（要求编号+引文）逐条比对并列出改挂；依据批注必填。
- **S5/S6 证据包**：新增 `scripts/issues/build_s5_packets.py`、`build_s5_arbitration.py`、`build_s6_packets.py`。复核与查证改为“脚本预打包定位处原文 → 模型只看证据包判定”，避免逐条回查 `doc.json`（128 条候选实测 40 多分钟无输出）。流程见 SKILL.md「语义阶段怎么跑」。
- **其他**：`.doc` 转换输出到运行目录；包推荐读 `word/document.xml`；报告中的硬编码数字改为动态；4 个遗留脚本恢复可导入；`scripts/polish/lint_paragraphs.py` 改为复用 `scripts/evidence` 的同一份规则表。

暂缓（会改动安徽金标准，需重冻结后再做）：fast 切片字节上限、表题回看距离、有效数字修约建议、事实卡身份层正则。

## 10. 2026-12-19 两份报告实测后的修改

两份真实报告各跑了一遍全流程：溪山水库改造提升评估报告（水库类，`_run/xishan`）与瓦埠湖排涝站规划报告（排涝类，`_run/wabu-pi`，由 pi 独立按文档操作，汇报见该目录的 `测试汇报_wabu-pi.md`）。据此修改：

- **证据包不再截掉引文**：表格证据始终带表头和引文所在行前后各 6 行，每格上限 60→240 字且引文所在格不截断；引文落在可见范围之外的候选标 `quote_outside_evidence`（多格拼接、跨行），复核者必须读完整表。瓦埠湖实测 22 条表格候选里 9 条的引文不在可见范围，其中一条据残表被误判为 drop。
- **S6 证据包带被引用的原文**：`build_s6_packets.py` 把问题陈述里按段落号、表格号、表号引用到的原文一并打包（`cited`），并支持 `--min-confidence`、`--only-keys`。查证者从“逐条回查 doc.json”变成“只读一个文件”。
- **降级裁决生效**：回收器从复核/仲裁记录读取 `new_sev` 和 `restated_detail`（此前误从候选读取，候选里没有，降级条目带着原来偏重的陈述进批注，C 级被机械降成 D）。`keep` 时采纳较低严重度，不采纳上调。
- **跨定位同源去重（从严）**：自动规则只在高置信时判同源——一方陈述引用了另一方的定位，且两份陈述的数值集合重合度 ≥0.6（节号、年份、概数不算特征数值）。首版规则只要求“引用了对方定位＋共有数值”，溪山实测把 128 条里的 25 条误判成重复（同一节里互相引用的不同问题、同一张表里不同金额行引出的不同问题），而误伤一条等于悄悄丢掉一条真问题，所以收紧。其余重复由复核/查证者在 S5/S6 条目里写 `duplicate_of` 指明，回收器记入 `suggestions.json` 并留痕（瓦埠湖征地补偿 926.16 对 6060.94 万元在两处各成一条，即属此类）。
- **Markdown 报告第四节按来源逐条列出**：此前只列事实卡和计算复核两段，还打印“本次无旧 42 条问题”，与 `issues.json` 自相矛盾。
- **`issues_stats.json` 随语义回收刷新**。
- **装机规则句式放宽**：先定位“单机…kW”再向前取紧邻的台数，认“布置/设/安装/选用 6 台”“单机装机功率”。瓦埠湖 11 条检查由 3 通过/8 跳过变为 8 通过/3 跳过；安徽 43 条输出不变。
- **S6 能更正而非只能否决**：陈述只是节号、段落号写错而实质成立的，查证者给 `restated_detail` 并判通过，回收器用它取代原陈述；主审人可用 `S6-manual-*.json` 覆盖 S6 的否决（溪山实测：32 条里 3 条只因节号写错被拒，其中一条没有别的候选覆盖）。回收报告新增 S6 汇总，“全部通过且零出处”时告警（瓦埠湖实测 148 条全过、零出处，等于空转）。
- **未加样式的紧连编号节标题**：抽取器此前只在全文没有标题样式时按“编号＋空格”识别标题；“3.5溢洪道工程地质条件”“1.4.2水文气象情报站网”这类编号与标题紧连的节标题被当成正文，其后所有段落的 `section` 停在上一节。现在按“形态像标题＋编号与已识别标题衔接（父级已出现或同层连号）”识别，编号后紧跟量词或单位的不算。溪山标题 63→86、131 个段落的章节归属更正；安徽与瓦埠湖不变。
- **任务书与文档**：提示模板里的输入路径由不存在的 `run/…` 改为 `<out>/…`；`tasks/README.md` 与 `tasks/out/README.md` 写明文件命名口径（两遍须两个文件、仲裁与 S6 的文件名）；SKILL.md 补充证据包流程与并发上限。

`tests/test_fixes.py` 新增 10 项（降级与仲裁陈述、同源判重规则与复核者指定的重复、长表引文可见、S6 更正与人工覆盖、紧连编号节标题），安徽样例全流程回归门禁 PASS、无回退。

**两份报告的实测结果（修改后）**

| | 溪山水库改造提升评估报告（水库类） | 瓦埠湖排涝站规划报告（排涝类，pi 独立操作） |
|---|---|---|
| 规模 | 529 段 / 20 表 | 1133 段 / 37 表 |
| 确定性层 | 事实卡 23 张（12 张排涝字段未提及）、冲突 0；计算复核 0 条；直出 1 条 | 事实卡冲突 0；计算复核 11 条（修改前 3 通过/8 跳过，修改后 8 通过/3 跳过）；直出 7 条 |
| S4 候选 | 128 条 | 157 条 |
| S5 两遍 | 一致 100、不一致 28；仲裁 12 保留/8 降级/8 删除 | 一致 143、不一致 14；仲裁 3/8/3 |
| S6 查证 | 109 条：通过 106、不通过 3，给出处 98 | 148 条全判通过、零出处（空转，现已告警） |
| 最终问题单（阈值 0.70） | 74 条 = 1 + 73 语义（A 3 / B 37 / C 33；E3 63 / E2 5 / E4 5） | 138 条 = 7 + 131 语义（A 1 / B 64 / C 65 / D 1；全部 E4） |
| 阈值 0.60 | 另增 28 条（27 条 C、1 条 B），均过两遍复核与 S6 | — |
| 写回 | 批注 105 条（含源文档自带 31 条），数字改动 0 | 批注 139 条（含源文档自带 1 条），数字改动 0 |

瓦埠湖用修改后的代码在原有 S4/S5/S6 产出上重新回收（`_run/wabu-opt`）：136 条 = 7 + 129 语义——2 条被判为同源重复（特征水位 18.13/18.29/17.9 m、建筑物底板高程，各是同一矛盾的两端，核对属实）；计算复核变为 8 通过/3 跳过；回收报告出现“S6 148 条全部通过、零出处”的空转告警。

溪山的 3 条 A 级：现状条件下两套泄流曲线（表 4.3.1 与表 5.4.1）相差约 2.1 倍并分别用于调洪和水面线；工程特性表“本次改造后”一列填的是现状成果；由设计暴雨推设计洪水却未率定产汇流参数（强条对照）。

**成本**：溪山的两遍复核、仲裁与查证合计约 20 个子代理任务；每个 14–16 条的批次用时 10–17 分钟、消耗 140 万–320 万 token（模型推理档位高）。提出候选便宜、复核与查证贵，且强模型的查证明显慢于 pi 用 deepseek-flash 做的复核（157 条 5–6 分钟）。两次运行时内存耗尽都发生在 15 个以上、以及 4 个高负载子代理并发时。

**并发上限**：实测时 15 个以上子代理同时在跑，运行时内存耗尽，后台任务全部中断且没写出结果。同时运行的子代理不要超过 4 个，并要求增量写盘。

**当时暂缓的四项待定事项**（原担心会改动安徽金标准）此后由 zcode 自行决定并落实，见 §11；结论是安徽金标准没有被改动，也不需要重冻结。

## 11. 2026-12-19 四项待定事项的决定与落实

用户授权 zcode 自行决定。四项都做了，其中两项的做法按实测证据改了方向，没有照原先的设想走。

### 11.1 事实卡：绑定具名对象，而不是放宽作用域

- 原设想是把“近/约/万km²”加进正则，再重冻结安徽金标准。评审时发现两个问题：其一，“治理面积6万km2”是省级规划尺度（“重点治理淮南两湖区等17个二级涝区”），与“本次治理面积 781km²”不是一个口径，并进去只会造出假冲突——**“万km²”不并入**；其二，瓦埠湖抽不到的真正原因不是写法，而是作用域写死了安徽样例的“两湖”。
- 第一次尝试把“涝区”加进耕地面积的作用域，安徽多抽到 6 处，全是子对象：瓦埠湖区 75.9 万亩、寿西湖排片 17.8 万亩、沿淮排片 1.8 万亩、“22m 水位以下”23.4 万亩、圩堤保护约 3.32 万亩。这张卡从“127 万亩占多数”退化成“8 种取值各执一词”，真信号被淹没。**事实卡必须绑定具名对象，泛词不行。**
- 落实：作用域里的“两湖”改成占位符 `{area}`，由 `run.py --area` 给出（默认仍是“两湖”）；“近/约/约为/大约”的取值标 `approx`，只当证据、不作为改数依据，全部是约数的卡标 `approx_only`；匹配点前紧邻窗口内出现“以下/其中/圩内”等分项标记的不计入（`near_exclude`）；“保护耕地”用否定回顾排除。
- 结果：安徽 23 张卡、43 条计算逐项不变，门禁 9 项 PASS，**金标准没有改动、不需要重冻结**；4 条数字修订候选（100→127、0.33→0.24、0.88→1.66、1280→1260）仍全部降级为批注。瓦埠湖加 `--area 瓦埠湖` 后：治理面积 182.6km² 两处一致、耕地面积约 60 万亩四处一致、人口 15.89 万——原来这三张卡整张抽不到。

### 11.2 低置信补充建议：单列，不并入

置信度低于阈值（默认 0.70）、但去重、S5 两遍一致（或经仲裁）、S6 查证都通过的候选，写 `supplements.json`，报告“四·补”单列；主清单与 Word 批注仍按阈值。溪山主清单 74 条不变，另有 28 条补充建议（27 条 E3、1 条 E4；C 27、B 1）；瓦埠湖 136 条不变，另有 17 条。没过复核的低置信候选保留真实状态，不再笼统记 `low_confidence`。

过程中修掉一个自身引入的缺陷：低置信候选先成为补充建议后，会把后到的、够得上主清单的同源候选吸收掉——溪山实测里置信 0.85、人工复核过的“由于……未发生重大变化”那条被一条 0.62 的候选顶掉了。现在反过来：补充建议给主清单候选让位，并在 `suggestions.json` 记 `duplicate` 留痕。

### 11.3 待复核计算命题：让跨段计算关系成为必经环节

两份报告实测里，确定性计算复核几乎没出力，因为它只认同一句里的输入。现在流水线第 4 步自动跑 `scripts/calc/pending_props.py`：把“句内缺输入”而跳过的关系做成半成品命题——本句已有的量、公式还缺什么、全文里可能补上的候选（排序：同段还有同关系的量 > 同对象 > 同章 > 段落距离），写 `calc/pending_propositions.json`；没有 fail 但有待复核命题时也生成 `S4-calc` 任务书。复核者核实同对象同口径后把命题写进 `tasks/out/S4-calc*.json`，重跑时先并入 `calc_propositions.json` 交 formula_lib 复算。

- 瓦埠湖：3 条待复核命题（11 处保庄圩模数 0.51～1.13、生产圩 0.3～1、总装机 25200kW）。以复核者身份走了一遍：7 条命题被回收复算，计算复核 11→18 条；其中模数那条补出了实数——8 处保庄圩 82.05/104.04=0.79、九里保庄圩 1.01、唐山保庄圩 1.00，都落在文中区间内；城南防洪圈圩 3.2×17.80=56.96 对 57.7。第 3 条（总装机）确认已由 P0768 的句内规则覆盖，记入 `unresolved`。
- 顺手修了 evaluator 的一个缺陷：命题默认容差只看文中值末位，没把输入的取整误差传进去，3.2×17.8=56.96 对 57.7 会被判成“不通过”，而 3.2 正是 57.7/17.8 取一位小数的结果。现在取“文中值末位 ±1”与“各带小数输入按末位半个单位扰动的结果摆动”的较大者，标 `tolerance_source=输入取整`；整数输入不放宽，真差 3.7 的仍然不通过。
- 安徽：17 条待复核命题已列在 `S4-calc` 任务书里，未处理（安徽验收不带语义阶段，不要求处理）。
- **没有设成门禁硬卡**：快速档不带语义阶段，硬卡要么误伤、要么沦为名义检查。未处理数量写在报告“三、计算复核”与任务书里。

### 11.4 水库检查包一期：只有事实卡，没有公式

`packages/reservoir/`：16 张卡。12 张特征参数（集雨面积、总库容、正常/死/汛限/设计/校核洪水位、坝顶高程、最大坝高、溢洪道堰顶高程、设计/实际灌溉面积）做冲突判定、只批注，并排除历史阶段值（原设计/原校核/初步设计）与要求值（“设计所需坝顶高程”）；洪峰流量、洪水标准、多年平均径流量只罗列——溪山报告里同一指标有原设计（设计洪峰 45.2、设计洪水位 61.62）与本次复核（48.3、61.66）两套值，报告自己写明“设计洪水成果发生明显变化”，这不是矛盾。文件名含水库/大坝，或正文“水库”≥15 次且不少于“排涝”的两倍时自动推荐；安徽与瓦埠湖都不触发。

溪山实测：12 张特征参数 11 张有值且全部跨章一致；“汛限水位”未提及，与 S4 发现的“汛限水位通篇未给数值”互相印证。没有做公式：库容曲线内插、调洪演算、坝顶超高的输入分散在表格与多段之间，确定性规则做不可靠，交给待复核命题与 S4。

### 11.5 回归

单测 46 项通过（`tests/test_postreview.py` 新增 16 项：补充建议的分流与让位、事实卡对象名/约数/子口径、待复核命题的取值与排序、容差计入输入取整、水库包排除规则）。安徽全流程门禁 9 项 PASS、243 条不变；瓦埠湖 136 条、溪山 74 条，门禁均 PASS。

### 11.6 2026-12-21 七星水库实测修正：水库事实卡对象绑定与集雨面积写法

用《0七星水库放空评估报告（审定稿）.docx》（417 段/41 表，正文为军潭扩容引水改造工程对七星、条铺、军潭、黄家潭四座梯级电站的影响分析）跑通全流程（含 S8 速审档）时暴露两个水库包的缺陷：

1. **多水库取值被池成假冲突**：`packages/reservoir/fact_fields.json` 之前不按对象过滤，七星 9993、条铺 429、军潭 4627 三座水库的「总库容」被抽进同一张卡判成 `conflict_tie`，正常蓄水位、死水位同理，产出一期 I0003～I0005 三条假阳性问题（速审读者 L01 也独立指出这三个值分属不同水库）。
2. **集雨面积 0 命中**：规则只认字面“集雨面积”，报告写的是“坝址控制流域面积219km2”“坝址以上流域面积285.6km2”“坝址以上控制流域面积350km2”。

落实：
- 水库包 16 张卡全部加 `object_bind: true`。`facts.py` 按段落/章节主语把取值归属到 `--area` 指定的对象：段落里先点名 `{area}` 就归它、先点名别的 `X水库/X水电站` 就不是；段落没点名时看 section 路径（如“水库调度规程 / 七星水库 / 防洪调度”）。`--area` 不在正文里出现时不过滤——xishan 等单水库报告没传 `--area`（默认“两湖”）的旧行为不变。`run.py` 选水库包且 `--area` 仍为默认“两湖”时打印提示。**（2026-12-24 起改为逐个取值判归属，上段“段落先点名就整段归它”与“`--area` 没出现就不过滤”已作废；现状见 §30。）**
- 集雨面积别名/正则覆盖“集雨面积/集水面积/控制流域面积/控制集水面积/坝址（以上）流域面积”，**不匹配**孤立的“流域面积”（十五都港流域面积 376km2 是流域尺度）与“省境流域面积”；设计/校核洪水位允许“（P=1%）/（P=0.2%）”括号写法。
- 实测（`_run/qixing-test`，`--area 七星水库`）：水库特征参数 6/12 张有值（集雨面积 219×1、总库容 9993×1、正常蓄水位 339.50×3 一致、死水位 310×1、设计洪水位 339.8×1、校核洪水位 340.72×1），冲突 0 个；一期问题 5→2 条（只剩两条 legacy 编号问题），门禁 PASS。
- 测试：`tests/test_postreview.py` 新增 `ReservoirObjectScopeTests` 4 项（多水库不混池且 section 归属、换 `--area` 跟随对象、`--area` 不在正文时保留旧不过滤行为、集雨面积别名）；全量单测 96 项通过。

## 12. 溪山试点（S8 开放审查层）结论（2026-12-19 首跑，12-20 补跑见 §12.7）

**流程跑通了。** 规划（1 条主审查人线，23 步）→ 发线 3 条 → 调查 21 条发现 → 引文核对/预聚类/发号 → 按章 5 包复核 → 三态 + 并入 + 两轴定级 → 深度档第二复核者 4 包 8 票 → 全收口（保留 19）→ 两遍重合度 → 重跑报告，报告“七·补”S8 章节生成，门禁 PASS，单测 59 项 OK（收尾核对时新增 1 项）。运行目录 `_run/xishan`，writeback 全程关闭（S8 发现只进报告、不写回 docx）。

### 12.1 两个零成本判定（首次拿到实跑数值）

- **与一期重复率 0.421**（8/19 条保留发现与一期问题单同一问题，`dup_of_phase1` 非空）：低于但接近“过半就不上标准档”的线（再多一条重复就是 9/19）。一期 74 条清单之外确有新问题面——11 条新增发现里 5 条定 A/B（A 1、B 4），多为“改造后成果缺失/无出处”类。（这是第一波单独的口径；第二三波补跑后全量为 0.477，见 §12.7。）
- **两遍重合度 1.0，但这个数偏宽**（L02 原样重发为 L04：第一遍 11 条、第二遍 8 条按定位相交全部配得上，明细 `open/two_pass-L02.json`）。同一任务书、两个互不知情的调查员，注意力落在同一批段落和表上；但发现并不是同一批。逐条对读：第一遍 11 条里 7 条在第二遍有对应（特性表“改造后”列是现状值、改造后成果缺失、17.5 对 15.7、投资口径、超高缺口无对应措施、爬高中间量、工况只算两种），4 条没有再次找到（组合方案缺失、风速取 1.5 倍、汛限水位无数值、引水建筑物两行），第二遍另有 1 条第一遍没有的（现状净宽两个口径）。核心问题两遍都抓到了，细节类的不稳。

### 12.2 三态与第二复核者

- 第一轮复核 21 条：**推翻 0、削弱 2（O0002、O0015，已按 restated 更正）、未推翻 19**；2 条与包内另一条同问题并入（O0004/O0005 → O0003）。收口后 19 条保留（A 级 2、B 级 11、C 级 6），全部标“待人工判断”。
- 第二独立复核者（高后果）：8 票 **0 推翻、2 削弱（O0002、O0015）、6 未推翻**。O0002 的第二票生效：第一票未推翻，第二票说重了，取它更窄的陈述、把握由强降为中，等级 A→B；O0015 第一票已削过，第二票的削弱只算支持（两票削的是同一句原陈述，不重复降级）。主持脚本原本只认推翻、把第二票的削弱当“支持”丢掉，收尾核对时发现并修正（`test_second_reviewer_weakened_applies_once`）。没有一条被推翻——调查员的引文已过脚本逐字核对，复核者实际能攻的只有口径与“缺失类是否真缺”；0 推翻究竟是证据过硬还是复核强度不足，一次试点定不了，留待下个报告观察。（第二三波补跑推翻了这个观察：21+230 条发现的第一、二票合计推翻 6 条，见 §12.7。）

### 12.3 保留发现举例（主会话抽检 6 条，全部对原文坐实）

- **O0003（A）**：特性表“本次改造后”列除堰顶净宽 18.0m 外，洪水位 62.09/61.66、下泄 15.7/33.4、总库容 383、坝顶 63 全是现状 13.0m 净宽的复核值；全文无 18.0m 泄流曲线与调洪成果，“使坝顶超高满足规范要求”无数据支撑。
- **O0006（B）**：用报告自身数据量化超高缺口 0.38/0.12m（表 4.3.4：所需 63.38/63.12 对现状 63.00，“不满足”），并复算 18.0m 净宽在 61.285m 上限水位的泄流能力远小于设计洪峰 48.3m³/s——扩宽方案补不上缺口。
- **O0013（C）**：“汛限水位”全文仅 3 处且全部出现在“设计规模未发生重大变化”的套话里，通篇无数值。
- **O0016（C）**：校核标准取 1000 年一遇（300→1000），但 SL 252 的 4 级建筑物洪水标准范围全文未给，“取规范下限/上限”无从核验。
- **O0017（B）**：4.1.7 从“产流分区均为Ⅴ区”直接跳到“经计算 48.3m³/s”，推理公式法的产汇流参数（m、n、τ）全文无取值、无率定验证。

### 12.4 成本（工具调用步数，`open/trace.jsonl`）

按 `open/trace.jsonl` 逐条计数：规划 23；调查线 L01 23（预算用尽，未查完）、L02 21、L03 19、L04 12（两遍重合度重发），合计 75；复核 5 包 24+25+16+10+7 = 82（含两个中途退出的子代理退出前已发出的调用）；第二复核者 4 包 24+6+6+6 = 42；主会话核对 57、抽检 14。合计 294 次 doctools 调用。子代理模型开销未逐项统计（参考量级：规划约 111 万 token、单条调查线 64–85 万——这是第二波不跑的直接原因）。（第二三波补跑后的全量步数与 token 量级见 §12.7。）

### 12.5 内存不足的教训与对策

上一会话运行时连续 4 次内存不足退出；本会话 b02 复核子代理又静默死亡 23 分钟（运行时进程退出，无任何通知）。对策已固化：**主会话不整读大文件、一次只派一个子代理；子代理先落盘骨架、每 1 条发现/复核就整体重写产出文件（中断不丢已完成条目）；主会话用盯梢循环看产出条数与 `trace.jsonl` 行数，6 分钟无动静判死，只对剩余编号重派**。本会话靠这套纪律零丢失地收完了全部五包与四个第二复核者包（b02 首派死亡后整包重做一次成功）。原因没有查明：出事时机器空闲内存 8 GB、Mira 主进程堆约 200 MB，与系统内存不足对不上，问题在子代理运行时内部；也没有找到记录这个错误的日志。

### 12.6 已知缺口

- L01 预算用尽标“未查完”（已落盘 3 条，不计入“查无实据”）；其残余怀疑留给人工或下一波。（第二波未实跑、排队线未发、写回通道未实测这三条已于 12-20 补跑解决，见 §12.7。）
- 发现均“待人工判断”，未经人工确认前不构成结论。
- 两遍重合度只测了 L02 一条线；脚本口径按定位相交，偏宽（L02 得 1.0，逐条对读约 7/11），量不出“发现是否相同”——方案里的止损条件目前要靠人逐条对读。其他类型的线（全局重点、章节覆盖）是否同样稳定，未验证。
- 复核推翻率：第一波 21 条发现加 8 张第二票零推翻（当时判断“复核强度够不够要看下一个报告”）；第二三波补跑后推翻出现（6 条，见 §12.7），推翻集中在“陈述绝对化、检索词不全”的发现上。

### 12.7 第二波与排队线补跑（2026-12-20，第二批）

**范围与发线。** 第二波规划者（PLAN2，13 步）最终交卷 12 条线；host 发线时按“规划线 + 章节兜底、深度档发 60%”发出 L05–L28 共 24 条（规划线 4 + 章节覆盖 20），规划者继续完善后多出的 8 条经 `--stage launch-queued` 补发为第三波 L29–L45（其中 1 条与已发 L08 同题改写、按同名去重跳过）。第一波 28 条排队线不用再发：3 条主审查人线被规划者更细的线取代（retired→L39/L40/L42）、23 条章节线同名已发（other_wave）、2 条章节已被读过（chapter_read）。全试点 45 条调查线全部收口：44 条有发现、L01 预算用尽“未查完”。

**流程与纪律。** 调查员一次一个起步，连续 3 条零死亡后每次并行 2 个；复核者与第二复核者始终一次一个，共 65 个复核包（W1 5 + W2 37 + W3 28）+ 37 个第二复核者包（W1 4 + W2 18 + W3 15）全部由独立子代理完成，主会话未代写任何复核结论；产出文件先骨架、每 1–2 条整体重写。

**成本（`open/trace.jsonl` 逐条计数）。** 调查（host 口径，`open/summary.json`）：第一波 L01–L03 共 3 线 63 步（另重发线 L04 12 步）、第二波 L05–L28 共 24 线 341 步、第三波 L29–L45 共 17 线 241 步，合计 45 线 657 步；规划者 PLAN2 13 步。复核 65 包 926 步、第二复核者 37 包 502 步、主会话抽检 14 步。`open/trace.jsonl` 共 2283 行，其中工具调用 2205 次（规划 36、调查 658、复核 926、第二复核 502、主会话核对与抽检 83）；第一批收尾时是 294 次。子代理 token 只有量级估计（规划约 76 万、单条调查线 30–125 万、单个复核包 20–130 万），没有逐项统计。

**结果。** 发现 251 条（第一波 21 + 补跑 230）。三态：未推翻 218、削弱 27、推翻 4（第一票）＋2（第二票）；8 条与包内另一条同问题并入。**保留 237 条**，等级 A 53／B 98／C 84／D 2；后果 高 69／中 124／低 44，把握 强 169／中 59／弱 9（并入前的 245 条是高 73／中 127／低 45）；全部标“待人工判断”，writeback 保持关闭（只进报告“七·补”，问题单仍 74 条）。

- **与一期重复率 0.477**（第一波 0.421 → 全量 0.477）：仍低于“过半就不上标准档”的线，但追深线与兜底读者确有相当比例落在一期已覆盖的问题面上。
- **推翻 6 条，全部带逐字反证（rebuttal）**。第一票 4 条：O0053（“集雨面积多在 3km² 以下”的量化限定词容纳 4.0km²，不构成矛盾）、O0065（调查员漏检 1.4.3 的“③生态用水调度”段）、O0101（把顺水流方向的“堰长 13m”误当横向总宽做几何对账）、O0246（只检索“启闭机”、漏掉“启闭设备／金属结构”，结论与投资其实都有落点）。第二票 2 条：O0029（第二票用报告自身附录 2/3 曲线按瞬态法独立复算，精确复现 62.09m／33.4m³/s 与超高差 0.12m，推翻“无法复算”——真问题降格为表 4.3.3 洪峰列标注口径瑕疵）、O0208（按 SL 252-2017 的 4 级建筑物洪水标准范围核对，“原标准取规范下限”自洽，推翻原推断）。每次推翻后复核者均换词补查确认无漏；削弱 27 条均给 restated 更正。
- **第二复核者的价值得到实证**：33 包 75 张第二票里推翻 2、削弱 6、未推翻 67；O0029 是全试点分量最重的一次纠偏——第一票只做了检索词补查、没有数值复算，第二票用报告自己的曲线把调洪过程算了一遍。深度档“高后果必须再投一票”的设计值得保留。

**主会话抽检（doctools 直读原文，4 条全部坐实）。**
- P0056“水库对下游无防洪任务” vs P0064/P0438“承担……区域防洪任务”——同一报告正反各说一次（O0238 一族保留）。
- P0038“死水位 50.4m”与 P0045“进口闸门井段底板高程 50.40m”同高：死水位工况下隧洞无水头放水，物理不成立（O0240 保留）。
- 表 4.3.1（T004）61.5/62/62.5/63m 泄量 9.4/29/53.7/82.7 对表 5.4.1（T010）4.57/14.02/25.68/39.47，比值 2.06～2.10，两处均自称“现状条件下的计算成果”（O0022 一族保留）。
- 特性表（T017）“本次改造后”列洪水位 62.09/61.66、下泄 15.7/33.4、库容 383 与表 4.3.3（T006）“本次复核”行逐项相同，同列堰顶净宽却是 18.0m——“改造后”一列实为现状复核值（O0175/O0228 一族保留）。

**稳定性与教训。** 本批 140 个子代理（规划 1、调查 41、复核 65、第二复核 33）零异常死亡（上一批 b02 死亡 1 次）；两次慢启动（L18 首派 9 分钟无产出、W3-b56 首轮 6 分钟无动静）经盯梢循环等待后自行完成，未误判、未重派。一条教训：规划者的盯梢条件“产出 `lines` 非空即完成”偏松——规划者首次落盘 4 条后仍在继续完善，主会话按规格提前收了线，多出的 8 条靠 launch-queued 通道找回；对规划者应盯到子代理进程退出，而不是产出非空。

**补跑后的已知缺口（替代 §12.6 对应条目）。** L01 仍未重跑；两遍重合度仍只测过 L02，第二三波的线没有重发验证；保留发现全部“待人工判断”，未入问题单；6 条推翻在原文错误类（144 条里 3 条）和缺失类（107 条里 3 条）都有，但都出在“陈述绝对化 + 检索词不全”这两类毛病上，复核强度的上限仍未探明。

## 13. 瓦埠湖：S8 第二份样例（标准档）（2026-12-20）

**验收条件达成：S8 标准档在第二份报告上完整跑通一遍**（方案 §15.14 的“两份样例”之二）。运行目录 `_run/wabu-open`（从 `_run/wabu-opt` 复制，一期 136 条问题单 + 17 条补充建议已完成），`open=yes`、`open_tier=standard`，writeback 全程关闭。规划（1 条主审查人线，11 步，交卷 15 条线）→ host 标准档一次发完 28 条线（15 条规划线 + 13 条未被点到的“阅读单元”兜底线，89 个章并成 43 个阅读单元、规划线覆盖了 30 个）→ 调查 28 条全部 outcome=finding（零“查无实据”）→ 218 条发现过引文核对/预聚类/发号 → 按章 36 包复核（每包 ≤10 条）→ 三态 + 并入 + 两轴定级 → 全波收口 → 重跑报告：门禁 PASS，报告“七·补”S8 章节生成，问题单仍 136 条（无 open 来源条目），单测 66 项 OK。

### 13.1 结果

- **发现 218 条**（原文错误 176、缺失 42；后果 高 63／中 93／低 62）。三态（并入前 213 条）：未推翻 191、削弱 22（均给 restated）、**推翻 5（全部带定位 + 逐字反证）**；15 条与包内另一条同问题并入（dup_of_open）。**保留 198 条**（并入后未推翻 179、削弱 19），等级 A 46／B 74／C 77／D 1，全部标“待人工判断”。
- **与一期重复率 0.571**（保留 198 条里 113 条 `dup_of_phase1` 非空；全部 218 条里 127 条）。**新增 85 条**（A 9／B 34／C 41／D 1；后果 高 14／中 44／低 27）。0.571 越过了方案 §15.14“与一期重复率过半就不上标准档”的止损线——这是在一份已做过 136 条深审的报告上再开 S8 的实测信号：新增里仍有 9 条 A、34 条 B，但按止损条件，S8 不进标准档（见 §14）。
- **推翻 5 条（每条都有带定位的反证）**：O0005（L01，“效果表述与表 6.3.9 自身数据不符”——P0476 是重现期分档表述，1954 属 >50 年档、2003 属 20 年档，22.99<23.0 成立，原文自洽）；O0055/O0056（L06，“地质章底板高程系统性偏差”——P0341 所列实为建基面高程，与主体设计明示底板厚逐建筑物精确吻合：拦污闸 13.7−1.5=12.20、箱涵 12.42−0.8=11.62 等，反证 P0514/P0516/P0522/P0571）；O0134（L15，“环评与工程章结论相左”——两章均以“抽排期间未限排”为前提且同处交代停排可消除影响，口径一致）；O0140（L16，“附表清单表号 12.2.3 三表共用”——P1120/P1123 两表自带“附表1/附表2”题注且与表体一致，共题注系提取工具归组伪象）。两处（建基面、工具伪象）说明复核者确实能纠调查员的“想当然”。

### 13.2 主会话抽检（doctools 直读原文，5 条全部坐实）

- **O0001（A）**：P0459“取瓦埠湖最低控制水位17.9m”逐字在原文，同表 T014 网格里“最低内水位 18.00”逐格在表——0.1m 冲突为真。
- **O0105（A）**：P1057“每年的运行管理费为1860万元”、P1091“按固定投资的2%计为1733.68万元”均逐字在原文；calc 复算 2%×98175.28=1963.51，与 1860、1733.68 都对不上——三口径并存、算法不闭合为真。
- **O0107（A）**：T032 表格网格实读 [32416.37, 32416.37, 32416.37, 98175.28]；32416.37×3=97249.11，差 926.17（恰为征地移民补偿口径差）——表内不闭合为真。
- **O0021（B）**：P0079“1954~2024年实测降雨资料”、P0458“长系列（1954年~2020年）排水演算”均逐字在原文，而 T016/P0476 含 2021 年——系列期四种口径并存为真。
- **O0086（A）**：全文检索“水雨情”仅 P0099/P0393 两处（即调度前提自引）、“723.21”仅 T031 一处——调度方案把信息化当前提、概算有投资而正文无内容，为真。

### 13.3 成本（`open/trace.jsonl` 逐条计数）

规划 PLAN 11 步；调查 28 线合计 534 步（预算口径，`open/summary.json`：L01 13／L02 15／L03 19／L04 16／L05 17／L06 17／L07 14／L08 16／L09 17／L10 19／L11 22／L12 21／L13 22／L14 23／L15 19／L16 18／L17 24／L18 20／L19 20／L20 9／L21 17／L22 21／L23 23／L24 19／L25 25／L26 22／L27 22／L28 24）；复核 36 包 893 次（复核不计预算）；主会话核对与抽检 17 次。`open/trace.jsonl` 共 1507 行，其中工具调用 1455 次（规划 11 + 调查 534 + 复核 893 + 主会话 17），另 52 行是各线的起止登记。子代理 token 只有量级估计（规划约 110 万、单条调查线 36–199 万、单个复核包 26–237 万），未逐项统计。

### 13.4 稳定性

本批 66 个子代理（规划 1、调查 28、复核 36 包 37 次派发——b31 重派 1 次）**调查线零死亡**；复核者死亡 1 次（b31 首派被子代理运行时的内容审查中断，退出前无落盘，按纪律整包重派一次成功）。四次 9 分钟盯梢上限到期但 trace 仍在增长（L08、L28、b10、b27），续盯一轮后全部自行完成，未误判、未重派。L03 调查员头 2 步因 Git Bash 反斜杠路径转义空转，其后各线提示统一加了“路径用正斜杠”提醒后未再发生。标准档只有一波、复核者不设第二票，流程确实轻得多：溪山深度档 45 线两波三复核 2283 行 trace，本档 28 线一波双角色 1507 行。

### 13.5 与溪山（深度档）对比与已知缺口

一句话对比：**深度档靠第二波与第二复核者换深度（溪山 251 发现／推翻 6，其中第二复核者 2／重复率 0.477），标准档一波收口换速度（瓦埠湖 218 发现／推翻 5／重复率 0.571）**——两份样例都跑通，推翻都出现且都有反证，复核层在两份不同类型的报告上都起了纠偏作用。已知缺口：两遍重合度在瓦埠湖未测（标准档不强制）；重复率 0.571 越过止损线，按 §15.14 不上标准档（见 §14）；兜底线是“读者”不是“追查者”，13 条兜底线共产出 83 条发现，其中表号/题注类问题被多条线重复命中（靠 dup_of_open 并入收敛）；保留发现全部“待人工判断”，未入问题单。

## 14. S8 进标准档的决定（2026-12-20）：当时不上

> 本节保留 2026-12-20 的决定与原委作历史记录。其中“默认关、默认只进报告”的结论已被 2026-12-22 用户的新决定取代：开放审查和开放写回都默认开，见 §20。

**两份样例都跑通了，但按方案 §15.14 的止损条件，S8 不进标准档，保持 `--open yes` 才开的可选层。** 当天曾按“都做”的指示先把深度模式改成默认开（标准档），安徽 fast 9/9、deep 10/10 回归都过；第二份样例出结果后当天改回，改回后安徽 fast 回归 9/9 PASS、243 条不变、快照基线未动（记在 `tests/golden/anhui/golden_meta.json` 的 `verify_log`）。

### 14.1 两份样例

| | 溪山（深度档，`_run/xishan`） | 瓦埠湖（标准档，`_run/wabu-open`） |
|---|---|---|
| 一期问题单 | 74 条 | 136 条 |
| 调查线 | 45 条（三波 + 1 条重发） | 28 条（15 条规划线 + 13 条兜底单元，一波发完） |
| 发现 | 251 条 | 218 条 |
| 三态 | 未推翻 218、削弱 27、推翻 6 | 未推翻 191、削弱 22、推翻 5 |
| 保留 | 237 条（A 53／B 98／C 84／D 2） | 198 条（A 46／B 74／C 77／D 1） |
| 与一期重复 | 113 条 | 113 条 |
| 新增 | 124 条 | 85 条 |
| **与一期重复率** | **0.477** | **0.571** |
| 第二复核者 | 37 包 75 票：推翻 2、削弱 6 | 不设（标准档） |
| 工具调用 | 2205 次 | 1455 次 |
| 运行异常 | 零死亡 | 复核者死亡 1 次，重派后完成 |

### 14.2 为什么是“不上”

- **止损条件**：方案 §15.14 写的是“与一期重复率过半，或两遍重合度过低，就不上标准档”。溪山 0.477 只差 6 条就过线，瓦埠湖 0.571 直接过线。
- **重复集中在规划者提的线上。** 瓦埠湖 15 条规划线的发现里 62%–77% 与一期重复，13 条自动兜底线只有 41%；溪山各类线在 43%–55% 之间。规划者读过一期问题单摘要，它提的“一期追深”“全局重点”线天然往一期已查出的地方追。想提高新增比例，方向是少让规划者追一期、多留兜底阅读——那是另一轮设计。**2026-12-20 用户定下：这一轮不试，S8 就保持 `--open yes` 才开的可选层**（默认关、默认只进报告、默认标准档，代码里本来就是这样，没有改动）。该口径已于 2026-12-22 改为默认开并默认写回，见 §20。
- **稳定性只量过一条线**，而且脚本口径按定位相交，偏宽（§12.1）。
- **方案 §15.14 的人工抽查（每种策略抽若干条、记录精确率，不设门槛）还没有人做过。** 两份样例里主会话各抽检了 4–5 条，都读原文坐实，但那是模型的自检，不是人工判。

### 14.3 这次留下的

- **功能**（单测 66 项）：档位开关 `--open-tier`；标准档一次发完、深度档第一波只发 60%；兜底线按“阅读单元”发（每个段落只归一个单元，父章和子章不重复读，太小的章并进相邻的章）；排队线补发 `--stage launch-queued`，不发的在原处留去向；每波规划者各用各的预算（`PLAN`、`PLAN2`…）；第二复核者的削弱票生效（第一票没削时取它的更正并降一级把握，两票削同一句原陈述时不重复降级）；原线重发量两遍重合度；写回通道实测通过（§12.6 之前的记录：开启后 11 条入单、8 条挂作补充、Word 批注 105→116，门禁 PASS）。
- **运行教训**（三批共 200 多个子代理换来的，源于 2026-12-22 前的手工调度）：子代理异常退出时主会话不会被唤醒，当年只能在前台用等待循环盯着（6 分钟没有工具调用就当它死了，只重派没完成的部分）；现在改走 §19.2 的派单板，完成靠通知/`next` 收卷、`wait` 只在没有通知时兜底。每个子代理先写骨架、每完成 1 条就整体重写产出文件；复核包一次最多 5–10 条；内存不足的原因始终没查明（出事时机器空闲内存 8 GB）。
- **修掉的三处写回缺陷（与 S8 无关）**：① 全新目录用 `--polish yes` 跑安徽，写回终检失败——计划 57 处修订只写入 44 处、接受视图 13 段不一致。原因是润色收口对“含公式或上下标的保护段”仍做了体例改动并留在计划里，而写回脚本对保护段一律不写修订，两边脱节。现在修订计划并入润色结果时按保护清单过滤并留痕（`build_rewrites_report.json` 的 `polish.skipped.protected`）。修后安徽全新目录 `--polish yes` 和 `_run/anhui-rework`（fast + polish yes）都跑通：写入 44 处、计划 44 处、接受与拒绝视图零不一致、门禁 9/9。② 写回独立终检的一处误判：产出没有批注部件时期望 0 条却记成 −1。③ 独立终检没扣源文件自带的修订与批注（2026-12-20 测耗时时发现）：瓦埠湖（自带 2 段修订、1 条批注）、溪山（自带 16 段修订、31 条批注）在全新目录用 `--polish yes` 跑，`postapply_check` 报“修订 45 段、期望 43”“期望 flag 0 条、产出批注 1 条”，流水线在 6/8 中断——安徽样例没有自带修订，所以 ① 修完只验到了“保护段”那一种成因。现在给了 `--src` 就从源文件里认出自带的修订段与批注：修订段 = 计划 ∪ 自带、批注 = 计划数 + 自带数，逐一对应、不少不多；自带的那些写回后必须原样不动（两个视图、每处 `w:ins/w:del`、每条批注的作者/时间/正文都与源文件比）。这比原来更严：旧插入被接受、旧插入的文字被改、批注被删或被改写，现在都会判失败（单测 `PostapplyPreExistingTests` 5 项）。修后两份样例全新目录 deep + `--polish yes` 都跑通（各 21–22 秒，门禁 PASS），安徽回归门禁 9/9、基线未动。没给 `--src` 时分不出哪些是自带的，照旧判失败并提示补 `--src`。

### 14.4 现在怎么用

```
python -X utf8 scripts/run.py "<docx>" --out <out>                       # 2026-12-22 起默认开开放审查，交互启动时选档（100 页速审档约 1 小时，见 §17、§20）
python -X utf8 scripts/run.py "<docx>" --out <out> --open-tier full       # 完整档（本节到 §15 的那一套，约 8 小时）
python -X utf8 scripts/run.py "<docx>" --out <out> --open-tier deep       # 深度档：第二波 + 高后果第二复核者
```

任务书出来后由主会话按 `SKILL.md`“开放审查层（S8）怎么跑”派子代理；2026-12-22 起开放审查默认开，交互启动时必须选档（1 速审 / 2 完整 / 3 深度，回车速审；非交互或 `--yes` 未指定时回退速审档），过了复核的发现默认入单并写 Word 批注（`--open-writeback no` 只进报告，`--open no` 整层关闭）。本节成文时的默认档是标准档，2026-12-21 起换为速审档，标准档改叫完整档、要 `--open-tier full`；2026-12-22 起交互启动时由用户选档（§20）。这一节成文时保留的发现一律是“待人工判断”——该做法已作废，由 §15 的定论环节取代；§12、§13 里“全部标待人工判断”的记述是当时的状态。

## 15. 定论环节：开放发现不再整批“待人工判断”（2026-12-20）

**起因。** §14 的两份样例收口后保留 435 条（溪山 237、瓦埠湖 198），全部标“待人工判断”；瓦埠湖 172 条、溪山 129 条的建议开头是“请核实”。Skill 查到一半的东西又整批推回给读者，四百多项判断全让人做。

**做法。** 复核收口后加一个**定论**环节（方案 §15.17，`s8_host.py --stage dispose`）：没推翻的发现按章分成定论包（每包 ≤10 条），每个包派一名定论者回原文，先把同一个问题的几条并成一条，再给每条一个结局——

- **直接改**：改法由报告自身唯一确定（错别字、漏单位、表号条款号引错、前后不一且报告里有能分主次的依据），给逐字的 `before→after` 和依据；
- **需补充**：缺什么已确定、内容只有作者能写，写明补什么、补在哪；
- **需核实**：哪个对取决于报告之外的资料，写明核实什么、去哪核实、为什么报告内定不了、核实后怎么改；
- **不成立**：回原文发现站不住，带定位和逐字反证。

脚本逐条把关（必要条件，不是充分条件）：原文片段在该段或该表格单元里逐字且只出现一次；改法新引入的数值在报告别处有同值（表号图号条款号要连字样一起找，章节号不能给表号作证）；陈述带“疑似/可能/请核实”的不算定论；A 级发现改数字又带连锁修正的退为需核实；一条改法有多处时有一处没过核对整套退为需核实。不过关的不判失败，退成“需核实”并写明原因。**数字只给结论和改法，不自动改**——自动改数字仍只走一期的三检验，快照基线没有动。各包收齐后由**终审归并**把跨包重复定论的同一个问题再并一轮；处置不同的不并，只在报告里互相标“同一处另见”。报告“七·补”改成直接改／需补充／需核实三张表，没有“待人工判断”这一栏了。

### 15.1 两份样例的结果

| | 溪山（深度档，`_run/xishan`） | 瓦埠湖（标准档，`_run/wabu-open`） |
|---|---|---|
| 定论包 | 24 包 | 20 包 |
| 保留的发现 | 237 条 | 198 条 |
| 定论者认定不成立 | 0 | 2（附表表号“重复”是提取假象） |
| 并入同一问题（包内 + 终审归并） | 58 + 54 | 50 + 10 |
| **归并后的问题数** | **125** | **136** |
| 直接改 | 31（A 4／B 9／C 18；逐字改法 73 处，其中改数字 31 处） | 53（A 10／B 14／C 29；逐字改法 95 处，其中改数字 34 处） |
| 需补充 | 59 | 38 |
| 需核实 | 35 | 45 |
| 未定论 | 0 | 0 |
| 同一处、处置不同的对照 | 42 对 | 12 对 |
| 抽查改判 | 11 | 2 |
| 定论环节工具调用 | 487 步（每包多在 14–25 步） | 405 步（每包 10–25 步） |

两份报告里“待人工判断”出现 0 次。需核实的条目都带了核实什么、去哪核实、为什么报告内定不了（溪山 35 条、瓦埠湖 45 条全部有“核实后怎么改”）；需补充的条目都带了补什么、补在哪。

### 15.2 抽查：脚本的核对是必要条件，定论入库后还要回原文看“直接改”

定论是模型下的结论。“直接改”是读者会照着动手的那一栏，所以两份样例的这一栏全部由主会话逐条回原文核过（模型自检，不是人工判）：

- **瓦埠湖 59 条**：56 条成立。1 条整套改法缺一处——表号重号的 5 处顺延里，顺延出来的新号“表6.3.10”没有同值，脚本原先把这一处摘掉、剩下 4 处照算直接改，照用会造成新的重号；补上定论者在依据里已经写明的 `why_new` 恢复整套，并把规则改成“一处不过、整套退”。1 条改判需核实（往五处引用里补注“（征求意见稿）”取决于规划有没有批复，是报告之外的事实）。另有 1 条（挪表题写成了改动说明）是试跑时就由脚本退成需补充的。
- **溪山 46 条**：37 条成立，9 条改判。退为需核实 5 条：转弯角“62.30。”补成“62.30°”（也可能是 62°30′）；ε 的定义去掉“闸墩”（前提“没有闸墩”与 P0138“堰顶设 6 个闸墩”对不上）；视频台数“4～6 台”是区间不是定值；方案一投资 545.15 万元是两个科目相加的新合计；10.1 结论里补“增大 31.7%”是推算值。退为需补充 3 条：汛限水位 61.00m（两条，都是以“无闸控制、堰顶与正常蓄水位齐平”推出来的，报告里没有写下这句话——按口径，工程常识只能用来提问）；往 8.2.3 整句增写一项措施。删掉一处没把握的改法 1 条（渗流量现状“人工目测”，与 5.3 现场查看渗流现象并不矛盾）。
- **归并之后又处理两处**：溪山有一处独立的改法（表 6.2.1“更新自动雨量站”应为“增设”）随整条被并进了另一条，拆回来单独成条；一条需补充里的规范参考值，两位定论者凭记忆给的数不一致（4 级校核洪水标准 1000～300 与 1000～500 年一遇），主条里补上“以条文原文为准”的提示。

改判用 `--stage audit --line <编号> --note '<改判后的定论>'` 做：原定论留在 `prev` 里，报告里标“抽查改判”并写明理由，重收时不会被原产出冲掉。另外抽读了瓦埠湖 10 条需核实、5 条需补充，核实什么、去哪核实、核实后怎么改都写得具体（例：东淝闸泄流能力曲线 7 格下降——去水工专业的计算书核对；吴岗两站耕地交叉相反——三种改法各自怎么改）。

### 15.3 放量中修掉的毛病

1. 归并任务书拿收卷前的名单出，146 条主条只列了 89 条 → 用收卷之后的主条出。
2. 归并者把“一条能直接改、一条需核实”的也并了，改法从“直接改”里消失 → 处置不同的不并，列成对照。
3. 子代理中途被限额打断，留下骨架 `{"merges": []}`，再跑一次就会被当成“确实没有重复” → 产出必须带 `n`（过了多少条），等于清单条数才收。
4. 顺延出来的“表4.1.1”被章节号“4.1.1 河流水系”当成了同值 → 表号图号条款号的同值要连字样一起找。
5. 一套改法里有一处没过核对，脚本只摘那一处 → 整套退为需核实，建议改法整套留着。
6. 标题去掉制表符、编号后补空格这类只动空白的改法被当成“改动为空”退掉（两份样例各一条）→ 算有效改法。
7. A 级连锁退为需核实之后，“核实什么”里写的是流水线口吻 → 改成给作者看的话（建议改法 + 改后还要做什么）。
8. 定论者反馈后写进任务书的：`read` 区间夹着表题段会整表重打；calc 默认容差 ±0.1 要按列的精度自己看；表号表题元数据可能是提取挂错的；别包的条目不要并（两边互相并会成环）；`fix` 的依据必须是报告自己写下的话。

### 15.4 成本

每包 0.5–4M tokens、通常 7–20 分钟；每份样例的定论环节合计约 2000–3000 万 tokens，归并 50–260 万。定论一共派了 45 个子代理（瓦埠湖 20、溪山 24、重派 1），中途被 5 小时用量上限打断过 4 个，重派后都从头做完了（骨架先落盘、交齐才收，打断不会留下半成品入库）。

### 15.5 已知局限

- **脚本的核对是必要条件。** A 级连锁只认 `why_new` 和 `need` 两个信号，B 级及以下的连锁靠定论者自觉（溪山 O0212 就是漏网、靠抽查拦下的）；定性措辞的改写脚本不核对；中文数字（五省→四省）不触发同值核对。
- **凭模型记忆写的东西脚本核对不了**：需补充里的规范参考数值（上面 4 级校核洪水标准就是两位定论者说法不一）、政治表述的取舍（瓦埠湖删“以科学发展观为指导”）、体例之间分不出主次的（标准编号用一字线还是连字符）。
- **表题写在表内首行的表，提取元数据挂的是上一张表的题名**（溪山 T006、T007、T011、T012、T017、T019）。定论任务书里提醒了，但一期和 S8 里凡依赖表题元数据的判断都还对不上，没有修。
- **跨包同题在各包各定一遍，靠归并收敛。** 被并条里独有的改法会跟着被并掉（溪山 1 处，靠抽查拆回），脚本不自动检查；归并者只看陈述（截断到 260 字）和动作摘要（300 字）。
- **定论者不联网**，规范条文、批复进展一类只能写成需核实。
- **抽查是模型自检**，§14.2 说的人工抽查仍然没有人做过。
- `read` 的长段截断、区间夹表整表重打，工具侧没有改。

### 15.6 现在怎么用

```
python -X utf8 scripts/open/s8_host.py --run <out> --stage dispose     # 复核收口后：出定论任务书 tasks/S8-dispose-bNN.md / 收卷
python -X utf8 scripts/open/s8_host.py --run <out> --stage status      # 看进度：直接改 / 需补充 / 需核实 / 未定论、哪些包没交
python -X utf8 scripts/open/s8_host.py --run <out> --stage audit --line O0041 --note '{"disposition": "verify", "what": "…", "why": "…", "audit_reason": "…"}'
```

定论任务书逐个派子代理（全局并发 ≤4；2026-12-22 起统一走 §19.2 的四槽派单板，不再用等待循环）；全部收齐后自动出 `tasks/S8-reconcile.md`，再派一个归并者。重跑 `scripts/report/build_report.py --run <out>` 即得到三张表。

## 16. 一份报告检查一遍要多久（2026-12-20 实测）

按页数估不准，按字数估：溪山 129 页只有 3.9 万字符（529 段、20 表），瓦埠湖 185 页有 9.9 万字符（1133 段、37 表），100 页的报告多在 4–8 万字符之间。模型阶段都是子代理并发 ≤4、含批次间隔的墙钟时间。

| 配置 | 实测 | 100 页的量级 |
|---|---|---|
| 只跑脚本（抽取、确定性检查、事实卡、计算复核、数字三检验、写回、门禁、报告） | fast：溪山 11 秒、瓦埠湖 12 秒；deep + `--polish yes`：21–22 秒 | 半分钟内 |
| 加 S4–S6 语义审查（模型读任务书） | 溪山 129 页（deep）约 3.7 小时：S4 14 分钟、S5 57 分钟、S6 104 分钟 | 约半天 |
| 再加 S8 开放审查层，速审档（启动选 1；非交互回退） | 溪山 129 页、瓦埠湖 185 页都是派出读者到全部交卷约 12 分钟，收卷不到 1 秒（§17） | 约 15 分钟；超过 4 块的每多一拨再加约 13 分钟 |
| S8 完整档（`--open-tier full`，要显式要） | 瓦埠湖 185 页约 8 小时：调查线 2 小时、复核 3 小时、定论 3 小时 | 约一天（8 小时） |
| S8 深度档（`--open-tier deep`） | 溪山 129 页约 12 小时（含第二波与排队线补发）：调查线 5 小时、复核 4 小时、定论 2 小时 | 大半天到一天 |

也就是 2026-12-21 量测时默认配置（不开 S8）约半天，开速审档再加一刻钟；2026-12-22 起默认开开放审查，交互启动时必须选档（非交互或 `--yes` 未指定时回退速审档；`--open no` 才回到约半天），开完整档约一天，深度档一天半。这些都是机器时间。§16 当时还是主会话在每个阶段亲自派子代理、在前台盯着的做法（§14.3）；2026-12-22 起 S4–S8 改走 §19.2 的四槽统一派单板，不再固定轮询。订阅的 5 小时用量上限仍会打断子代理。token 上最贵的是完整档的定论，每份样例约 2000–3000 万（§15.4）；速审档一份样例约 400 万。每档只有一个样例的点，后几行是量级不是承诺。

## 17. 开放审查速审档：100 页 1 小时（2026-12-21）

**起因。** §16 量出来开放审查层要 8～12 小时。用户定的口径：100 页的报告 30 分钟左右出结果才差不多（2026-12-21 放宽到 1 小时，见下文“预算”），按这个时间决定开放审查做到何种程度，该精简的精简、该省略的省略。时间预算只管开放审查这一层，不管它前面的 S4–S6。

**时间去向**（从两份样例的调用轨迹量出来的；溪山跑的是深度档，瓦埠湖是完整档）：

- 把每个任务里 10 分钟以上的停顿去掉，真正在连续调工具的时长并不长：调查线中位 4～5 分钟（九成在 10 分钟以内），复核包 1.5～3.6 分钟，定论包 5.5～8.4 分钟。可一条调查线从第一次到最后一次调工具中位要 62～67 分钟，九成以上的时间停着（续查、等主会话接手、等订阅重置）。
- 长在任务数和串行派发上：标准档 85 个任务（28 条调查线 + 36 个复核包 + 20 个定论包 + 规划者），深度档 181 个。相邻两个任务开始调工具相隔中位 1.6～2.4 分钟；按 5 分钟一格数，有任务在调工具的格子里中位只有 2 个任务在动（65%～79% 的格子是 1～2 个）。溪山前后跨 22 小时，其中有任务在调工具的时段合计约 9 小时，最长一段空档 8.4 小时（隔夜）。
- 按这个节奏，30 分钟只够派一拨 4 个任务。2026-12-21 预算放宽到 1 小时后流程不变（仍是 4 个读者各读一块），多出的时间用于自动续派排队的块（见下文“预算”）。

**产出在哪**：

- 按章通读是主力：溪山 251 条发现里 182 条、最终 31 个“直接改”里 26 个来自章节覆盖线，这类线约一半是一期没查到的新问题；瓦埠湖是 100/218、24/53。
- 规划者提的线与一期重复高：瓦埠湖一期追深线 62%、全局重点线 77%，章节覆盖线 49%；溪山各类线在 43%～55% 之间（§14.2）。
- 复核推翻的只占 2%：瓦埠湖 5/218，溪山 4/251（另有 2 条被第二复核者推翻）；削弱约 10%（22/218、27/251）。

**做法。** 2026-12-22 起开放审查默认开启，交互启动时必须选档（1 速审 / 2 完整 / 3 深度，回车速审；`--open-tier` 可显式指定，非交互或 `--yes` 未指定时回退速审档；`--open no` 才关），流程见 `SKILL.md`。脚本把全文分成 4 块，一拨同时派 4 个读者，任务书直接附该块全文、一期已查出的问题和经过该块的数值事实卡。每人 22 分钟、25 步、最多 12 条，直接在发现里写处置。收卷时脚本核对（与定论者同一套守卫，不放宽）、合并（两块各报一次的同一个问题由脚本并）、出报告；主会话用 `--stage spotcheck` 抽查“直接改”和 A 级。规划者、独立复核、定论包、归并者、第二波、第二复核者全部省掉，报告标“没有独立复核”。完整档与深度档保留为显式选项 `--open-tier full`、`--open-tier deep`，速审档验证过之后再定去留。

**实测**（2026-12-21，各跑一次）：

| | 溪山（129 页，529 段） | 瓦埠湖（185 页，1133 段） |
|---|---|---|
| 分块 | 4 块，每块 113～167 段 | 4 块，每块 208～339 段，含表 2～15 张 |
| 任务书 | 42～47 KB | 75～97 KB |
| 派出到全部交卷 | 约 12 分钟 | 约 12 分钟 |
| 出报告 | 收卷不到 1 秒 | 收卷不到 1 秒 |
| 读者用的步数 | 15、24、22、15 | 18、17、18、16 |
| 子代理 tokens | 约 399 万 | 约 376 万 |
| 原始发现 → 并后 | 37 → 24 | 47 → 41 |
| 直接改 / 需补充 / 需核实 | 3 / 14 / 7 | 14 / 11 / 16 |
| 抽查后 | 1 / 14 / 9（改判 2 条） | 14 / 11 / 16（1 条缩小了改法） |
| A 级 | 6 | 5 |
| 与一期重复率 | 0.708 | 0.683 |
| 完整档／深度档旧结果 | 深度档 125 个问题（31 / 59 / 35），约 12 小时 | 完整档 136 个问题（53 / 38 / 45），约 8 小时 |

与旧结果对照（口径偏宽：速审档任一条原始发现与旧结果主条的定位有交集就算找到）。旧结果的问题里，速审档重新找到的：溪山是直接改 23/31、需补充 49/59、需核实 30/35，瓦埠湖是 32/53、22/38、34/45。没再找到的：溪山 23 条（直接改 8、需补充 10、需核实 5），瓦埠湖 48 条（21、16、11）。其中多数是 C 级（15 条、30 条：错字、编号、体例），任务书让读者“小问题不报”，读者把这类疑点记进了 `doubts`（溪山 18 条、瓦埠湖 33 条）而没有立项。但也有 A 级——溪山 4 条：灌溉涵管已封堵、1.4.3 仍把它写成现行放水手段；上游护坡塌陷，第 8 章没有安排修复；投资匡算没列定额；暴雨方法取舍的自述与自身表格方向相反。瓦埠湖 5 条：特征水位表最低内水位 18.00m 对正文 17.9m；东淝闸泄流能力曲线同一水头下 7 处非单调；表 6.3.6 的 6/18 行水位与蓄水量对不上；八公山国家地质公园、生态保护红线没有专项评价。反过来，速审档里旧结果没有定位交集的：溪山 1 条，瓦埠湖 12 条，多是跳号、衍字、名称不一、章节引用错这类小错。

**抽查**（主会话，`--stage spotcheck`）。17 条“直接改”里 14 条站得住（错字、衍字、漏单位、表号重号顺延、章节引用错）。溪山 2 条是说法不同而事实相同：“勘察工作执行”对“本次评估工作执行”那一处，一句话里混着两件事；“坝顶超高裕度不足”对“不满足要求”。两条都改判为需核实。瓦埠湖 1 条改大了：表 3.1.1 的资料年限只该改有正文依据的东淝闸上、闸下两格，瓦埠湖站报告自己用的是到 2020 年的系列；改判缩小。据此在任务书里加了一条：说法不同不等于前后不一，不算错。

**已知局限**：

- 没有独立复核。抽查只覆盖“直接改”和 A 级；“需核实”“需补充”里的错（算错、看错段）只能靠读者自己。
- 读得浅：每人通读一整块（溪山 113～167 段，瓦埠湖 208～339 段），只报最重要的十来条；瓦埠湖三个读者报到了 12 条上限。旧结果的问题有近两成到三成半没再找到（溪山 23/125、瓦埠湖 48/136），其中有 A 级 4 条、5 条，见上面的对照。
- 与一期重复率比完整档、深度档高（0.708、0.683 对 0.477、0.571，§14.2）：读者拿着一期问题单，常在同一处补新事实，报告里标“一期同题”。
- 跨章的链式问题靠任务书里的事实卡链补，补回多少没有单独量。
- 两份样例各只跑了一次。子代理的实际用时随网络和模型快慢变；22 分钟的硬上限保证到点有报告，不保证读得完多少。

**预算**。实测一拨 12～13 分钟，远低于 22 分钟的读者截止。整层预算默认 60 分钟（1 小时；2026-12-21 从 30 分钟放宽）：这一拨都交卷了、预算里还放得下一拨（`wave_min` 预计 14 分钟）的，排队的块自动接着派；按实测速度可续派到第 4 拨、最多读完 16 块（约 4800 段），具体取决于文档分块数（每块不超过 300 段 / 4 万字符，默认先分 4 块）和读者交卷速度。安徽（1650 段）分 6 块，先派 4 块，第二拨补齐；放不下的 `--stage launch-queued` 手动再派。

**验收**。当时单测 97 项（2026-12-21 补水库对象绑定 4 项、调度提速 1 项后；2026-12-22 起为 113 项；其中 `test_open` 40 项，新增速审档 10 项（分块与块界、超限多分块、任务书内容、到点拦截、处置过同一套守卫、两块同题由脚本并、分拨与预算、抽查页、入口默认开且交互选档、默认 1 小时预算）。安徽回归不带和带 `--open yes` 都是门禁 9/9，基线 `40830f04f6d59cd5` 未动。证据目录：`_run/xishan-fast`、`_run/wabu-fast`。


## 18. 完整档/深度档调度提速（2026-12-21）

**为什么慢。** 完整档约 8 小时、深度档约 12 小时（溪山前后跨 22 小时，含 8.4 小时隔夜空档）。轨迹量出来：活跃时段里同时真正在跑的子代理中位只有 2 个（65%～79% 的 5 分钟格只有 1～2 个），而且调查→复核→定论之间有“全部收口才进下一步”的整批闸门。这一轮不改任务书、不放宽守卫、不改默认档位，只修调度。

**改法。**

- `s8_host.py` 新增 `--stage dispatch`：先收卷、给已复核保留的发现出定论包，再列出“任务书已出、产出未交”的可派任务（含上版不合约需重交的包）。主会话每有一个子代理交卷就重跑 host + dispatch，保持并发 ≤4，空一个槽补一个，不等整批交完；正在跑的从清单里自己扣掉。
- **按章流水**：复核收一条就 finalize 一条，`advance_full` 给已复核保留的发现先出定论包（`dispose(kept)` 不再等全局 `unreviewed==0`），与剩余调查线、其余章的复核并行。深度档高后果发现还在等第二复核票的不提前定论（`pending_second_ids`）；`_reconcile` 要等所有波次的线、复核（含深度档第二复核）都收口（`work_settled`）且全部定论包收齐，才出归并任务书。
- **不变量**：引文核对、定论守卫、复核规则、`review_batch`/`dispose_batch` 默认 10、并发上限 4，均未动。2026-12-21 成文时写回默认关；2026-12-22 已改为开放写回默认开（§20）。
- **2026-12-22 更新**：上面的“主会话从清单里自己扣掉正在跑的”已由 `scripts/squad.py` 的统一四槽账本取代（§19.2）；`--stage dispatch` 保留为只读清单。按章流水规则本身没变。

**验证。** 全量单测通过（`test_open` 新增“按章流水 + dispatch 可派任务”1 项，并在深度档第二复核用例里断言第二票未投前不提前定论）。这一轮只做了机制和单测，没有重跑真实全档样例；实际提速幅度待下一份全档实测（按活跃并发和闸门估计 30%～50%，属粗估不是实测）。


## 19. 云山复盘：事实卡复核闭环 + 四槽统一派单板（2026-12-22）

**复盘（2026-12-21 夜 pi 跑云山）**。30 个 worker 的日志里实际执行合计约 247 分钟、首尾跨度 142.4 分钟，按时间积分的平均并发只有 1.73/4；4 槽同时跑满只有 33.5 分钟。worker 的 95.5% 时间在模型生成（逐 API 轮 avg 13.3 秒，与当轮输出长度相关 0.87），工具时间只占 3.6%。主会话第 5 轮用两段固定次数 `sleep 20` 共 18.8 分钟等 4 个速审读者，实际最晚的读者 23:07:18 已写完，脚本仍等到 23:13:27——因为旧 SKILL 就叫主会话“每 20～30 秒看一次 out/trace”。同次还暴露两处“做了没用上”：S4-facts 对 10 条事实卡冲突逐条判“口径不同”，但结论只进一个没人读的 `fact_review_notes.json`，10 条仍以 B 级留在问题单和批注；门禁的 10/62 条“原文片段找不到”全是表格行引文，回收器和门禁各用一套单元格拼接口径。本轮把这两处闭环起来，并把“谁在跑、何时补位、何时收口”从主会话记忆搬进一个账本脚本。

### 19.1 事实卡复核闭环（P0）

口径、字段、门禁见 §4.1 末“事实卡复核闭环”。验收：

- 云山原 run 的 `tasks/out/S4-facts.json` 本来就有 10 条 `fields`（judgement 全为“口径不同”）；此前无人读取。用改后脚本在复制目录（不动原 run）重算：`build_issues` 撤下 10 条 facts 问题，`fact_review_result.json` 记 reviewed_fields=10、clear=10、annotate=0、invalid=0；报告新增“S4 事实卡复核口径说明”列出 10 条 rationale。
- 该副本最终问题 52 条（legacy 1 + semantic 51；facts 0；没有重跑 open 层，所以不是与原 73 条做全链比较）。门禁独立重算 PASS：`facts_conflicts` 冲突 10 → facts 问题 0、撤单 10 冲突/10 条问题、仍批注 0、缺失去向 0、矛盾 0；`quotes` 52/52（paragraph 39 + table 13），0 找不到。
- 负测：移走 `tasks/out/S4-facts.json` 后 `quality_gate` 的 `facts_conflicts` FAIL（缺合法覆盖 10），说明它确实从 `doc.json`+备注重算，不是读 `fact_review_result.json` 缓存。恢复文件后 PASS。
- `tests/test_fact_review.py` 11 项：合法 drop/comment、非法枚举/证据/短理由拒绝、同 key 矛盾不采用、缺覆盖/不一致计数、门禁与不撤回旧行为的正反用例。全量单测 113 项 OK（32.8 秒）。
- 仍属模型判断：脚本只验“结论写全、证据定位真实且在冲突点、覆盖自洽”，不证明 rationale 在语义上正确；报告以“S4 事实卡复核口径说明”单独列出，不把它写成已裁定事实。缺复核文件时仍按旧行为（冲突全留）用于旧样例回归；新的 S4 任务书已要求必须逐项复核。

### 19.2 统一四槽派单板（P1）

新增 `scripts/squad.py`（CLI 账本，不调用模型）。账本在 `<run>/tasks/squad/board.json`，S4/S5/S6/S8 所有 stage 共用**同一本账和全局 4 个槽**，不再由主会话从长清单里手工扣“正在跑”。

```powershell
python -X utf8 scripts/squad.py --run <out> --json next                    # 默认 --scope all；或 --scope semantic / --scope s8
python -X utf8 scripts/squad.py --run <out> --json complete <task_id>      # 运行时通知已到，或 worker 已写 done 时用它收卷
python -X utf8 scripts/squad.py --run <out> --json status
python -X utf8 scripts/squad.py --run <out> wait --timeout 600             # 无通知机制时的兜底；不写固定次数轮询
```

- 全局选项 `--run/--scope/--json/--slots` 写在**子命令之前**；`--slots` 可调低不能超过 4。任务 id 用 `assignments[].task_id` 原值（语义包 `S4-facts`/`S5-pass1-b01`/`S5-arb-b01`/`S6-verify-b01`，速审读者是 `L01`…）。
- **落盘纪律与租约兜底（2026-12-22）**：`running` 任务带租约（`--lease-min` 默认 25 分钟，`--max-attempts` 默认 3），最后活动时间 = max(输出文件 mtime, 进度心跳 `tasks/squad/progress/<task_id>.json` mtime, `claimed_at`)；超时则标 `failed(lease_expired)`，未到重试上限自动回 `pending` 等下一次 `next` 重派（`attempts`+1），到上限标 `dead` 不再自动重派（确认旧进程已死才可 `retry <id> --force`）。分配时的 prompt 硬要求 worker **开工第一件事先落盘合法 JSON 骨架、每完成 1–2 条整体重写一次输出文件并写进度心跳**；若已有部分输出，prompt 会自动附“已覆盖 N/M 个 key、只补剩余”（实测 luotuowan 救回 6/15 条已复核结果）。`status` 显示 `attempts`、`idle_min` 与进度。
- **不能只等失败通知：主动观察与存活对账（2026-12-22 复测追加）**：复测中一次真实子进程在写出空骨架后退出，运行时**没有**推送失败通知。主会话派出后要立刻用运行时实际返回的 run id 执行 `bind <task_id> <run_id>`，并用后台工具启动 `python -X utf8 scripts/squad.py --run <out> --json watch --timeout 1800`（别前台阻塞）。`watch` 只读账本和输出/进度文件 mtime，不认领、不收卷、不杀/重派仍可能存活的 worker：同 scope 的 running 写出 done 标记就唤醒（`done_marker`）；超过 `--stall-min`（默认 5 分钟）没有输出/心跳就唤醒（`stalled`，附 `idle_min`、进度及处置建议），回执落在 `tasks/squad/watch_result.json`。唤醒后先向运行时确认存活：活着就 steer 要求立刻落盘已有结论，不把“暂时没写”当死亡；确认已退出才 `reconcile --failed-run <id>`（或已死 running 用 `retry --force`）。能拿到运行时**当前仍存活任务的完整 run-id 集**时，写成 JSON 数组或 `{"active_run_ids":[...]}`，跑 `runtime-sync --active-file <snapshot.json>`：先收合法 done，再只把已绑定却不在完整快照中的 running 任务按重试上限回 `pending`/`dead`（`runtime_missing`）；未绑定的只列 `unverified` 提醒、绝不猜着回收。快照必须完整且取名单时点一致，空集显式给 `[]` 文件，无输入会被拒绝；不要用逐条完成通知冒充完整存活集。每次重派/重新认领会 retire 旧 `runtime_run_id`：旧 run 的迟到通知不会误伤新尝试，但新 worker 派出后必须重新 `bind`。该机制依赖主会话实际启动看门狗/提供可信快照，不宣称运行时本身已保证推送。
- 子代理契约：读分配里的 taskbook、写 output，**全部写完**后最后一步写 `tasks/squad/done/<task_id>.json`（`{"task_id":"…","status":"done"}`）。只写部分/只回 outcome=finding/只写计划不算完成。`next` 收 done；`complete <id>` 收运行时通知并校验输出；`fail <id>` 记失败放槽；`retry <id>` 重新待派。`next` 只在有合法完整输出时收完成；新发现已有合法输出则直接收编（计 adopted），不合法保持待派并提示。
- 自动流水：`next` 会读 `<run>/tasks/index.json` 管 S4；S4 全完成 → 自动调用 `build_s5_packets` 出两遍 S5 任务与提示（写 `tasks/squad/prompts/`）→ 全完成 → 调 `build_s5_arbitration`，不一致项按每片≤14 拆成 `S5-arb-bNN` → 全完成 → `build_s6_packets.build` 出 `S6-verify-bNN` → 全完成 → `semantic_collect.collect` 回收并刷新。所有 builder 仍走原有校验和证据打包，没有放宽门槛。
- S8 桥：`next --scope s8`（或 all）调用 `s8_host.Host.prepare()`，速审档 `auto_fast()`，完整/深度 `advance_full()`；再用 `ready_tasks()` 把已出的线/复核/定论/归并任务吸收进同一账本并占槽。原有 `--stage dispatch` 保留为只读清单；速审“整拨续派、时间够才发下一拨”的预算规则没改，不在同一拨内部逐槽补。本轮未改 `s8_host.py` 的派发逻辑，只加了这层账本。
- 验证：`tests/test_squad.py` **16 项**（4 槽/仅收合法 done/阶段自动推进与 S8 桥/不超全局 4/失败重试 + 租约超时自动重派与 dead/心跳续租/部分输出续写提示/`bind`+`reconcile`/`retry --force` 与 CLI 选项；追加 `watch` 卡住/心跳续活/done 唤醒且只读不派活、`runtime-sync` 只回收已绑定且不在完整存活快照的任务、未绑定只提醒、重跑未重新绑定不误伤、旧 run 通知不影响新尝试、done 标记优先于回收、CLI 拒绝空快照输入）。另用合成 run 手工走完 S4→S5 两遍→S6→回收、以及 `make_run` 速审样例的 S8 桥：空输出被拒，补写合法输出后收卷并进入下一阶段；S8 `next` 一次认领 4 个读者，重复 `next` 不超派。全量单测 **129 项 OK（33.1 秒）**（含 2026-12-23 批注精简 5 项）。**2026-12-22 luotuowan 实跑暴露：子进程会随机消失（四次 `repaired_stale`），旧版任务永久占槽、只能人工 fail+retry；当时加固后由单测覆盖租约回收与部分输出续写；同日复测又暴露“失败无通知”，本轮新增后台看门狗、完整存活快照对账与重派重新绑定，仍以单测/合成回放验证，不外推为外部运行时已修复。**

## 20. 默认口径调整（2026-12-22）：开放审查与开放写回都默认开，档位交互必选

用户决定：把开放审查设为默认，开放审查发现写回 Word 批注也设为默认。§14 的“默认关、只进报告”是历史口径，已被本节取代。

**现行默认**

- `--open auto`（默认）且交互：第 4 问默认是；非交互或 `--yes` 也取是。`--open no` 关闭。
- 开放审查默认开，但**交互启动时必须选档**：第 4 项选是后，紧接着选 1 速审档约 1 小时 / 2 完整档约 8 小时 / 3 深度档约 12 小时（回车速审）。`--open-tier fast|full|deep` 可直接指定，免问档。
- 非交互或 `--yes` 没有交互选档，未指定 `--open-tier` 时回退速审档。
- 开放层运行后，过了复核的发现默认写 Word 批注（`--open-writeback auto`）。`--open-writeback no` 只进报告；`--open no` 时无论写回开关如何都不写。
- 逐段润色、强条当时仍默认否（2026-12-23 起逐段润色改默认开，见 §22）；检查包按内容自动推荐 `core` 加 `hydro` / `reservoir`。
- `--yes` 现在代表“全默认”：包括开放审查（未指定 `--open-tier` 时用速审档）和开放写回。需要关闭时显式 `--open no` / `--open-writeback no`。

**实现与验证**：`scripts/run.py` 的 `resolve_open` 默认改为是，新增 `resolve_open_writeback(a, open_on, interactive)` 统一解析写回开关；`resolve_open_tier(a, interactive=False)` 在交互启动时调用 `ask_open_tier()` 选档（1 速审 / 2 完整 / 3 深度，回车速审）；`--help` 与 `tests/test_open.py` 的 `OpenDefaultTests` 同步。全量单测 113 项通过（`test_open` 40 项）。

## 21. Word 批注精简为两行（2026-12-23 用户反馈，v2 再压缩）

> 注：当日深夜用户再反馈「问题描述过于简单」，已扩为三行，见 §26；本节是两行时代的记录。

- 用户先反馈原版批注太长（平均 506.7 字/条，最长 1533 字），v1 压到“标题 / 问题 / 建议 / 详情见校审报告”平均 160.6 字后，用户仍觉得累、不易抓要点 → v2 改为**两行**：
  - `【等级】要点`：≤22 字，写“哪里/什么不对”，带关键数值（首行加粗）；
  - `建议：动作`：≤24 字，写“怎么改/核实什么”；
  - 不再写“问题：”标签，不再写“详情见校审报告。”；完整论证留在校审报告与 `issues.json`。
- **职责分工**：要点摘要需要理解语义，交给模型写——新增 **S7 批注提要**：`scripts/writeback/comment_briefs.py --run <out> --prepare` 出任务书 `tasks/S7-comment-brief.md` 与输入；模型按 `templates/prompts/s7_comment_brief.md` 写 `tasks/out/S7-comment-brief.json`（`id/title/advice`）；`--collect` 校验字数与内部标识后写 `writeback/comment_briefs.json`；`attach_comments` 按 id+loc+quote 核对后使用。没有提要时用 `comment_format` 的确定性压缩兜底（同样两行、同样字数上限），保证任何报告都不会再出长批注。
- **上标格式误判修复（同日用户反馈）**：乐平稳态 32 条中的 I0032「7110m3/s 漏立方米上标」是误报——源文档该处 `3` 是 run 级 `w:vertAlign=superscript`，Word 显示为 7110m³/s；旧抽取只读纯文本 `m3`，S8 读者据此误判。修复：
  - `scripts/extract/lib_docx.py` 把 run 级上/下标换算成 Unicode 上下标字符（`m3`+上标→`m³`），段落、表格、接受视图同口径；`verify_revisions` / `postapply_check` / `apply_track_changes` 的写回与终检用同一换算（`verify_revisions` 同时兼容旧 run 的原始文本视图），`polish/extract_body_paragraphs.py`、`scan_protect.py` 同步（单位格式上标不再还原成普通数字）。
  - `scripts/open/s8_host.py` 的 `--stage audit` 支持带 `rebuttal` 改判为 `reject`；I0032 已按此撤单（audit_reason 记录“3 为上标格式”），问题单/报告/Word 批注由 32 条变 **31 条**。
- 验证：`tests/test_fixes.py` 的 `ConciseCommentsTests`、`CommentBriefsTests`、`AttachCommentsTests`、`SuperscriptFormatTests` 全过；全量单测 **136 项 OK**。乐平复测 31/31 条用 S7 提要重挂，`verify_revisions.ok=true`、门禁 PASS；字符平均 506.7 → **39.7**（-92%），最长 49（原 1533），31 条全部逐条锚定。`…-校审修订.docx` 与 `…-精简批注版.docx` 已同步为新版。

## 22. 逐段润色默认开（2026-12-23）

- `--polish auto` 的解析从「非交互 / `--yes` 默认关、互问答否」改为**默认开**：新增 `scripts/run.py` 的 `resolve_polish(a, interactive)`——`auto` 时交互确认默认是（提示 `1. 是否启用逐段润色（两遍改写+仲裁+查证）？ [Y/n] ：`，回车即开），非交互 / `--yes` 也取开；`--polish no` 显式关闭，`--polish yes` 强制开。
- 强条仍默认否、交互必问（`resolve_strong`）；启动日志的确认行由「否（默认）」改为「是（默认）」。
- 文档：`SKILL.md` 的「新报告：默认交互确认四项」与主要开关说明同步（`--polish auto/no/yes` 默认 auto 即开，`--polish no` 才关闭）。
- 验证：`tests/test_open.py` 的 `PolishStartupDefaultTests`（`test_polish_is_on_by_default`、`test_strong_articles_still_asked_and_off_by_default`）。

## 23. 深度档耗时优化：去浪费 + 流水化 + 档位实验（2026-12-23）

- **背景**：进贤 54 页报告原版实测 157.5 分钟墙钟（S4 深审 25 章 + 事实卡 + S8 速审 + S5 两遍/仲裁 + S6 查证）。拆账：56 个子代理累计 503 分钟、2080 轮；每轮 ≈ 7 s 固定开销 + 输出 token ÷ 124 tok/s（固定开销约 242 分钟，占 40%）；输出 227 万 token 里约 73% 是隐藏推理；S6 179 条全过 0 拒不拦截；45% 轮次是 worker 手写 `python -c` 查证；257 轮在翻 skill 源码。目标定为：50 多页 deep 模式一小时内。
- **第一档（全部落地）**：
  1. 任务书自包含、禁读源码：`templates/prompts/s4_deep_review.md`、`s5_cross_verify.md`、`s6_verify.md` 写入旧口径 id 与名称、本章事实卡命中、置信度规则、完整 schema 与样例；`scripts/issues/build_taskbooks.py` 内嵌章节正文（带段号）并预置本章已有产出；`scripts/squad.py` 的 `_prompt` 加“不要读 `scripts/` 和 README”。
  2. 新增 `scripts/issues/validate_out.py`：一次校验 schema / 枚举 / 引文回扫 / key 覆盖，`--task` 对账 `board.json`，覆盖 S4 / S5 / 仲裁 / S6 四类产出。
  3. `scripts/open/doctools.py` 补 `refs`（标准法规索引检索）与可配置正文渲染；S4/S5/S6 任务书写明只用它查证。
  4. 只合并过小章：进贤 25 章 → 16 个 S4 任务组，旧的 25 份任务产出挪入 `tasks/out/_stale/`；质量门禁改为“每个章节块恰好属于一份任务书”。不合并大章（4 槽下长任务尾部空转更亏）。
  5. 低置信（< 0.70）候选不过 S6：`build_s6_packets.build(..., min_confidence=0.70)`，补充建议标“未查证”。
  6. 按批流水：`scripts/issues/build_s5_packets.py` / `build_s6_packets.py` 支持增量追加、按字节切批（S5 32 条/90KB、S6 24 条/110KB）；`scripts/squad.py` 的 S4→S5→仲裁→S6 按已交卷批冲刷不再等全阶段，收集只读已交卷产出；新增 `--lean`、`watch --bind TASK=RUN_ID`；`SKILL.md` 的补槽写成 next → 派出 → bind 三步；修 S8 截止时间在流水线初始化时写入而过期的 bug。
  7. S8 改序（deep）：`scripts/open/s8_host.py` 等 S4 交卷再发线，S4 候选作为“已查出”附给读者并参与重复判定；截止时刻认领时重算；新增 `--stage prepare`。
  8. 表题校正（共享）：进贤 19 张表里有 4 张把表题写在表格首行（跨列合并单元格），抽取把上一张表名挂了上去 → 任务书、查证工具、证据包共用“以表内首行为准”的校正，避免“引用的表不存在”误报。
  - 验证：全量单测 **155 项 OK**（基线 136，新增 19 项：流水化冲刷、低置信不过 S6、认领排序、精简模式、watch --bind、深度档 S8 等 S4、截止时刻刷新、S4 候选进读者任务书、doctools 新命令、证据包增量与字节切批、表题校正、slots 上限）。
- **推理档位对照（第 7 项，实测）**：同一 4 个最大 S4 组（G04/G10/G13/G14），deepseek-v4-flash，high vs low 各跑一遍，S5 第一遍用同配置评：

  | 指标 | high | low |
  |---|---|---|
  | 墙钟（4 路） | 9.6 min（sum 35.6） | 9.5 min（sum 34.3） |
  | 候选 | 24（B12 C12） | 24（A2 B9 C13） |
  | 置信 < 0.70 | 0 | 4 |
  | S5 第一遍 | keep 21 / downgrade 3 / drop 0（去重后 19） | keep 17 / downgrade 7 / drop 0（去重后 16） |

  结论：**low 没省时间**（−3.7%），质量还略差（降级 7 vs 3，低置信 4 vs 0）。DeepSeek 下推理档位不是杠杆，不改 low。
- **并发压测（第 10 项，实测）**：`scripts/squad.py` 设 `MAX_SLOTS = 16`（`--slots` 上限从 4 放开到 16，默认仍 4）。在同一 run 用 `--slots 8` 再起 8 个 S4 组（G01/G03/G05/G07/G08/G09/G15/G16，flash high），全部校验 OK（37 条候选）。8 个 done 用时 5.7–16.3 min（均 10.75，sum 86.0），墙钟 16.25 min；4 路那 4 组 8.2–9.6 min（均 8.9），墙钟 9.6 min。单位时间完成数只 +18%（8/16.25 vs 4/9.6）、单任务均时 +21%。内存：全程空闲最低 10.9 GB / 32.4 GB（均 11.9），python 峰值 1254 MB，node 峰值 1869 MB —— 内存不是瓶颈，但吞吐没翻倍。结论：**不把默认从 4 改 8**；`--slots` 最高 16 保留，仅在阶段尾部补槽或实验时用。
- **第 8 项（验证分级）暂缓**：两臂的 S5 第一遍 drop 都是 0（high 24 → keep 21 / downgrade 3；low 24 → keep 17 / downgrade 7），验证层几乎不毙候选，实际承担的是“给定出处 + 理由 + 降级”的核验价值；C 级占多数（high C12/24、low C13/24）且 low 的 C 级仍有 10 条 keep，分级省下的时间没有误报率数据支撑，暂不改。
- **主要改动文件**：`scripts/squad.py`、`scripts/issues/build_taskbooks.py`、`build_s5_packets.py`、`build_s6_packets.py`、`build_s5_arbitration.py`、`semantic_collect.py`、`validate_out.py`（新）、`scripts/open/doctools.py`、`scripts/open/s8_host.py`、三份 prompts + `s8_read.md`、`scripts/quality_gate.py`、`SKILL.md`、`tests/test_squad.py`、`tests/test_fixes.py`、`tests/test_open.py`、`tests/test_postreview.py`。

## 24. 深档耗时优化端到端实测：进贤 54 页 157.5 → 71.4 分钟（首版）/ 84.0 分钟（终版）（2026-12-23）

同一份进贤报告（54 页、358 段、19 张表），同一口径（`--mode deep --packages core,hydro --area 进贤县 --polish yes --open yes --open-tier fast --open-writeback yes --yes`），用改后的流水线在 `_run/jinxian-20261223-v2` 重跑。主会话派单只用 `scripts/squad.py --lean --json next`（DeepSeek v4 flash，reasoning_effort=high，每次 next 返回的 assignment 派一个子代理读 full.md 任务书）。

### 时间账

| 口径 | 墙钟 | 说明 |
|---|---|---|
| 旧版（优化前测的 `_run/jinxian-20261223`） | 157.5 min | 56 个子代理、累计 503 min |
| 新版：首次派单 → 首次出报告 | 71.4 min | 21:28:37 → 22:40:00；其中含 L02 漏派空转 26.2 min |
| 新版：首次派单 → 终版（补完仲裁+查证） | 84.0 min | 21:28:37 → 22:52:36；问题单 74 条、门禁 PASS |
| 扣除漏派空转与 BOM 返工 | ≈ 45 min | 正常流水线的实测值（不含开发调试） |

- 阶段墙钟（互相重叠，不可相加）：S4 21:28:37→21:58:46 = 30.1 min（旧 56）；S5 两遍+仲裁 21:55:38→22:13:35 = 17.9 min（旧 35.5+10）；S6 22:13:35→22:21:09 = 7.6 min（旧 30）；S8 读者 22:05:51→22:38:04 = 32.2 min（旧 13，含 L02 空转 26.2）。
- 任务数 34（S4 深审 16 + 事实卡 1 + S5 两遍 6 + 仲裁 2 + S6 5 + S8 读者 4），旧 56。
- 流水化生效：S4 还有 4 组没交时（21:55:38）S5 b01 已开工；S5 两遍并行；S6 最后一批只剩 7 条。S6 共查 73 条全部通过（0 拒），其中 59 条给出处（旧 179 条全过、145 条给出处）——「不拦截」没有变，所以暂缓的验证分级仍是下一步的质量/成本问题。
- 漏派的那一条（L02）：主会话调 subagent 时漏了一次，认领后 25 分钟没心跳被租约自动回收重派（attempts 2/3），补派后约 6 分钟交卷。教训：**每次 next 返回的每个 assignment 都要真的派出**；租约兜底有效但代价是 26 分钟空槽。

### 本轮端到端又暴露、并当场修掉的 bug

1. **validate_out 不认 S8 读者产出**：读者照任务书校验得到「缺 candidates 数组」。`scripts/issues/validate_out.py` 加 `s8line` 类型（`S8-line-*.json`）：kind∈直接改/需补充/需核实、consequence∈高/中/低、confidence∈强/中/弱、statement 必填、loc 用 host.valid_loc 核对、原文错误要至少一条引文过 host.verify_quote、缺失要 search_terms 且至少一个有效 nearest。`tests/test_open.py` 加 `ValidateOutS8Tests`（2 项）。
2. **run.py 重跑把开放发现冲掉**：fast 档改成只 prepare 之后，收尾重跑 `build_issues` 从 findings.json 重建 issues（44 条，source=open 的 5 条消失）。修：`resolve_open_tier` 后加 `s8_stage_for(open_tier, out)`——fast 且 `open/lines_wave1.json` 还不存在才 prepare，否则 auto（收卷 + 重新并单）。`tests/test_open.py` 加 `S8StageOnRerunTests`（3 项）。重跑后 49 条（open 5 条回来）。
3. **UTF-8 BOM 让 30 条候选没被回收**：worker 写的 `tasks/out/S5-pass1-b01.json` 带 BOM——validate_out 用 utf-8-sig 校验通过，但 `semantic_collect.py` 用 utf-8 读整份失败（`Unexpected UTF-8 BOM ...`），32 张票（30 条 pending_s5 + 2 条 duplicate）没进来。修：`semantic_collect.py`、`build_s5_arbitration.py`、`build_s6_packets.py` 的读入统一改 `encoding='utf-8-sig'`；加 `tests/test_squad.py::WorkerJsonBomTests`。重收后又暴露 3 条 S5 两遍不一致却没有仲裁（因为 `_sync_semantic` 在 stage==collected 后直接 return）：备份 board 后把 `semantic.stage` 拨回 `s6` 并清 `arb_seen`/`s6_seen`，再 next 生成并认领 `S5-arb-b02`（3 条）与 `S6-verify-b04/b05`（21 + 7 条）；补完三批后终态 74 条（semantic 68 + open 5 + legacy42 1）。

### 终版质量口径

- 单测 **161 项 OK**（155 → 加 ValidateOutS8 2、S8StageOnRerun 3、WorkerJsonBom 1）。
- `quality_gate` PASS；`writeback/verify_report.json`：ok true，comments_written 74，revisions_written 21（全 polish），accept/reject view mismatch 0，paragraphs 358；产物：`…-校审修订.docx`、校审报告.html / .md。
- 终版 issues 74 条：by_sev A2 B26 C46；by_source semantic 68 / open 5 / legacy42 1。semantic：候选 86 → accepted 68、suggestions 9（补充建议）、supplements 9（低置信未查证）、rejected_by_s5 3、duplicate 6；S6 verified 73 ok 73 sourced 59。
- ⚠️ **候选数 199 → 86（−57%）、问题单 127 → 74（−42%）**。结构指标（校验/门禁/回扫）全过，但没做人工漏报抽查：候选腰斩可能是任务书自包含后不再重复、也可能是过滤过头 / 建议写得更保守。**时间账是实测；质量是否等价还需要人工抽 10 条对照旧单**，别把「跑得快」当成「查得好」。
- 未提交 git（工作区自 2026-12-22 起累积未提交）。

## 25. 用户反馈「HTML 里的问题没进 Word」→ 实为 S7 批注提要漏做、兜底截断（2026-12-23 晚）

用户反馈：`校审报告.html` 的 74 条问题「很多没有反映到校审修订.docx」。核对：74 条 `fix=comment` 的批注与锚点一条不少（comments.xml 74 条、commentRangeStart/End 各 74），但 `writeback/attach_report.json` 里 `briefs_used=0`、`briefs_fallback=74`，40/74 条批注结尾是「…」的半句（如「…改为“在余干县大溪…”」）。根因：§24 的端到端重跑走完了派单/回收/写回，却漏了 SKILL.md 步骤 7 的 S7 批注提要（`comment_briefs.py --prepare/--collect`），写回时静默回落 `comment_format._fallback_brief`，把 `suggest` 按 22/24 字硬截断。

处置：

- 补做 S7：`comment_briefs.py --prepare` 生成 74 条任务书；拆两半（37+37）派两个 flash 子代理写 `title ≤22 / advice ≤24`，合并 `tasks/out/S7-comment-brief.json` 后 `--collect` 通过（issues 74、briefs 74、missing/errors 空，`writeback/comment_briefs.json` 已落）。
- 重跑 `run.py`（参数同 §24，**必须带 `--semantic-collect`**）：中途漏带时 build_issues 把语义问题冲掉、issues 74→6，带上即恢复 74。终版 attach：`briefs_used 74 / briefs_fallback 0 / briefs_stale 0`；verify ok、comments 74、revisions 21；抽读 comments.xml 已是新提要（如「【重要】大溪渡误属进贤县｜建议：改为余干县，复核大溪渡、瑞洪区属」）。
- 护栏：`attach_comments.py` 与 `run.py` 在 briefs_fallback>0 时打印 `[警告] S7 批注提要未生效`；SKILL.md 步骤 7 改成「交付前必做」并要求 `attach_report.briefs_fallback == 0`，同时写明 run.py 重跑收尾必须带 `--semantic-collect`。单测 161 项 OK。
- 仍按设计只在 HTML 的：`supplements.json` 的低置信补充建议 9 条（不写批注）；S8 的 14 条保留发现里 5 条新开问题（I0070–I0074，进 74 条、有批注），另 9 条拆成 36 段 `open_supplements` 并入 12 条既有问题（I0016/I0021/I0022/I0035/I0036/I0038/I0042/I0043/I0046/I0047/I0048/I0053），只在 HTML 对应问题下，不进 Word 批注。


## 26. 用户反馈「批注中的问题描述过于简单」→ 提要从两行扩成三行（2026-12-23 深夜）

用户反馈：批注只有 22 字标题 + 24 字建议（如「【重要】大溪渡误归进贤县，实属余干县｜建议：改为在余干县大溪渡附近…」），作者不打开校审报告就看不懂哪里错、依据是什么。

改动（`scripts/writeback/comment_format.py`、`scripts/writeback/comment_briefs.py`、`templates/prompts/s7_comment_brief.md`）：

- 批注由两行扩为**三行**：`【等级】要点`（≤22 字，加粗）→ 问题描述 `detail`（新字段，**必填**，≤150 字，1～3 句写清「问题是什么 + 依据是什么」）→ `建议：动作`（≤50 字，原 24 字）。
- `validate_brief`：`detail` 必填、≤`BRIEF_DETAIL_MAX`=150，和 title/advice 一样查换行与内部标识（P#/T#/I#/E1–E4/core/hydro）；`issue_comment` 有 detail 时输出三行（Word 里是三个段落），无提要的确定性兜底仍两行；`--collect` 把 detail 一并存进 `writeback/comment_briefs.json`，报告 `limits` 增 `detail`。
- 任务书模板写明 detail 写法：保留关键数值和精度、写清和哪个数值/表/章节对不上、不照抄 quote 整句、不写栏目名、不写「详情见校审报告」、不编造新数值；示例改为三行。旧的两行提要（只有 title+advice）会被 `--collect` 拒收（缺 detail）；旧 run 里已存的 comment_briefs.json 仍可被 attach 读（无 detail 时渲染两行）。

实测（进贤 74 条，run `_run/jinxian-20261223-v2`）：

- `comment_briefs.py --prepare` 重出任务书（74 条）；拆 4 份（19/19/18/18）派 4 个 deepseek-v4-flash 子代理扩写，约 3 分钟交卷；合并自检 74/74、0 错。字数：title 10–22、detail 51–139（中位 80）、advice 19–49（中位 29）。旧两行提要备份在 `tasks/out/_s7_two_line/`。
- `--collect` → issues 74 / briefs 74 / missing [] / errors []，limits `{title:22, detail:150, advice:50}`。
- 重跑 `run.py`（同 §24 参数，**带 `--semantic-collect`**，日志 `_console_final6.log`）→ exit 0、门禁 PASS、issues 74；`attach_report`：briefs_used 74 / briefs_fallback 0 / briefs_stale 0；verify ok，comments 74，revisions 21。docx 内 74 条批注都是 3 段，平均 137.5 字、最长 216 字（旧两行约 40 字）；新 docx 23:32:40 写盘，532,893 字节。
- 效果例：`【重要】大溪渡误归进贤县，实属余干县` / `信江「在进贤县大溪渡附近分为东西两支」，但大溪渡（大溪乡）隶属上饶市余干县；文中水面线复核写余干县信瑞联圩河段（大溪渡以下），瑞洪站也记为余干县瑞洪镇。` / `建议：改为「在余干县大溪渡附近」，并复核全章大溪渡、瑞洪的行政区属表述`。
- 单测 **161 项 OK**（更新 `ConciseCommentsTests.test_s7_brief_takes_priority_and_is_validated`、`CommentBriefsTests.test_prepare_then_collect_and_attach_uses_briefs` 的三行断言，未增测试数）。
- 仍按设计只在 HTML 的：低置信补充建议 9 条、`open_supplements` 36 段（同 §25）。

## 27. 测试拆分：默认单测脱离历史目录（2026-12-24，优化方案 §2.1）

**问题**。`tests/test_rework.py` 原先直接读 `_run/anhui-rework`、`_run/qixing-rework` 两个历史运行目录：全新检出、没有 `_run` 的机器上默认单测 162 项报 5 个错误（全是文件缺失，其中一处发生在类初始化阶段），分不清是环境缺件还是逻辑回退。

**改法**。默认单测只依赖仓库内小样本（`tests/fixtures`）与临时目录 `_run/_selftest/`（自建、可随时删）。必须用真实源稿的断言移到显式运行的集成套件 `tests/integration_real.py`，断言逐条原样迁入（数字三检验四条候选、长章切分安徽 1650 段规模、候选逐字回扫、润色写回、七星门禁）。默认套件里的替代覆盖：合成可判定的数字候选（允许 revise / 原值残留降级 / 复算值无佐证判不了唯一 / 事实多数派无区间来源降级 / 强改被门禁拦）、按 400 段与 120KB 两种上限切章、合成两段文档的回扫与去重。没有用空文件、统一跳过或改写金标准消除错误。新增守卫 `tests/test_suite_isolation.py`：默认套件里出现 `_run/<非 _selftest>` 路径或 import 集成套件即失败。

```powershell
python -X utf8 -m unittest discover -s tests -p "test_*.py"     # 默认单测：任何机器都能跑
python -X utf8 tests/integration_real.py --list                 # 只列真实源稿集成用例
python -X utf8 tests/integration_real.py --anhui-docx "<安徽源docx>" --qixing-docx "<七星源docx>" [--require-all]
python -X utf8 tests/shanxu_product_regression.py               # 山许：只有冻结产物，仅产物级（原样保留）
```

- 集成套件源稿路径也可用环境变量 `DRDR_ANHUI_DOCX` / `DRDR_QIXING_DOCX`；每次在独立目录 `_run/_integration/<样例>` 重跑流水线后只断言本轮结果，不读写任何历史运行目录。缺件时逐条报“未验证”（不算通过也不算跳过），默认退出码 0，`--require-all` 返回 2；任一用例失败返回 1。
- 本轮结果：全新目录（不含 `_run`）连续两次默认单测 169 项 OK；集成套件 9 条 = 通过 7 + 失败 1 + 错误 1。**集成套件抓到的既有问题（不是拆分引入）**：安徽全新重跑时门禁 `artifacts` 有 7 个比对文件与冻结金标准不一致（`tables.json`、`captions.json`、`citations.json`、`det_table.json`、`det_numbers.json`、`det_suspects.json`、`_slices/groupB.json`），原因已核实到字符级——12-23 提交 `377aeea` 有意把 Word 上标格式转为 Unicode 上标字符（`²`/`³`），把两侧上标还原成 ASCII 后完全相等；之后没在全新目录重跑过安徽，旧目录的门禁报告是改动前的。
- **处置（2026-12-24，维护者评审后选择重冻结）**：逐字段比对确认 7 个文件合计 280 处字符串差异全部是上/下标字符换算（tables 185、captions 2、citations 19、det_table 6、det_numbers 39、det_suspects 10、groupB 19），结构、条目数、数字与判定均未变。用当前代码全新重跑安徽（`_run/_benchmark/anhui`）取这 7 个文件替换 `tests/golden/anhui/artifacts/`，原因写进 `tests/golden/anhui/golden_meta.json` 的 `refreeze_log`；其余 7 个已登记豁免文件、`deep_snapshot.json`、`findings_golden.json` 未动。重冻结后 `python -X utf8 tests/integration_real.py` 两条流水线退出码均为 0，**8 条用例全部通过**（含安徽 `test_gate_report_has_all_seven_checks`，安徽门禁 PASS、七星门禁 PASS）。这不是“为过门改基线”：差异先经评审确认是 377aeea 的有意输出变化，才更新冻结件。
- 山许产物级回归原样保留（退出 0，PASS）。

## 28. 续跑沿用已确认配置（2026-12-24，优化方案 §2.2）

**问题**。`run.py` 原先只看运行目录里有没有 `confirmed=true`，随后按本次参数和默认值重算配置：首轮选了整章深审、关了润色和开放审查，收尾只传 `--semantic-collect` 会悄悄变回常规档、把两项打开、对象名回到“两湖”；同一目录还能被同名新稿复用。旧门禁/终检报告还在参数与输入校验之前就被删掉。

**改法**（`scripts/run.py`）。“命令行未指定”与“显式选默认值”分开（`--mode`/`--area`/`--semantic-min-confidence` 不给时是 `None`）；`run_config.json` 升到 `config_version=2`，记源稿规范路径、sha256 内容摘要、配置版本、最终生效值、`status`（running/finished）、`last_run` 与 `history`，写入先写临时文件再原子替换。

1. 同源同配置续跑：没给的字段继承旧值（五项确认、`--area`、开放写回、`--golden/--legacy-findings/--allow/--deep-baseline`、`--semantic-min-confidence`）。显式参数与已确认配置不同 → 先列差异，退出码 2；带 `--yes` 或交互确认才执行并记入 `history`。`--skip-gate`、`--no-writeback`、`--semantic-collect` 只对本次生效，不沿用。
2. `--area` 或检查包与首轮不同、源稿内容与首轮不同（同路径换稿、同名异稿）、旧目录没有源稿摘要 → 退出码 3 拒绝复用，`--yes` 不能越过。升级前建的旧目录可用 `--adopt-source` 登记后续跑（须先向用户核实当前文件就是原稿；旧配置留底 `run_config.pre-v2.json`）。
3. 参数、检查包、输入和确认全部通过后才建目录、清旧门禁/终检报告；被拒绝或待确认时运行目录一个字节都不动。新一轮开始先记 `status=running`、清沿用的 `exit_code`，结束时原子更新。

**回归用例**：`tests/test_startup_confirm.py` 23 项（原 5 + 新 18；新增 `tests/synth_report.py` 合成小报告做端到端）。方案 §2.2 用例表逐行覆盖：只带 `--semantic-collect` 续跑字段逐项不变且不新开 S8 / 不出现“两湖”；首轮 deep 续跑传 fast 返回 2 且旧报告不变、`--yes` 后记入 `history`；同路径换稿含 `--yes` 返回 3 且旧 issues、门禁、Word 内容摘要不变；无效检查包或不存在的回归目录报错返回 2 且原门禁/终检仍在；全新目录非交互未确认返回 2 且不建目录。另验证调试开关不沿用、原子状态更新、`--adopt-source`、被拒启动不执行任何流水线步骤。

**真实源稿验证**（临时目录，不碰历史运行目录）：七星首轮 deep + 润色关 + 强条开 + `core,hydro,reservoir` + 开放关 + `--area 七星水库`，只带 `--semantic-collect` 续跑后 14 个字段全部一致、无 `open/`、无“两湖”、事实冲突 0；改 `--mode fast` 返回 2 旧报告未动，换 `--area` 返回 3。安徽首轮与只带回收参数的续跑字段全部一致；历史目录副本（升级前旧配置）默认返回 3、`--adopt-source` 后退出 0，`run_config.pre-v2.json` 逐字节相同。

**顺带发现（未改，属既有口径）**：门禁 `taskbooks` 要求任务书 ≥5 份；只选 `core`（不带 hydro）、不润色的小文档本来只有 3 份，会 FAIL。

## 29. 报告首页回答“审完了吗”（2026-12-24，优化方案 §3.1）

**问题**。退出码 0 或门禁 PASS 只说明产物检查通过，回答不了“用户委托的审查还剩哪些工作”：语义任务书是只生成了没执行、S5/S6 交没交、开放审查有没有块没读完，原先要翻好几个文件。

**改法**。新增 `scripts/report/completion.py`，`collect()` 只读运行目录算一份完成情况；校审报告（`build_report.py`，HTML 与 Markdown 首页第一屏“零、审完了吗”）、`assemble_report.py` 和 `run.py` 收尾输出共用它，机读落 `completion.json`。

- **质量门禁**：FAIL、被跳过或没跑 → 阻止正式交付，列出失败项或待执行的检查；`--no-writeback` 的调试运行也不算可交付。
- **委托范围完成度**：按 13 个阶段列出已交/应交、待交或失败的任务 ID、失败原因与续跑动作。任务清单取“任务书索引 + 派单板账本 + `tasks/out` 实际产出”的并集，产出须有效（在、是合法 JSON 对象、关键数组在；派单板带 key 覆盖要求的按它核）才算交卷，手工执行的任务书也计入，零候选的合法产出算“查了、没问题”。没有派单板时不默认全部完成；动态生成的 S5/S6 要上游交齐且派单板收口才算完成；产出交齐还要有比产出新的回收记录才算“已回收”。
- **证据限制**：语义条目证据等级（E4 / 经 S6 给出处的 E2·E3）、未查证的低置信补充建议、速审档未经独立复核、N/A 的门禁项（保留 N/A，不算通过）、旧 42 条是重放而不是重审。
- 判定只有三种：**可交付** / **阶段性结果** / **阻止正式交付**。随时可查 `python -X utf8 scripts/report/completion.py --run <out>`（退出码 0 可交付 / 2 阶段性 / 1 阻止交付）。

**回归用例**：`tests/test_completion.py` 26 项，覆盖未生成任务、仅生成任务书、有效的零发现产出、已完成未回收与新产出后需重收、部分失败列 ID 与原因、全量完成列实际范围与 N/A、动态 S5/S6 等上游、无派单板时手工产出计入与坏 JSON 不算交卷、门禁 FAIL/跳过阻止交付、HTML/Markdown/收尾输出同一结果（`RenderConsistencyTests` 5 项）。

**真实运行对照**（在历史运行目录的副本上跑）：进贤 `jinxian-20261223-v2` → 阶段性结果（S4 16/16、S5 8/8、S6 5/5、已回收，但开放审查 4 块里 1 块没读完）；安徽 `anhui-rework` → 阶段性结果（只生成了任务书，整章审查 0/5）；安徽 `anhui-deep-rework` → 阶段性结果（0/27，强条任务书 1 份未交）。三者与人工查看产物的结论一致。

## 30. 事实归属：先判断取值属于谁，再比较数值（2026-12-24，优化方案 §3.2）

**问题**。`scripts/facts/facts.py` 原先按整段判断对象归属：段里先点名 `--area` 就整段归它；`--area` 没在正文出现就不过滤。一段话写几座水库时整段归了先点名的那座；“其中枫林水库…”这类句中写法认不出；`--area` 拼错或只出现在表头时放宽过滤，多水库报告的值全部池进同一张卡。真实数据上：骆驼湾水闸报告（`_run/luotuowan-retest-cc-20261222`）的 2 条“事实冲突”（集雨面积 10 种取值、总库容 4 种取值）全是上游 4 座水库（枫林、坪村、河江、锅底潭）和 6 个水文站的集水面积/库容，没有一条是骆驼湾自己的。

**改法**（只动水库包 `object_bind` 字段；不带水库包的规格不建归属器，安徽金标准快照不受影响；`packages/reservoir/fact_fields.json` 新增 `object_table_scan` 开关）。

- **逐个取值判归属**：分句点名（与取值同一分句里最近的对象）→ 同句点名（前面的分句只点了一个对象才沿用）→ 段落点名（同段前面的句子只点了一个对象才沿用）→ 章节路径（只作补充）。对象名在句中也认，名字前粘着的虚词/时间词会去掉（“其中枫林水库”→枫林），粘着“新/老/上/下”的不剥（“新七星水库”是另一座）；以“的/为”结尾的动词短语不当对象；紧挨着水文站/雨量站、或所在句主语是站而指标是集水面积的，算站点的。不带“水库/电站”后缀的对象名（水闸、枢纽）字面出现也算对象证据。
- **表格**：表头是对象名的按列归属（本对象列计入、别家列排除）；表头只是“数值”而行名点了对象的按行名归属；行名是指标、表头却是工况/阶段的工程特性表（“除险加固设计 | 本次改造后”）转待核实，不自动比对；表头与行名点名的对象不一致（证据矛盾）转待核实；站网一览、调洪成果这类表不碰。
- **判断不了的转待核实**：同一分句并列多个对象、同句前面点了多个对象而这一分句没点名、`--area` 没命中而报告里有多个对象。保留原文（位置、字段、取值、限定语、原因），不进事实卡比对、不参与数字修订、也不静默丢弃：写 `facts/fact_attribution.json`，`facts.md` 与校审报告事实卡一节列出，事实卡标 `pending_count`。
- **`--area` 没命中**：报告里只有一个对象、或一个对象占绝对多数（溪山 77 处提到溪山水库、2 处提到庆丰水库）时按它归属并提示；有多个对象又分不出主次时全部转待核实、不池进同一张卡，并列出实际候选对象与受影响字段数；只错在后缀（“青龙水厍”）时主体名能对上就照常归属，但提示名字没有逐字出现。`run.py` 把这些提示写进 `run.log`。
- **模型候选同样过归属**（`facts.py --candidates`）：别家对象的候选记 `other_object` 不采纳，判断不了的记 `object_unresolved` 并进待核实。每条取值记 `object`、`object_basis`、`condition`（取值前的限定语，如“下游十年一遇”）；冲突卡片每个取值簇列出限定语。

**合成对照组**（`tests/test_attribution.py`，29 项；方案 §3.2 四组逐条对应）：甲库 100 m / 乙库 105 m 正文与表格交叉出现 → 跨库冲突为零；甲库同工况同基准两值 → 保留 `conflict_tie` 与两处定位、`majority_value=None`、不自动选多数值；表格并列两库表头明确按列归属，移除表头与上下文转待核实且 `pending_count=2` 不静默丢弃；拼错对象名不混合比较并列出候选与受影响字段，对象只在表头出现仍给出表头证据。另有句中对象名、水文站集水面积、“新X水库≠X水库”、章节路径只作补充、并列对象转待核实、待核实不进数字三检验、模型候选过归属、特性表列工况、证据矛盾、按行名归属、站网表不碰、主要对象判定、hydro 规格不受影响、命令行输出与报告/日志呈现。

**真实报告新旧对照**（改动前 `899e58e` 的 `facts.py` 与现在，对 `_run/` 下 20 个有 `extract/doc.json` 的运行目录用同一 `--pkg`/`--area` 各跑一遍，只读历史目录）：

| 运行目录 | 事实卡差异 | 说明 |
|---|---|---|
| 安徽 ×5、进贤 ×3、瓦埠湖 ×4、七星 ×2（纯 hydro，14 个） | 0 | 不带水库包不建归属器 |
| 溪山 ×2（没传 `--area`） | 0 | 按主要对象溪山水库归属并提示（77 处 vs 庆丰 2 处） |
| 胜利水库 | 0，冲突 2→2 | — |
| 七星（`--area 七星水库`） | 1 张：集雨面积 仅一处→一致 | P0210 里七星自己的“控制流域面积219km2”原先被整段排除，现在计入；同句军潭 350、水文站 311 正确排除；冲突 0→0 |
| 骆驼湾 ×2（`--area 骆驼湾`） | 2 张，**冲突 2→0** | 上游 4 座水库与 6 个水文站的值全部排除；待核实 0 |
| 乐平枢纽 | 1 张，冲突 5→5 | P0064 一段同时提乐平枢纽和共产主义水库、取值所在句没点名，3 条灌溉面积转待核实；冲突键不变 |

特性表里的取值按“列是工况、未比对”列为待核实：溪山 14 条、胜利 12 条（例如正文总库容 366 万 m³，特性表“本次改造后”一栏是 383）。

**本轮结果**：默认单测 242 项 OK（约 73 秒，其中 `tests/test_attribution.py` 29 项、`tests/test_completion.py` 26 项、`tests/test_startup_confirm.py` 23 项）；真实报告对照待核实条目均为特性表工况列与并列对象句，没有把跨对象误报换成大批待核实。

## 31. 人工标注基准：计分脚本与草稿片段（2026-12-24，优化方案 §4）

优化方案 §4 的效果评估先落地计分工具与首批片段，**没有**把草稿冒充满意度结论：

- `tests/benchmark/clips.json`：18 条片段（多水库 8、单水库 5、排涝 5；真实冲突 2、条件不同但数值合理 14、证据不足 2），来自 7 份真实报告的原运行与原文摘录，每条记录对象、指标、工况、原文位置、预期处置、是否允许自动修订、原文依据。2026-12-24 按用户要求由 Claude 对照原文逐条复核并全部标 `review_status: "confirmed"`；复核改正：MR-05 设计洪水位由“条件不同但数值合理”改标“证据不足”（32.09 与 31.76 两处未说明对应部位/频率），MR-01 补入骆驼湾自身 1300km²（P0037/P0093），SR-05 补 P0436，MR-03/MR-07/DR-02/03/04 的原文依据改精确（记在 `clips.json` 的 `note`）。这是 agent 复核，不是领域专家签字。
- `tests/benchmark/score.py`：按对象/指标/条件/证据位置一对一匹配 `issues.json`，计问题准确率与召回率（分母为零记 N/A 并报原始计数）、错误自动修订数、跨对象误报与待核实数（并列）、耗时与返工量；默认只计 `confirmed`，草稿要显式 `--include-draft` 且输出标“仅观察值”。`tests/test_benchmark.py` 5 项用合成运行目录测计分脚本本身（默认单测不读 `_run/`）。
- 现版本在 `_run/_benchmark/<报告>` 重跑确定性层后的观察值：骆驼湾、七星跨对象假冲突 0；乐平 3 条条件/部位不同的冲突误报 + 1 条证据不足（设计洪水位）被报为冲突、胜利 2 条原设计 vs 本次复核误报、安徽 3 条不同阶段/版本成果误报、进贤 1 条分项误报；真实冲突（乐平正常蓄水位 152.0、安徽耕地 127/100）均命中；错误自动修订 0。说明 §3.2 解决了跨对象混池，**口径/工况/分项**仍是下一轮要处理的主要误报来源。
- 计分口径、字段说明、观察值表与待办见 [tests/benchmark/README.md](tests/benchmark/README.md)。

## 32. 耗时二轮工程优化：去轮次浪费 + 证据包去重预取 + 均衡并组与调度去空转（2026-12-31）

在保持全部校审功能、两遍独立复核、数字三检验、质量门禁与金标准口径**零删减**的前提下，针对实测暴露的五类隐性空转分两阶段落地六项纯工程提速（E1–E6）：

### Phase 1（基础设施与证据包：E1–E3）

- **E1 增量追加写盘 + 校验通过自动标 done**：新增 `scripts/issues/out_writer.py`，统一支持 `s4`/`s4_facts`/`s4_calc`/`s4_strong`/`s5`/`arb`/`s6`/`s8line` 的 `init`/`append`（按 key 原地更新/追加、UTF-8 无 BOM 原子写盘，并自动刷新 `tasks/squad/progress/<task_id>.json` 心跳与总条数），消除每 1–2 条整文件重写的 $O(N^2)$ 输出和单独写心跳轮次；`scripts/issues/validate_out.py` 新增 `--mark-done`（仅校验全过 `OK` 时原子写入 `tasks/squad/done/<task_id>.json`，失败绝不写）并补齐 `s4_facts`/`s4_calc`/`s4_strong` 校验。
- **E2 `doctools` 批量查询 + 懒加载**：`scripts/open/doctools.py` 的 `Run` 改为按需懒加载 `meta`/`facts`/`calc`/`issues`/`units` 并缓存标准法规索引（独立 `refs`/`calc` 不读 `doc.json`）；新增 `batch` 子命令，单进程一次加载执行多条查证，逐条严格执行 `guard` 预算/截止守卫与 `trace.jsonl` 记步。
- **E3 证据包去重预取 + S4 三模板自包含**：新增 `scripts/issues/packet_helpers.py`，删去 `build_s6_packets.py` 冗余的 `evidence_text` 字段；同批出现 ≥2 次的段落/表格抽至批顶层 `shared_refs`（按增量字节切批，仲裁与 S6 透明还原）；把 `cited`、标准法规命中 `refs_hits` 与缺失类预检索 `search_preview` 前移打入 S5 证据包与仲裁输入；`build_taskbooks.py` 同步把 `S4-facts`、`S4-calc`、`S4-strong-articles` 补齐为内嵌原文上下文 + `doctools batch` + `out_writer` + `validate_out --mark-done`，并更新 7 份提示模板与 `SKILL.md`。

### Phase 2（切组与调度收尾：E4–E6）

- **E4 S4 均衡并组（槽位波次对齐）**：不动 `tasks/chapters/CHxx.json` 切分与 `deep_chapters` 门禁；`build_taskbooks.py` 的 `group_blocks()` 从“3KB 即切”升级为动态规划均衡并组（目标 ~18KB、上限 ≤36KB 且 ≤120 段、轻微优先同章聚合、组数按 4 槽波次对齐消除 `4n+1` 孤立尾波）。54 页 25 块规模从 16 组收敛为均衡的 8 组（2 满波）。
- **E5 调度去空转 + S8 按块解锁 + S7 并入派单板 + `watch` 提速与防漏派**：
  - `scripts/squad.py`：认领后仍有空闲槽位时提前冲刷积压候选（S5 ≥12 条、仲裁 ≥3 条、S6 ≥12 条）；deep 档下覆盖某速审块段落的 S4 组全部交卷即可通过 `s8_host.launch_fast_units()` 单独解锁该块（S4 全交齐后立刻补齐第 1 拨其余块）；支持 `--scope s7` / `--with-s7` 自动派发并回收 S7 分片；`watch`/`wait` 默认轮询间隔从 15s 降至 2s，`next` 新增 `--complete <id>` 合并命令，`watch --bind` 发现仍有未绑定 `runtime_run_id` 的在跑任务时输出 `unbound_running` 告警防漏派。
  - `scripts/writeback/comment_briefs.py`：`--prepare` 保留汇总任务书的同时自动拆出 1–4 份 `tasks/S7-brief-pNN.md` 分片（带 `validate_out --mark-done`），`--collect` 自动合并分片产出；`validate_out.py` 新增 `s7` 提要校验。
- **E6 `run.py` 续跑增量复用**：源稿 sha256 与上游配置未变且无 `--golden` 时，`--semantic-collect` / S7 收尾重跑自动复用已有 `extract/`、确定性证据、`facts/`、`calc/`（有新计算命题时自动重算）、`polish/final.json` 与 `tasks/`，并在 `run_config.json` 的 `last_run.reused_steps` 中记录；新增 `--force-rerun` 强制全量重算。

### 验证

- 新增 `tests/test_phase1_speed.py`（8 项）与 `tests/test_phase2_speed.py`（7 项），全量默认单测 **262 项 OK**（48.65s，含隔离守卫 `test_suite_isolation`）；山许产物级回归 `tests/shanxu_product_regression.py` **PASS**（未登记差异 0 处）。端到端真实报告墙钟降幅与召回对照待下一份真实报告实测补充。

## 33. 2026 大纲实测驱动的三轮质量与效率优化（P0/P1/P2，2026-12-31）

在真实超大综合技术大纲（`235 MB`、2584 段、113 张表，涵盖 5 县市 + 13 条中小河流 + 1 座大型水库）全链路实测复盘后，分 P0/P1/P2 落地以下修复与优化：

### P0：S8 速审防误吞 + 3 项确定性缺陷修复

- **S8 速审档判重改“定位 + 内容重合”与防黑洞兜底**（`scripts/open/s8_host.py`）：
  - `finalize_fast()` 新增 `_same_phase1()`，不再仅凭 `loc` 交集把同段/同表的不同问题全部判重，综合中文 bigram、文本相似度、引文重合、特征数值重合，并增加严重度保护（S8 严重度高两级如 A 对 C 时须高置信重合才允许归并）；
  - `s4_related()` 在 `semantic_report.json` 存在（已完成语义回收）后返回空、回收前跳过低置信候选，防止落选/低置信 S4 候选抑制 S8；`writeback()` 若在回收后 `dup_of_phase1` 未命中任何正式条目，照常入单不静默吞掉。
  - 2026 大纲实测副本对比：S8 重复率由 `0.842` 校准为 `0.281`，独立入单由 **9 条（A=0）** 恢复为 **41 条（A=4, B=17, C=20）**，原本被 C 级小问题或落选候选吞掉的 4 条独立 A 级重大缺陷全部入单，真重复条目仍正常归并。
- **确定性层 3 项实锤修复**：
  - `scripts/extract/lib_docx.py`：`CAPTION_RE` / `CAPTION_DEF_RE` 编号段由 `{1,3}` 放宽为 `{1,5}`，修复四级节号题注（如 `表 6.2.1.1-1`）截断导致的 `gram_007` 假重复（2026 大纲 7 组题注问题降至 2 组真实间断，5 组假重复清零）；
  - `scripts/evidence/deterministic_checks.py`：`_scan_pow10()` 兼容 Unicode 上标（`×10⁸`/`×10⁴`）与脱字符（`×10^8`），修复上标归一后 `std_001` 漏检 46 处 `10ⁿ` 与文字单位混用的回归；
  - `scripts/evidence/deterministic_checks.py`：`_to_3sig()` 去掉对负小数位的 `max(d, 0)` 截断，修复 ≥1000 流量整数修约建议输出原值（`11270 → 11300`、`15880 → 15900`）。

### P1：S4/S5/S6 算力与任务数减半（质量零损失）

- **S5 入口旁路低置信 + 窄化仲裁**（`scripts/issues/build_s5_packets.py`、`build_s5_arbitration.py`、`semantic_collect.py`、`scripts/squad.py`）：
  - 低于 `--semantic-min-confidence`（默认 `0.70`）的候选在 S5 入口直接旁路（记入 `s5_packets/index.json` 的 `skipped_low_confidence`），回收时直接进 `supplements.json`（`s5.decision="skipped_low_conf"`），不再白跑两遍复核与仲裁；
  - 新增 `needs_arbitration(decs, sev)`：仅涉及 `drop`（真假分歧）或 A 级重大问题的分歧才启动仲裁；非 A 级的 `keep/downgrade` 分歧由规则保守取 `downgrade`（`source="two_pass_conservative"`），审计记入 `arbitration.json` 的 `auto_downgrade`。
- **S6 精准路由**（`scripts/issues/build_s6_packets.py`、`semantic_collect.py`、`scripts/report/completion.py`）：
  - 新增 `needs_s6()`：A 级、外部标准/法规/计算复核、全文缺失类、引文超出 S5 窗口、单点无互证条目走 S6；其余非 A 级且文内双端原文已在 S5 两遍核实的纯内部条目跳过 S6（记 `skipped_internal_verified`），回收时标记 `s6.state="skipped_internal"` 并升为 `E3`。
- **超大文档 S4 按正文文本字节并组**（`scripts/issues/build_taskbooks.py`）：
  - 渲染正文超过 `200 KB` 且使用默认阈值时，自动改按正文字节并组（目标 `24 KB`、上限 `42 KB` / `180` 段）；中小文档（≤200 KB 正文）保持原 `18 KB JSON` 口径不变。
- **2026 大纲端到端模拟对比**：S4（62 → **20 组**）、S5 两遍（32 → **28 任务**，159 条低置信跳过）、S5 仲裁（11 → **1 任务**，45 条非 A 级保守降级）、S6（18 → **7 任务**，176 条文内互证跳过）；总语义任务数 **123 → 56（-54.5%）**，采纳问题数 **308 → 308（0 条损失）**。

### P2：多对象/分坝体事实归属加固 + Word 批注降噪开关

- **事实归属与冲突展示修复**（`scripts/facts/facts.py`）：
  - 同对象带动词前缀（如 `柘林水库` 与 `批复柘林水库`）归一到同一对象键，并扩充 `_OBJ_GENERIC_RE`（`非线性|已建|土坝|河川|处老` 等），修复核心概述段误入 `pending`；
  - 新增非水库设施（航运枢纽/拦河坝/电排站/泵站）、区域水库汇总（`已建水库249座`）、独立河流/模型集水面积与同级他对象子章节（`area_parent_prefixes`）排除；
  - 同一水库不同分建筑物（`主坝`/`Ⅰ～Ⅲ副坝`/溢洪道）各簇分体互斥时记 `sub_object_multi` 不报假冲突（同分体两值仍照常报冲突）；
  - 冲突摘要遇跨量级换算时同时展示原单位与折算值（如 `10.639亿m³（折合106390万m3）`）。
  - 2026 大纲实测（`--area 柘林水库`）：水库事实卡假冲突 **8 → 0**、待核实 **3 → 0**、未点名误归 **33 → 0**，集雨面积 `9340 km²` 与正常/设计/校核洪水位全部准确识别。
- **Word 批注严重度阈值**（`scripts/run.py`、`scripts/writeback/attach_comments.py`、`verify_revisions.py`）：新增 `--writeback-min-sev {A,B,C,D}`（默认 `D` 全写回；大报告可设 `B` 仅把 A/B 级写入 Word 批注，C 级保留在 HTML/MD 报告），写回报告与终检期望批注数自动对齐。

### 验证

- 新增回归用例 11 项（`test_open.py`、`test_fixes.py`、`test_phase2_speed.py`、`test_attribution.py`），全量默认单测 **273 项 OK**；山许产物级回归 `tests/shanxu_product_regression.py` **PASS**（未登记差异 0 处）。

## 34. 确定性补强与收口合并：表内算术复算 + 单位一致性（含子域隔离）+ 问题级归并 + S8 公开/内部分离（2026-12-31）

合入另一台工作站基于首轮深度校审复盘落地的四类确定性补强，并在 `2026大纲` 实测反馈上补齐 `length` 物理子域隔离与并列自比修复：

- **表内算术复算**（`scripts/evidence/table_arithmetic.py`、`table_arith_merge.py`，由 `semantic_collect.py` 自动调用）：对合计/总计行、平均行、最大/最小行、小计/合计列及灌溉制度表阶段天数与合计做独立复算并写 `table_arithmetic.json`；“语义优先、机器补漏”幂等执行，仅语义未覆盖的表才补立 `source=table_arith`（E1、B、comment）。
- **单位/数量级一致性检查**（`scripts/evidence/unit_consistency.py`，由 `semantic_collect.py` 在表算术之后、问题归并之前调用）：复用 `numeric_units.py` 抽取的“数值+单位”，做**同值异单位**（≥4 位有效数字、同量纲）与同句**分量超总量**两类严格判定并写 `unit_consistency.json`，表格单元格定位统一归一为表号字符串，仅未覆盖异常补立 `source=unit_consistency`（`req=unit_001`、E1、B、comment）。
  - **跨子域隔离与并列修复**：针对 `2026大纲` 实测中“洪峰水位/设计洪水位（m）”与“省道/乡村道路长度（km）”纯数值巧合误报（`41.79`、`70.13`），为 `length` 量纲增加物理子域隔离（`rain` 降雨/蒸发、`elev` 水位/高程、`linear` 道路/河长/堤线、`section` 管径/断面），按最靠近数值的紧邻指标词判定，互异子域不再碰撞（同子域仍照常检出）；同时修复 1:1 并列时 top 桶与自身对比产生 `ratio=1` 的缺陷。`2026大纲` 全文 5338 条数值+单位验证 0 误报。
- **问题级同根因归并**（`scripts/issues/issue_dedup.py`，接入 `semantic_collect.py`）：在候选级去重之后对 `fix=comment` 条目按可审计规则/阈值（`EXACT_SIM`/`SAME_REQ_SIM`/`PARAPHRASE_SIM`/`NUM_OVERLAP`）做第二道同根因归并，保留证据更充分的主条目，被并条目完整归档至 `merged_duplicates` 与 `issue_dedup.json`，主条目附 `related_locs`；自动修订（`revise`）不参与。
- **S8 公开/内部分离、批注来源标签、`watch` 阶段宽限与计算证据受限**：
  - `scripts/open/s8_host.py` 拆分公开 `disposition_text()` 与内部 `disposition_internal_text()`，不再把“依据/同值核对/去哪核实/报告内定不了的原因”拼进公开问题单与 Word 批注；
  - `scripts/writeback/comment_format.py` 与 `scripts/report/build_report.py` 增补 `table_arith`、`unit_consistency` 来源展示及去重口径 `dedup_accounting()`（将归并前/归并后与后续追加条目分列）；
  - `scripts/squad.py` `watch` 默认空闲告警阈值按阶段放宽（S4/S5/S6 15 分钟、S8 20 分钟，`--stall-min` 仍可显式覆盖，只告警不重派）；
  - `scripts/report/completion.py` 对 `calc_checks.json` 非空且全部 `skip/na` 并写清原因的命题标为 `limited`（证据受限，不算未完成、不降级可交付判定、不要求重跑）。

### 验证

- 新增 `tests/test_table_arithmetic.py`、`tests/test_unit_consistency.py`（含 `length` 跨子域防误报与并列回归 12 项）、`tests/test_issue_dedup.py` 及 `test_completion.py`/`test_open.py`/`test_rework.py`/`test_squad.py` 回归，全量默认单测 **307 项 OK**；山许产物级回归 `tests/shanxu_product_regression.py` **PASS**（未登记差异 0 处）。
