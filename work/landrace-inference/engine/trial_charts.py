"""Deterministic statistical visualization and chart-selection rationales."""
import sys
sys.dont_write_bytecode = True

import io
import math
import statistics
from xml.sax.saxutils import escape


GROUP_METHODS = {"welch_t", "student_t", "mann_whitney", "anova", "welch_anova", "kruskal"}
PAIRED_METHODS = {"paired_t", "wilcoxon"}
CORR_METHODS = {"pearson", "spearman"}
COUNT_METHODS = {"chi_square", "fisher"}


def chart_metadata(estimate):
    """Return a concise (chart_type, chart_rationale) pair aligned with the analysis design."""
    method = estimate.get("method", "")
    if estimate.get("status") == "unavailable":
        return (
            "unavailable_summary",
            "该问受样本量、方差或单位冲突限制未能完成推断，仅展示受限原因与可用分组计数，避免误导性图形。",
        )
    if method in GROUP_METHODS:
        return (
            "boxplot_jitter_ci",
            "针对独立分组连续结局，选用箱线图叠加原始散点、离群高亮及组均值 95% CI 误差棒，同时展示分布偏态、离散度、离群点与均值估计精度，避免普通柱状图遮蔽分布形态。",
        )
    if method == "describe":
        return (
            "distribution_strip_ci",
            "针对描述性连续指标，选用箱线图叠加原始分布散点与均值 95% CI 标注，同时呈现中位数、四分位距、极值与均值不确定性。",
        )
    if method in PAIRED_METHODS:
        return (
            "paired_slope_and_diff",
            "针对配对观测，选用双面板图（左面板前后配对连线图展示个体轨迹，右面板配对差分布与零参考线及均值 95% CI），避免把样本内变化混同为独立组间分布。",
        )
    if method in CORR_METHODS:
        return (
            "scatter_trend",
            "针对双连续变量关联，选用原始散点图叠加趋势拟合线并高亮离群点，直观检验线性/单调形态、聚集结构及极端值杠杆，避免单靠相关系数遮蔽非线性关系。",
        )
    if method == "ols":
        return (
            "ols_residuals_and_cooks",
            "针对多元线性回归，选用双面板诊断图（残差-拟合值图检查非线性与异方差，Cook's D 棒图叠加 4/N 阈值识别高影响观测），避免把量纲迥异的截距与斜率挤在同一坐标轴。",
        )
    if method in COUNT_METHODS:
        return (
            "stacked_contingency",
            "针对分类列联表，选用分组 100% 堆叠比例条形图并标注实际频数，直观对比各组事件比例与样本量差异。",
        )
    return ("summary_bar", "展示主要统计汇总结果与样本量。")


def _load_matplotlib():
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        return matplotlib, plt
    except Exception:
        return None, None


def _fmt(value):
    if value is None:
        return "—"
    if isinstance(value, (int, float)):
        return f"{value:.4g}"
    return str(value)


def _deterministic_jitter(n, scale=0.11):
    """Symmetric low-discrepancy offsets in [-scale, +scale] with zero random state."""
    if n <= 1:
        return [0.0] * n
    seq = []
    for idx in range(n):
        frac = ((idx * 0.6180339887498949) % 1.0) - 0.5
        seq.append(frac * 2.0 * scale)
    return seq


def _t_critical_95(df):
    if df < 1:
        return 1.959963984540054
    try:
        from scipy import stats
        return float(stats.t.ppf(0.975, df))
    except Exception:
        return 1.959963984540054


def _mean_ci95(values):
    n = len(values)
    if n == 0:
        return None, None
    mean = statistics.fmean(values)
    if n < 2:
        return mean, 0.0
    se = statistics.stdev(values) / math.sqrt(n)
    return mean, _t_critical_95(n - 1) * se


