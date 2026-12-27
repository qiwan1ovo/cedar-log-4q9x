# Landrace Inference 提交说明

## 好任务

科研数据分析（如材料性能、理化成分、生物表型、临床随访或农艺田间试验）往往同时包含缺失值、异常值、重复记录、多表 SQLite 视图、子集筛选及多道独立/配对统计问题。基础 Agent 容易把整数分类编码当成连续变量、静默删除同值异号独立观测、在配对秩检验前误删零差值改变总体均差、混算多物理单位、仅输出单一 p 值而缺失效应量与敏感性对照，或在严格 `output_contract` 下因文件名或超大 JSON 回执导致交付中断。

本工具源于农艺试验统计推断并通用化适配任意 CSV/TSV/SQLite 科研数据集。所有报告标题、单位、筛选条件与结论均严格源于实际输入文件与数据字典，不套用无关领域标签，也不承担实验方案设计、样本量估算或论文代写。

## 好作品

- **只读盘点与口径治理**（[landrace_inference.py](engine/landrace_inference.py)、[analysis_inputs.py](engine/analysis_inputs.py)）：自动优先识别含数值测量列的主数据表（避开词典小表），区分 2–6 水平整数编码与离散连续量，支持只读 SQLite 表/视图（`VIEW`）及安全确定性 SQL 函数，支持声明式 `where` 逐问子集过滤，先审原始列再做派生列计算，并阻断混合单位静默混算。
- **统计推断、诊断图与敏感性对照**（[trial_tools.py](engine/trial_tools.py)、[trial_charts.py](engine/trial_charts.py)、[trial_report.py](engine/trial_report.py)）：覆盖 Welch/Student t、Mann–Whitney、ANOVA/Welch ANOVA/Kruskal（附组内 Holm 校正）、配对 t/Wilcoxon（全量完整配对口径与非零符号秩口径分离）、Pearson/Spearman、卡方/Fisher 精确检验、HC3 稳健回归（Cook's D > 4/N 重拟合 + 结局单变量离群敏感性 + RESET-2）及统一 Holm 族的探索性筛查；内置 14 组常见方法别名归一，为不同设计自动绘制确定性多类型统计诊断图（箱线+散点+95% CI、配对连线+差值、散点+趋势线、残差+Cook's D、堆叠列联表）并写入图表选择依据；支持在计划中挂载 `title`/`study_context`/`conclusions`/`narrative`，生成完全领域中性的统计报告。
- **契约韧性、紧凑回执与独立复算**（[delivery.py](engine/delivery.py)、[recheck_trials.py](engine/recheck_trials.py)、[trial_checks.py](engine/trial_checks.py)）：`analysis_evidence.json` 保存完整逐行数组供独立复算，`result.json` 保持紧凑（千行多变量 OLS 下仍远低于 32 KB）；常见契约文件名自动语义绑定并支持显式 `file_bindings`，未绑定的自定义必填文件诚实落盘为 `partial` 并在 stdout/stderr 明确提示 `finalize` 补齐；`verify`/`audit-only` 重新打开原始数据源，跨报告、证据 JSON 与回执三端拦截单值篡改。

## 好效果

以下结果均来自本包的纯合成离线验证（不涉及外部平台分数），可在包根目录一键复现：

| 验收命令 | 本地实测 |
|---|---|
| `python -B -m unittest discover -s tests -v` | 全部离线单测通过（含原有 57 项核心测试 + 26 项 Q02 专项回归测试） |
| `python -B audit/tool_probes.py` | 6/6 故障守卫探针通过 |
| `python -B fixtures/smoke_check.py` | 离线端到端示例复算通过 |

关键实测验证点包括：12 行双问试验同值异号样本保留且离群敏感性准确；Wilcoxon 零差值保留在完整配对均差/CI 而仅剔除于符号秩；1,030 行 8 预测变量 OLS 的 `result.json` 体积紧凑且不误删过半正常样本；SQLite `VIEW` 与 CSV `where` 独立复算通过；自定义契约文件自动绑定与 `partial → finalize → verify` 闭环无崩溃；三端单值篡改 100% 拦截。
