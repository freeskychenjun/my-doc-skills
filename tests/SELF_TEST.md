# 自测记录（一期 · 返工版，2026-12-19）

环境：Windows；`C:\Python314\python.exe`（Python 3.14.0）；`python-docx==1.2.0`。以下命令均在 skill 根目录 `D:\Claude Code\design-report-deep-review` 执行（`python` 指向该解释器）。源 docx、两个旧 skill、`tests/golden/` 只读；运行产物全部在 `_run/`。原始输出文件同步在 `tests/selftest_*`。

## 0. 结果总览

| 验证 | 结果 |
|---|---|
| 安徽两湖主测 `_run/anhui-rework`（fast + 金标准重放 + `--polish yes`） | **run 退出 0；门禁 7/7 PASS** |
| 七星水库第二样例 `_run/qixing-rework`（无 golden，`--polish yes`） | **run 退出 0；门禁 PASS（3 PASS + 2 N/A）** |
| 安徽深度档 `_run/anhui-deep-rework`（deep + 强条任务书，不润色） | **run 退出 0；门禁 8/8 PASS（含 deep_chapters）** |
| 语义回收端到端冒烟 `_run/anhui-semantic-smoke`（加 `--semantic-collect`，无 polish） | **run 退出 0；门禁 7/7 PASS；issues 243→244** |
| `tests/test_rework.py` 13 项 | **13/13 OK**；日志 `_run/selftest_rework_unit.txt` |
| `tests/shanxu_product_regression.py`（无源 docx，只产物级） | **退出 0，PASS**；输出 `tests/selftest_shanxu_output.txt` |

## 1. 安徽两湖：一键 fast 全流程（验收主测）

```powershell
python -X utf8 scripts/run.py "D:\Claude Code\报告智能检查skill\安徽两湖涝区项建第2、3、5章.docx" `
  --out _run/anhui-rework --yes --golden tests/golden/anhui `
  --legacy-findings tests/golden/anhui/findings_golden.json --polish yes
python -X utf8 scripts/quality_gate.py --run _run/anhui-rework --golden tests/golden/anhui
```

实测：`run_config.json`：`exit_code=0`、`mode=fast`、`polish=true`、`strong_articles=false`、`golden=tests/golden/anhui`。文件摘要：

| 项 | 实测值 |
|---|---|
| 抽取 `extract/meta.json` | 1650 段 / 98 表（`doc.json` 的 `paragraphs`/`tables` 同） |
| 事实卡 `facts.json` | **23 张**：consistent 4、conflict_majority 1、conflict_tie 3、single 4、identity 5、reference_multi 5、no_mention 1；layer：规模参数 5 字段、投资 1、建设内容 6、项目身份 5、水文成果 6 |
| 计算 `calc_checks.json` | 43 条：pass 19 / fail 3 / skip 21 |
| 问题单 `issues.json` | 243 = legacy42 236 + facts 4 + calc 3；严重度 A27/B39/C177；修复 comment 243 / **revise 0** |
| 旧 findings 保留 | legacy_original=236、legacy_excluded=0（`legacy_issues_preserved` PASS） |
| 数字语义护栏 `numeric_guard_report.json` | **evaluated 4 / passed 0 / downgraded 4**；每条的 `numeric_guard.checks` 有唯一性/合理性/后矛盾三项与理由 |
| 写回 `writeback/verify_report.json` | `ok=true`；`revise_issues=0`；`revisions_written=58=expected_total`（**全部 `POL-*` 润色体例修订**）；`comments_written=243=expected_total`；`numeric_removed={}`、`numeric_added={}`、`numeric_extra=[]`、`zero_new=0`；接受/拒绝视图不一致均 0；`w:ins=91`、`w:del=101`（跨 run 拆分） |
| 润色 `polish/polish_summary.json` | `status=complete`、`pass_engine=lint_auto_fix_deterministic`、parts=6、final_total=1113、changed=58、flagged=0、paren_mode=full → `polish_revisions=58`、`polish_flag_only_comments=0` |
| 报告 | `校审报告.html`、`校审报告.md`（同一 issues） |
| 任务书 | fast 9 份（S4 groupA1/A2/B/C/D、facts、calc、S5、S6） |

### 四条数字候选的最终处置（P0）

| issue / 位置 | 原候选 | ①唯一性 | ②合理性 | ③无新矛盾 | 最终 |
|---|---|---|---|---|---|
| I0237 P0112 耕地 | 100→127（事实多数派 4:1） | 过 | 不过：事实多数派无明确区间来源 | 过 | comment，带三修法 |
| I0241 P0235 排涝模数 | 0.33→0.24 | 不过（0.33 另见 P0238/P0310/P0940；0.24 无同值佐证） | 不过（无法定重现期/农田城镇） | 不过（原值仍见 P0238/P0310/P0940） | comment |
| I0242 P0285 排涝模数 | 0.88→1.66 | 不过（0.88 另见 P0315；1.66 无佐证） | 不过 | 不过（P0315） | comment |
| I0243 P0993 装机分组 | 1280→1260 | 不过（1280 另见 P0293；1260 无佐证） | 不过（无区间来源） | 不过（P0293） | comment |

- 每条的 `suggest` 写三种修法（改文中值/改输入 A/改输入 B）及各自复算值/定位/依据。如 I0241：改文为 0.24（5÷21=0.2381）；或面积改 15.15km²；或流量改 6.93m³/s。I0242：面积 32.74÷0.88=37.2km² 或流量 0.88×19.68=17.32m³/s。I0243：改两组单机功率 160/165kW 等。
- 因此最终没有任何数字写入（`numeric_removed/numeric_added={}`），`numeric_extra=[]`、`zero_new=0`。这不是“修订数误为 0”，而是三检验全部未通过后的有意降级；原始候选/证据保留供人工选。
- 事实多数派现在也不能直接改正文：`_check_plausibility` 对事实多数派及除排涝模数外的规则视为无依据来源 → 不过。`tests/test_rework.py` 断言了 I0237 仅 ② 不过，以及强改 I0241 为 revise 会被独立 `verify_guard` 拦下（证明门禁不信任自述）。

