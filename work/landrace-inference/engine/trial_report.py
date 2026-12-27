"""Human-readable, domain-neutral statistical report for a reviewed analysis plan."""
import sys
sys.dont_write_bytecode = True


def fmt(x):
    if isinstance(x, (list, tuple)):
        return ", ".join(map(fmt, x))
    if x is None:
        return "—"
    return f"{x:.10g}" if isinstance(x, (int, float)) else str(x)


def ci(bounds):
    if not bounds or all(x is None for x in bounds):
        return "—"
    return "[" + ", ".join(fmt(x) if x is not None else "unbounded" for x in bounds) + "]"


def safe(value):
    return fmt(value).replace("|", "&#124;").replace("\r", " ").replace("\n", " ").strip() or "—"


def row(*items):
    return "| " + " | ".join(map(safe, items)) + " |"


def diagnostic(label, test):
    if test.get("p") is None:
        return f"{label} unavailable — {test.get('reason', 'insufficient support')}."
    return f"{label} statistic = {fmt(test['statistic'])}, p = {fmt(test['p'])}."


def diagnosis(assumptions):
    lines = []
    for label, test in assumptions.get("shapiro", {}).items():
        lines.append(diagnostic("Shapiro–Wilk (" + safe(label) + ")", test))
    for key, label in (("shapiro_differences", "Shapiro–Wilk (paired differences)"),
                       ("residual_shapiro", "Residual Shapiro–Wilk"), ("levene", "Median-centered Levene"),
                       ("reset2", "RESET-2")):
        if key in assumptions:
            lines.append(diagnostic(label, assumptions[key]))
    if lines:
        shape = [*assumptions.get("shapiro", {}).values(), assumptions.get("shapiro_differences", {}),
                 assumptions.get("residual_shapiro", {})]
        if any(t.get("p") is not None and t["p"] < .05 for t in shape):
            lines.append("Shapiro–Wilk 提示分布偏离正态。请核查偏态和极端记录对均值或回归推断的影响。")
        else:
            lines.append("小样本下 Shapiro–Wilk 检验能力有限。独立性需结合研究设计与观测单位判断。")
    if "levene" in assumptions:
        p = assumptions["levene"].get("p")
        if p is not None and p < .05:
            lines.append("Levene 提示组间方差可能不同，请复核等方差假设和 Welch 结果。")
        else:
            lines.append("单凭 Levene 结果不能确认各组方差相等，仍需检查组内离散程度。")
    if "sparse_cells" in assumptions:
        lines.append(f"Expected counts below five (sparse_cells) = {assumptions['sparse_cells']}. "
                     "Sparse counts weaken chi-square approximations. Fisher uses an exact probability.")
    return ["- " + line for line in lines]


def movement(before, after):
    direction = "方向一致" if (before > 0)-(before < 0) == (after > 0)-(after < 0) else "方向改变"
    change = abs(after)-abs(before)
    magnitude = ("增加 " if change > 0 else "减少 ") + fmt(abs(change)) if change else "不变"
    return f"{fmt(before)} → {fmt(after)}，{direction}，幅度{magnitude}"


def regression(item):
    refit = item["refit"]
    lines = [f"R² = {fmt(item['r_squared'])}, adjusted R² = {fmt(item['adj_r_squared'])}, "
             f"residual df = {item['residual_df']}. The summary shows the first predictor.", "",
             "| Term | Coefficient | HC3 SE | 95% CI | t | Raw p | Influence refit |",
             "|---|---:|---:|---:|---:|---:|---|"]
    for k, beta in item["coefficients"].items():
        change = movement(beta, refit["coefficients"][k]) if "coefficients" in refit else "unavailable"
        lines.append(row(k, beta, item["hc3"][k], ci(item["ci95"][k]), item["statistic"][k], item["p"][k], change))
    flagged_list = [f"{i} (D = {fmt(d)})" for i, d in zip(item["records"], item["cooks_d"]) if d > item["influence_cutoff"]]
    if len(flagged_list) > 20:
        flagged_text = ", ".join(flagged_list[:20]) + f" ... ({len(flagged_list)} total)"
    else:
        flagged_text = ", ".join(flagged_list) or "none"
    lines.extend(["", f"Cook's D > 4/N = {fmt(item['influence_cutoff'])}. Flagged records — "
                  + flagged_text + f". Influence refit n = {refit['n']}. "
                  + refit.get("unavailable", "The primary fit retains all eligible records.")])
    lines.append("多元回归的高影响点敏感性以 Cook's D > 4/N 重拟合为主；若结局变量存在单变量离群标记，下方另列结局离群敏感性对照。")
    if "hc3_p" in item["reset2"]:
        lines.append(f"RESET-2 HC3 p = {fmt(item['reset2']['hc3_p'])}. Review possible nonlinear responses.")
    return lines


