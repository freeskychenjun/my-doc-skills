# my-doc-skills

处理文档的 AI agent skill 合集（Claude Code / DSH 等通用 `.agents/skills` 结构）。

## Skills

| Skill | 功能 |
|-------|------|
| [docx-paragraph-polish](docx-paragraph-polish/) | 校正 Word 文档正文段落：逐段润色/逻辑重构，以 Word 修订（track changes）模式写回，纯 OpenXML 实现，不依赖本机安装 Word/WPS |
| [design-report-review](design-report-review/) | 水利工程设计报告智能校审：8 大类 42 条逐项检查，输出仪表板式 HTML 或 Markdown 校审报告 |
| [design-report-format](design-report-format/) | 一键排版中文设计/工程报告（Word .doc/.docx）：页面、标题、正文、图表名、表格边框 |
| [design-report-deep-review](design-report-deep-review/) | 水利工程设计报告深度校审：抽取、旧 42 条口径回归、事实卡与跨章一致性、计算复核、语义提案回收（S4/S5/S6 任务书）、开放审查（S8）、逐段润色与 Word 修订/批注、HTML/Markdown 校审报告与质量门禁 |

> **WPS 实时协作已独立成库**：原 `wps-word-cooperate`（在 WPS Writer 里实时改 Word）已并入
> [**wps-office-cooperate**](https://github.com/freeskychenjun/wps-office-cooperate) —— Word / Excel / PPT 统一入口，
> 包含原 Word 版的全部命令（修订、批注、排版、表格题注目录、渲染核对、快照 diff）以及之后的演进。
> 本仓库自 2026-10-25 起只保留纯文件处理的 skill，不再包含需要本机 WPS/Office 的组件（`design-report-deep-review` 里调用 Word COM 的页码映射是可选项，不可用时自动跳过）。

## 安装

```bash
git clone https://github.com/freeskychenjun/my-doc-skills.git
# 把需要的 skill 目录复制到（或 junction 到）你的技能目录：
#   Claude Code / DSH:  ~/.agents/skills/<skill-name>
```

各 skill 的环境要求与用法见各自目录下的 `SKILL.md`（`design-report-deep-review` 另有 `requirements.txt`，依赖 `python-docx`）。

## 仓库约定

- 每个 skill 一个顶层目录，目录名即 skill 名。
- `design-report-review`、`design-report-format`、`design-report-deep-review` 以 git subtree 迁入（保留完整历史），今后在本仓库统一维护。
- 四个 skill 都以**纯文件处理**为主，不需要本机安装 Word / WPS；`design-report-deep-review` 的 `.docx` 输入与全流程只依赖 Python（`python-docx`），仅 `.doc` 转换与可选的页码映射才会用到本机 Word。
- 每个 skill 自带 `README.md`（给人看）与 `SKILL.md`（给 AI 看）。
- 需要驱动本机 WPS 的实时协作 skill 见独立仓库 [wps-office-cooperate](https://github.com/freeskychenjun/wps-office-cooperate)。

## 致谢

- [copylee711/dsh-office](https://github.com/copylee711/dsh-office)（MIT）：`wps-office-cooperate` 的**做法**取自它——用 COM 让 Office/WPS 自己动手改文档、用页面图元（EMF）而不是截图来核对版式；其中的 WPS 与 Word 差异清单（`reference/`），有相当一部分是通过观察它的行为归纳的。**代码没有拷贝它的**：helper 是按本项目需求从零写的（C# 5、多 partial class 文件），实现路径也做了不同取舍（它用常驻进程 + JSON 管道，本项目用"一命令一进程 + UTF-8 文件往返"，换来零安装与易分发）。
- `docx-paragraph-polish` 的规则库与校审条目，来自本院历年报告的校审实践，不依赖任何第三方库；`wps-office-cooperate` 的验收语料是合成报告（非真实项目文档）。
- 测试与文档生成用了 Python 生态（`python-docx`、`Pillow`、`PyMuPDF`）与系统自带的 .NET `csc.exe`；它们只用于开发/验证，不是运行依赖。

## 许可证

本仓库采用 **MIT License**，见 [LICENSE](LICENSE)。各 skill 目录内若另有 `LICENSE`（如 `design-report-review/`），以目录内那份为准。