def _svg_fallback(title, estimate):
    """Dependency-free deterministic SVG used when matplotlib is unavailable."""
    method = estimate.get("method", "")
    unit = estimate.get("unit") or "unit unspecified"
    chart_type, _ = chart_metadata(estimate)
    if estimate.get("status") == "unavailable":
        bars = [(str(k), v) for k, v in (estimate.get("sizes") or {}).items()]
        metric = "Unavailable — see report for limitation"
    elif estimate.get("descriptives") and method in GROUP_METHODS | {"describe"}:
        bars = [(k, v["mean"]) for k, v in estimate["descriptives"].items()]
        metric = "Group mean"
    elif "table" in estimate:
        bars = [
            (f"{label} / {cat}", count)
            for label, counts in zip(estimate["levels"], estimate["table"])
            for cat, count in zip(estimate["categories"], counts)
        ]
        metric = "Observed count"
    elif "coefficients" in estimate:
        bars = list(estimate["coefficients"].items())
        metric = "OLS coefficients"
    elif "r" in estimate:
        bars = [(f"{method} r", estimate["r"])]
        metric = "Correlation"
    else:
        pairs = estimate.get("pairs") or []
        bars = [(str(p["subject"]), p["difference"]) for p in pairs[:25]]
        metric = "Within-subject paired change"
    height = max(140, 110 + 32 * len(bars))
    bound = max((abs(v) for _, v in bars), default=1.0) or 1.0
    ns = "http://www.w3.org/2000/svg"
    items = [
        f'<svg xmlns="{ns}" width="840" height="{height}" viewBox="0 0 840 {height}">',
        '<rect width="100%" height="100%" fill="#ffffff"/>',
        '<g font-family="DejaVu Sans, sans-serif" font-size="13" fill="#1d2f2b">',
        f'<text x="18" y="28" font-size="18" font-weight="bold">{escape(str(title))}</text>',
        f'<text x="18" y="52">{escape(metric)} · {escape(chart_type)} · N = {estimate.get("n", 0)} · {escape(str(unit))}</text>',
        f'<path d="M480 66V{height - 14}" stroke="#9aaea8"/>',
    ]
    if estimate.get("status") == "unavailable":
        reason = str(estimate.get("reason", "Insufficient data support"))[:110]
        items.append(f'<text x="18" y="84" fill="#9a3412">{escape(reason)}</text>')
    for i, (label, value) in enumerate(bars):
        width = 230 * abs(value) / bound
        x = 480 - width if value < 0 else 480
        y = 74 + 32 * i
        color = "#b45309" if value < 0 else "#1f6f5b"
        items.extend([
            f'<text x="18" y="{y + 15}">{escape(str(label))}</text>',
            f'<rect x="{x:.3f}" y="{y}" width="{width:.3f}" height="19" fill="{color}"/>',
            f'<text x="730" y="{y + 15}">{value:.6g}</text>',
        ])
    return ("\n".join(items + ["</g></svg>", ""])).encode("utf-8")


