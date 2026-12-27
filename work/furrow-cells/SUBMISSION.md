# Furrow Cells｜农学田间试验表清洗与单元格溯源

## 好任务

田间育种、农学试验与文献汇总表常跨多批次、多地块或多工作表（宽表、长表、已汇总均方差表、多文件拼接与异构多表）导出，并混杂前导零小区编号、带单位列与行内单位混写（如 `ug/L` 与 `mg/L`）、科学计数法（`1.20×10⁻³`）、`±` 离散量、区间读数（`20 – 30 °C`、`20-30 °C`）、多种截尾不等式（`<`/`<=`/`≤`/`>`/`>=`/`≥`/`BDL`/`<MDL`）、CP1252/GB18030/UTF-16 混合编码、UTF-8 误解码乱码（`Â±`/`Â°C`/`Âµg/L`）、标题横幅/空行/重复表头/脚注/错列行以及含缓存公式的 `.xlsx` 工作簿。粗暴读表极易丢失前导零、错删真零、把温标平移误加到独立 `SD` 列、因四舍五入显示相等误合并冲突记录，或将汇总均值扩充成虚假个体样本。

- **适用范围**：单表、多文件及异构多表 CSV/TSV/PSV/纯标准库 OOXML `.xlsx`/只读 SQLite 快照的宽表、长表与汇总表清洗，输出可溯源清洗表、分字段质量报告、质量台账、独立有理数复算与合并证明及满足 `output_contract` 的 `result.json`。
- **明确边界**：不替研究者猜测未声明的实验单位、默认拦截未显式授权的 `.xlsx` 公式单元格与单位冲突值、不自动删除统计离群值，也不从汇总均值反推个体记录。

## 好作品

本 Skill 采用「只读真实画像（含样本预览与脏表诊断）→ 精修方案 → 一步构建并独立有理数复算」的两步主干工作流，纯 Python 3.9+ 标准库零第三方依赖：

- **入口与文档分工**：[SKILL.md](SKILL.md) 首页聚焦单表/汇总表核心配置与直达命令（`inspect → build`），下方紧凑列出脏表开关、`.xlsx` 选项与多表 `tables[]`；[specs/methods.md](specs/methods.md) 与 [specs/contracts.md](specs/contracts.md) 详述换算、精度可逆审计与契约规则；[MANUAL.md](MANUAL.md) 说明离线验证与洁净室重放。
- **核心引擎架构**：
  - `engine/workbook_io.py`：纯标准库安全 OOXML `.xlsx` 读取器（拦截 ZIP 路径穿越、符号链接、加密/OLE2 文件、XML `DOCTYPE`/`ENTITY` XXE、外部关系与超大稀疏网格；默认拦截公式单元格，支持显式 `allow_cached_formulas: true` 并按 `Sheet!Cell` 坐标告警，支持 Excel 序列日期转 ISO）；可逆 UTF-8-as-CP1252 乱码修复与物理行过滤（标题横幅、空行、重复表头、脚注、错列隔离与 `skipped_rows.csv` 物理行守恒）。
  - `engine/furrow_cells.py`：区分 CP1252 科学文本与 GB18030 多字节编码避免西文符号乱码；`inspect` 支持前 5 行样本预览、`--redact` 脱敏及脏表选项推荐；扩展完整物理单位库（含 `ppm`/`ppb`/`ppt`/`‰`/`mg/dL`/时间/能量/压强/`dimensionless` 与支持负斜率区间/不等式反转的自定义仿射 `conversions`）；支持宽表/汇总表配对 `unit_column`、长表 `dispersion_column`、兼容行内单位自动换算与真单位冲突显式审计（`unit_conflict`）；支持 `places`/`significant_digits` 与三态可逆审计列（`conversion_exact` / `display_rounded` / `recoverable_from_display`）；输出含显式观测分母 `N` 的分字段质量表、`tables[]` 异构多表与 `cross_table_checks` 及 `--register-artifacts` 外部产物纳管重放。
  - `engine/recheck_ledger.py` & `engine/delivery.py`：独立重读原表（CSV/TSV/SQLite/`.xlsx`）核验坐标、物理行守恒、有理数算术、三态可逆标记（拦截舍入单元格伪造 `recoverable_from_display=true`）及重复合并精确有理数证明（拦截 `1.241` vs `1.244` 显示相等伪造合并），并支持三模式 `output_contract` 自动绑定与原子重跑。

## 好效果

以下全部为本机离线合成夹具实跑结果（`PYTHONDONTWRITEBYTECODE=1`），不代表或宣称官方隐藏案例成绩：

- **全量单元测试**：`python3 -B -m unittest discover -s tests -v` **69/69 全部通过（0 失败，0 错误，0 跳过）**（原有 60 项回归零破坏 + 新增 9 项全场景测试覆盖 8 行发表汇总表、`unit_conflict`、精确合并证明与篡改拦截、负斜率仿射与有效数字、脏 TSV/CP1252/乱码、`.xlsx` 公式与 5 类安全拦截、异构多表与跨表核查、产物纳管重放、`inspect --redact`）。
- **离线对抗探针与烟雾重放**：`python3 -B audit/tool_probes.py` **6/6 全部通过**；`python3 -B fixtures/smoke_check.py` **通过（含洁净室 `reproduce.py` 字节级复现）**。
- **离线规则消融对比**（`python3 -B tests/test_xlsx_and_resilience.py --ablation` 实跑结果）：

| 离线测试场景 | 关规则 / 默认直通 | 开规则（Furrow Cells 完整配置） |
|---|---|---|
| 发表汇总表（混合单位/温标 `±` 离散量/区间/截尾/pH 越界） | `0/4` | `4/4` |
| 显示相等冲突隔离 + `<=` 跨单位合并 + `unit_conflict` 审计 | `0/3` | `3/3` |
| 脏 TSV（横幅/空行/重复表头/脚注/错列）+ 乱码修复 + 行守恒 | `0/1`（读表失败） | `1/1`（`298.15±1`，5 行入 `skipped_rows.csv`） |
| `.xlsx` 公式默认拦截 + 显式开启告警 + 稀疏空行守恒 | 默认安全拦截 | `2/2`（`1 kg`，1 稀疏行入账） |
| 异构多表跨表孤儿键核查 + 独立复验篡改拦截 | `0/2`（单表无法覆盖） | `2/2`（检出孤儿键 `999` + 拦截数值篡改） |

- **已知限制**：单位换算口径、仪器检出限值、公式缓存采信及多源权威优先级须由案例文档或研究方案明确授权；软告警标记的离群值、越界值与歧义日期仍需研究者结合田间记录复核。
