# Trellis Layout｜科研演示稿模板迁移与论文建稿

## 应用场景

研究团队需要把已有汇报稿迁入学院或会议的 PPTX/POTX 模板，也可以从论文、图像与数据表编写新稿。工具适用于各学科。农学示例重点核对小麦产量、水稻叶绿素 SPAD、试验编号 `001`、零值与单位。

## 工作流程

按 [SKILL.md](SKILL.md) 运行 `inspect`，复核 `layout_digest.md` 和 `layout.starter.json`，再用 `build` 或 `run --plan FILE` 建稿。`init` 启动分阶段流程，需继续执行 `build` 和 `verify`。契约缺少有证据支持的字段时可以运行 `finalize --finalize-values FILE`。输入、工作和发布目录彼此隔离。`case.json` 与 `task.md` 均可省略，缺失信息有告警，损坏的 JSON 会被拦截。

| 模块 | 可复核内容 |
|---|---|
| `engine/trellis_layout.py` | 按封面、章节、对照、图表和正文等角色选版，解析主题、渐变、图像和图案背景，避让横幅与组合徽标，保留原生占位符及动态页码。逐字节比对母版、版式、主题、备注母版和关联部件。 |
| `engine/field_sources.py` | 盘点 PDF、Markdown、TXT 和 TeX 标题、题注与定量片段。支持论文裁图、双栏图文或图表、指标卡和页级溯源。 |
| `engine/exhibit_style.py` | 计算自然行高，移除隐式条纹，按单元格实际底色配置文字。图表适配模板色板和字体，独立核对公式、缓存、分类、轴单位、标题及嵌入工作簿。 |
| `engine/deck_proof.py` | 串行调用本机 LibreOffice，逐段测量 PDF 的 RGB 对比度。冻结装饰只有在与全部可编辑对象分离时才进入提示清单。问题页最多修复两轮，逐轮核对未动页像素哈希。 |
| `engine/delivery.py` | 解析可选输入与交付契约，生成可重复的输入标识，校验受限发布、证据文件和回执。 |

开放交付包含可编辑 PPTX、`transfer_audit.json`、`transfer_report.md`、`evidence_map.json`、`speaker_notes.md`、`reproduce.py` 与 `result.json`。渲染成功时另有 `slides.pdf` 和逐页 PNG。工作目录的 `render_review.json` 记录文字位置、实测色值、缺陷归属和修复前后数据。`elapsed_seconds` 记录本次构建从读取快照到原生审计、渲染及修复结束的耗时，复验时沿用同一记录。

## 离线验收

本机使用 Python 3.14.3。两轮均按表中顺序执行，墙钟时间包含进程启动。限用逻辑处理器 0–15 的设置仅在该轮 PowerShell 进程及其子进程中生效。

| 命令 | 结果 | 默认调度墙钟时间 | 逻辑处理器 0–15 墙钟时间 |
|---|---|---:|---:|
| `python -B fixtures/smoke_check.py` | `PASS: trellis-layout offline field presentation verified` | 2.455 秒 | 2.355 秒 |
| `python -B audit/tool_probes.py` | `TOOL PROBES: 9/9 passed` | 5.144 秒 | 4.952 秒 |
| `python -B -m unittest discover -s tests -v` | 73 项全部通过 | 95.695 秒 | 57.237 秒 |
| 三条命令合计 | 0 失败、0 错误、0 跳过 | 103.302 秒 | 64.551 秒 |

`unittest` 内部计时分别为 94.773 秒和 56.419 秒。本机默认调度下未达到 70 秒目标。限用逻辑处理器 0–15 的一轮达到目标，可在独立 PowerShell 窗口中先执行 `(Get-Process -Id $PID).ProcessorAffinity = [IntPtr]65535` 复测。

原有 47 项用例全部保留。新增 26 项覆盖 RGB 归因、零退化回滚、可选输入、论文建稿、主题变换、标题层级和原生展件。无草稿回放用例分别在单模板和多模板目录中调用 `reproduce.py`，核对退出码及交付 PPTX 的逐字节一致性。冒烟测试独立走原生回读，九项探针保留原六项，再检查浅色条纹行白字、局部相交和未动页退化。

两次启动 LibreOffice，共串行导出三份真实 PDF。首次批量导出两份初稿，按 PPTX 字节的 SHA-256 与实际 CLI 构建结果逐份配对。第二次只导出修复稿。

- 宽屏四页初稿迁入深色 4:3 模板。封面使用 Title Slide，结果、表格和柱状图使用 Title and Content。表格六个单元格及图表标签的实测对比度均达 4.5:1。冻结横幅的低对比文字单独记录。
- 多背景模板包含三色标渐变、主题色变换、缺省背景和带亮带的图片。首轮仅第 4 页触发修复。仅该页 XML 发生变化，修复后可编辑文字最低对比度达到 4.5:1，前 3 页 RGB 像素哈希逐字节一致。

## 复核边界

PDF 测量依赖可提取的文字和本机字体。扫描论文、转曲字、照片内标注、复杂矢量、渐变局部亮区及科学论断归属仍需人工复核。源稿编组默认被拦截，显式选择 `flatten_groups` 后按子对象重新布局。可选渲染工具缺失时会披露限制，契约强制要求 PDF 时必须真实生成。未执行外部提交。
