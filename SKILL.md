---
name: design-report-deep-review
description: 对水利工程设计报告（.docx）做深度校审：统一抽取、旧 42 条口径回归、23 张事实卡与跨章一致性、计算复核、语义提案回收、Word 修订与批注、HTML/Markdown 校审报告、质量门禁与 S4/S5/S6 任务书。当用户要“深度校审/审查报告/查跨章矛盾/核对报告数字与事实/要带修订和批注的校审稿”时使用；区别于只做清单快审的 design-report-review、只做段落润色的 docx-paragraph-polish。一期覆盖 core+hydro 两个包，并可按内容自动加 reservoir（水库）包；不自动调用模型。
---

# design-report-deep-review（一期 · 返工版）

全新、自包含的深度校审 skill。只读本目录 `scripts/`、`packages/`、`references/`、`templates/` 和命令行传入的源文档（旧金标准仅用于回归）；不 import、不读取、不修改两个旧 skill。所有运行产物放 `_run/<slug>/`，源 docx 只读。完整口径见 [README.md](README.md)，可复跑证据见 [tests/SELF_TEST.md](tests/SELF_TEST.md)。

## 适用与边界

- 输入：中文水利工程设计报告 `.docx`。安徽样例 1650 段/98 表；七星样例 417 段/41 表，均可跑。
- 适用：深度校审、跨章事实一致性、计算复核、带 Word 修订/批注的校审稿。
- 不做：纯排版、纯润色；完整规范条文库、core/hydro/reservoir 之外的专业检查包、整改闭环表（方案 §1.3，一期不做）。
- **不自动调用 LLM**：脚本负责抽取/复算/回扫/合并/门禁；S4/S5/S6 的语义候选由使用本 skill 的 agent 或人写文件产生，再用 `--semantic-collect` 回收。没有执行任务书时不能宣称语义审查完成。

## 运行前检查

1. 工作目录为 skill 根目录（或把脚本换成绝对路径）。`python -c "import docx; print(docx.__version__)"` 应为 **1.2.0**；缺依赖 `python -m pip install -r requirements.txt`。
2. `tests/golden/` 是只读回归基线；不要为运行结果改它。
3. 山西山许只有冻结产物、无源 docx：只跑 `python tests/shanxu_product_regression.py`，不能冒充全链路测试。

## 启动前必做：先向用户确认选项（硬性）

**运行 `run.py` 之前，必须先把下面这些选择列给用户、等用户确认；用户答复前不得执行，也不得直接加 `--yes` 跳过询问。** 有默认值也要问（默认值只是推荐，不是可以替用户拍板的理由）：

| 项 | 选项 | 默认/推荐 |
|---|---|---|
| ① 校审深度 | `--mode fast` 常规（按旧证据切片）/ `--mode deep` 整章深度（按二/三级标题切整章出任务书） | 推荐 `fast`（时间短）或 `deep`（更细） |
| ② 逐段润色 | `--polish yes/no`（两遍改写+仲裁+查证，工作量大） | 默认 `yes` |
| ③ 强制性条文逐条对照 | `--strong-articles yes/no`（只生成 11 条对照任务书，不自动判合规） | 默认 `no` |
| ④ 检查包 | `--packages core,hydro,reservoir`（按报告内容推荐 hydro / reservoir，换了报告先确认） | 脚本会先推荐，推荐值给用户确认 |
| ⑤ 开放审查及档位 | `--open yes/no`；选是再选 `--open-tier`：`fast` 速审约 1 小时 / `full` 完整约 8 小时 / `deep` 深度约 12 小时 | 默认开 + 速审 |

**不问的两项**（默认/自定，不列入确认清单）：开放审查写回 Word 批注默认开（`--open-writeback no` 可关）；事实卡对象名 `--area` 由 agent 按报告内容自行指定（默认「两湖」只适用安徽样例，如 `--area 瓦埠湖` / `--area 七星水库`）。

拿到用户答复后，带**显式参数**（可加 `--yes` 表示用户已确认）执行；用户明确说“都用默认 / 你定”才可以只带 `--yes` 执行。
**脚本护栏**：非交互终端（agent 在 shell 里跑）、未传 `--yes`、且该运行目录此前未经确认（`run_config.json` 里没有 `confirmed=true`）时，`run.py` 不会静默按默认值开跑：它会打印上面这份待确认清单（含默认值）并以**退出码 2** 退出，等确认后重跑。已确认过的运行目录重跑（如收尾 `--semantic-collect`）可省略 `--yes`；强制重新确认就删 `run_config.json` 或换新运行目录。

**续跑沿用已确认的配置（2026-12-24）**：同一份报告从启动到回收用同一个运行目录，命令行没给的字段继承上一轮的生效值——五项确认，以及 `--area`、开放写回、`--golden/--legacy-findings/--allow/--deep-baseline`、`--semantic-min-confidence`；`--skip-gate`、`--no-writeback`、`--semantic-collect` 只对本次生效，不沿用。`run_config.json` 记录源稿规范路径、内容摘要、配置版本与最终生效值。

