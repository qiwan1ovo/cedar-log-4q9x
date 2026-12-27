# Canopy Ink 操作手册

## 本地准备

使用 Python 3.9 及以上版本。在包目录执行命令，示例采用相对路径。源目录只放原始材料。工作目录保存计划和复核记录，发布目录保存契约允许的成品。三个目录必须互不包含，路径不能带父级跳转、符号链接或目录联接。

| 位置 | 用途 |
|---|---|
| `engine/canopy_ink.py` | 统一命令入口和兼容导出 |
| `engine/plan_config.py` | 读取配置与词表，解析面板路径、继承规则和素材来源 |
| `engine/svg_pipeline.py` | 安全解析静态 SVG，处理级联、文本、局部图标替换并提取科学指纹 |
| `engine/style_engine.py` | 跨图分配颜色，分别处理填充、描边、通道透明度和活跃箭头 |
| `engine/audit_render.py` | 几何检测、成品回读、计数、多后端光栅预览与交接导出 |
| `engine/series_edition.py` | 组织盘点、编图、交付和重验各阶段 |
| `engine/ink_common.py` | 公用路径、编码、色名、摘要和本地样式表读取 |
| `engine/delivery.py` | 契约解析、白名单、原子写入、受保护字段与回执 |
| `schemas/panel-lock.schema.json` | 计划格式和可验证的农学示例 |

核心矢量流程可离线运行。计划使用随包的 `LocalValidator`。可选的 `jsonschema` 提供更完整的结果契约校验。PNG 使用可用的本地渲染器。Pillow 用于位图检查和并排拼图。Playwright 仅在其他光栅后端均不可用时尝试截图，不运行矢量编辑逻辑。

## 盘点与生产

将原始面板、`case.json`、试验说明 `task.md` 和已有配置放在 `input/`。此处沿用 [README 的水稻示例](README.md)。

```sh
python3 -B engine/canopy_ink.py inspect --source input --scratch work --publish output
python3 -B engine/canopy_ink.py build --source input --scratch work --publish output
python3 -B engine/canopy_ink.py verify --source input --scratch work --publish output
```

- `inspect` 也可写成 `--inspect`。它只在工作目录写入盘点和草案。核对 `series_digest.md` 中源图和交付路径，尤其是多个站点重复使用相同文件名的情况。
- `--input`、`--work`、`--output` 分别是上述三个路径参数的别名。可在每步使用 `--spec approved.json` 或 `--plan approved.json`。未指定时优先读取当前批次的 `work/spec.json`，再读取输入计划。
- 首次直接 `build` 自动初始化并复核。需要分阶段审定时先运行 `init`，编辑 `work/spec.json` 后执行 `build` 和 `verify`，也可用 `run` 连续构建和复核。更换输入批次时使用新工作目录或重新执行 `init`。
- 先处理 `drawing_tasks.json` 中真正缺少的处理图。将已批准的新作图放入工作目录，按[契约说明](specs/contracts.md)登记。工具不会自行编造观测值或处理组。
- 完成后确认 `status` 为 `completed`、`contract_valid` 为 true。按 `problems` 排查阻断原因，按 `warnings` 检查预览和几何估算的局限。受限契约可能把详细记录保留在工作目录。
- 仅在 `output_contract_check.needs_agent_mapping` 列出额外字段时，用实测记录计算补值，运行 `finalize --finalize-values work/values.json`，同时传入相同的三个目录参数。

| 退出码 | 含义 |
|---|---|
| 0 | 当前阶段成功。分阶段构建仍需独立复核。 |
| 1 | 交付不完整、复核未通过或仍缺契约值。 |
| 2 | 参数、路径、素材、配置或建图输入发生错误。检查标准错误和已有回执。 |

## 核对面板与并排预览

在 `style.json`、案例或计划中设置 `"contact_sheet": true`，也可指定 `"contact_sheet": "proofs/pair.png"`。拼图把各面板以相同比例横向排列，保留视口之间的尺寸差。尺寸过大时会统一缩小。白名单不含拼图时，选配拼图留在工作目录。若契约明确要求该 PNG，必须允许发布它并具备可用后端。

1. 在拼图上核对水稻处理顺序、对象身份色、文字层级、图标实际占用尺寸和促进边、抑制边的颜色。
2. 在最终交付尺寸下重开每张 SVG，放大检查根冠连线、虚线、坐标端点、化学下标及嵌套剂量。检查半透明填色叠在底色上的效果。
3. 对照 `figure_details.json` 的 `science`、`asset_counts`、`style_audit` 与渲染器记录。文本宽度采用估算。复杂变换、相对尺寸和非矩形裁剪需要查看实际渲染。

## 新增处理与复放旧版

增补图 C 时，在全新输入目录放入新 `case.json`、`series_c.svg`、说明和前序发布的 `style.json`、`assets_map.json`、`terms.csv`。可设 `"inherit": true`。导出清单会标明旧面板。C 图自身的强制计数应放在本次案例或计划。若使用内嵌图标，校验不通过时恢复原快照或提供经批准的本地 SVG。核对新图中的剂量，例如 `14 mg`，以及图标路径、引用次数、术语和通道透明度。

复放旧版需要保留原始输入和软件版本。将工作及发布位置指向新目录。

```sh
python3 -B output/reproduce.py --kit . --source input --scratch replay-work --publish replay-output
```

字体和渲染器版本会影响 PNG 字节。切换环境后应另建版本比较。离线验收命令和结果见 [SUBMISSION.md](SUBMISSION.md)。