### 门禁原始输出（与 `tests/selftest_gate_output.txt` 相同）

```text
==============================================================
 design-report-deep-review 质量门禁  PASS
==============================================================
[PASS] 旧 review 五项回归门禁（覆盖/判定/数量/反幻觉/黑话）
       [4] 反幻觉抽查：采样 40 条，原文片段失败 0，loc 不存在 0 / [5] 机器黑话残留：0 / ==== 回归门禁 PASS ====
[PASS] 确定性产物/切片回归（预期变更已显式豁免）
       [artifacts] _slices/groupC.json    内容有差异（豁免） / [artifacts] _slices/groupD.json    内容有差异（豁免） / ==== artifacts 比对 PASS ====
[PASS] 每条 issue 的原文片段都能在文档中找到
       核对 243 条：{'body': 240, 'textbox': 2, 'table': 1}；找不到 0 条
[PASS] 数字修订机械护栏（单点替换/依据批注/两遍一致/终检数字清单）
       应修订 0 条，单点替换通过 0 条；错误 0: []
[PASS] 数字修订语义护栏（三检验：唯一判定/合理性区间/修订后无新矛盾）
       审查 fix=revise 0 条；降级批注 4 条带三种修法；语义护栏错误 0
[PASS] 事实卡/计算复核输出快照一致
       facts 23 张，calc 43 条；基线 tests/golden/anhui/deep_snapshot.json
[PASS] 旧 42 条问题全部保留（不静默丢条）
       旧金标准 issues 236 条 → 新问题单 legacy42 236 条（禁止丢失；可补充）
--------------------------------------------------------------
gate report: D:\Claude Code\design-report-deep-review\_run\anhui-rework\gate\gate_report.json
```

说明：`legacy_five` PASS 来自旧金标准 236 条重放+旧回归；`artifacts` 只豁免已登记的 7 项旧产物预期差异（`fulltext.md,numbers.json,det_citations.json,groupA1,groupA2,groupC,groupD`）。旧 42 条不等于新脚本重判。完整门禁 JSON 见 `_run/anhui-rework/gate/gate_report.json`。

## 2. 七星水库：第二份可跑样例（无 golden，冒烟）

```powershell
python -X utf8 scripts/run.py "D:\Claude Code\报告智能检查skill\0七星水库放空评估报告（审定稿）.docx" `
  --out _run/qixing-rework --yes --polish yes
python -X utf8 scripts/quality_gate.py --run _run/qixing-rework
```

实测：退出码 0；`run_config.json`：`exit_code=0`、`polish=true`、`golden=""`。417 段 / 41 表；**facts 23**（identity 5、reference_multi 2、no_mention 16）；**calc 2 条均为 skip**；issues 2 条（均为 comment，C 级；无旧 findings 金标准，来自确定性旧检查直出）；`revise_issues=0`；润色 final_total 219、changed 21（`pass_engine=lint_auto_fix_deterministic`）→ `revisions_written=21`（全 `POL-*`）、`comments_written=2`、接受/拒绝视图不一致 0、`numeric_extra=[]`、`zero_new=0`。文件名是“七星水库放空评估报告”，正文工程名可为其他名；以原文事实卡为准。

门禁原始输出（`tests/selftest_gate_qixing_output.txt`）：

```text
==============================================================
 design-report-deep-review 质量门禁  PASS
==============================================================
[N/A ] 旧 review 五项回归门禁
       无 --golden，仅通用门禁
[PASS] 每条 issue 的原文片段都能在文档中找到
       核对 2 条：{'body': 2}；找不到 0 条
[PASS] 数字修订机械护栏（单点替换/依据批注/两遍一致/终检数字清单）
       应修订 0 条，单点替换通过 0 条；错误 0: []
[PASS] 数字修订语义护栏（三检验：唯一判定/合理性区间/修订后无新矛盾）
       审查 fix=revise 0 条；降级批注 0 条带三种修法；语义护栏错误 0
[N/A ] 事实卡/计算复核输出快照一致
       未提供 --deep-baseline
--------------------------------------------------------------
gate report: D:\Claude Code\design-report-deep-review\_run\qixing-rework\gate\gate_report.json
```

**N/A 不算通过**：七星没有旧 findings 金标准/深度基线，不能宣称旧 42 条或快照回归通过；它证明通用流程在第二份文档上可跑。初次冒烟发现并修复了 verify 对 `w:tab` 等 Word 特殊节点漏计的问题（现 `views()` 已补齐 tab/ptab/br/cr/noBreakHyphen 折算并区分接受/拒绝视图）。

## 3. 安徽深度档（切章 + 强条任务书）

```powershell
python -X utf8 scripts/run.py "D:\Claude Code\报告智能检查skill\安徽两湖涝区项建第2、3、5章.docx" `
  --out _run/anhui-deep-rework --yes --mode deep --strong-articles yes `
  --golden tests/golden/anhui --legacy-findings tests/golden/anhui/findings_golden.json
