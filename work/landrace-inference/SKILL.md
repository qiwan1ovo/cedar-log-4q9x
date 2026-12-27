---
name: landrace-inference
description: Inspect field-trial observations, assign crop and treatment roles, estimate group, paired, categorical and regression effects, and independently audit the reported evidence.
---

# Landrace inference for crop trials

Identify the randomized unit first. Leaves from one plot share a treatment assignment. Keep plot identifiers as text. Use Python 3.9+ with NumPy and SciPy. Keep the read-only source, scratch and publication directories disjoint.

## 首选工作流

按 `inspect → 编辑 trial.plan.json → build --plan → verify --plan → 按需 finalize` 操作。检查结束后，把 `trial.starter.json` 复制为 `trial.plan.json`，逐问编辑并保存。每次调整计划后重新构建和核验。

```sh
KIT_HOME=/skills/weekly-skill
[ -d "$KIT_HOME/engine" ] || KIT_HOME=.
ENGINE="$KIT_HOME/engine/landrace_inference.py"
PLAN=/app/work/trial.plan.json
python3 -B "$ENGINE" inspect
# Review /app/work/trial_digest.md and edit a copy of trial.starter.json as trial.plan.json.
python3 -B "$ENGINE" build --plan "$PLAN"
python3 -B "$ENGINE" verify --plan "$PLAN"
```

默认目录为 `/input`、`/app/work`、`/app/output`。更换目录时，每条命令在子命令之后传入同一组 `--source`、`--scratch`、`--publish`，也可用 `--input`、`--work`、`--output`。仅当 `output_contract_check.needs_agent_mapping` 列出待补字段时，根据原始证据计算答案并保存为 JSON 对象，执行下条命令，再核验回执。

```sh
python3 -B "$ENGINE" finalize --plan "$PLAN" --finalize-values /app/work/contract_values.json
```

## 执行前 6 项核对清单

1. 先读 `case.json`、`task.md`、数据字典、田间记录及全部表或 SQLite schema，明确试验单元、作物和时期。
2. 核对列角色和物理单位。2–6 个整数可能表示品种编码，也可能是龄期天数 `age_days`。用 `factor` 或 `numeric` 明确声明。单位不明写 `unit unspecified`，不从“95% CI”猜单位。遇混合单位先阻断该问，按字典核对换算。
3. 每一问单独建项，锁定来源、纳入条件、分母、方向和 `primary_question`。组间按 `levels[0] minus levels[1]`，配对按 `after minus before`。
4. 核对原始与派生缺失、离群和完全重复行。对照敏感性复算，检查预设的 `practical_threshold` 与区间。统计显著性不能单独证明实际意义。
5. 逐问查看 `status` 和 `reason`。保留可答问题及受限问题的描述支持，在 `warnings` 和 `uncertainty` 中确认需复核的范围。
6. 交付前核验 `result.json` 的原始 `case_id`、`status="completed"`、`contract_valid=true`、`output_contract_check.needs_agent_mapping=[]`。逐问对照 `analysis_evidence.json` 和 `interpretation.md` 的分母、方向、估计、区间和 p 值，检查契约指定的图件、图注与文件。

## 小麦旗叶读数示例

```json
{
  "feed": {"file": "wheat.csv"},
  "column_roles": {
    "plot_id": "identifier",
    "arm": "factor",
    "baseline": {"role": "numeric", "unit": "SPAD"},
    "harvest": {"role": "numeric", "unit": "SPAD"}
  },
  "duplicates": "keep",
  "derive": {},
  "primary_question": "G1",
  "questions": [
    {"name":"G1","method":"welch_t","group":"arm","outcome":"harvest","levels":["irrigated","rainfed"]},
    {"name":"P1","method":"paired_t","subject":"plot_id","before":"baseline","after":"harvest"}
  ],
  "responses": {}
}
```

G1 为灌溉组减雨养组。P1 为同一小区 `harvest minus baseline`。配对差衡量样本内变化，不能替代独立处理组间差。`n` 为全部完整配对数，包括零差值。仅 Wilcoxon 符号秩检验使用 `nonzero_n` 对非零差值。全零时符号秩未定义。

## 方法与证据

- 每问可覆盖 `feed`、`source`、`table` 或只读 `sql`。CSV、TSV 和已关闭的 SQLite 快照均可用。记录测量单位可用结构化角色、`units`、单问 `unit` 或 `unit_column`。明确的列名单位如 `yield (t/ha)` 也可识别。
- 两组用 `welch_t`、`student_t` 或 `mann_whitney`，多组用 `anova`、`welch_anova` 或 `kruskal`。核对效应量、区间和每问成对比较的 Holm 校正。秩检验的 p 值不能当作均差检验的 p 值。
- `paired_t`、`wilcoxon` 需要唯一受试单元键及明确的前后测量或访视。`pearson`、`spearman` 报近似 Fisher-z 区间和预设相关族的 Holm 校正。`ols` 核查 HC3、残差、RESET-2 和 Cook 距离重拟合。`chi_square` 核查稀疏格，`fisher` 明确事件及组序。
- `describe` 可分组描述。仅有默认 `auto` 或调用 `screen` 时，按角色、完整度与变异性筛选至多 24 项，全部可估计的探索性检验统一做 Holm 校正。探索性筛查，不可冒充预设验证。
- `duplicates="keep"` 保留原始有效记录。仅在确认抄录重复时使用 `drop_exact`。同值异号的独立小区要保留。`row_quality.csv` 分列标记原始缺陷和派生空值。核对 `descriptives.csv`、`posthoc.csv`、`assumptions.json` 和 `figures/`。
- `primary_question` 或单问 `"primary": true` 绑定主图与图注。未指定时使用首个可答问题。非空 `allowed_files` 限制公开产物，若未允许公开回执，到工作目录核验。

## 补充说明

`run --plan`、`analyze --plan` 和 `audit-only --plan` 保留既有接口。旧版预先锁定估计目标的流程在单独的工作目录使用 `init` 和 `stat_spec.json`。**警告：该格式的配对方向是第一水平减第二水平。** 同样计算后减前时，旧格式写 `["after","before"]`，常规 `trial.plan.json` 的长表访视顺序写 `["before","after"]`。详见 [MANUAL.md](MANUAL.md)、[方法](specs/methods.md) 和 [契约](specs/contracts.md)。
