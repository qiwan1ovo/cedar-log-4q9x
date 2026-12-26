# Scion Revision｜育种试验演示稿定点校改、工作簿同步与未改页字节锁

## 好任务

在育种与农学试验 PPT 的返修阶段，经常只需修改某几处品种代号、生育期标签、带符号产量差值、表格中的个别单元格或原生图表里的某几个数据点，或者重排/删减并增补汇报页。若整稿重写，不仅容易误伤未改动页面的样式与排版，还常出现“图表缓存数值改了但嵌入 Excel 工作簿没改”或“表格更新了但正文/备注没同步”的严重学术隐患。

本 Skill 面向农学汇报 PPTX 的**对象级精准定位、文本/表格/原生图表双端同步修订、页序调整与未改页 XML 字节保护**。输入为 `/input` 下的原 PPTX、`task.md`、`case.json` 与修订说明；输出为修订版 PPTX、`change_log.md`、`content_map.json`、`evidence_map.json`、`reproduce.py`/`reproduce.sh` 与 `/app/output/result.json`。不处理未经作者授权改写公式单元格、外部链接表格或跨图共享工作簿的静默覆盖。

## 好作品

入口 [SKILL.md](SKILL.md) 协调 `engine/` 下的两步流程（`scion_revision.py inspect` → 审阅 `object_inventory.json` 与 `revision.starter.json` 写出 `/app/work/patch_spec.json` → `scion_revision.py build`，支持 `verify` 与 `finalize --finalize-values`）：

- **对象级编目与只读基线（`scion_revision.py`）**：输出 `object_inventory.json` 与 `slide_inventory.json`，登记每页原始 XML 摘要、形状编号、表格单元格、原生图表点位与嵌入工作簿路径，空输入目录安全返回 0。
- **受控对象修订与工作簿同步**：支持按原始页号和形状 ID 做 `replace`/`words` 文本替换、`table`/`cell` 单元格修订（校验旧值一致再写入）、`chart`/`point` 原生图表点位更新（同步改写图表 XML 缓存与嵌入 Excel 工作簿并保护公式区），以及 `order`/`remove`/`add` 增删重排；每轮修订前在工作区留存 `versions/` 恢复副本。
- **未改页字节锁与渲染核验（`deck_proof.py`）**：独立回读成品 PPTX，验证未改动页面 XML 逐字节不变（哪怕仅插一个空格即拦截）、逐项比对图表缓存与工作簿终值，并校验 WCAG 4.5:1 对比度；具备 LibreOffice 与 PyMuPDF 时同步导出 PDF 与 1440×1080 PNG 预览并校验摘要。
- **三形态契约与幂等重跑（`delivery.py`）**：支持嵌套描述符、JSON Schema 与平铺路径映射，支持 `allowed_files` 裁剪与 `--finalize-values` 开放字段补值，严禁覆写已锁定的审计结论与状态。

## 好效果

以下为本机离线单测、对抗探针与端到端实测结果（不含任何未公开隐藏集分数）：

- **单元测试**：`python3 -B -m unittest discover -s tests -v` 共 **70 项全通过、0 跳过**（覆盖跨图多点同改工作簿双端校验、仅改未改页空格触发字节锁拦截、三线表与多系列图增补、公式单元保护、低对比度拦截与跨目录重放）。
- **6 项对抗探针与冒烟**：`python3 -B audit/tool_probes.py` 输出 `TOOL PROBES: 6/6 passed`；`python3 -B fixtures/smoke_check.py` 自动构造水稻叶绿素返修演示稿并回读验证 `41.2` 读数与增补页备注 `PASS`。
- **模拟容器 E2E 验证**：使用真实 3 页育种 PPTX（含文本、表格与原生图表）及嵌套 `revised_deck`/`report` 契约，在独立 `/app` 目录执行 `inspect → build`，全程 `rc=0`、`status=completed`、`contract_valid=true`。
- **已知边界**：图表点位修订要求目标工作簿单元格为明确静态数值格，公式衍生单元格或共享外部表需由作者提供核准新源；缺少办公渲染器时保留 XML 与工作簿级全量审计并在 `warnings` 说明。
