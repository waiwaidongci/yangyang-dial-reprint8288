"""Domain entry points for the application and its background worker."""

from .binning import CategoryScore, build_bin_plan
from .encoding import fit_history, grouped_out_of_fold, smoothed_rate
from .evaluation import holdout_diagnostics
from .fixtures import demo_rows
from .records import normalize_rows
from .reports import (
    bin_scheme_table,
    comparison_table,
    frozen_codebook,
    review_queue,
    trace_table,
)
from .settings import FEATURES, SPEC, parse_settings

__all__ = ["SPEC", "demo_rows", "normalize_rows", "analyze", "build_feature_plans"]


def build_feature_plans(history, weight: float, locks: dict | None = None) -> dict:
    """Freeze at-most-four-tier binnings for both category fields."""
    locks = locks or {}
    plans = {}
    for field in FEATURES:
        categories = [
            CategoryScore(code=code, score=smoothed_rate(count, history.prior, weight), weight=count.rows)
            for (category_field, code), count in history.categories.items()
            if category_field == field
        ]
        plans[field] = build_bin_plan(categories, locks.get(field))
    return plans


def analyze(rows: list[dict], settings: dict, locks: dict | None = None) -> dict:
    options = parse_settings(settings)
    ordered = sorted(normalize_rows(rows), key=lambda row: row["id"])
    train = [row for row in ordered if row["split"] == "train"]
    weight = options["smoothing"]
    history = fit_history(train)
    plans = build_feature_plans(history, weight, locks)
    historical_encodings = grouped_out_of_fold(train, history, weight)
    holdout = [history.transform(row, weight) for row in ordered if row["split"] == "holdout"]
    pending = [history.transform(row, weight) for row in ordered if row["split"] == "pending"]
    comparison, warnings = holdout_diagnostics(holdout)
    queue, prioritized = review_queue(pending, options["review_threshold"], plans)
    historical_batches = len({row["batch_id"] for row in train})
    if history.total.positives in (0, history.total.rows):
        warnings.append("历史拟合样本仅有一种返印结果，编码无法据此区分类别。")
    if any(row.has_fallback for row in historical_encodings):
        warnings.append("部分历史类别只在一个批次出现，折外编码使用其余批次的返印率。")
    if not pending:
        warnings.append("本次未导入待检首件，交班名单为空。")
    for field in FEATURES:
        if plans[field].bin_count < 4:
            warnings.append(f"{field} 的历史类别不足四个独立分值，实际只分 {plans[field].bin_count} 档。")
    return {
        "summary": (
            f"{len(train)} 件历史首件按 {historical_batches} 个生产批次逐批留出编码。"
            f"冻结历史编码后，在 {len(comparison) - 1} 个留出批次共 {len(holdout)} 件上"
            f"对照历史均值、印版编码与油墨编码的 Brier 分数。"
            f"{len(pending)} 件待检首件中有 {prioritized} 件需先查新类别或优先复核。"
        ),
        "metrics": {
            "冻结历史返印率": round(history.prior, 6),
            "优先处理首件数": prioritized,
            "留出历史均值 Brier": comparison[0]["baseline_brier"],
            "留出印版 Brier": comparison[0]["plate_code_brier"],
            "留出油墨 Brier": comparison[0]["ink_code_brier"],
            "印版档数": plans["plate_code"].bin_count,
            "油墨档数": plans["ink_code"].bin_count,
        },
        "binning": {
            field: {
                "bin_count": plan.bin_count,
                "sse": round(plan.sse, 12),
                "bins": [
                    {
                        "bin_no": bin_no,
                        "bin_score": round(plan.bin_score[bin_no], 6),
                        "codes": [item.code for item in plan.items if plan.label_by_code[item.code] == bin_no],
                    }
                    for bin_no in sorted(plan.bin_score)
                ],
            }
            for field, plan in plans.items()
        },
        "tables": [
            queue,
            comparison_table(comparison),
            trace_table("historical_out_of_fold", "历史分组折外编码", historical_encodings),
            trace_table("holdout_encodings", "留出件编码明细", holdout),
            frozen_codebook(history, weight, plans),
            bin_scheme_table(plans),
        ],
        "warnings": warnings,
    }