def _draw_matplotlib(title, estimate, plot_data, suffix):
    _, plt = _load_matplotlib()
    if plt is None:
        return None
    method = estimate.get("method", "")
    unit = estimate.get("unit") or "unit unspecified"
    unit_suffix = f" ({unit})" if unit and unit != "unit unspecified" else ""
    pdata = plot_data or {}
    outliers = set(pdata.get("outlier_records") or ())

    rc = {
        "svg.hashsalt": "landrace-inference-v2",
        "svg.fonttype": "none",
        "font.family": "DejaVu Sans",
        "axes.unicode_minus": False,
        "axes.edgecolor": "#475569",
        "axes.linewidth": 0.9,
        "grid.color": "#e2e8f0",
        "grid.linestyle": "--",
        "grid.linewidth": 0.7,
    }

    with plt.rc_context(rc):
        if estimate.get("status") == "unavailable":
            fig, ax = plt.subplots(figsize=(7.6, 3.4))
            sizes = estimate.get("sizes") or {}
            if sizes:
                labels = list(sizes.keys())
                vals = [sizes[k] for k in labels]
                ax.bar(labels, vals, color="#94a3b8", edgecolor="#475569", width=0.5)
                ax.set_ylabel("Observed count (n)")
                ax.grid(axis="y", alpha=0.6)
            else:
                ax.axis("off")
            reason = str(estimate.get("reason", "Inestimable under supplied records"))
            ax.set_title(f"{title} — unavailable (N={estimate.get('n', 0)})", fontsize=11, fontweight="bold")
            fig.text(0.5, 0.03, reason[:130], ha="center", va="bottom", fontsize=9, color="#9a3412")
            fig.tight_layout(rect=[0, 0.1, 1, 1])

        elif method in GROUP_METHODS or method == "describe":
            groups = pdata.get("groups") or {}
            if not groups and estimate.get("descriptives"):
                groups = {k: [(0, v["mean"])] for k, v in estimate["descriptives"].items()}
            labels = list(groups.keys())
            fig_w = max(6.8, min(11.0, 2.2 + 1.35 * len(labels)))
            fig, ax = plt.subplots(figsize=(fig_w, 4.6))
            raw_lists = [[val for _, val in groups[k]] for k in labels]
            positions = list(range(1, len(labels) + 1))
            if any(len(vals) >= 2 for vals in raw_lists):
                ax.boxplot(
                    raw_lists,
                    positions=positions,
                    widths=0.42,
                    showfliers=False,
                    patch_artist=True,
                    boxprops=dict(facecolor="#e6f4ef", edgecolor="#1f6f5b", linewidth=1.1),
                    medianprops=dict(color="#0f3d32", linewidth=1.5),
                    whiskerprops=dict(color="#1f6f5b", linewidth=1.0),
                    capprops=dict(color="#1f6f5b", linewidth=1.0),
                )
            for pos, key in zip(positions, labels):
                pts = groups[key]
                if len(pts) > 250:
                    step = max(1, len(pts) // 250)
                    sampled = [p for idx, p in enumerate(pts) if idx % step == 0 or p[0] in outliers]
                else:
                    sampled = pts
                offsets = _deterministic_jitter(len(sampled), 0.13)
                norm_x, norm_y, out_x, out_y = [], [], [], []
                for (rec_id, val), dx in zip(sampled, offsets):
                    if rec_id in outliers:
                        out_x.append(pos + dx)
                        out_y.append(val)
                    else:
                        norm_x.append(pos + dx)
                        norm_y.append(val)
                if norm_x:
                    ax.scatter(norm_x, norm_y, s=22, alpha=0.65, color="#2563eb", edgecolors="none", zorder=3)
                if out_x:
                    ax.scatter(out_x, out_y, s=34, alpha=0.9, color="#dc2626", marker="D", zorder=4, label="Flagged outlier" if pos == 1 else None)
                vals = [v for _, v in pts]
                mean, half = _mean_ci95(vals)
                if mean is not None:
                    ax.errorbar(
                        [pos + 0.24], [mean], yerr=[half or 0.0],
                        fmt="o", color="#0f766e", ecolor="#0f766e", elinewidth=1.6, capsize=4, markersize=5.5, zorder=5,
                        label="Mean ± 95% CI" if pos == 1 else None,
                    )
            tick_labels = [f"{k}\n(n={len(groups[k])})" for k in labels]
            ax.set_xticks(positions)
            ax.set_xticklabels(tick_labels, fontsize=9)
            ax.set_ylabel(f"{estimate.get('outcome') or 'Response'}{unit_suffix}")
            p_val = estimate.get("p")
            p_str = f" · p = {_fmt(p_val)}" if p_val is not None else ""
            ax.set_title(f"{title} ({method}, N={estimate.get('n', 0)}{p_str})", fontsize=11, fontweight="bold")
            ax.grid(axis="y", alpha=0.65)
            handles, leg_labels = ax.get_legend_handles_labels()
            if handles:
                ax.legend(handles, leg_labels, loc="best", frameon=True, fontsize=8.5)
            fig.tight_layout()

        elif method in PAIRED_METHODS:
            pairs = pdata.get("pairs") or estimate.get("pairs") or []
            fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(9.2, 4.4))
            before_label = pdata.get("before_label", "Before")
            after_label = pdata.get("after_label", "After")
            shown = pairs[:120]
            for row in shown:
                diff = row["difference"]
                color = "#1f6f5b" if diff >= 0 else "#b45309"
                ax1.plot([0, 1], [row["before"], row["after"]], color=color, alpha=0.55, linewidth=1.1, marker="o", markersize=3.8)
            ax1.set_xticks([0, 1])
            ax1.set_xticklabels([str(before_label), str(after_label)])
            ax1.set_ylabel(f"Measurement{unit_suffix}")
            ax1.set_title("Paired trajectories", fontsize=10)
            ax1.grid(axis="y", alpha=0.6)

            deltas = [row["difference"] for row in pairs]
            if deltas:
                ax2.boxplot([deltas], positions=[1], widths=0.35, showfliers=False, patch_artist=True,
                            boxprops=dict(facecolor="#e6f4ef", edgecolor="#1f6f5b"),
                            medianprops=dict(color="#0f3d32", linewidth=1.5))
                offsets = _deterministic_jitter(len(deltas), 0.1)
                ax2.scatter([1 + dx for dx in offsets], deltas, s=22, alpha=0.7, color="#2563eb", zorder=3)
                mean, half = _mean_ci95(deltas)
                ax2.errorbar([1.25], [mean], yerr=[half or 0.0], fmt="o", color="#0f766e", capsize=4, elinewidth=1.6, zorder=5)
            ax2.axhline(0.0, color="#dc2626", linestyle="--", linewidth=1.0)
            ax2.set_xticks([1])
            ax2.set_xticklabels([f"After - Before\n(n={len(deltas)})"])
            ax2.set_ylabel(f"Paired difference{unit_suffix}")
            ax2.set_title("Within-subject paired change", fontsize=10)
            ax2.grid(axis="y", alpha=0.6)
            fig.suptitle(f"{title} ({method}, N={estimate.get('n', 0)}, p={_fmt(estimate.get('p'))})", fontsize=11, fontweight="bold")
            fig.tight_layout(rect=[0, 0, 1, 0.94])

        elif method in CORR_METHODS:
            pts = pdata.get("xy") or []
            fig, ax = plt.subplots(figsize=(7.2, 4.6))
            norm_x, norm_y, out_x, out_y = [], [], [], []
            for rec_id, xv, yv in pts:
                if rec_id in outliers:
                    out_x.append(xv)
                    out_y.append(yv)
                else:
                    norm_x.append(xv)
                    norm_y.append(yv)
            if norm_x:
                ax.scatter(norm_x, norm_y, s=24, alpha=0.68, color="#2563eb", edgecolors="none", label="Observation")
            if out_x:
                ax.scatter(out_x, out_y, s=36, alpha=0.92, color="#dc2626", marker="D", label="Flagged outlier")
            if len(pts) >= 2:
                xs = [p[1] for p in pts]
                ys = [p[2] for p in pts]
                mx, my = statistics.fmean(xs), statistics.fmean(ys)
                sxx = sum((v - mx) ** 2 for v in xs)
                if sxx > 0:
                    slope = sum((xv - mx) * (yv - my) for xv, yv in zip(xs, ys)) / sxx
                    intercept = my - slope * mx
                    x_line = [min(xs), max(xs)]
                    y_line = [intercept + slope * v for v in x_line]
                    ax.plot(x_line, y_line, color="#0f766e", linewidth=1.8, label="Linear reference")
            pred = pdata.get("predictor") or estimate.get("predictor") or "X"
            outc = estimate.get("outcome") or "Y"
            var_units = estimate.get("variable_units") or {}
            px_u = var_units.get(pred, "")
            py_u = var_units.get(outc, unit)
            ax.set_xlabel(f"{pred}" + (f" ({px_u})" if px_u and px_u != "unit unspecified" else ""))
            ax.set_ylabel(f"{outc}" + (f" ({py_u})" if py_u and py_u != "unit unspecified" else ""))
            ci = estimate.get("ci95")
            ci_str = f", 95% CI [{_fmt(ci[0])}, {_fmt(ci[1])}]" if ci else ""
            ax.set_title(f"{title} ({method}, N={estimate.get('n', 0)}, r={_fmt(estimate.get('r'))}{ci_str}, p={_fmt(estimate.get('p'))})",
                         fontsize=10.5, fontweight="bold")
            ax.grid(alpha=0.6)
            ax.legend(loc="best", frameon=True, fontsize=8.5)
            fig.tight_layout()

        elif method == "ols":
            fitted = pdata.get("fitted") or []
            residuals = pdata.get("residuals") or []
            cooks = pdata.get("cooks_d") or estimate.get("cooks_d") or []
            cutoff = estimate.get("influence_cutoff") or (4.0 / max(1, len(cooks)))
            fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(9.6, 4.4))
            if fitted and residuals:
                ax1.scatter(fitted, residuals, s=20, alpha=0.65, color="#2563eb", edgecolors="none")
                ax1.axhline(0.0, color="#dc2626", linestyle="--", linewidth=1.1)
                ax1.set_xlabel(f"Fitted {estimate.get('outcome') or 'response'}{unit_suffix}")
                ax1.set_ylabel(f"Residual{unit_suffix}")
            ax1.set_title("Residuals vs. fitted", fontsize=10)
            ax1.grid(alpha=0.6)

            if cooks:
                xs = list(range(1, len(cooks) + 1))
                colors = ["#dc2626" if d > cutoff else "#1f6f5b" for d in cooks]
                ax2.vlines(xs, [0.0] * len(cooks), cooks, colors=colors, linewidth=1.0, alpha=0.8)
                ax2.axhline(cutoff, color="#dc2626", linestyle="--", linewidth=1.0, label=f"4/N = {_fmt(cutoff)}")
                ax2.set_xlabel("Observation index")
                ax2.set_ylabel("Cook's D")
                ax2.legend(loc="best", frameon=True, fontsize=8.5)
            ax2.set_title("Influence diagnostics (Cook's D)", fontsize=10)
            ax2.grid(axis="y", alpha=0.6)
            fig.suptitle(
                f"{title} (OLS HC3, N={estimate.get('n', 0)}, R²={_fmt(estimate.get('r_squared'))}, adj R²={_fmt(estimate.get('adj_r_squared'))})",
                fontsize=10.5, fontweight="bold",
            )
            fig.tight_layout(rect=[0, 0, 1, 0.94])

        elif method in COUNT_METHODS:
            levels = estimate.get("levels") or []
            cats = estimate.get("categories") or []
            table = estimate.get("table") or []
            fig, ax = plt.subplots(figsize=(max(6.4, 2.0 + 1.4 * len(levels)), 4.4))
            palette = ["#1f6f5b", "#d97706", "#2563eb", "#7c3aed", "#dc2626", "#0891b2"]
            bottoms = [0.0] * len(levels)
            totals = [sum(row) or 1 for row in table]
            for c_idx, cat in enumerate(cats):
                props = [table[r_idx][c_idx] / totals[r_idx] for r_idx in range(len(levels))]
                counts = [table[r_idx][c_idx] for r_idx in range(len(levels))]
                bars = ax.bar(levels, props, bottom=bottoms, width=0.52,
                              color=palette[c_idx % len(palette)], edgecolor="#ffffff", label=str(cat))
                for bar, prop, cnt, bot in zip(bars, props, counts, bottoms):
                    if prop >= 0.08:
                        ax.text(bar.get_x() + bar.get_width() / 2.0, bot + prop / 2.0,
                                f"{cnt}\n({prop * 100:.0f}%)", ha="center", va="center", color="#ffffff", fontsize=8.5, fontweight="bold")
                bottoms = [b + p for b, p in zip(bottoms, props)]
            ax.set_ylim(0, 1.05)
            ax.set_ylabel("Within-group proportion")
            ax.set_title(f"{title} ({method}, N={estimate.get('n', 0)}, p={_fmt(estimate.get('p'))})", fontsize=11, fontweight="bold")
            ax.legend(title=str(estimate.get("outcome") or "Category"), loc="best", frameon=True, fontsize=8.5)
            ax.grid(axis="y", alpha=0.5)
            fig.tight_layout()
        else:
            plt.close("all")
            return None

        buf = io.BytesIO()
        fmt = suffix.lstrip(".").lower()
        save_kwargs = {"format": fmt}
        if fmt == "svg":
            save_kwargs["metadata"] = {"Date": None, "Creator": "landrace-inference"}
        elif fmt == "pdf":
            save_kwargs["metadata"] = {"CreationDate": None, "Producer": "landrace-inference"}
        elif fmt == "png":
            save_kwargs["dpi"] = 180
            save_kwargs["metadata"] = {"Software": "landrace-inference"}
        fig.savefig(buf, **save_kwargs)
        plt.close(fig)
        return buf.getvalue()


def render_figure(title, estimate, plot_data=None, suffix=".svg"):
    """Render SVG/PNG/PDF deterministically via matplotlib when present, with SVG fallback."""
    suffix = suffix.lower()
    if not suffix.startswith("."):
        suffix = "." + suffix
    rendered = _draw_matplotlib(title, estimate, plot_data, suffix)
    if rendered is not None:
        return rendered
    if suffix == ".svg":
        return _svg_fallback(title, estimate)
    return None
