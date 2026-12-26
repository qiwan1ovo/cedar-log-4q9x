# Plotgrain｜田间试验数据可溯源科研绘图与独立重算核验

## 好任务

作物生理与田间育种试验绘图（如不同小麦品种开花期叶绿素 SPAD 对比、冠气温差带符号柱图、生长期动态趋势与经验分布）常面临三大顽疾：带前导零的品种代码（如 `001`、`002`）被当连续数值画成横轴、低于检出限或实测零值被静默过滤导致样本量 `N` 失真、误差棒（SD/SE/95% CI）口径与图注不一致且无法从成图反查原始记录。

本 Skill 面向农学与试验表格的**只读盘点、规范化科研制图（SVG/PDF/320 DPI PNG）、自动化图注与独立数据回读审计**。输入为 `/input` 下的 CSV、TSV 或只读 SQLite、`task.md`、`case.json` 与数据字典；输出为每面板的可编辑矢量 SVG、PDF、高分辨率 PNG、图注 `.md`、带源文件 SHA-256 的点位台账 `.points.json` 及 `/app/output/result.json`。不处理未经试验方案确认的生物重复合并或替用户编造缺失观测值。

## 好作品

入口 [SKILL.md](SKILL.md) 驱动 `engine/` 下的两步核心命令（`plotgrain.py inspect` → 编写 `/app/work/viz_spec.json` → `plotgrain.py build --plan /app/work/viz_spec.json`，另支持 `verify` 与 `finalize --finalize-values`）：

- **实表盘点与变量角色把关（`plotgrain.py`）**：读取真实 CSV/TSV/SQLite 列名与样本值并写出 `plot_digest.md` 和 `plot.starter.json`，空目录盘点安全返回 0；保持低基数品种代码为分类变量，拒绝把分类编码误绘成时间轴。
- **多图型科研绘板与无障碍编码**：支持 `strip`（散点避让不改真实纵坐标）、`bar`（强制物理零基线）、`trend`、`scatter`、`count`、`ecdf`；误差棒支持 `none`/`SD`/`SE`/`CI95`（要求足够样本量才计算方差），严格保留实测零值并记录剔除原因，采用颜色+线型/点型/填充纹理冗余编码。
- **独立重读与像素/矢量体检（`recheck_series.py`、`plate_review.py`）**：独立重读原始数据表逐点重构分组 `N`、坐标与不确定度区间，校验点位台账与图注一致性、矢量文本可编辑性及 PNG 分辨率与边墨。
- **全形态契约与安全交付（`delivery.py`）**：支持嵌套 `{type, required, value}`、JSON Schema 与平铺路径映射，支持 `allowed_files` 过滤与非空输出目录幂等重跑，开放字段通过 `--finalize-values` 补齐且禁止覆盖已校验绘图数据。

## 好效果

以下均为本机离线实测结果（不构成未公开测试集评分断言）：

- **单元测试**：`python3 -B -m unittest discover -s tests -v` 共 **33 项全通过、0 跳过**（覆盖零值保留、前导零品种代码保护、多种误差棒重算、篡改图件/图注检出、源文件快照锁、三形态契约与原子补值）。
- **6 项对抗探针与冒烟**：`python3 -B audit/tool_probes.py` 输出 `TOOL PROBES: 6/6 passed`；`python3 -B fixtures/smoke_check.py` 端到端生成小麦试验表、出图并独立重读验证 `PASS`。
- **模拟容器 E2E 验证**：使用含前导零 `001`/`002` 的真实水稻 SPAD 表与嵌套 `figure_png`/`figure_svg`/`caption_md` 契约，在独立 `/app` 目录执行 `inspect → build`，输出齐全且 `status=completed`、`contract_valid=true`。
- **已知边界**：程序依据源表行记录核算 `N` 与误差棒，但无法替代农学试验设计本身判断两次采样是否属于独立生物重复或处理分配是否合理；缺失 PyMuPDF 时自动退回结构级矢量审计并在 `warnings` 说明。