```

实测：退出码 0；门禁 **8/8 PASS**（fast 7 项 + `deep_chapters`）。issues 243 同主测全 comment、facts 23、calc 43 相同；不润色 → `revisions_written=0`、`comments_written=243`、视图不一致 0。`tasks/index.json` 任务书 32 份（27 个 `S4-deep-CHxx` + facts + calc + 强条 + S5 + S6）。`tasks/chapters/index.json` 的 validation：`ok=true`、blocks 27、paragraphs 1650、tables_covered 98、tables_orphan 0、max_paragraphs 339/400、max_bytes 81379/122880。即原单块 1245 段/202KB 的 CH03 已按二/三级标题切小。

`deep_chapters` 门禁原文（完整输出见 `tests/selftest_gate_deep_output.txt`）：

```text
[PASS] deep 档章节切分（按二级/三级标题；单块≤400段且≤120KB；段落/表格不重不漏）
       块数 27；覆盖段落 1650、表格 98；最大段数 339/400，最大文件 81379/122880 字节；错误 0
```

`--strong-articles yes` 只新增 11 条强制条文摘录的对照任务书，由模型/人判，脚本不自动判合规。任务书存在不等于语义审查完成。

## 4. 语义提案回收端到端冒烟（P1.1）

`_run/anhui-semantic-smoke` 的 `tasks/out` 预置一条**测试用** S4 候选（quote=`两湖涝区属于淮河中游南部丘陵区`，loc=P0006，非正式审查结论）+ S5 `keep` + S6 `ok=true`，然后：

```powershell
python -X utf8 scripts/run.py "D:\Claude Code\报告智能检查skill\安徽两湖涝区项建第2、3、5章.docx" `
  --out _run/anhui-semantic-smoke --yes --golden tests/golden/anhui `
  --legacy-findings tests/golden/anhui/findings_golden.json --semantic-collect --polish no
