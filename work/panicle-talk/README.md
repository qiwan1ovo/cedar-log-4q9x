# Panicle Talk

将农学论文、田间试验台账和图件转成可编辑的 PowerPoint。逐页核验处理归属、原始精度、派生计算、母版、图表工作簿和限时讲稿。执行 Agent 的写作与复核步骤见 [SKILL.md](SKILL.md)，验收范围见 [SUBMISSION.md](SUBMISSION.md)。

## 在本地运行

使用 Python 3.9+、python-pptx 1.x 及其依赖 lxml、Pillow、XlsxWriter。PDF 读取和逐页渲染使用 PyMuPDF。建议安装 jsonschema，缺少时由内置验证器检查计划使用的规则。预览需要 PATH 中的 LibreOffice。可从本地依赖缓存安装，运行时无需网络。以下命令均在包根目录执行。

```powershell
python -B engine\panicle_talk.py inspect --input .\input --work .\work --output .\output
# 根据 work\talk.starter.json 编写 work\deck_spec.json，复核其引用、结论和时长
python -B engine\panicle_talk.py build --input .\input --work .\work --output .\output --spec .\work\deck_spec.json
python -B engine\panicle_talk.py verify --input .\input --work .\work --output .\output
python -B engine\panicle_talk.py finalize --input .\input --work .\work --output .\output
```

三个根目录互不包含。`--source`、`--scratch`、`--publish` 分别是上述路径参数的等价写法，默认路径分别为 `/input`、`/app/work`、`/app/output`。输入只读。不要把模板和生成物放在同一目录。

| 动作 | 行为与检查点 |
|---|---|
| `inspect` | 写 `talk_digest.md` 和 `talk.starter.json`。首次有效检查还提供 `paper_index.json` 与图件裁切，不覆盖封印中的索引。空输入保留空骨架。 |
| `init` | 显式重建索引和 `deck_spec.json` 初稿，运行前保存人工审定稿。可用 `--spec` 指定审定计划。 |
| `build` | 从工作目录或 `--spec` 读计划。首次自动建索引会串联核验。已显式初始化的分步构建保留 `partial`，随后运行 `verify`。 |
| `verify` | 重新提取原件，核对计划、PPTX、母版、讲稿、工作簿、预览、证据图谱和回执。检测到篡改或硬错误时停止。 |
| `finalize` | 用相同目录重验并封印。额外业务值可用 `--finalize-values .\work\contract_values.json` 提供顶层 JSON 对象。禁止覆盖状态与证据。 |

退出码 0 表示该动作成功。1 表示检查未通过或仍需补齐交付。2 表示用法、输入、结构或路径错误。最终以回执中的 `status`、`contract_valid`、`missing_files` 和实际文件为准。

## 输入与任务约束

- `case.json` 中保留原始类型的 `case_id`，结合 `task.md` 解析精确页数、最少页数、最多页数、秒数、听众、语言及输出路径。例句“共 8 页”指定精确值，“不超过 10 页”只限定上限。`6–10 slides` 给出闭区间。硬约束冲突进入 `brief_constraints.conflicts` 并阻止发布。`language` 可由审定计划显式覆盖。
- Markdown 与 TXT 按行号定位，LaTeX 提取正文、章节、图注和常见表格行，不执行 TeX 命令或外部包含。JSON 试验记录保留对象路径与小数原文。CSV/TSV 按完整观测行核验，重复表头和列数不一致的表格隔离处理。
- PDF 按物理页、分栏和栏内顺序登记文本块。嵌入位图以 300 DPI 裁切，保留归一化坐标、旋转、图注和 SHA-256。`subpanels` 可记录 `(a)`、`B.`、左图、右图等标记对应的描述。图片也支持 JPEG/PNG。无可读文字层、加密、损坏或超大裁图会留下逐文件或逐页警告。没有 OCR，也不推测未提取的图像数值。
- 阅读 `paper_index.json` 后逐页选 `eN` 与 `fN`。短计划只需 `pages` 及各页必需属性，省略总时长时计算页秒数之和。初稿和默认讲稿均须人工复核。两页示例见 [计划 Schema](schemas/talk-outline.schema.json)，五页实例见 [同输入对照](audit/compare_trial.py)。

## 事实、图表与母版

用 `claims` 记录主体、指标、条件、原精度字符串、单位、极性、适用范围、汇总口径和证据键。无数值的限制语可省略成对的 `value`、`unit`。在 `derived_metrics` 中给出每个变量的来源、值和单位，推荐再填 `subject` 或 `label`。仅允许有界十进制算术、`abs` 与 `round`。逐输入查证、检查口径、重算成功后才允许该页使用派生量。完整示例见 [SKILL.md](SKILL.md)。语言检查依赖可辨认的处理名称和限定语，须人工核对别名、隐含条件、否定范围和图像内容。

单系列图继续接受 `chart.points`。下例是 `chart` 对象，引用对照脚本中的四条虚构 SPAD 读数，页级 `sources` 须包括 `e3` 至 `e6`。将 `type` 换成 `column` 或 `bar` 可作并列柱图或横条图。

```json
{
  "type": "line",
  "unit": "SPAD",
  "series": [
    {"name":"Irrigated","points":[
      {"label":"Heading","value":"42.0","source":"e3"},
      {"label":"Flowering","value":"40.0","source":"e4"}
    ]},
    {"name":"Rainfed","points":[
      {"label":"Heading","value":"41.0","source":"e5"},
      {"label":"Flowering","value":"35.0","source":"e6"}
    ]}
  ]
}
```