def posthoc(item):
    lines = ["", "### Post hoc comparisons", "",
             "Holm correction is local to this question. Mean intervals use Welch standard errors. "
             "Rank comparisons use two-sided Mann–Whitney probabilities.", "",
             "| Contrast | Test | Mean difference | 95% CI | Hedges' g | g 95% CI | Raw p | Holm p |",
             "|---|---|---:|---:|---:|---:|---:|---:|"]
    for pair in item["posthoc"]:
        lines.append(row(pair["left"]+" minus "+pair["right"], pair["test"], pair["difference"],
                         ci(pair["difference_ci95"]), pair["g"], ci(pair["ci95"]), pair["p"], pair["holm"]))
    return lines


def sensitivity(fit, fields):
    lines = []
    for key, label in (("outlier_sensitivity", "离群值敏感性"), ("duplicate_sensitivity", "完全重复行敏感性")):
        alt = fit.get(key)
        if not alt:
            continue
        ids = alt["removed_records"]
        shown_ids = ids[:15]
        id_text = fmt(shown_ids) + (f" ... (共 {len(ids)} 条)" if len(ids) > 15 else "")
        prefix = f"{label} — 仅在本次复算中去掉 {len(ids)} 条标记记录（{id_text}），有效 n = {alt['n']}。"
        marked = alt.get("flagged_values", [])
        if marked:
            detail = "、".join(f"记录 {v['record']} 的 {safe(v['column'])} = {fmt(v['value'])}" for v in marked[:4])
            prefix += "标记值包括" + detail + "。"
        if alt["status"] == "unavailable":
            lines.append(prefix + "无法估计，" + alt["reason"])
            continue
        a, b = fields(fit), fields(alt)
        if "coefficients" in fit:
            for term, beta in fit["coefficients"].items():
                lines.append(prefix + f"{safe(term)} 系数 {movement(beta, alt['coefficients'][term])}，"
                             f"95% CI {ci(alt['ci95'][term])}，p = {fmt(alt['p'][term])}。")
        else:
            x, y = a["estimate"], b["estimate"]
            if a["effect_name"] in ("eta_squared", "epsilon_squared", "cramers_v"):
                change = f"{a['effect_name']} {fmt(x)} → {fmt(y)}，幅度变化 {fmt(y-x)}，总体检验无正负方向"
            else:
                change = movement(x, y)
            if b["p"] is not None:
                stability = ("两次原始 p 值分处 0.05 两侧，判断受这些记录影响。"
                             if (a["p"] < .05) != (b["p"] < .05) else "两次原始 p 值在 0.05 的同一侧。")
            else:
                stability = ""
            lines.append(prefix + f"{change}，95% CI {ci([b['ci_low'], b['ci_high']])}，原始 p = {fmt(b['p'])}。" + stability)
    return lines


def practical(item, summary):
    threshold = item.get("practical_threshold")
    if threshold is None:
        return "未预设实际意义阈值，统计显著性不能单独证明差异具有实际或科学决策意义。"
    point, low, high = [summary[key] for key in ("estimate", "ci_low", "ci_high")]
    decision = "达到" if abs(point) >= threshold else "未达到"
    text = f"预设实际意义阈值为 {fmt(threshold)}，点估计的绝对值{decision}该阈值。"
    if low is not None and high is not None:
        if low >= threshold or high <= -threshold:
            text += "区间在同一方向上达到阈值。"
        elif -threshold < low and high < threshold:
            text += "区间内的效应幅度均低于阈值。"
        else:
            text += "区间仍涵盖幅度低于阈值的效应，决策需考虑估计不确定性。"
    return text


