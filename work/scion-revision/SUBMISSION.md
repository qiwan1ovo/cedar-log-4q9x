# Scion Revision｜学术 PPT 模板生成、定点修订与双轨事实验证工具包

## 好任务

科研人员将论文或实验材料转化为可讲、可编辑的学术汇报 PPT，或在返修阶段对已有演示稿做局部改数、换受众改写、补图和增删页时，基础 Agent 常出现六类顽疾：把论文段落整段塞进页面导致溢出；复制或更新关键数字时将同段相邻指标串用、或正文改了而表格/图表工作簿/图注/讲稿仍留旧值；将无原始数据的位图凭空重绘或拉伸变形；破坏既有模板的母版、配色、页脚与 4:3/16:9 画布比例；修改一页时破坏未改动页 XML 和原有样式；多轮迭代后缺乏可复跑版本记录与完整交付契约字段。

`scion-revision` 聚焦学术演示稿的**真实模板继承新建**与**已有稿零破坏定点修订**两条主线。输入为 `/input` 下的 `case.json`、`task.md`、论文/结构化材料（`.pdf`/`.md`/`.txt`/`.json`/`.csv`/`.tsv`）、配图（`.png`/`.jpg`）、目标模板（`.pptx`/`.potx`）及可选已有草稿；输出为原生可编辑 PPTX、真实导出 PDF 与逐页 PNG 预览（具备 LibreOffice 时）、`deck_plan.json`、`speaker_notes.md`、`evidence_map.json`、`content_map.json`、`change_log.md`、`reproduce.py`/`reproduce.sh` 及满足当次契约的 `/app/output/result.json`。不覆盖含公式或跨图共享的外部工作簿，也不伪造缺失的渲染导出件或实验数据。

## 好作品

入口 [SKILL.md](SKILL.md) 统一采用 `$KIT_HOME=/skills/weekly-skill` 挂载路径，通过 `scion_revision.py inspect` → 编写 `/app/work/patch_spec.json` → `scion_revision.py build`（兼容分步 `init`/`build`/`verify`/`finalize` 与 `--finalize-values`）驱动声明式 Schema 引擎：

- **全材料只读盘点（`engine/claim_audit.py`、`engine/delivery.py`）**：统一扫描 `.pptx`/`.potx`（页数、画布尺寸、多母版版式、形状 ID、表格、图表缓存、工作簿公式与备注）、`.md`/`.txt`/`.json` 工单与正文段落、`.pdf` 页数/目录/摘要、`.csv`/`.tsv` 表头及 `.png`/`.jpg` 像素尺寸与宽高比，生成 `revision_digest.md`、`object_inventory.json` 与 `revision.starter.json`。
- **真实模板继承与富版面建页（`engine/scion_revision.py`）**：支持加载 `.pptx`/`.potx` 模板并彻底剥离样例页与样例独占媒体，完整保留母版、版式、主题配色、页脚/页码占位符与真实画布比例；支持结论标题、精炼要点、双栏对比（`columns`）、三线表（`table`）、内嵌工作簿原生图表（`chart`）、等比论文原图与图注（`figure`）、页底来源角标（`credit`）与多段落演讲备注（`notes`），并自动适配字号与检测画布边界。
- **零破坏精准修订与工作簿同步**：在保留未改页和未授权讲稿 XML 逐字节不变的前提下，支持跨样式 Run 文本替换（`words`）、表格单元格精确改写（`cell`）、图表单点与表格镜像联动（`point`+`mirror`）、全系列图表工作簿更新（`series`）、图表标题修订（`chart_title`）、多段文本框改写（`rewrite`）、讲稿局部修订与多段覆写（`note`）、等比插/换图（`figure`）以及删页/重排/增页（`remove`/`order`/`add`）。
- **双轨独立审计与一等交付契约（`engine/claim_audit.py`、`engine/deck_proof.py`、`engine/delivery.py`）**：将“文件完整性（OPC、字节锁、工作簿、画布越界、对比度、真实 PDF 行重叠/越界复核）”与“定量事实核查（跨学科中英文指标/实体/时间点/单位/分母/方向语义绑定，精准拦截同句双指标串用，将无依据数值单列 `unverified_claims`）”显式拆分；同步执行改数后旧值残留扫描（`stale_readings`）、工单逐条回读（`checklist`）与演讲时长预算核算（`deck_plan.json` / `time_budget`）；全面绑定 `editable_source`、`export_artifact`、`content_map`、`compliance_checks`、`exceptions`、`speaker_notes` 与 `slide_plan`。

## 好效果

以下均为本机离线验证结果（不代表平台未公开案例成绩）：

- **全量单元测试**：`python -B -m unittest discover -s tests -v` 共 **79 项全通过、0 跳过**（完整覆盖原有 71 项回归测试及新增 8 组综合验收测试：4:3 低对比度 `.pptx`/`.potx` 模板继承与页脚保护、跨学科中英文定量防串用核查、PDF/图片盘点与等比插图、多段改写/备注覆写/编组子形状/图表标题/全系列同步、旧值残留审计、公开 7 字段交付契约与包卫生验证）。
- **对抗探针与冒烟**：`python -B audit/tool_probes.py` 输出 `TOOL PROBES: 6/6 passed`；`python -B fixtures/smoke_check.py` 端到端回读通过。
- **真实 LibreOffice 导出验证**：使用本机 LibreOffice 实测 4:3 含样例页与低对比度主题模板的 `.pptx`/`.potx` 生成与导出，验证 PDF 页数、首尾页文本、0 样例残留、0 越界及公开 7 字段契约全部 `status=completed`、`contract_valid=true`；并验证清空 `PATH` 无渲染器时不伪造 PDF 且诚实记录异常。
- **已知边界**：图表数据编辑限于单工作表无公式的专用内嵌 XLSX；无 LibreOffice 时跳过 PDF 渲染并在 `warnings`/`exceptions` 如实披露，若契约强制要求 PDF 则保持 `partial` 状态；跨句隐含语义推断需结合人工复核。