| 情形 | 结果 |
|---|---|
| 原稿、原目录，只带收尾参数（如 `--semantic-collect`） | 沿用首轮配置，不再按默认值重算（首轮选的深度档、关闭项、对象名都保持） |
| 显式传入的字段与已确认配置不同（如首轮 deep，续跑传 `--mode fast`） | 先列差异，**退出码 2**；用户确认后带 `--yes` 才执行，变化记入 `run_config.json` 的 `history` |
| `--area` 或检查包与首轮不同 | **退出码 3**，换新的运行目录（对象和规则变了，旧任务书、旧证据不能混用） |
| 源稿内容与首轮不同（同路径换稿、同名异稿） | **退出码 3**，旧目录原封不动；要审新稿换新目录，要回收旧任务用首轮那份源稿 |
| 升级前建的旧目录（配置里没有源稿摘要） | **退出码 3**；向用户核实当前文件就是当时的原稿后，加 `--adopt-source` 登记后续跑 |

被拒绝或待确认时运行目录一个字节都不动；参数、检查包、输入和确认全部通过之后才清理旧的门禁/终检报告。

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

# 新报告：先按上面「启动前必做」向用户确认 5 项，再带显式参数（+ --yes 表示用户已确认）执行；
# 交互终端里脚本会逐项询问（第 0 项深度、第 1 项润色、第 2 项强条、第 3 项检查包、第 4 项开放审查及档位）；
# 写回批注默认开、--area 由 agent 按报告指定，这两项不询问；
# 非交互且无 --yes 会打印待确认清单并 exit 2。以下写法仅示意“用户已确认”后的执行：
python -X utf8 scripts/run.py "D:\path\to\报告.docx" --out _run/<slug> --mode fast --polish yes --strong-articles no --packages core,hydro --open yes --open-tier fast --yes
```

- 退出码 0 = 门禁 PASS（有 N/A 时其余 PASS）；1 = 某步失败或门禁 FAIL；2 = 启动选项未经确认（非交互未传 `--yes`，或显式参数与已确认配置不同，脚本已打印待确认清单/差异，未执行流水线）；3 = 拒绝复用运行目录（源稿换了、对象名或检查包变了、旧目录没有源稿摘要）。日志 `<out>/run.log`；配置、运行状态与退出码 `<out>/run_config.json`；机读门禁 `<out>/gate/gate_report.json`。**门禁 FAIL 不得交付**；`--skip-gate`/`--no-writeback` 仅调试。
- 主要开关：`--polish auto/no/yes`（默认 auto，即开；`--polish no` 才关闭润色阶段）、`--strong-articles auto/no/yes`（默认 no；交互时询问；只生成任务书）、`--packages core,hydro,reservoir`、`--open auto/no/yes`（默认 auto，即开）、`--open-writeback auto/no/yes`（默认 auto，即开）、`--open-tier auto/fast/full/standard/deep`（默认 auto：交互时选档，非交互回退速审档）、`--mode fast/deep`、`--golden <dir>`、`--legacy-findings <json>`、`--allow <csv>`、`--deep-baseline <json>`、`--semantic-collect`。全部见 `python scripts/run.py --help`。

### 启动确认（方案 §4）

**agent 侧硬性前置**：运行 `run.py` 前必须按上文「启动前必做」把选项交给用户确认，再带显式参数（+ `--yes`）执行；不得因为选项都有默认值就静默跳过确认。

脚本的交互确认（仅 TTY 交互终端且未传 `--yes` 时触发）：0. 是否用整章深度档（`--mode deep`）？默认按当前值；① 逐段润色？默认是（可回 n 关闭）；② 强制性条文逐条对照？必问，默认否（只加任务书，不自动判）；③ 检查包？先自动推荐，回车接受或手输修改；④ 做开放审查？默认是；选是后接着选档（1 速审档约 1 小时 / 2 完整档约 8 小时 / 3 深度档约 12 小时，回车速审）。开放写回默认开、`--area` 由 agent 按报告指定，这两项不问；`--open-writeback no` 可关写回。选择与 `confirmed` 标记写入 `run_config.json`。可识别的包是 `core/hydro/reservoir`，其他包会报错。

**非交互护栏**：非 TTY、未传 `--yes` 且该运行目录没有 `confirmed=true` 的 `run_config.json` 时，`run.py` 不按默认值开跑：打印待确认清单（含每项默认值）并**退出码 2**，不执行流水线。带 `--yes`（表示已获用户确认）或该查看已有 `confirmed=true` 的运行目录时才继续；新目录里 `--yes` 下的取值：校审深度按 `--mode`（默认 fast）、逐段润色开、强条否、自动推荐包、开放审查开并写回（未指定 `--open-tier` 用速审档）；已有目录沿用上面“续跑沿用已确认的配置”。

**审完了吗（交付判定，2026-12-24）**：校审报告首页第一屏（HTML 与 Markdown）是“零、审完了吗”，`run.py` 收尾也会打印同一段，机读在 `<out>/completion.json`。判定只有三种：**可交付**（门禁通过、已选任务全部交卷并回收、Word 已写回并终检）/ **阶段性结果**（门禁通过但还有没做完的，按阶段列出待交或失败的任务 ID 与续跑动作）/ **阻止正式交付**（门禁 FAIL、被跳过或没跑，列出失败项或待执行的检查）；另列证据限制（语义条目的证据等级、未查证的补充建议、N/A 的门禁项、旧 42 条是重放而不是重审）。它读的是本轮配置、任务书清单、派单板账本、实际产出与回收记录：手工执行的任务书按有效产出计入；没有派单板时不默认全部完成；动态生成的 S5/S6 要等上游交齐才算数。**最终回复照这一段说，不要只凭退出码 0 或门禁 PASS 说“审完了”**。随时可查：`python -X utf8 scripts/report/completion.py --run <out>`（退出码 0 可交付 / 2 阶段性结果 / 1 阻止交付）。

## 流水线与产物
## 语义阶段怎么跑（S4 → S5 → S6 → 回收）

**先看：派活统一走 `scripts/squad.py` 的四槽派单板（2026-12-22；2026-12-23 流水化）。** `run.py` 出好任务书后：

```powershell
python -X utf8 scripts/squad.py --run <out> --lean --json next              # 默认 --scope all；只跑语义用 --scope semantic，只跑开放用 --scope s8
# 一条后台命令做两件事：先把刚派出这一批的 run id 绑上，再守候到有人交卷或卡住就退出
python -X utf8 scripts/squad.py --run <out> --json watch --timeout 1800 --bind <task_id>=<runtime_run_id> --bind <task_id>=<runtime_run_id>
python -X utf8 scripts/squad.py --run <out> --lean --json complete <task_id>   # 收到运行时“子代理已完成”时（仍校验输出）
python -X utf8 scripts/squad.py --run <out> --lean --json status
```

- **精简模式 `--lean`（2026-12-23）**：`next` / `wait` / `status` 的输出只留派单要用的字段；每个认领的任务把“契约 + 任务书全文”合成一个文件（`assignments[].prompt_file`），`prompt` 只是一句指向它的话。主会话每派一个任务少输出一千多字，worker 一次 Read 就拿到全部指令、少一轮。不加 `--lean` 时与原来一样（`prompt` 是完整契约，`taskbook` 另读）。
- `next` 按**全局空槽**（S4/S5/S6/S8 共用，默认上限 4；`--slots` 可调到 16，8 路实测见 README §23——默认仍 4：8 路只把单位时间完成数提高约 18%、单任务均时 +21%，内存余量够（空闲 ≥10.9 GB））返回 `assignments[]`；把这一批的 `prompt` **一条消息同时派出**（默认的通用子代理即可）。认领顺序：S4 → S5 两遍 → 仲裁 → S6 → S8（S8 与语义链无关，只填空槽）；同级里证据包长的先派，收尾时尾部短。不要自己从长清单里扣“在跑的”，不要按整批等，也不要写固定次数的 `sleep` 轮询。
- 子代理读完 `taskbook`、把输出写到 `output`；**全部做完并写完**后，最后一步写 `tasks/squad/done/<task_id>.json`（`{"task_id":"…","status":"done"}`）。只写了一半、只回报 `outcome=finding` 或只写计划不算完成。下次 `next` 会自动收完成标记；运行时通知已到但标记没落盘时用 `complete <id>`。`fail <id> --note …` 把任务记失败并放槽；`retry <id>` 才重新待派（`retry --force` 可对已确认死掉的 running 任务强重新派）；`wait --timeout 600` 在一条命令里等空槽（会被运行时完成通知唤醒的主会话不用 wait）。
- **落盘纪律与租约兜底**：worker 的 prompt 要求**开工第一件事先落盘合法 JSON 骨架，之后每完成 1–2 条整体重写一次输出文件**，每次重写顺手写进度心跳 `tasks/squad/progress/<task_id>.json`；重派时已有部分输出，prompt 自动指出“已覆盖 N/M 个 key、只补剩余”。`--lease-min`（默认 25 分钟）只是慢兜底：输出/心跳/`claimed_at` 的最后更新时间超时后，标 `failed(lease_expired)`，未到 `--max-attempts`（默认 3）就回 `pending` 等下一次 `next` 认领，到上限标 `dead` 等人工（确认旧进程已死才可 `retry --force`）。`status` / `next` 的 running 项显示 `attempts`、`idle_min`、进度。
- **不能只等失败通知（2026-12-22 复测）**：复测有一次 worker 写完空骨架后退出，运行时没有推送失败通知。派出后要**立刻 `bind <task_id> <runtime_run_id>`**，并用后台工具启动 `watch`：它只读账本与文件 mtime；同 scope 的 running 写出 done 标记即唤醒（`done_marker`），超过 `--stall-min`（默认 5 分钟）无输出/心跳更新也唤醒（`stalled`，附 `idle_min`、进度与处置建议）。它**不认领、不收卷、不杀/不重派仍可能存活的 worker**；回执在 `tasks/squad/watch_result.json`。唤醒后：`done_marker` → `next`（或 `complete`）；`stalled` → 先向运行时确认它是否活着。活着就发 steer：“停止扩展调研，立刻把已有结论写入输出并更新进度”，否则用已绑定的 run id `reconcile --failed-run <id>`；已确认进程死掉也可 `retry --force`。**worker 常见病是无休止查资料/连续几十次调用不落盘，强推落盘比等它自己交卷有效；不要因久等就认为它死了。**
- **主动对账缺口的失败**：主会话能拿到运行时“当前仍存活”的完整 run-id 集时，保存为 JSON 数组（或 `{"active_run_ids":[...]}`），运行 `python -X utf8 scripts/squad.py --run <out> --scope semantic --json runtime-sync --active-file <snapshot.json>`。它先收合法 done；再只把**已绑定且不在完整存活快照中**的 running 任务按重试上限回 pending/dead（`runtime_missing`）；未绑定的运行任务只列入 `unverified` 提醒，绝不猜着回收。快照必须完整且与取名单时点一致；空集也须显式给 `[]` 文件，不传输入会拒绝。每次重派/重新认领都会 retire 旧 `runtime_run_id`，**旧 run 的迟到通知不会误伤新尝试，但新 worker 派出后必须重新 bind**。
- **流水化（2026-12-23）**：`next` 内的刷新按批推进，链上每一步都不等上一步全部交齐。S4 交一组就把它产出的候选打进 S5 证据包，没打包的攒够 32 条或 90KB 就发一批两遍复核（不到半批的零头留给后面的候选凑批，S4 交齐那一次全发）；某一批两遍都交了，票齐而结论不同的攒够 6 条就出仲裁片（每片 ≤14 条；两遍全交齐后不论多少都出）；定了的候选（两遍一致或经仲裁）攒够 24 条或 110KB 就进 S6，**置信度低于 0.70 的不进 S6**；S4、两遍、仲裁、S6 都交卷后自动 `semantic_collect` 回收。`semantic_phase` 报的是链上最早没收口的那一步。账本里的 S4 任务与 `tasks/index.json` 对不上（任务重新并过组）时会停下并在 `notes` 里说明——换新的运行目录，或删掉 `tasks/squad/board.json` 重跑。S8（速审/完整/深度）也经 `s8_host` 出任务，汇进同一账本。旧的手工 `build_*` / `s8_host.py --stage dispatch` 命令仍可调试，但不记槽、不代替派单板。

1. **S4**：deep 档按任务组出任务书 `tasks/S4-deep-G01…`（不足 3KB 的章节块并入相邻块；进贤 25 块 → 16 组；旧目录是一块一份的 `S4-deep-CHxx`）。每份任务书自带这一组的全文（段落带段落号、表格带网格）、42 条旧口径、脚本在这一组已查出的结果、查证工具命令和文末的校验命令——**worker 不必、也不该再去读 `scripts/`、README、SKILL.md**。产出 `tasks/out/<task_id>.json`，每条候选带 `candidate_key`（`<task_id>#<下标>`）；写完成标记前先跑任务书末尾的校验命令（`scripts/issues/validate_out.py`），最后一行是 `OK` 才算写完。查原文只用任务书给的查证工具：`python -X utf8 scripts/open/doctools.py --run "<out>" --line <任务id> --compact <search|read|table|evidence|calc|refs>`（任务 id 作 line：只记轨迹、不占预算）。
2. **S5 证据包**：派单板自动打（增量追加、按条数和字节数切批）。手工调试：`python scripts/issues/build_s5_packets.py --run <out> [--batch-size 32] [--max-bytes 92160] [--incremental]` → `tasks/s5_packets/batchNN.json`（每条候选定位处的原文段落、前后段、表格网格）。**不要让复核者自己逐条回查 doc.json**——128 条候选实测 40 多分钟无输出。长表始终带表头与引文所在行前后各 6 行；`quote_outside_evidence=true` 的（多格拼接、跨行）必须读完整表格，不能据残表下结论。
3. **S5 两遍**：每批各做一遍独立复核，写 `tasks/out/S5-pass1-bNN.json` 与 `S5-pass2-bNN.json`（`passes.pass1` / `passes.pass2`）。**两个文件、两个独立上下文才算两票**，同一文件里写两遍记 `single_pass`。条目带 `decision`/`reason`/`new_sev`/`restated_detail`：`downgrade` 必须给 `restated_detail`（降级后仍成立的陈述），回收器用它取代原陈述；`new_sev` 在 keep 时取较低者、downgrade 时直接采用。
4. **仲裁**：`python scripts/issues/build_s5_arbitration.py --run <out>` → `tasks/s5_packets/arbitration.json`；对 `conflicts` 逐条裁决，写 `tasks/out/S5-arbitration.json`（`arbitration` 数组；条目多时拆成分片 `S5-arb-bNN.json`，每片不超过 14 条、两个仲裁者并行）。两遍一致或经仲裁的才进入下一步。
5. **S6 证据包**：`python scripts/issues/build_s6_packets.py --run <out> [--min-confidence 0.7] [--only-keys 文件]` → `tasks/s6_packets/batchNN.json`，每条带定位处原文和**问题陈述里引用到的每个段落/表格原文**（`cited`），查证者不必回查；`--min-confidence` 与回收阈值一致可省掉必被阈值拦下的条目；仲裁后新增的条目用 `--only-keys` 只打包这些。逐批查证，写 `tasks/out/S6-verify-bNN.json`（`verified` 数组；`ok=false` 被拒收；`ok=true` 且给 `source` 才把 `evi` 从 E4 升到 E2/E3——全判 ok 却不给出处，这一遍等于白做）。陈述只是节号、段落号写错而实质成立的，查证者给 `restated_detail`（更正后的完整陈述）并判 `ok=true`，回收器用它取代原陈述；S6 判不通过的条目交回重议后，主审人可写 `S6-manual-*.json` 覆盖（回收结果标 `manual_override`）。回收报告会汇总 S6，出现“全部通过且零出处”时告警。
6. **回收**：`python -X utf8 scripts/run.py "<docx>" --out <out> --yes --semantic-collect [--semantic-min-confidence 0.6] [--area <对象名>]`。续跑沿用这个目录已确认的配置，不必逐项重带首轮参数；但**不要在收尾时改对象名、深度档或关闭项**——显式传入且与首轮不同会先列差异（退出码 2），`--area`/检查包不同直接被拒（退出码 3）。源稿必须是首轮那一份（按内容摘要核对）。
7. **S7 批注提要（写回前，面向作者的批注三行：要点 + 问题描述 + 建议；交付前必做）**：问题单定稿后跑 `python -X utf8 scripts/writeback/comment_briefs.py --run <out> --prepare`，按 `tasks/S7-comment-brief.md` 给每条 `fix=comment` 问题写提要 `tasks/out/S7-comment-brief.json`（`[{"id":"I0001","title":"…","detail":"…","advice":"…"}]`；`title` 写哪里/什么不对，≤22 字；`detail` **必填**，1～3 句写清“问题是什么 + 依据是什么”，≤150 字；`advice` 写怎么改/核实什么，≤50 字；不写段落号/问题编号/证据等级）。只给 title+advice 的旧两行提要会被 `--collect` 拒收（2026-12-23 用户反馈“批注中的问题描述过于简单”后由两行扩成三行）。写完 `python -X utf8 scripts/writeback/comment_briefs.py --run <out> --collect` 校验并落 `writeback/comment_briefs.json`，再跑写回。**没有提要时 `attach_comments` 的确定性压缩兜底会把话截成半句（如「…改为“在余干县大溪…”」），读者会当成问题没进 Word（2026-12-23 进贤实测 40/74 条带省略号，用户中招）**；`run.py` 与 `attach_comments` 现在会打印 `[警告] S7 批注提要未生效`，交付前确认 `writeback/attach_report.json` 的 `briefs_fallback == 0`。提要可由主会话直接写，也可派子代理写（74 条拆 4 份约 3 分钟）；`issues.json` 重跑后 id 变了要重新 prepare/collect。重跑 `run.py` 收尾**必须带 `--semantic-collect`**，否则 `build_issues` 会把语义问题冲掉（实测 74→6）。

