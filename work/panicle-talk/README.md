# panicle-talk v2

把一篇论文、随附数据和图件整理为可编辑的学术汇报。计划用物理页码和连续原文直接定位证据。农学小区试验是随附示例，核验逻辑不依赖作物或研究主题。

## 本地运行

环境需有 Python 3.10+、PyMuPDF（建议 1.24.4+）、python-pptx 1.x、Pillow 10.1+、openpyxl、XlsxWriter、lxml 和 jsonschema 4.x。LibreOffice 为可选的实投渲染器。用已安装的依赖即可离线执行。

在包根目录执行，先把原件放进独立的输入目录。以下示例使用默认路径。

```sh
python -B engine/panicle_talk.py inspect
# 阅读 /app/work/talk_digest.md 与 paper_pages.json
# 根据 talk.starter.json 写 /app/work/deck_plan.json
python -B engine/panicle_talk.py build
python -B engine/panicle_talk.py verify
```

| 参数 | 用途 |
| --- | --- |
| `--source` 或 `--input` | 只读原件目录，默认 `/input` |
| `--scratch` 或 `--work` | 工作目录，默认 `/app/work` |
| `--publish` 或 `--output` | 交付目录，默认 `/app/output` |
| `--spec PATH` | 指定计划，构建和后续核验用同一路径 |
| `--finalize-values PATH` | 有依据的附加字段 JSON 对象 |
| `--render-mode auto\|office\|wireframe` | 构建时自动或显式尝试 Office，也可直接输出线框 |

三个目录须互不包含。目录路径不得含 `..` 或链接。计划和契约内的文件用相对路径和正斜杠。命令行文件参数按当前目录解析。命令向标准输出写一条 JSON。

- `inspect` 与 `init` 等价，只更新工作区索引和提纲，不改审定计划。空输入可盘点，不能据此编造论文。
- `build` 从原件重建索引，核对计划、生成幻灯片、重新打开 PPTX、渲染并交付。可直接构建已有计划。
- `verify` 重新读取原件和计划，检查封印、证据映射、裁图、PPTX 内部结构与产物摘要。
- `finalize` 在重开通过后补填契约字段。变更正文、原件或版式必须重新构建。

## 计划与原件

完整字段见 [计划 Schema](schemas/talk-outline.schema.json)，最小示例见 [SKILL.md](SKILL.md)。[冒烟用例](fixtures/smoke_check.py) 的 `example()` 同时生成虚构论文和可运行的四页计划。

PDF 按文件内 1 起算物理页索引。MD、TXT、TEX、CSV、TSV 和 JSON 保留原始文本，以换页符划页，通常是第 1 页。CSV、TSV 另存解析行。单一主 PDF 优先绑定，其次选择唯一文本论文。多个候选时指定顶层 `paper` 或逐页 `source`。图件、模板、任务说明与契约不充当论文引句。

顶层必填 `title`、`cover_notes` 和非空 `slides`。封面另建，正文首项对应第 2 张。可填 `subtitle`、`language`（zh/en）、`deck`、`duration_seconds`、`cover_seconds`、`responses`。页数约束 `exact_slides`、`min_slides`、`max_slides` 均计封面。引擎从 `case.json`、`task.md` 与契约读取任务要求，优先采用明确的结构化设置。请先核对摘要中识别出的约束。

有总时长时，先保留指定秒数，再把剩余时间分给封面和未定时正文。无预算且正文均指定秒数时按总和计算，未单列的开场计入首段。无预算而需要自动配速时默认开场 12 秒、未指定正文每页 40 秒。讲稿既可用字符串，也可按 `explain`、`guide`、`caveat`、`transition` 顺序填写任意非空组合。

正文必填 `kind`、`title`、`page`、`quote`、`notes`。可加 `summary`、`locator`、`seconds`、`bullets`。默认 `layout_mode: "wide"`，分栏用 `"split"`。普通结果可省 `role`，方法、前人、局限和示意分别用 method、prior、limitation、schematic。前人归属用 `attribution` 姓名或数组，每项须可在引句内核对。

| 页型 | 内容 |
| --- | --- |
| findings | 1–5 条要点、两组 `{title, bullets}` 对比列、2–4 个 `{label, value, unit}` 指标，均省略时显示引句 |
| figure | `figure` 内写 PDF 坐标 `crop_box` 或索引中的 `figure_id` |
| chart | `chart.categories` 为分类名数组，单系列填 `name` 和 `values`，多系列填 1–4 组 `series`，每组含 `name` 与等长 `values`。共用 `unit`，`type` 为 column、bar 或 line |
| table | `table.headers` 和矩形 `table.rows`，单位写在表头或 `table.unit`。顶线、表头线和底线可编辑 |
| schematic | `steps` 为非空字符串数组。页面可见 `[Schematic]`，示意数据不得绘为实测图表 |

### 原图、模板和证据