def report(evidence, notices, fields, source_label):
    answers = evidence["analyses"]
    title = str(evidence.get("title") or "Statistical analysis report").strip()
    lines = [f"# {title}", "", f"case_id = {safe(str(evidence['case_id']))}", ""]
    if evidence.get("study_context"):
        lines.extend(["## Study context", "", str(evidence["study_context"]).strip(), ""])
    lines.extend([
        "| Question | Source | Method | Direction / Contrast | Unit | N (excluded) | Estimate | 95% CI | Effect Size | Statistic | df | Raw p | Adjusted p |",
        "|---|---|---|---|---|---:|---:|---:|---|---:|---:|---:|---:|",
    ])
    for name, item in answers.items():
        f = fields(item)
        effect = f"{f['effect_name']} = {fmt(f['effect_size'])}" if f["effect_name"] else None
        values = (f["estimate"], ci([f["ci_low"], f["ci_high"]]), effect, f["statistic"], f["df"], f["p"], f["holm_p"])
        if item["status"] == "unavailable":
            values = ("unavailable", *([None]*6))
        lines.append(row(name, source_label(item["source"]), item["method"], item["direction"], item["unit"],
                         f"{item['n']} ({len(item['excluded_records'])})", *values))
    lines += ["", "N counts complete units or pairs. Parentheses count excluded source rows. "
              "A dash marks an inapplicable or unavailable quantity. Omnibus estimates show a variance or rank proportion. "
              "Intervals are pointwise. Adjusted p uses Holm within the stated family.",
              "95% 置信区间刻画总体参数估计的不确定性，并非单个观测样本的取值范围。",
              "配对差衡量样本内变化，不能替代独立处理组间差。独立组间均差按所列第一组减第二组计算。"]
    if any(item["exploratory"] for item in answers.values()):
        lines += ["", "**探索性筛查，不可冒充预设验证。** 所有可估计的探索性检验共用一个 Holm 校正族，"
                  f"共 {evidence['exploratory_family_size']} 项。"]
    for name, item in answers.items():
        method = item["method"]
        label = "探索性筛查" if item["exploratory"] else "预设问题"
        outcome = safe(item["outcome"]) + " · " if item.get("outcome") else ""
        focus = "主问题 · " if name == evidence["primary_question"] else ""
        lines.extend(["", f"## {safe(name)}", "", f"{focus}{label} · {outcome}{safe(item['direction'])} · {safe(item['unit'])}", ""])
        if item.get("question_text"):
            lines.extend([f"Question brief: {str(item['question_text']).strip()}", ""])
        if item.get("filter"):
            lines.extend([f"Subset filter: `{item['filter']}` (excluded {item.get('filter_excluded_count', 0)} rows before modeling).", ""])
        if item["excluded_records"]:
            lines.extend([f"排除的源记录（{len(item['excluded_records'])} 条）见该问 excluded_records 及 row_quality.csv。", ""])
        if item["status"] == "unavailable":
            lines += [f"**受限 / unavailable** — {item['reason']} 请核对原始记录、单位和研究设计后再作推断。"]
            if "nonzero_n" in item:
                lines.append(f"n = {item['n']} 完整配对。非零差值 nonzero_n = {item['nonzero_n']} 对。")
            if item.get("sizes"):
                lines.append("各组有效记录数为 " + ", ".join(f"{safe(k)} = {v}" for k, v in item["sizes"].items()) + "。")
        else:
            f = fields(item)
            p = f["holm_p"] if f["holm_p"] is not None else f["p"]
            if p is not None:
                basis = "Holm p" if f["holm_p"] is not None else "Raw p"
                target = {"welch_t": "两组均值存在差异", "student_t": "两组均值存在差异",
                          "mann_whitney": "两组秩分布存在差异", "wilcoxon": "配对差的符号秩偏离零假设",
                          "paired_t": "平均配对差偏离零", "kruskal": "组间秩分布存在差异",
                          "anova": "至少一组均值与其他组不同", "welch_anova": "至少一组均值与其他组不同",
                          "pearson": "存在线性相关", "spearman": "存在单调关联",
                          "ols": "首个预测变量的斜率偏离零"}.get(method, "两分类变量有关联")
                finding = f"数据支持{target}。" if p < .05 else f"证据不足以认定{target}，也不能据此认定等效。"
                lines.append(f"{basis} = {fmt(p)}. 以 0.05 为参考，{finding}")
            if "difference" in item:
                lines.append(f"Mean difference = {fmt(item['difference'])}. 95% CI {ci(item.get('ci95'))}.")
                if item.get("ci95"):
                    lo, hi = item["ci95"]
                    lines.append("均差区间包含零，方向仍有不确定性。" if lo <= 0 <= hi else
                                 "均差区间整体位于零以上。" if lo > 0 else "均差区间整体位于零以下。")
            if "hedges_g" in item:
                lines.append(f"Cohen's d = {fmt(item['cohens_d'])}. Hedges' g = {fmt(item['hedges_g'])}, "
                             f"95% CI {ci(item['hedges_g_ci95'])}.")
            if "median_difference" in item:
                lines.append(f"Median difference = {fmt(item['median_difference'])}.")
            if method in ("wilcoxon", "paired_t"):
                lines.append(f"After minus before, n = {item['n']} 完整配对。Cohen's dz = {fmt(item['cohens_dz'])}, "
                             f"Hedges' gz = {fmt(item['hedges_gz'])}.")
                if method == "wilcoxon":
                    lines.append(f"仅符号秩检验使用非零差值，nonzero_n = {item['nonzero_n']} 对。"
                                 f"Rank-biserial r = {fmt(item['rank_biserial_r'])}.")
            if method in ("mann_whitney", "kruskal", "wilcoxon"):
                lines.append("The p value tests ranks. Mean differences and their t intervals describe a separate estimand. "
                             "Distribution shape and ties can affect ranks.")
            if method == "mann_whitney":
                lines.append(f"U = {fmt(item['statistic'])}. Cliff's delta = {fmt(item['cliffs_delta'])}.")
            if "r" in item:
                lines.append(f"r = {fmt(item['r'])}. Approximate Fisher-z 95% CI {ci(item['ci95'])} "
                             f"(requires n > 3). Raw p = {fmt(item['p'])}, Holm-adjusted p = {fmt(item['holm'])}, "
                             f"family_size = {item['family_size']}.")
            if "rd" in item:
                lines.append(f"Risk difference = {fmt(item['rd'])}, Newcombe 95% CI {ci(item['rd_ci95'])}. "
                             f"Odds ratio = {fmt(item['odds_ratio']) if item['odds_ratio'] is not None else 'infinite'}, "
                             f"conditional exact 95% CI {ci(item['odds_ci95'])}.")
            if method == "ols":
                lines.extend(["", *regression(item)])
            lines += ["", practical(item, f)]
            lines += ["", *sensitivity(item, fields)]
        if item.get("chart_type") and item.get("chart_rationale"):
            lines.extend(["", f"图表选择（`{item['chart_type']}`）— {item['chart_rationale']}"])
        if item.get("narrative"):
            lines.extend(["", str(item["narrative"]).strip()])
        lines.append("")
        for level, values in item.get("descriptives", {}).items():
            lines.append(f"- {safe(level)} — n = {values['n']}, mean = {fmt(values['mean'])}, "
                         f"SD = {fmt(values['sd'])}, median = {fmt(values['median'])}.")
        lines.extend(diagnosis(item["assumptions"]))
        if method in ("anova", "welch_anova", "kruskal") and item.get("posthoc"):
            lines.extend(posthoc(item))
    if evidence.get("conclusions"):
        lines += ["", "## Conclusions", ""]
        conclusions = evidence["conclusions"]
        if isinstance(conclusions, list):
            lines.extend(f"- {str(entry).strip()}" for entry in conclusions if str(entry).strip())
        else:
            lines.append(str(conclusions).strip())
    lines += ["", "## Quality ledger", ""]
    for key, title_label in (("raw_quality_counts", "原始列"), ("derived_quality_counts", "派生列")):
        lines.append("- " + title_label + " — " + ", ".join(f"{k} = {v}" for k, v in evidence[key].items()))
    lines += ["", "这里统计标记次数，同一观测可命中两条离群规则，敏感性复算按记录去重。",
              "派生空值包括缺失操作数或定义域错误，单独记账。重复编号与完全重复行分别标记，同值异号的独立观测记录保留。",
              "", "## Scope", "",
              "Hedges' g uses pooled SD and the exact Gamma correction. Its noncentral t interval assumes common variance. "
              "Paired dz uses the SD of complete differences. gz uses the same correction with n−1 df.",
              "ANOVA η² = between-group SS / total SS, descriptive also for Welch ANOVA. "
              "Kruskal–Wallis ε² = H / (N−1). Associations alone cannot establish causality.",
              "Unit 表示结局的测量单位。相关系数和标准化效应无量纲，回归斜率按预测变量每增加一单位解释。"]
    lines.extend("- " + message for message in dict.fromkeys(notices))
    return ("\n".join(lines)+"\n").encode("utf8")