**派子代理的纪律**：同时在跑的不超过 4 个（两份报告实测时 15 个以上并发把运行时内存耗尽，后台任务全部中断且没写出结果）——这是**全局**槽位，S4/S5/S6/S8 共用 `scripts/squad.py` 的账，不按阶段各算 4 个；默认 4，确需补槽可用 `--slots` 调到至多 16（8 路重上下文实测内存余量 10.9 GB、吞吐只 +18%，默认不放开，见 README §23）；每个子代理只读一个文件、只写一个文件；要求它**开工先落盘合法 JSON 骨架、每完成 1–2 条就把已有结果整体重写进输出文件并写进度心跳**，**全部完成后再写 `tasks/squad/done/<task_id>.json`**。每收到一个完成通知就 `squad next` 补槽，不要等整批。

回收器口径：语义候选一律 `fix=comment`；S5 须两遍一致或经仲裁，单遍判定不进问题单；`human_verified` 只对 manual-/human-/三审 文件生效；语义条目 `evi` 一律 E4，只有 S6 通过且给出证据出处时升级；跨定位的同源判重从严——一方陈述引用了另一方的定位，且两份陈述的数值集合重合度 ≥0.6 才判同源（节号、年份、概数不算特征数值；溪山实测首版规则只要求“引用了对方定位＋共有数值”，128 条里 25 条被误判，等于悄悄丢掉真问题）；其余重复由复核/查证者在条目里写 `duplicate_of`（另一候选的 `candidate_key`）指明，回收器照办并留痕；解析失败与未识别的 schema 记入 `semantic_report.json`；回收后 `issues_stats.json` 同步刷新。

