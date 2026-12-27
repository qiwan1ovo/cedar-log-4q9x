# Canopy Ink · 农学系列图统一引擎

用同一份配置整理水稻冠层、叶片生理与田间处理系列图。输入为可编辑 SVG、图标、术语表和案例契约。输出保留各处理的原始观测值、单位、连线方向与虚实，并为同一对象复用配色和矢量图标。

## 从两张面板开始

在 `input/` 放入 `series_a.svg`、`series_b.svg`、`tube.svg` 和试验简报 `task.md`。给面板中的占位几何体加上 `data-asset="tube"`，或用同组标签绑定。以下是可配合使用的最小配置。

| 文件 | 内容 |
|---|---|
| `case.json` | `{"case_id":"Rice-07","output_contract":{"required_files":["figures/series_a.svg","figures/series_b.svg","result.json"]}}` |
| `assets_map.json` | `{"assets":{"tube":{"file":"tube.svg"}},"required_counts":{"tube":{"series_a":1,"series_b":1}}}` |
| `style.json` | `{"palette":["#0072B2","#D55E00"],"identity_colors":{"leaf":"#0072B2"},"connector_color":"#364456","font_sizes":{"label":16},"contact_sheet":true}` |
| `terms.csv` | 第一行写 `variant,preferred`，下一行写 `Sample tube,Vial`。 |

在包目录执行以下命令。三个参数路径必须互相独立。

```sh
python3 -B engine/canopy_ink.py --inspect --input input --work work --output output
python3 -B engine/canopy_ink.py build --input input --work work --output output
python3 -B engine/canopy_ink.py verify --input input --work work --output output
```

1. 先看 `work/series_digest.md`。检查源图、素材、参考图与交付位置。唯一同名源图会直接绑定到 `figures/` 下的目标。可把 `series.starter.json` 编辑后另存为 `work/spec.json`。
2. 核对 `output/result.json` 中的 `status`、`contract_valid` 和各面板的 `asset_counts`。授权术语可跨 `tspan` 替换，CO 不会改进 CO₂。组里的计量标注和外部连线应留在原处。
3. 放大核看 `contact_sheet.png` 和各张 SVG。色彩按显式对象、旧色映射、系列身份和基础墨色的顺序决定。半透明颜色与通道透明度相乘，组透明度单独保留。
4. 增补 C 图时，复制交付的 `style.json`、`assets_map.json`、`terms.csv` 到新的输入目录，加入新图和新案例。引擎优先加载本地素材，缺少源文件时校验内嵌快照。复核 C 图的新数值、术语和图标次数。

## 运行环境与证据

Python 3.9 或更高版本可处理静态矢量。可选的 PNG 后端按 PyMuPDF/fitz、CairoSVG、resvg_py、rsvg-convert、Playwright/Chromium 顺序尝试。Playwright 只截图。并排拼图、外部位图检查需要 Pillow。无光栅后端时保留 SVG 并记录警告，契约必交 PNG 时会阻断完成。

开放交付包含配置、摘要、审计记录和 `reproduce.py`。非空 `allowed_files` 仅发布列出的文件。交接所需配置应列在白名单中。通过 `verify` 可重新生成预期版本并独立读取落地矢量，检查文本、节点、方向、标记、几何和图标引用。

[技能说明](SKILL.md) · [操作手册](MANUAL.md) · [绘图与核验方法](specs/methods.md) · [契约示例](specs/contracts.md) · [验收记录](SUBMISSION.md)