每个系列使用相同的 2–8 个分类和相同单位。多系列支持 2–4 组，工作簿 A 列为分类，B 至 E 列为各处理。保存后逐格核对嵌入表、图表缓存、系列名、符号、颜色与零轴。多系列折线以图例和不同点标记区分处理，不叠印每点数值。原生三线表提供 `table.headers`、`rows`、`sources`，改名字段另填 `columns`，数字建议写成字符串。

模板版式编号从 1 开始。选用顺序为页级 `layout`、角色字段 `cover_layout` 或 `content_layout`、旧版统一 `layout`、自动推荐。`safe_canvas` 使用点为单位的左、上、宽、高。参考 `placeholder_map`、`avoid_regions` 和 `layout_warnings`，必要时换版式。保留母版、版式、主题与相关图件原始部件，正文使用局部底板和明确 sRGB，重开检查 WCAG 对比度至少 4.5。沿用墨蓝 `193746`、叶绿 `087566`、浅沙 `EFF5F2`、锈红 `AD4A2E`、灰蓝 `446370` 和可编辑麦穗纹样。

## 排练、修复和回执

`notes_overlap` 综合中英文词或汉字集合与相邻二元组。非封面讲解与正文重合度 ≥ 0.72 且达到长度阈值时产生 `high` 提醒。完整照抄标题或单个要点会换成中性提示并标记。根据 `pacing_audit` 中的秒数范围、偏离比例和听众建议排练。四页以上另看 `storyline_audit`，检查正文标题顺序和方法、核心证据、局限是否齐全。

`slide_audit.json` 与 `render_review.json` 都含 `repair_plan`，每条列出页码、严重度、类别、对象、原因和改法。全局问题的页码为 `null`。遇到失败先看工作目录诊断，修复原计划再重建。渲染空白或越界会保留先前 PPTX。核验失败保留原渲染记录，另存 `failed_render_review.json`。预览不可用时原生核验继续，缺少必需预览时回执保持 `partial`。`SOFFICE_TIMEOUT` 默认 90 秒。

| 位置 | 内容 |
|---|---|
| 工作目录 | `talk_digest.md`、`talk.starter.json`、`paper_index.json`、`deck_spec.json`、按需生成的 `crops/`、`wireframes.svg`、`slide_audit.json`、`render_review.json`、`versions/`、`publication.json`、`delivery_record.json` |
| 开放交付 | `talk.pptx` 或指定路径、`slide_audit.json`、`speaker_notes.md`、`evidence_map.json`、`reproduce.py`、`result.json` |
| 可用预览 | 默认 `slides.pdf`、`previews/slide-001.png` 等。`preview_dir` 指定目录后，默认在该目录放 `slides.pdf` 和 `slide-001.png` 等。`preview_pdf` 可单独指定。明确要求的逐页 PNG 按文件名末尾的物理页码映射，也识别 `cover.png`。无法映射的必需路径按缺失处理。 |
| 按需交付 | 通过 `required_files` 可交付 `wireframes.svg`、`render_review.json` 及指定路径的预览。非空 `allowed_files` 限制公开文件，其他材料留在 `publication_evidence/`。 |

`output_contract` 接受必需字段、文件清单、JSON Schema 和嵌套字段描述。检查 `output_contract_check.needs_agent_mapping`，用有据的值补齐。逐件核对 `artifacts` 和 `preview_sha256`。受限 JSON Schema 的完整记录保存在工作目录。`reproduce.py` 复核源哈希后重建，重放时另选干净目录。

```powershell
python -B .\output\reproduce.py --kit-home . --input .\input --work .\replay-work --output .\replay-output
```

## 源码与验收

| 文件 | 职责 |
|---|---|
| `engine/panicle_talk.py` | CLI、来源索引、叙事、原生排版、逐页回读与封印编排 |
| `engine/field_intake.py` | 简报约束、结构化文本、栏序、分图与多页草稿 |
| `engine/field_facts.py` | 事实归属、极性边界、统计口径和白名单算式 |
| `engine/talk_evidence.py` | 讲稿排练、标题主线、证据图谱与重放脚本 |
| `engine/deck_proof.py` | LibreOffice、PDF/PNG 体检、修复记录和保底版本 |
| `engine/delivery.py` | 契约适配、预览路径、允许清单、原子回执与哈希复核 |
| `schemas/talk-outline.schema.json` | 可向后兼容的计划与两页示例 |
| `fixtures/smoke_check.py`、`audit/tool_probes.py`、`audit/compare_trial.py`、`tests/` | 两页冒烟、16 项探针、五页对照和 110 项单元测试 |

```powershell
python -B fixtures\smoke_check.py
python -B audit\tool_probes.py
python -B -m unittest discover -s tests -v
python -B audit\compare_trial.py
```

前三项是离线验收。对照脚本可加 `--native-only` 排除转换器耗时。两份计划读取相同输入，脚本以独立的物理页码和原文哈希核对错页、错引，输出每轮实际耗时和返工页。临时 PPTX、PDF、PNG 在运行结束后清理。该对照验证一个虚构试验，不能据此推断其他论文的错误率或节省时间。