**低置信补充建议**：置信度低于 `--semantic-min-confidence`（默认 0.70）、但去重与 S5 两遍一致（或经仲裁）的候选，**不进问题单、不写批注，也不做 S6 查证**（2026-12-23 起：近四次运行 446 条查证只拦下 1 条，46 条低置信候选也全部通过），写 `supplements.json` 并在报告“低置信补充建议”一节单列，表里逐条标“未查证”。没过复核的低置信候选保留真实状态（`pending_s5` / `pass_conflict` …），不再笼统记 `low_confidence`。主清单候选与补充建议同源时由主清单候选承载，补充建议让位并在 `suggestions.json` 记 `duplicate`（溪山实测：置信 0.85、人工复核过的那条曾被先到的低置信候选吸收）。要把补充建议并入主清单，降低阈值重跑。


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
| `<报告名>-校审修订.docx` | Word 修订+批注；拒绝修订应严格还原源文本。**批注三行**（面向报告作者，`scripts/writeback/comment_format.py`）：`【等级】要点`（≤22字，加粗）+ 问题描述（`detail`，≤150字）+ `建议：动作`（≤50字）；S7 提要先写进 `writeback/comment_briefs.json`，缺失时确定性压缩兜底（仅两行）。不复述原文引文、不写`详情见校审报告`、不列位置/证据等级/复核过程，不出现问题编号、证据等级、检查包、段落号；完整依据留在报告与 `issues.json` |
| `tasks/index.json`、`tasks/S4-deep-Gxx`、`tasks/out/README.md` | S4/S5/S6 任务与候选文件约定；deep 按任务组出 `S4-deep-G01…`（不足 3KB 的章并入相邻块），每份自带全文、旧口径、本章确定性结果、查证与校验命令 |
| `suggestions.json`、`semantic_report.json` | 回收审计、未采纳原因（去重/待复核/S5 冲突/S6 拒） |
| `supplements.json` | 低置信补充建议：两遍复核一致、只差置信度；不进问题单、不写批注、不做 S6 查证（报告里标“未查证”） |
| `open/summary.json`、`open/findings.json`、`open/trace.jsonl` | 开放审查（S8，默认开，`--open no` 关闭）：调查线统计、发现（后果 × 把握定级）、每次工具调用的轨迹；过了复核和定论的发现默认入单并写 Word 批注（`--open-writeback no` 只进报告） |
| `calc/pending_propositions.json`、`calc_propositions.json` | 待复核计算命题（缺口与候选线索）；回收后的命题（来自 `tasks/out/S4-calc*.json`） |

