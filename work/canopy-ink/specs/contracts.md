# 冠层系列图的交付契约与交接规则

## 输入、目标和参考图

`case.json` 保留原始 `case_id`。带前导零的编号使用字符串。下面的案例要求两张水稻处理图和回执，并要求填写试验站。

```json
{
  "case_id": "Rice-0007",
  "output_contract": {
    "type": "object",
    "required": ["station"],
    "properties": {"station": {"type": "string", "minLength": 1}},
    "required_files": ["figures/series_a.svg", "figures/series_b.svg", "result.json"],
    "allowed_files": []
  }
}
```

`inspect` 和 `--inspect` 将同名且无歧义的 `series_a.svg` 绑定到 `figures/series_a.svg`。作物处理图、参考图和图标可同时放在源目录。若要更名或在重名图之间选择，直接在计划里写明对应关系。

```json
{
  "sheets": [
    {"source": "north/rice.svg", "output": "figures/series_a.svg"},
    {"source": "south/rice.svg", "output": "figures/series_b.svg"}
  ],
  "primary_sheet": "north/rice.svg",
  "library": {"blade": "assets/leaf.svg"},
  "labels": {"Flag leaf": "blade"},
  "required_counts": {"blade": {"series_a": 1, "series_b": 2}}
}
```

也可将源路径写入 `sheets` 列表，用 `sheet_targets` 给出源路径到目标路径的字典，或用带 `source` 和 `output` 的记录列表。若只给出源文件名，未重定向的图默认保持原相对路径。同一源图不能同时作为图标和面板，目标路径不能重复。明确指定的处理图和图标必须能被解析。路径相对各自的根目录，禁止上跳和链接。

## 三种结果约定

| 形式 | 示例 |
|---|---|
| JSON Schema | `{"required":["figure_svg"],"properties":{"figure_svg":{"type":"string","const":"figures/series_b.svg"}}}` |
| 类型描述符 | `{"crop":{"type":"string","required":true,"value":"rice"},"station":{"type":"string","required":true}}` |
| 扁平文件映射 | `{"figure":"figures/plot.svg","report_md":"checks/review.md","summary_json":"checks/panels.json"}` |

`required_files` 指定最低交付集合。`required_fields` 可另列必填值。未提供 `allowed_files` 或给出空数组时，发布完整证据。非空列表限制所有公开文件，包括图、预览和配置。若排除 `result.json`，可到工作目录查看回执。封闭的结果 Schema 只公开指定字段，完整核查信息保存在工作目录的 `delivery_record.json`。

`primary_sheet` 默认取第一张已选面板。它可提供 `figure`、`figure_svg`、`figure_png` 和 `figure_pdf`。PDF 是核验过的 PNG 打印稿。可用 `caption` 提供标题说明，或由可见标签生成。用 `caption_md`、`report_md`、`summary_json` 定位图注、审阅表和分图记录。指定另一张已选图的路径时，交付对应的真实处理图。

## 计数与新增处理

| 规则 | 校验范围 |
|---|---|
| `{"blade":3}` | 当前系列合计三次 |
| `{"series_a":{"blade":1},"series_b":{"blade":2}}` | 每张图分别要求一次和两次 |
| `{"blade":{"figures/series_a.svg":1,"series_b.svg":2}}` | 按素材列出各图次数 |

允许交付相对路径、源相对路径、文件名和去后缀名称。歧义会报错。只统计可见实例，隐藏分支和定义本身不计数。零次也必须满足。少用、多用、引用失效和空符号均会阻断验收。不得在工作计划里删减输入已声明的要求。

缺少的新处理会列在 `drawing_tasks.json`。同名的 SVG 和 PNG 归为一项。经批准的工作目录 SVG 通过 `generated_svg` 或旧字段 `supplies` 绑定到要求的目标。仅要求位图时可用 `generated_image` 提供已批准的 PNG 或 JPEG。位图不能满足可编辑 SVG 要求。应保留新处理自身的测量结果。

## 在洁净目录增补 C 图

1. 从前序交付复制 `style.json`、`assets_map.json`、`terms.csv`。若使用发布白名单，请先列入这三个文件。不要复制旧工作计划和输入锁。
2. 加入 `series_c.svg`、新说明与下方案例，在独立工作目录和发布目录运行 `build`。
3. 核对 `figure_details.json` 或回执里的 `pieces["figures/series_c.svg"]`。检查 `14 mg` 等新值、跨片段术语、图标形状和次数。并排比较新图与前序版本的图例、连线和字体。

```json
{
  "case_id": "Rice-0007-C",
  "inherit": true,
  "required_counts": {"series_c": {"blade": 1}},
  "output_contract": {"required_files": ["figures/series_c.svg", "result.json"]}
}
```

导出的 `style.json` 保存实际使用的色板、显式映射、身份分配、字体、字号、线宽、背景和圆角。导出的素材条目含原相对路径 `source`、冻结局部 CSS 的 `inline_svg`、`viewBox` 和快照 UTF-8 字节的 `sha256`。该摘要用于检查快照完整性。另存的 `labels`、`sheet_targets` 和 `required_counts` 供新批次解析。

本地文件优先。没有本地图标时，先校验快照再载入。两者均不可用或摘要错误会写入 `problems`，状态为 `partial`。带旧面板清单的交接文件能自动识别跨批次复用。对于无清单的旧素材表，可显式设置 `inherit`。旧表中缺席面板的逐图规则不阻断增补。当前批次的案例和计划要求、仍存在的面板要求与全系列总量规则继续执行。

## 复核与恢复

- 在 `series_digest.md` 检查映射，在 `intake.json` 核查输入摘要，在 `edition.json` 核查计划与成品摘要。`verify` 会另行读回交付 SVG，比较文字、单位、上下标、节点、连线、虚实、标记和符号引用。
- 可选拼图用 `"contact_sheet":true`，自定义 PNG 名称也可。白名单排除时只在工作目录生成。若必须公开拼图，在必交清单中列出 `contact_sheet.png` 并允许该路径。
- 可选光栅渲染失败时，检查 `warnings` 并保留已核验的 SVG。必交 PNG 缺失会阻断完成。
- 需要额外实测字段时，在 `answers` 中填写，或按 `output_contract_check.needs_agent_mapping` 提供 JSON 对象，例如 `{"station":"Field 7"}`。使用相同目录运行 `finalize --finalize-values work/values.json`。状态、来源、证据、文件存在性和摘要由程序计算。
- 复核后检查 `status`、`contract_valid`、`sources`、`artifacts`、`change_record`、`uncertainty`。若发现改动，请恢复经批准的材料或重新构建。复核不会用重建结果覆盖被修改的矢量。
