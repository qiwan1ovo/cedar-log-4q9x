# Trellis Layout｜农学试验演示稿母版适配与版式无损迁移

## 好任务

科研团队在将田间试验汇报稿（如小麦成熟期产量、水稻叶绿素 SPAD 对比与多处理柱状/折线图）套用学院或学术会议 PPTX/POTX 模板时，常遇到占位符几何丢失、母版与主题 XML 被误改、作物照片裁切或宽高比变形、原生图表被拍扁成图片，以及试验编号（如 `001`/`002`）与实测零值在迁表时丢失等问题。

本 Skill 面向农学与田间试验 PPT 的**模板母版只读保护、版式映射、图文表与原生图表无损迁移及演讲备注追踪**。输入为 `/input` 中的研究初稿、目标模板、`task.md`、`case.json` 及可选试验数据表；输出为适配后的可编辑 PPTX、`transfer_audit.json`、`speaker_notes.md`、`evidence_map.json`、`reproduce.py` 与 `/app/output/result.json`。不处理未解组复杂矢量组合图形的自动拆解或任意背景照片的自动抠图重绘。

## 好作品

入口 [SKILL.md](SKILL.md) 组织 `engine/` 下的模块化流水线（`trellis_layout.py inspect` → 审阅 `layout.starter.json` 保存为 `/app/work/adapt_spec.json` → `trellis_layout.py build`，支持 `verify` 独立复验与 `finalize --finalize-values` 补值）：

- **初稿与母版角色识别（`trellis_layout.py`）**：自动区分研究初稿与学院母版，扫描可用版式编号、安全占位框与受保护主题部件，空输入目录亦可无错返回 0 并写出 `layout_digest.md`。
- **农学数据与视觉对象迁移**：在保留原始页序、田间照片比例、三线表前导零编号与原生图表内嵌工作簿的前提下，将内容装入目标版式安全框，区分原稿备注与补充讲解提示，同时逐字节保护模板母版、版式与主题文件。
- **独立回读与渲染核验（`deck_proof.py`）**：重新打开成品 PPTX 核验占位符定位坐标、图片纵横比、文字对比度、表格数值与图表工作簿；容器装有 LibreOffice 与 PyMuPDF 时同步导出 PDF 与 PNG 预览并校验页数与 SHA-256，缺渲染工具时保留可编辑交付并在 `warnings` 如实披露。
- **三形态契约与幂等重跑（`delivery.py`）**：支持 JSON Schema、嵌套 `{type, required, value}` 与平铺文件映射，支持非空 `/app/output` 原子安全重跑与开放字段补值，严禁通过补值覆盖已验证的测量指标或状态。

## 好效果

以下均为本机离线真实运行记录（不构成未公开隐藏评测得分承诺）：

- **单元测试**：`python3 -B -m unittest discover -s tests -v` 共 **45 项全通过、0 跳过**（覆盖空输入盘点、模板迁移、占位符几何缺失拦截、主题/数据/自动缩放漂移检出、图表工作簿双端校验、三形态契约与重放一致）。
- **6 项离线探针与冒烟**：`python3 -B audit/tool_probes.py` 输出 `TOOL PROBES: 6/6 passed`；`python3 -B fixtures/smoke_check.py` 通过并回读校验 `6.3 t/ha` 等试验记录与占位符几何。
- **模拟容器 E2E 验证**：使用真实农学 3 页 PPTX（含文本、表格与原生图）+ 独立学院模板 PPTX 与嵌套 `adapted_deck`/`report` 契约，全程 `rc=0`、`status=completed`、`contract_valid=true`。
- **已知边界**：字号适配依赖当前环境已安装字体；极密集图表标签、花哨渐变背景及嵌套编组图件需结合渲染预览人工复核，编组图件建议先在副本中解组后迁移。