`paper_pages.json` 列出页宽高、旋转角、图注、光栅图、矢量绘图聚类、独立 PNG/JPEG 和模板版式。自动框可能漏掉标注或合并同图注的子图，先看预览，再用 `crop_box` 精确修正。可单独截取公式、矢量曲线和任意子图。

```json
{"figure":{"crop_box":[83,150,492,365],"coord_mode":"display","dpi":300,"caption_anchor":"Fig. 1"}}
```

坐标原点为左上，按左、上、右、下给 PDF 点。默认使用旋转后的显示坐标，`unrotated` 接受原始页方向。DPI 范围 220–600，默认 300。锚点须在同栏 72 点内唯一命中。独立图片用相对文件名作 `figure_id`。拒绝空图、纯色图、跨错页图和变形图。证据映射保存 PNG 的 SHA-256。

`template` 使用 PPTX/POTX 的母版与版式，清理样张。起始稿用 `seed_deck`，保留尺寸及对应页 ID、版式，按计划原位改写内容，增删页列入 `slide_changes.json`。两者择一。锁定的母版、版式、主题和备注母版部件逐字节比较。继承色、渐变或背景图无法完全解析时须人工复核。

文本匹配归一换行、软连字符和常见连字，保留正负号、小数和上下标。数值字符串按原精度比较，JSON 数字按数值比较。保留尾零时请写字符串。多篇引文可共存。主体互换须有局部明确绑定，限定语反转须有实际主题重叠。遇到省略指代、跨语言改写、罕见单位或扫描件，应回看原件。

下例演示相对增幅。每项在本页 `calculations` 数组中独立声明。

```json
{
  "name": "相对增幅", "value": "24.0", "unit": "%",
  "formula": "round((a/b-1)*100,1)",
  "operands": {
    "a": {"value":"6.20","unit":"t/ha","statistic":"mean"},
    "b": {"value":"5.00","unit":"t/ha","statistic":"mean"}
  }
}
```

每个操作数默认引用本页摘录，引用同论文其他页时同时给出 `page` 和 `quote`。支持命名映射或带 `name` 的数组。加减须同单位，禁止 single 与 mean 混用。仅允许四则运算、abs、round、常量 1 和 100，round 精度为 0–12 位。保存重算过程与操作数出处。不得把低于 1.95 的两数倍比说成翻倍。

## 交付与重开

开放交付包括主稿（默认 `talk.pptx`）、`speaker_notes.md`、`evidence_map.json`、`slide_audit.json`、`reproduce.py`、`result.json` 和 `previews/slide-001.png` 等预览。实投成功另交 `slides.pdf`。LibreOffice 不可用或超时（环境变量 `SOFFICE_TIMEOUT` 默认 90 秒）会输出标明 WIREFRAME 和页号的 PNG 并告警。线框只能核对结构。契约必交 PDF 时，缺文件保持 partial。

支持 `case.json` 内的 `output_contract` 和独立 `output_contract.json`。文件约束用 `required_files`、`allowed_files`，可指定 `output_pptx`、`deck_name`、`preview_dir`、`preview_pdf`。自定义逐页 PNG 用末尾页码，例如 `views/page-02.png`，封面可用 `cover.png`。白名单外的审计材料留在工作区 `artifacts/`。结果可用 `required_fields`、`result_schema` 或直接的 JSON Schema，闭合模式仅公开获准的属性。

```sh
python -B engine/panicle_talk.py finalize --finalize-values /app/work/answers.json
python -B engine/panicle_talk.py verify
python -B /app/output/reproduce.py --input /input --work /app/replay-work --output /app/replay-out
```

补值文件与 `responses` 都是附加字段对象。系统状态、原类型的 `case_id`、制品路径和摘要受保护。重放脚本携带计划与已补值字段，使用原件和本地引擎。移动后可通过 `--engine` 指定引擎目录。重放对照证据、数值与内容，Office 文件内的时间戳可能不同。

成功须同时满足退出码 0、`status == "completed"`、`contract_valid == true`。盘点单独返回 inspected。失败查 `issues`、`missing_files` 与 `output_contract_check.needs_agent_mapping`。核验或补值失败保留原封印，当前错误写入工作区 `last_failure.json` 和标准输出。闭合或受限交付以工作区 `delivery_record.json` 为完整记录。该摘要用于检测文件变化，不提供身份认证。

视觉审验针对可解析的文字和背景计算 WCAG，阈值为 4.5。缩字、未知主题色、讲稿高度重合、语速偏差与多页报告缺少局限说明进入 `warnings`。发布前逐页看实投，确认字体替换、图注和科学解释。

## 离线验收

```powershell
python -B fixtures\smoke_check.py
python -B audit\tool_probes.py
python -B -m unittest discover -s tests -v
```

共 12 项对抗探针、38 项单元及集成测试。无 LibreOffice 时，实投测试标为跳过，线框和超时测试仍会执行。所有测试数据在包内临时目录创建并清理。