## 开放审查层（S8）怎么跑（方案 §15、§15.18）

一期的注意力由检查清单决定；开放层反过来——看什么、问什么由读的人定，脚本只管过程与证据。**2026-12-22 起默认开，且交互启动时必须选档**：不传 `--open` 即 `auto`，交互第 4 项问“是否做开放审查”（默认是），答是后立刻选档（1 速审档约 1 小时 / 2 完整档约 8 小时 / 3 深度档约 12 小时，回车速审档）；`--open-tier full` / `--open-tier deep` 等显式指定可跳过问档；非交互或 `--yes` 未指定 `--open-tier` 时回退速审档；`--open no` 关闭整层。**速审档**按“100 页的报告 1 小时出结果”设计（2026-12-20 定 30 分钟，2026-12-21 用户放宽到 1 小时），溪山、瓦埠湖实测从派出读者到出报告 13～15 分钟。原来的完整档（规划者 + 调查 + 独立复核 + 定论 + 归并，8 小时上下）保留为显式选项 `--open-tier full`，深度档 12 小时上下、要 `--open-tier deep`。过了复核和定论的发现默认入单并写回 Word 批注（`--open-writeback no` 只进报告，`--open no` 时整层关）。强模型才跑这一层。

### 速审档（启动选 1）

**一拨 4 个读者各读全文的四分之一，直接在发现里写处置；核对、合并、出报告全由脚本做。** 没有规划者、独立复核、定论包、归并者——2026-12-20 从两份样例的轨迹量出来：调查线每个任务真正调工具只有 1～10 分钟，时间花在任务数（标准档 85 个）和派发节奏上；产出主要来自按章通读；复核推翻的只占 2%、削弱约 10%。