```

实测退出码 0，门禁 7/7 PASS；`issues=244`（多出 `I0244`，`source=semantic`、`fix=comment`）；quotes 核对 244 条（body 241/textbox2/table1）找不到 0；`comments_written=244`、`revisions_written=0`。该测试条只用于证明 `tasks/out → 回扫验真/去重/S5/S6 → issues.json → 批注 docx/报告/门禁` 的接入，**不进**正式 `anhui-rework` 的 243 条。原始 gate：`_run/anhui-semantic-smoke/gate/gate_report.json`。不加 `--semantic-collect` 时此步骤完全不发生。

可重复的 fixture 级测试在 `tests/test_rework.py::SemanticCollectorTests`：`tests/fixtures/semantic_probe_inputs` 的 8 条候选 → accepted 2、suggestions 6（duplicate1/invalid1/low_confidence1/pass_conflict2/rejected_by_s6 1），生成 I0002/I0003 两条 comments，建议数 6。

## 5. 新增单元/集成自测 `tests/test_rework.py`（13 项）

> 2026-12-24 起本节是历史记录：`tests/test_rework.py` 里读历史运行目录的断言已迁到显式运行的集成套件
> `tests/integration_real.py`，默认套件改用合成小文档。现行跑法、迁移对照表与结果见 [第 9 节](#9-2026-12-24-测试拆分默认单测脱离历史目录优化方案-21)。

```powershell
python -X utf8 tests/test_rework.py -v
# 退出码 0：Ran 13 tests，OK（日志 _run/selftest_rework_unit.txt）
```

覆盖：
- NumericGuard：4 条候选降级且 revise=0、I0237 仅 ② 不过、三修法关键词、`verify_guard` 对原单出 errors=[]、强行把 I0241 改回 revise 必报“无法唯一判定错数”、gate 7 项 id 齐。
- FormulaLib：排涝流量、W=Q·T、R=W/F、α=R/P、Q/F、P=1/T、km²→万亩换算、share、component_sum 全部 pass；`(W-V)/8.64` 自定义表达式 pass（E1-自定义）；`__import__(...)` 与 `2 ** 8` 被 `SafeExprError` 拒（“不支持的语法节点”）。
- SemanticCollector：探针计数/状态/ID/quote/fix 断言。
- SplitChapters：安徽 blocks 用 `split_chapters.split_document` + `validate_blocks`：覆盖段/表、无越限，max_paragraphs≤400、max_bytes≤122880。
- FactCandidate：安徽工程名称 P0024 已被确定性正则抽到；pass1 同候选+一条不存在引文、pass2 同候选 → `accepted=[T,F,T]`、`appended=[F,F,F]`，第一/三条 `confirmed_already_present`，第二条 `quote_not_found`；mention 数不增，未混入 model_candidate_confirmed。合成文本 `本工程位于新安江右岸支流练江上游` 的两遍候选仅首条新增（`appended=True`），第二条去重，最终该字段只有 1 条 model_candidate_confirmed。
- PolishIntegration：verify `ok=true`、`revise_issues=0`、`polish_revisions>0`、修订/批注 expected-write 相等、接受/拒绝 mismatch 0、numeric_extra[]、zero_new0。
- QixingRun：gate passed、legacy_five N/A（不冒充回归）、quotes/semantic guard PASS、run_config exit0。

## 6. 山许：只做冻结产物级回归（无源 docx）

本机未找到山许源 `.docx`；按约定不重新抽取/不重算 facts/calc/写回，只跑：

```powershell
python tests/shanxu_product_regression.py
```

实测退出 0、PASS（完整输出 `tests/selftest_shanxu_output.txt`，JSON `_run/shanxu-product/shanxu_product_regression.json`）：

```text
det_table.json           identical diff=0
det_citations.json       diff      diff=3
det_numbers.json         identical diff=0
det_numbering.json       identical diff=0
det_suspects.json        identical diff=0
_slices/groupA1.json     identical diff=0
_slices/groupA2.json     identical diff=0
_slices/groupB.json      identical diff=0
_slices/groupC.json      identical diff=0
_slices/groupD.json      diff      diff=4
已登记序号偏移 7 处（均断言 新=旧-1）；未登记差异 0 处
冻结 findings：42 条要求，126 条 issue（只读计数，不重跑）
PASS
```

只比 10 个可重算文件；7 处差异均为新 `references_index` 整体前移 1 导致（`det_citations` 3 + groupD 4），语义/命中文本一致。**没有**重算/比对 fulltext、tables、numbers、det_findings、facts/calc/写回/报告——山许不是全链路通过。

## 7. 快照基线维护（P1.2 正当扩层）

- `_run/anhui-rework` 的 facts/calc 通过 `deep_snapshot`。本次 `tests/golden/anhui/deep_snapshot.json` 由旧 12 张事实卡更新为 23 张：旧 12 张 `key/value/unit/status/mentions` 逐项未变；新增项目身份 5 + 水文成果 6；calc 43 条逐项未变；`findings_golden.json` 236 条未改。原因明确写入 `tests/golden/anhui/golden_meta.json` 的 `refreeze_log`，`golden_meta.json` 可正常 JSON 解析。不是为了让门禁放水改数。
- 显式维护入口（本次自测没有改第二遍基线；正常 `run.py` 从不写基线）：
  ```powershell
  python scripts/quality_gate.py --run _run/anhui-rework --golden tests/golden/anhui `
    --deep-baseline tests/golden/anhui/deep_snapshot.json `
    --write-deep-baseline _run/anhui-rework/gate/deep_snapshot_check.json
  ```
  这会验证 7 项并把当前快照写 `_run/` 副本；只有把 `--write-deep-baseline` 指向 golden 才是维护者显式重冻结，禁止为过门自动调用。`--write-deep-baseline` 是否用绝对路径均可。本次实测该命令退出 0、PASS，生成 `_run/anhui-rework/gate/deep_snapshot_check.json`；前后 golden 快照 SHA256 相同、`golden_unchanged=True`，stdout 存档 `_run/anhui-rework/gate/baseline_copy_check_stdout.txt`。

## 8. 复跑边界与未测项

- 安徽验收主测必须带 `--golden tests/golden/anhui --legacy-findings tests/golden/anhui/findings_golden.json`；不要用旧运行目录残留 findings 冒充重放。旧 42 条是新脚本重放旧金标准的回归，不是重新跑模型审了 42 条。
- 不自动调用 LLM：S4/S5/S6 只有任务书/候选回收协议；未执行任务书不得说语义审查完成。`--polish yes` 在没有外部 pass 文件时走确定性 lint（`pass_engine=lint_auto_fix_deterministic`），不是两遍语义改写。
- 7 项/8 项门禁证明引文可定位、旧问题不丢、数字无误改、快照一致、事实/计算可追溯；不等于事实抽取准确率/计算误报率经过人工标注评估（没有 precision/recall）。没有为招回更多数字而放宽三检验；安徽自动数字修订 0 条是预期。
- 未改两个旧 skill 的任何文件；运行产物写在本项目 `_run/`；正常 `run.py` 只读取 `tests/golden/`。截至 2026-12-24 的 golden 更新仅两次：P1.2 扩层后的快照重冻结，以及 2026-12-24 评审后 7 个确定性产物的上下标换算重冻结（第 9.3 节），均已记入 `golden_meta.json` 的 `refreeze_log`；维护命令写 `_run/` 副本不改 golden。

## 9. 2026-12-24 测试拆分：默认单测脱离历史目录（优化方案 §2.1）

**问题**。`tests/test_rework.py` 原先直接读 `_run/anhui-rework`、`_run/qixing-rework` 两个历史运行目录。在全新检出、没有 `_run` 的机器上，默认单测 `python -X utf8 -m unittest discover -s tests -p "test_*.py"` 报 162 项、5 个错误，全部是文件缺失（其中一处发生在 `NumericGuardTests.setUpClass`，不能据此推算通过数），分不清是环境缺件还是逻辑回退。

**改法**。默认单测只依赖仓库内的小样本（`tests/fixtures`）与临时目录（`_run/_selftest/`，自建、可随时删除）；必须用真实源稿的断言移到显式运行的集成套件 `tests/integration_real.py`，断言逐条原样迁入。没有用空文件、统一跳过或改写金标准来消除错误。

### 9.1 怎么跑

```powershell
python -X utf8 -m unittest discover -s tests -p "test_*.py"     # 默认单测：任何机器都能跑，不读历史运行目录
python -X utf8 tests/integration_real.py --list                 # 只列集成用例
python -X utf8 tests/integration_real.py --anhui-docx "<安徽源docx>" --qixing-docx "<七星源docx>"
python -X utf8 tests/integration_real.py --require-all          # 完整验收：缺源稿或不通过都返回非零
python -X utf8 tests/shanxu_product_regression.py               # 山许：只有冻结产物，仅产物级（原样保留）
```

- 集成套件的源稿路径也可用环境变量 `DRDR_ANHUI_DOCX` / `DRDR_QIXING_DOCX` 给出；都不给时按默认位置查找并在输出里写明来源。
- 集成套件每次先检查源稿在不在，再在独立目录 `_run/_integration/<样例>` 重跑流水线，只断言本轮结果；只清理带 `.integration-scratch` 标记的、自己建的目录，不读写任何历史运行目录；源稿只读，不改金标准。
- 缺件时列出缺失路径，对应用例逐条报“未验证”（不算通过、也不算跳过），默认退出码 0；加 `--require-all` 返回 2。任一用例失败或出错返回 1。

### 9.2 迁移对照（迁移前的断言一条不丢）

| 迁移前的用例（`tests/test_rework.py`） | 缺失输入 | 现在的位置 | 默认套件里的替代覆盖 |
|---|---|---|---|
| `FactCandidateTests.test_model_candidate_rescan_accepts_only_verbatim_quote_and_does_not_double_count` | 安徽 `extract/doc.json`、`facts.json` | 集成套件（原断言） | 合成两段小文档，同口径断言：`accepted=[T,F,T]`、`appended` 全 False、原因 `confirmed_already_present / quote_not_found / confirmed_already_present`、pass 标记、23 张卡、提及数不增、不混入 `model_candidate_confirmed`。另加 `loc_not_found / value_not_in_quote / unknown_field` 三种拒收 |
| `SplitChaptersTests.test_anhui_blocks_cover_and_respect_limits` | 安徽 `extract/doc.json` | 集成套件（原断言；安徽 1650 段/98 表规模） | 合成文档：超过 400 段的章按段落边界硬切、段落少但字节超限的章按字节上限切、从首段到末段每段恰好落一块、表随锚点归块、孤儿表不归任何块、两个上限都满足；另加小文档按标题顺序两块 |
| `NumericGuardTests` 4 条（四条候选降级、I0237 仅 ② 不过、门禁独立复算与强改被拦、gate 七项） | 安徽 `issues.json`、`extract/doc.json`、`numeric_guard_report.json`、`gate/gate_report.json` | 集成套件（原断言；安徽四条候选 I0237/I0241/I0242/I0243 单独保留） | 合成可判定的数字候选：三检验全过保留 revise 且门禁复算放行；原值在别处残留 → ③ 不过降级批注并给三种修法；复算值无同值佐证 → ① 判不了唯一；事实多数派无区间来源 → ② 不过降级（I0237 的同口径）；强改回 revise 被门禁拦下，连自报通过的护栏结果一并篡改也拦 |
| `PolishIntegrationTests.test_polish_revisions_and_comments_are_verified_in_docx` | 安徽 `writeback/verify_report.json` | 集成套件（原断言） | 无替代：必须真实写回 docx 才能验证 |
| `QixingRunTests.test_qixing_rework_gate_passed` | 七星 `gate/gate_report.json`、`run_config.json` | 集成套件（原断言） | 无替代：第二份真实报告的可跑性 |

`FormulaLibTests`（3 条）、`SemanticCollectorTests`（2 条）、`FactCandidateTests.test_two_pass_union_adds_new_evidence_once` 原样未动。
新增守卫 `tests/test_suite_isolation.py`（2 条）：默认套件里出现 `_run/<非 _selftest>` 的路径即失败；默认套件不得 import 集成套件。

### 9.3 本轮结果（拆分刚完成、尚未改 `run.py` 时；HEAD `899e58e`）

| 验证 | 结果 |
|---|---|
| 全新目录（导出工作区、不含 `_run`）连续两次默认单测 | **169 项 OK / 169 项 OK**；运行后 `_run/` 下只有自建的 `_selftest/` |
| 本机默认单测 | **169 项 OK** |
| 集成套件（真实源稿，独立目录） | **9 条 = 通过 7 + 失败 1 + 错误 1**：安徽 7 条原断言里 6 条通过，七星 1 条通过 |
| 山许产物级回归 | **退出 0，PASS**（`det_citations` diff=3、`groupD` diff=4、已登记序号偏移 7 处，与第 6 节记录一致） |

**集成套件抓到的既有问题（不是拆分引入的）**。安徽 `test_gate_report_has_all_seven_checks` 失败（“安徽门禁应 PASS”），流水线退出码 1：门禁的 `artifacts`（确定性产物/切片回归）有 7 个比对文件与冻结金标准不一致——`tables.json`、`captions.json`、`citations.json`、`det_table.json`、`det_numbers.json`、`det_suspects.json`、`_slices/groupB.json`。其余门禁项都 PASS（四条数字候选、引文 243 条、事实卡 23 张、计算 43 条、旧问题 236 条保留）。

原因已核实到字符级：这 7 个文件在历史运行 `_run/anhui-rework`（12-21）、`_run/anhui-deep-rework`（12-19）里与金标准完全一致；把两侧的 Unicode 上标字符（`²`、`³`）还原成 ASCII 后，本轮产物与金标准**完全相等**。差异全部来自 12-23 提交 `377aeea` 有意引入的“Word 上标格式（vertAlign）→ Unicode 上标字符”（`scripts/extract/lib_docx.py`），条目数与判定都没变。那次改动之后没有在全新目录重跑过安徽，旧目录里的门禁报告是改动前的，所以一直没暴露——这正是“默认单测读历史目录”的代价。

处置：按规则**没有**为过门刷新金标准，也没有自行登记豁免。它需要维护者二选一：评审后重冻结这 7 个产物，或把它们登记为预期变更。在此之前，安徽全新目录重跑的门禁会因 `artifacts` 一项 FAIL 而退出码 1；不能据此宣称“安徽门禁 7/7 PASS”。

**后续处置（2026-12-24，选择重冻结）**。逐字段比对确认这 7 个文件合计 280 处字符串差异全部是 377aeea 的上下标字符换算（185+2+19+6+39+10+19），还原为 ASCII 后与旧冻结完全相等，结构/条目数/数字/判定不变。用当前代码全新重跑安徽（`_run/_benchmark/anhui`，`--packages core,hydro --area 两湖`）取这 7 个文件替换 `tests/golden/anhui/artifacts/`，原因记入 `tests/golden/anhui/golden_meta.json` 的 `refreeze_log`；其余 7 个已登记豁免文件、`deep_snapshot.json`、`findings_golden.json` 未改。重冻结后重跑集成套件：安徽 48.2 秒退出码 0、七星 24.1 秒退出码 0，**8 条用例全部通过**（通过 8 + 失败 0 + 错误 0 + 未验证 0），安徽门禁 PASS。§10 表的“集成套件 9 条”是重冻结前的历史记录。

## 10. 2026-12-24 续跑沿用已确认配置（优化方案 §2.2）

**问题**。`run.py` 只看运行目录里有没有 `confirmed=true`，随后按**本次参数和默认值**重算配置。首轮选了整章深审、关了润色和开放审查，收尾只传 `--semantic-collect` 时会悄悄变回常规档、把两项打开、对象名回到“两湖”；同一目录还能被同名新稿复用。另外，旧的门禁/终检报告在检查包、金标准、旧结论校验**之前**就被删除，参数报错后旧结果已经没了。

**改法**（`scripts/run.py`，调度器未改）。五项启动确认、源稿只读和数字修订保护原样保留。

1. “命令行未指定”与“显式选默认值”分开：`--mode`、`--area`、`--semantic-min-confidence` 不给时是 `None`，其余开关仍是 `auto`/空串。
2. `run_config.json` 升到 `config_version=2`：记源稿规范路径、内容摘要（sha256）、配置版本和最终生效值；`status`（running/finished）、`last_run`（本次动作与调试开关）、`history`（每次经确认的配置变化）。写入先写临时文件再替换。
3. 同源同配置续跑：没给的字段继承旧值。显式参数与已确认配置不同 → 列差异，退出码 2；带 `--yes`（或交互确认）才执行并记入 `history`。
4. 对象名或检查包与首轮不同、源稿内容与首轮不同（同路径换稿、同名异稿）、旧目录没有源稿摘要 → 退出码 3 拒绝复用，`--yes` 不能越过；升级前建的旧目录可用 `--adopt-source` 登记后继续（旧配置留底为 `run_config.pre-v2.json`）。
5. 参数、检查包、输入和确认全部通过之后才建目录、清旧报告；被拒绝或待确认时运行目录一个字节都不动。`--skip-gate`、`--no-writeback`、`--semantic-collect` 只对本次生效。

**回归用例**（`tests/test_startup_confirm.py`，23 项 = 原 5 项 + 新 18 项；方案 §2.2 的用例表逐行都有对应）。

| 方案用例表的场景 | 现在的可观察结果 | 用例 |
|---|---|---|
| 首轮 deep、润色关、强条开、core + reservoir、开放关、对象甲水库；原稿原目录只加 `--semantic-collect` | 13 个配置字段与首轮逐项相同，不新开 S8（没有 `open/`），配置里不出现“两湖” | `test_collect_only_rerun_keeps_first_round_choices`、`test_same_source_rerun_inherits_every_confirmed_field` |
| 首轮 deep，续跑显式传 fast | 列差异返回 2；`校审报告.html`、门禁、issues、配置的摘要不变；`--yes` 后执行并记入 `history` | `test_explicit_mode_change_needs_confirmation_and_leaves_old_report` |
| 同路径替换正文后再回收，含传 `--yes` | 返回 3；旧 issues、门禁、Word 文件、配置摘要不变；同名异稿同样被拒 | `test_replaced_source_at_same_path_is_blocked_even_with_yes`、`test_changed_source_is_rejected_even_with_yes` |
| 无效检查包或不存在的回归目录 | 参数报错返回 2；原门禁和终检文件仍在 | `test_invalid_package_or_missing_regression_input_leaves_old_results`、`test_unknown_package_and_bad_threshold_do_not_touch_the_directory` |
| 全新目录、非交互、未确认 | 沿用待确认清单与退出码 2，连目录都不建 | `test_non_interactive_cli_exits_2_before_running_pipeline` |

另有：对象名/检查包变了要换新目录、调试开关不沿用、运行状态原子更新、旧目录需 `--adopt-source`、被拒绝的启动不执行任何流水线步骤（进程内用 `Runner` 打桩验证）。

**本轮结果**

| 验证 | 结果 |
|---|---|
| 全新目录（导出工作区、不含 `_run`）连续两次默认单测 | **187 项 OK / 187 项 OK**（约 31 秒/次；运行后 `_run/` 下只有自建的 `_selftest/`） |
| 本机默认单测 | 187 项 OK |
| 集成套件 | 与第 9.3 节相同：9 条 = 通过 7 + 失败 1 + 错误 1（安徽既有的 `artifacts` 漂移）；`run.py` 改造没有引入新的不通过。（2026-12-24 重冻结后复跑：8 条全部通过，见第 9.3 节后续处置） |
| 真实源稿续跑（临时目录，不碰历史运行目录）：七星 | 首轮 deep + 润色关 + 强条开 + `core,hydro,reservoir` + 开放关 + `--area 七星水库`，门禁 PASS；只带 `--semantic-collect` 续跑后 14 个字段全部一致、无 `open/`、无“两湖”、事实冲突 0；改 `--mode fast` 返回 2 且旧报告未动；换 `--area` 返回 3 |
| 真实源稿续跑：安徽 | 带 `--golden`/`--legacy-findings` 的首轮与只带 `--semantic-collect` 的续跑，字段全部一致（含豁免清单、快照基线）；issues 243、降级批注 4；门禁仍只有既有的 `artifacts` FAIL（第 9.3 节；2026-12-24 重冻结后已 PASS） |
| 历史运行目录的**副本**（升级前的旧配置） | 默认返回 3、旧配置未动；`--adopt-source` 后退出 0，`config_version=2`，`run_config.pre-v2.json` 与旧配置逐字节相同 |

**顺带发现（未改，属既有口径）**：门禁 `taskbooks` 项要求任务书 ≥5 份；只选 `core`（不带 hydro）、不润色的小文档本来就只有 3 份，会 FAIL。合成小报告的端到端用例因此只断言配置与文件摘要，不断言门禁。

## 11. 2026-12-24 报告首页回答“审完了吗”（优化方案 §3.1）

**问题**。退出码 0 或门禁 PASS 只说明产物检查通过，回答不了“用户委托的审查还剩哪些工作”：语义任务书是不是只生成了没执行、S5/S6 交没交、开放审查有没有块没读完，要另外翻好几个文件。

**改法**。新增 `scripts/report/completion.py`，`collect()` 只读运行目录，算出一份完成情况；校审报告（`build_report.py`，HTML 与 Markdown 首页第一屏“零、审完了吗”）、汇总脚本（`assemble_report.py`）和 `run.py` 的收尾输出共用它，并落 `completion.json`。三件事分开看：

- **质量门禁**：FAIL、被跳过或没跑 → 阻止正式交付，列出失败项或待执行的检查；`--no-writeback` 的调试运行同样不算可交付。
- **委托范围完成度**：按 13 个阶段列出已交 / 应交、待交或失败的任务 ID、失败原因与续跑动作。任务清单取“任务书索引 + 派单板账本 + `tasks/out` 实际产出”的并集，产出要有效（在、是合法 JSON 对象、关键数组在；派单板带 key 覆盖要求的按它核）才算交卷，所以手工执行的任务书也计入，零候选的合法产出算“查了、没问题”。没有派单板时不默认全部完成；S5/S6 是动态生成的，必须上游交齐且派单板收口才算完成，否则写“S4 还没交齐，候选尚未打包复核”这类实际状态。产出交齐了还要有比产出新的回收记录才算“已回收”。
- **证据限制**：语义条目的证据等级（E4 / 经 S6 给出处的 E2·E3）、未查证的低置信补充建议、速审档未经独立复核、N/A 的门禁项（保留 N/A，不算通过）、旧 42 条是重放而不是重审。

**回归用例**（`tests/test_completion.py`，26 项）。方案要求核对的情形逐一模拟：

| 情形 | 预期 | 用例 |
|---|---|---|
| 未生成任务 | S4“任务书尚未生成”，阶段性结果 | `test_no_taskbooks_generated` |
| 仅生成任务书 | 0/N，列出待交 ID；S5/S6 未开始；回收未完成 | `test_taskbooks_only_lists_missing_ids` |
| 有效的零发现结果 | S4 完成，S5/S6 为 N/A（零候选），可交付 | `test_valid_zero_finding_outputs_count_as_done` |
| 已完成但未回收 | 交卷齐但不给“可交付”，提示带 `--semantic-collect`；回收后又有新产出也要重收 | `test_done_but_not_collected`、`test_collection_record_older_than_outputs_needs_recollect` |
| 部分失败 | 失败任务的 ID 与原因、待交 ID、续跑动作 | `test_partial_failure_lists_failed_and_pending` |
| 全量完成 | 可交付，列实际执行范围、未启用项、N/A 原因 | `test_full_completion_is_deliverable_with_scope_and_na` |
| 动态 S5/S6 的上游 | S4 没交齐 / 派单板没收口时 S5、S6 不算完成 | `test_dynamic_s5_s6_wait_for_upstream` |
| 没有派单板 | 手工产出计入，坏 JSON 不算交卷，并写明无法确认派发 | `test_manual_outputs_count_without_a_board`、`test_invalid_output_does_not_count_even_if_board_says_complete` |
| 门禁 FAIL / 跳过 | 阻止正式交付，列出失败项 | `test_gate_fail_blocks_delivery_and_lists_failed_checks`、`test_gate_skipped_or_missing_blocks_delivery` |
| HTML / Markdown / 最终回复同一结果 | 三种输出带同一句摘要与判定；HTML 转义；报告首页排在结论摘要之前 | `RenderConsistencyTests`（5 项） |

**真实运行对照**（在历史运行目录的**副本**上跑，不写原目录）：进贤 `jinxian-20261223-v2` → 阶段性结果（S4 16/16、S5 8/8、S6 5/5、已回收，但开放审查 4 块里 1 块没读完）；安徽 `anhui-rework` → 阶段性结果（只生成了任务书，整章审查 0/5）；安徽 `anhui-deep-rework` → 阶段性结果（0/27，强条任务书 1 份未交）。三个都与人工查看产物的结论一致。

## 12. 2026-12-24 事实归属：先判断取值属于谁，再比较数值（优化方案 §3.2）

**问题**。`scripts/facts/facts.py` 的对象绑定按整段判断：段里先点名的是 `--area` 就整段归它；`--area` 没在正文出现就干脆不筛。三处漏洞——

1. 一段话写几座水库时整段归了先点名的那座，别家的值成了它的“冲突”；
2. 对象名只在名字前不是汉字时才认得出，“其中枫林水库…”这种句中写法认不出来，别家水库的值被当成本对象的；
3. `--area` 拼错（或只出现在表头）时放宽过滤，多水库报告的取值全部池进同一张卡。

**真实数据上的证据**：骆驼湾水闸报告（`_run/luotuowan-retest-cc-20261222`）的 2 条“事实冲突”——集雨面积 10 种取值、总库容 4 种取值——全是上游 4 座水库（枫林、坪村、河江、锅底潭）和 6 个水文站的集水面积/库容，没有一条是骆驼湾自己的。

**改法**（只动水库包的 `object_bind` 字段；不带水库包的规格不建归属器，安徽金标准快照不受影响）。

- **逐个取值判归属**：分句点名（与取值同一分句里最近的对象）→ 同句点名（前面的分句只点了一个对象才沿用）→ 段落点名（同段前面的句子只点了一个对象才沿用）→ 章节路径（只作补充）。对象名在句中也认，名字前粘着的虚词/时间词会去掉（“其中枫林水库”→枫林），粘着“新/老/上/下”的不剥（“新七星水库”是另一座）；以“的/为”结尾的动词短语（“形成的水库为…”“水位为水库校核…”）不当对象；紧挨着水文站/雨量站、或所在句主语是站而指标是集水面积的，算站点的。不带“水库/电站”后缀的对象名（水闸、枢纽）在正文里字面出现也算对象证据。
- **表格**（水库包新增开关 `object_table_scan`）：表头是对象名的按列归属（本对象列计入、别家列排除）；表头只是“数值”而行名点了对象的按行名归属；行名是指标、表头却是工况/阶段的工程特性表（“除险加固设计 | 本次改造后”）转待核实，不自动比对；表头与行名点名的对象不一致（证据矛盾）转待核实；站网一览、调洪成果这类表不碰。
- **判断不了的转待核实**：同一分句并列多个对象、同句前面点了多个对象而这一分句没点名、`--area` 没命中而报告里有多个对象。保留原文（位置、字段、取值、限定语、原因），不进事实卡比对，不参与数字修订，也不会静默丢弃：写在 `facts/fact_attribution.json`，`facts.md` 与校审报告事实卡一节列出，事实卡上标 `pending_count`。
- **`--area` 没命中**：报告里只有一个对象、或一个对象占绝对多数（溪山 77 处是溪山水库、2 处提到庆丰水库）时按它归属并提示；有多个对象又分不出主次时全部转待核实、不池进同一张卡，并提示实际候选对象与受影响字段数；只错在后缀（“青龙水厍”）时主体名能对上就照常归属，但提示名字没有逐字出现。`run.py` 把这些提示写进 `run.log`。
- **模型候选同样过归属**（`facts.py --candidates`）：别家对象的候选记 `other_object` 不采纳，判断不了的记 `object_unresolved` 并进待核实，不再绕开对象绑定。
- 每条取值记 `object`、`object_basis`、`condition`（取值前的限定语，如“下游十年一遇”）；冲突卡片的每个取值簇列出限定语，读的人一眼能看出是不是工况不同。

**合成对照组**（`tests/test_attribution.py`，29 项；方案 §3.2 的四组逐条对应）。

| 方案的控制组 | 预期 | 结果 |
|---|---|---|
| 甲库 100 m、乙库 105 m，正文与表格交叉出现 | 跨库冲突为零 | `test_two_reservoirs_in_text_and_table_give_zero_cross_conflict`：甲取到正文 100 与表头列 100，乙的四处全部排除，冲突 0；换成审乙同理 |
| 甲库同一工况、同一高程基准下写 100 m 和 105 m | 保留冲突及两处定位，不自动选多数值 | `test_same_object_two_values_keeps_conflict_with_both_locations`：`conflict_tie`，两处定位 P0000/P0001，`majority_value=None`，`adopted=False` |
| 表格并列两库且表头明确；移除表头和上下文 | 按列归属；转待核实，不能静默丢弃 | `test_side_by_side_table_binds_by_header`（依据“表头列”）、`test_without_header_and_context_goes_pending_not_dropped`（两条都在待核实里，卡上标 `pending_count=2`） |
| 对象名拼错；仅在表头出现 | 提示未命中、不混合比较；给出表头证据 | `test_misspelled_area_in_multi_object_report_does_not_pool`（`unbound`，列出候选“甲水库、乙水库”与受影响字段）、`test_object_only_in_table_header_still_gives_header_evidence`（`area_hit=True`，表里的取值依据“表头列”） |

另有：句中对象名、水文站集水面积、“新X水库≠X水库”、章节路径只作补充、并列对象转待核实、待核实不进数字三检验、模型候选过归属、特性表列工况、证据矛盾、按行名归属、站网表不碰、主要对象判定、hydro 规格不受影响、`facts.py` 命令行输出、`run.py` 日志与校审报告呈现。`tests/test_postreview.py` 里原先断言“对象没出现就不筛、池在一起且有冲突”的那条，按新口径改为两条（多对象不混合 / 单对象沿用）。

**真实报告新旧对照**（改动前 `899e58e` 的 `facts.py` 与现在，对 `_run/` 下全部 20 个有 `extract/doc.json` 的运行目录用同一 `--pkg`/`--area` 各跑一遍，逐字段比对状态、值、取值位置与簇；只读历史目录）。

| 运行目录 | 事实卡差异 | 说明 |
|---|---|---|
| 安徽 ×5、进贤 ×3、瓦埠湖 ×4、七星 ×2（纯 hydro，14 个） | **0** | 不带水库包不建归属器，安徽金标准快照不受影响 |
| 溪山 ×2（没传 `--area`） | **0** | 报告主要对象是溪山水库（77 处），提到庆丰水库 2 处；按溪山归属并提示 |
| 胜利水库 | **0**，冲突 2→2 | — |
| 七星（`--area 七星水库`） | 1 张：集雨面积 仅一处→一致 | P0210 里七星自己的“控制流域面积219km2”原先被整段排除，现在计入；同句军潭的 350 排除、水文站的 311 按站点排除；冲突 0→0 |
| 骆驼湾 ×2（`--area 骆驼湾`） | 2 张，**冲突 2→0** | 上游 4 座水库的集雨面积/总库容、6 个水文站的集水面积全部排除；待核实 0 |
| 乐平枢纽 | 1 张，冲突 5→5 | P0064 一段同时提到乐平枢纽和共产主义水库、取值所在的句子没点名，3 条灌溉面积转待核实；冲突键不变 |

特性表里的取值按“列是工况、未比对”列为待核实：溪山 14 条、胜利 12 条（例如正文总库容 366 万 m³，特性表“本次改造后”一栏是 383）。

**本轮结果**：默认单测 242 项 OK（约 37 秒）。