1. **发线**（派单板在认领那一刻发；流水线里只准备）：`s8_host.py --stage prepare` 生成预算、章节地图与范围；全文按文档顺序分成 4 块（`open/budget.json` 的 `units`；每块不超过 300 段、4 万字符，超了就多分一块；十几段的小文档就一块），每段只归一块，块界尽量落在章的起点上。每块一份读者任务书 `tasks/S8-line-Lxx.md`：附这一块的全文、一期在这一块已查出的问题（不重复报）、深度审查（S4）在这一块已报的候选（深度档下读者等 S4 交齐才发线；候选还没复核、也还没进问题单，不列出来读者会再报一遍——进贤实测重复率 0.857、没有一条独立入单）、经过这一块的数值事实卡、处置规则。读者 22 分钟（`deadline_min`）、25 步、最多 12 条（`max_findings`）；**截止时刻从被认领那一刻起算**（任务书在排队时早就写好了，从发线起算的话轮到读者开工多半已过期），记在 `open/deadline.json`，到点工具返回 `time_up` 不再执行。
2. **派读者**：`python -X utf8 scripts/squad.py --run <out> --lean --json next`（默认 `--scope all`，只做开放层可加 `--scope s8`）让 `s8_host` 出读者任务书（`S8-line-Lxx`，任务 id 是 `Lxx`）并认领空槽，返回里的 `s8_deadline` 是各线刷新后的截止时刻；**同一条消息把 `assignments[].prompt` 全部派出**（S4–S6 与 S8 共用全局槽位，默认 4、`--slots` 可调到 16；读者排在语义链后面，只填空槽）。**旧的“每 20～30 秒看一次 out/trace、别结束本轮”做法作废**：读者把 `outcome` 写成 `finding` 后常常还在往里加条，只有输出写完才写 `tasks/squad/done/<id>.json`；运行时通知到达后用 `squad complete <id>`，或下一次 `squad next` 收完成标记并补槽。
3. **收卷**：读者都回报后重跑 `s8_host.py --run <out>`（不到 1 秒）。引文逐条核对（必须逐字出自该段落或表格，核不过的不成立）；读者写的处置过**与定论者同一套核对**——原文唯一命中、新数值在报告别处有同值（表号图号条款号连字样找）、A 级改数字带连锁的退为需核实、整套改法有一处不过就整套退、陈述带“疑似/可能/请核实”的不算定论——没给处置或不合约的退为需核实并写明原因；两块各报一次的同一个问题由脚本并（定位有交集、处置相同、已确定的事实里有相同的数字或文字大半相同），处置不同的不并、互相标“同一处另见”。发现标“未经独立复核”，与一期的重复按定位相交判。结果在 `open/dispositions.json`，报告“七·补”按“直接改／需补充／需核实”三张表列出。读者全部交卷后重跑 `scripts/run.py`（与启动同参数）或 `s8_host.py --stage auto` 收卷出报告；速审档只要 `open/lines_wave1.json` 已存在，重跑 run.py 就会走 auto（收卷 + 重新并入开放发现），不再只 prepare。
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

11. **连续补位（2026-12-21 调度提速；2026-12-22 改走统一派单板）**：完整档/深度档不要整批等完再派。用 `python -X utf8 scripts/squad.py --run <out> --json next`（必要时 `--scope s8`）刷新：脚本先收卷、给已复核保留的发现出复核/定论任务书，再把 `s8_host.ready_tasks()` 当前可派的任务收入同一本账并**认领**（无需、也不要再从清单手工扣“正在跑”）。每收到子代理交卷（`complete`，或它写了 done 后下一次 `next`）立刻再 `next` 补槽，全局 ≤4（默认；`--slots` 可调到 16）；复核包可以同剩余调查线并行，某章复核收口就出该章定论包，不等别的章。速审档仍按原预算规则整拨续派（一波 4 个都收齐、时间还够才出下一拨，不在这一拨内部逐槽补位）。`S8-reconcile.md` 要等所有波次的线、复核（含深度档第二复核）都收口才出。旧 `s8_host.py --run <out> --stage dispatch` 只是只读清单，不再用于派活记账。

**规则口径**（两份报告实测后定的）：约束过程，放开内容。该写成规则的是——拿什么作证、遇到线索怎么追（调工具，不凭记忆下结论）、何时停、产出什么、谁判；不该写成规则的是——查哪些维度、按什么顺序、每章找出几条。自主度放开的每一步都必须产出一个可核对的东西：错在原文的发现必须引原文并过核对；缺失类发现（该做没做、正文没回答）的证据是检索轨迹和最近相关段落；钉不住证据的只记疑点；不指向具体段落的通用说教直接丢弃；模型的工程常识只能用来提问，不能单独作为结论。

**写回与隔离**：2026-12-22 起开放层默认开，过了复核和定论的发现**默认入单并写 Word 批注**（`--open-writeback no` 只进报告，`--open no` 整层关）：`source=open`、要求编号为空、`evi=E4`、只批注，批注文字按定论写：已确定的事实 + 要做的事；与一期重复的挂到对应条目作补充，不新开条目。两个零成本判定：与一期重复率（过半就不上标准档）、两遍重合度（`s8_host.py --overlap a.json b.json`）。溪山实测写回通道：开启后 11 条新增入单（只批注、E4）、8 条挂到一期条目作补充，Word 批注 105→116，门禁 PASS；关掉重跑即回到原状，不留残余。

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
- **水库包 `reservoir`**（一期，只有事实卡）：文件名含水库/大坝，或正文“水库”≥15 次且不少于“排涝”的两倍时自动推荐；`facts.py --pkg hydro,reservoir` 合并回扫。12 张特征参数卡（集雨面积、总库容、正常/死/汛限/设计/校核洪水位、坝顶高程、最大坝高、溢洪道堰顶高程、设计/实际灌溉面积）做冲突判定、只批注，并排除历史阶段值（原设计/原校核/初步设计）与要求值（“设计所需坝顶高程”）；洪峰流量、洪水标准、径流量只罗列——同一报告常有原设计与本次复核两套成果。溪山实测 11/12 张有值且全部一致，“汛限水位”未提及与 S4 的发现互相印证。**全部 16 张卡按 `--area` 绑定对象（`object_bind`），2026-12-24 起先判断取值属于谁、再比较数值**：逐个取值找与它同一分句里最近的对象（分句点名）→ 同句前面的分句只点了一个对象时沿用 → 同段前面的句子只点了一个对象时沿用 → 章节路径只作补充；对象名在句中也认（“其中枫林水库…”），紧挨着水文站/雨量站的集水面积算站点的；表格先看表头是不是对象名（按列归属），再看行名。判断不了的（同一分句并列多个对象、`--area` 没命中而报告里有多个对象、特性表的列是工况而不是对象）列为**待核实**：保留原文、不参与冲突判定与数字修订，也不静默丢弃（`facts/fact_attribution.json`，校审报告事实卡一节列出）。`--area` 没命中时：报告里只有一个对象或一个对象占绝对多数，按它归属并提示；有多个对象又分不出主次，全部转待核实、不池进同一张卡。**多水库/梯级电站报告仍应传 `--area <主对象名>`**（七星实测：七星/条铺/军潭混池曾造出 3 条假冲突；骆驼湾水闸报告里上游 4 座水库、6 个水文站的集水面积曾被当成假冲突，现在都能正确排除）。集雨面积覆盖“集雨面积/集水面积/控制流域面积/控制集水面积/坝址（以上）流域面积”写法（不取孤立“流域面积”和“省境流域面积”）；设计/校核洪水位允许“（P=1%）”这类括号写法。
- **事实卡复核闭环（2026-12-22，云山实测后）**：S4-facts 按 `templates/prompts/s4_fact_review.md`，把逐条裁决写进 `tasks/out/S4-facts*.json` 的 `fields`（同目录其他非 S5/S6 的含 `fields` JSON 也可）。每条 `key` 对应 `facts/facts_conflicts.json` 的一个冲突：`judgement=口径不同`／`不成立` 时 `recommend_fix=drop`，撤下该冲突问题；`同口径不同值`／`证据不足` 时 `recommend_fix=comment`，保留批注。每条必填 `rationale`（≥8 个字，写清对象/口径/时点依据）和 `evidence_locs`（≥1 个真实 `P####`/`T###`，且至少一处落在该冲突 `clusters` 的定位内）。`build_issues` 校验后写 `fact_review_result.json`：合法 `drop` 的 facts 问题从问题单与 Word 批注撤下，改列报告“S4 事实卡复核口径说明”；合法 `comment` 的复核意见追加进 issue 的 `detail`，随报告和 Word 批注显示。门禁 `facts_conflicts` 从 `doc.json` + `tasks/out/S4-facts*.json` 重算、不信缓存：每个冲突要有合法复核，撤单的不得仍是 facts 问题、保留的必须有 facts 问题；非法枚举/证据、同 key 矛盾备注、覆盖不上都会 FAIL，冲突存在而缺复核同样 FAIL。没有复核记录时按旧行为（冲突全部保留）。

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
- **开放层默认开，默认写回**：S8 交互启动时选档（1 速审 / 2 完整 / 3 深度；非交互或 `--yes` 未指定 `--open-tier` 时回退速审档；`--open no` 关闭），过了复核和定论的发现默认入单并写 Word 批注（`--open-writeback no` 只进报告；`--open no` 时无论写回开关如何都不写）。“未推翻”不等于成立；推翻必须带定位与反证。**没推翻的发现不许整批标“待人工判断”推给读者**：定论者必须逐条落到直接改／需补充／需核实；说“直接改”的，改法要逐字落回原文且唯一、新数值在报告内有同值，否则脚本退成“需核实”。S8 的数字只给改法，不自动改。开放发现不混入 42 条覆盖统计。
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
python -X utf8 -m unittest discover -s tests -p "test_*.py"    # 默认单测：只用仓库内小样本与临时目录，不读历史运行目录，任何机器都能跑
python -X utf8 tests/integration_real.py --list               # 真实源稿集成套件（显式运行）：只列用例
python -X utf8 tests/integration_real.py --anhui-docx "<安徽源docx>" --qixing-docx "<七星源docx>" [--require-all]
#   集成套件在独立目录 _run/_integration/ 重跑流水线后断言；缺源稿时逐条报“未验证”（--require-all 时返回非零）
python tests/shanxu_product_regression.py                      # 山许：只有冻结产物，仅产物级回归（不是全链路）
python -X utf8 scripts/report/completion.py --run <out>        # 审完了吗：与报告首页同一份完成情况（0 可交付 / 2 阶段性 / 1 阻止交付）

# 仅显式维护快照（评审 diff 后）
python scripts/quality_gate.py --run _run/anhui-rework --golden tests/golden/anhui `
  --deep-baseline tests/golden/anhui/deep_snapshot.json --write-deep-baseline tests/golden/anhui/deep_snapshot.json
```

## 已知缺口速览（最终交付也要如实说）

- 不自动调 LLM；语义审查靠文件任务书；无外部输出时 polish auto 是确定性 lint 改写，不是语义两遍。
- 旧 42 条验收是重放+回归，不是自动重审；新文档旧语义结论需 agent 走任务书。
- 事实 23（hydro）+16（reservoir）字段仍以确定性正则/表格为主；hydro 数值字段按安徽排涝样例定制、reservoir 事实卡按对象绑定，换报告要给 `--area`（多水库报告必须给主对象名）；两遍模型入口需外部候选文件，身份/成果层不自动判冲突；无通用全域一致性器。
- 水库包一期只有事实卡、没有公式：库容曲线内插、调洪演算、坝顶超高等关系输入分散在表格与多段之间，交给待复核命题与 S4；待复核命题目前只覆盖排涝模数与装机容量两类关系，候选排序是启发式。
- 计算自动覆盖仅 5 个规则族；通用 10 类公式为命题式；排涝模数是唯一有明确合理性区间的指标；未做全量量纲/洪峰模数区间。
- 无人工标注深度金标准，只有防回退快照；无 precision/recall 数。
- 强条只任务书；山许无源 docx 只产物级（10 文件、7 序号偏移）；完整条文库/其他包/整改闭环表为 §1.3 不做项。

更完整说明、逐项差异和运行数字见 [README.md](README.md) 与 [tests/SELF_TEST.md](tests/SELF_TEST.md)。
