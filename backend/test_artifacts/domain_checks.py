"""Pure-domain checks for frozen four-tier binning (stdlib unittest only).

Run from the backend directory:

    PYTHONPATH=src python3 test_artifacts/domain_checks.py -v
"""

import unittest
from itertools import combinations

from src.domain.binning import CategoryScore, InfeasibleBins, build_bin_plan
from src.domain.encoding import fit_history, smoothed_rate
from src.domain.fixtures import demo_rows
from src.domain.project import analyze, build_feature_plans
from src.domain.settings import FEATURES


def items_from_demo(weight=8.0):
    history = fit_history([row for row in demo_rows() if row["split"] == "train"])
    result = {}
    for field in FEATURES:
        result[field] = [
            CategoryScore(code=code, score=smoothed_rate(count, history.prior, weight), weight=count.rows)
            for (category_field, code), count in history.categories.items()
            if category_field == field
        ]
    return history, result


def brute_force_partitions(items, locks=None):
    """Exhaustive tie-group-aligned partition cost honoring hard locks."""
    locks = locks or {}
    ordered = tuple(sorted(items, key=lambda item: item.score))
    groups = []
    for index, item in enumerate(ordered):
        if not groups or item.score != ordered[groups[-1][0]].score:
            groups.append([])
        groups[-1].append(index)
    group_locks = {}
    for gi, group in enumerate(groups):
        labels = {locks[ordered[i].code] for i in group if ordered[i].code in locks}
        if labels:
            group_locks[gi] = labels.pop()
    best = float("inf")
    best_spec = None
    g_count = len(groups)
    for k in range(1, min(4, g_count) + 1):
        for cuts in combinations(range(1, g_count), k - 1):
            bounds = (0,) + cuts + (g_count,)
            feasible = True
            cost = 0.0
            for bin_no, (lo, hi) in enumerate(zip(bounds, bounds[1:]), start=1):
                if any(group_locks.get(gi) not in (None, bin_no) for gi in range(lo, hi)):
                    feasible = False
                    break
                idxs = [i for gi in range(lo, hi) for i in groups[gi]]
                wsum = sum(ordered[i].weight for i in idxs)
                mean = sum(ordered[i].score * ordered[i].weight for i in idxs) / wsum
                cost += sum(ordered[i].weight * (ordered[i].score - mean) ** 2 for i in idxs)
            if feasible and set(group_locks.values()).issubset(range(1, k + 1)) and cost < best:
                best, best_spec = cost, (k, bounds)
    return best, best_spec


class BinningChecks(unittest.TestCase):
    def test_demo_plans_use_four_tiers_and_minimize_weighted_sse(self):
        _, items = items_from_demo()
        for field in FEATURES:
            plan = build_bin_plan(items[field])
            self.assertEqual(plan.bin_count, 4)
            expected_cost, _ = brute_force_partitions(items[field])
            self.assertAlmostEqual(plan.sse, expected_cost, places=12)

    def test_bin_scores_are_piece_count_weighted_means(self):
        _, items = items_from_demo()
        plan = build_bin_plan(items["plate_code"])
        for bin_no, score in plan.bin_score.items():
            members = [item for item in plan.items if plan.label_by_code[item.code] == bin_no]
            wsum = sum(item.weight for item in members)
            mean = sum(item.score * item.weight for item in members) / wsum
            self.assertAlmostEqual(score, mean, places=12)

    def test_equal_scores_always_share_a_bin(self):
        items = [
            CategoryScore("A", 0.2, 5), CategoryScore("B", 0.2, 3),
            CategoryScore("C", 0.4, 8), CategoryScore("D", 0.6, 2),
            CategoryScore("E", 0.9, 4),
        ]
        plan = build_bin_plan(items)
        self.assertEqual(plan.label_by_code["A"], plan.label_by_code["B"])
        # ascending order means bin numbers never decrease as scores grow
        labels = [plan.label_by_code[item.code] for item in plan.items]
        self.assertEqual(labels, sorted(labels))

    def test_at_most_four_bins_even_when_more_distinct_scores_exist(self):
        items = [CategoryScore(f"C{i}", i / 10, 1) for i in range(1, 8)]
        plan = build_bin_plan(items)
        self.assertLessEqual(plan.bin_count, 4)
        expected_cost, _ = brute_force_partitions(items)
        self.assertAlmostEqual(plan.sse, expected_cost, places=12)

    def test_fewer_tiers_when_that_minimizes_error(self):
        # Two widely separated clusters of identical scores: best SSE uses two bins.
        items = [
            CategoryScore("A", 0.1, 10), CategoryScore("B", 0.1, 10),
            CategoryScore("C", 0.9, 10), CategoryScore("D", 0.9, 10),
        ]
        plan = build_bin_plan(items)
        self.assertEqual(plan.bin_count, 2)
        self.assertAlmostEqual(plan.sse, 0.0, places=12)

    def test_locks_are_honored_and_still_optimal(self):
        _, items = items_from_demo()
        locks = {"DP-24": 1, "DP-63": 4}
        plan = build_bin_plan(items["plate_code"], locks)
        self.assertEqual(plan.label_of("DP-24"), 1)
        self.assertEqual(plan.label_of("DP-63"), 4)
        expected_cost, _ = brute_force_partitions(items["plate_code"], locks)
        self.assertAlmostEqual(plan.sse, expected_cost, places=12)

    def test_lock_tie_conflict_is_infeasible(self):
        items = [
            CategoryScore("A", 0.2, 5), CategoryScore("B", 0.2, 3),
            CategoryScore("C", 0.5, 8), CategoryScore("D", 0.8, 2),
        ]
        with self.assertRaises(InfeasibleBins):
            build_bin_plan(items, {"A": 1, "B": 2})

    def test_lock_order_inversion_is_infeasible(self):
        items = [
            CategoryScore("A", 0.1, 5), CategoryScore("B", 0.2, 3),
            CategoryScore("C", 0.5, 8), CategoryScore("D", 0.9, 2),
        ]
        with self.assertRaises(InfeasibleBins):
            build_bin_plan(items, {"A": 3, "B": 1})

    def test_lock_outside_four_tiers_is_infeasible(self):
        items = [CategoryScore(f"C{i}", i / 6, 1) for i in range(1, 7)]
        with self.assertRaises(InfeasibleBins):
            build_bin_plan(items, {"C6": 5})

    def test_locked_rebin_matches_brute_force_on_random_scores(self):
        import random
        rng = random.Random(251127)
        for trial in range(40):
            n = rng.randint(4, 9)
            items = [
                CategoryScore(f"C{i}", round(rng.random(), 3), rng.randint(1, 12))
                for i in range(n)
            ]
            ordered = sorted(items, key=lambda item: item.score)
            locks = {ordered[0].code: 1, ordered[-1].code: rng.randint(2, 4)}
            try:
                plan = build_bin_plan(items, locks)
            except InfeasibleBins:
                expected, _ = brute_force_partitions(items, locks)
                self.assertEqual(expected, float("inf"))
                continue
            expected, _ = brute_force_partitions(items, locks)
            self.assertAlmostEqual(plan.sse, expected, places=10)
            for code, label in locks.items():
                self.assertEqual(plan.label_of(code), label)


class AnalyzeIntegrationChecks(unittest.TestCase):
    def test_analyze_keeps_holdout_conclusions_and_adds_bins(self):
        result = analyze(demo_rows(), {})
        metrics = result["metrics"]
        self.assertEqual(metrics["留出历史均值 Brier"], 0.234396)
        self.assertEqual(metrics["留出印版 Brier"], 0.203046)
        self.assertEqual(metrics["留出油墨 Brier"], 0.232678)
        self.assertEqual(metrics["优先处理首件数"], 15)
        self.assertEqual(metrics["印版档数"], 4)
        keys = {table["key"] for table in result["tables"]}
        self.assertEqual(keys, {
            "first_piece_queue", "holdout_comparison", "historical_out_of_fold",
            "holdout_encodings", "frozen_codebook", "bin_scheme",
        })

    def test_pending_unseen_categories_have_no_bin_and_still_lead_queue(self):
        result = analyze(demo_rows(), {})
        queue = next(t for t in result["tables"] if t["key"] == "first_piece_queue")
        first_five = queue["rows"][:5]
        self.assertTrue(all(row["action"] == "先查新类别" for row in first_five))
        unseen = [row for row in queue["rows"] if row["plate_code"] == "DP-N72"]
        self.assertTrue(unseen)
        self.assertTrue(all(row["plate_code_bin"] is None for row in unseen))
        self.assertTrue(all(row["plate_code_bin_score"] is None for row in unseen))

    def test_smoothing_changes_bins_together_with_encodings(self):
        history, _ = items_from_demo(weight=8.0)
        plans_8 = build_feature_plans(history, 8.0)
        plans_30 = build_feature_plans(history, 30.0)
        plan_8 = plans_8["plate_code"]
        plan_30 = plans_30["plate_code"]
        r08_8 = next(item for item in plan_8.items if item.code == "DP-R08")
        r08_30 = next(item for item in plan_30.items if item.code == "DP-R08")
        self.assertAlmostEqual(r08_8.score, 0.44856, places=6)
        self.assertAlmostEqual(r08_30.score, 0.399642, places=6)
        # Both plans stay within four tiers.
        self.assertLessEqual(plan_8.bin_count, 4)
        self.assertLessEqual(plan_30.bin_count, 4)

    def test_locked_rebin_through_analyze(self):
        history, items = items_from_demo()
        free = build_feature_plans(history, 8.0)
        locks = {field: {plan.items[0].code: 1} for field, plan in free.items()}
        locked = build_feature_plans(history, 8.0, locks)
        for field, plan in locked.items():
            self.assertEqual(plan.label_of(plan.items[0].code), 1)
            self.assertLessEqual(plan.bin_count, 4)

    def test_threshold_only_changes_priority_not_bins_or_brier(self):
        default = analyze(demo_rows(), {})
        strict = analyze(demo_rows(), {"review_threshold": 1.0})
        self.assertEqual(default["metrics"]["印版档数"], strict["metrics"]["印版档数"])
        self.assertEqual(default["metrics"]["留出印版 Brier"], strict["metrics"]["留出印版 Brier"])
        self.assertEqual(strict["metrics"]["优先处理首件数"], 5)
        default_queue = next(t for t in default["tables"] if t["key"] == "first_piece_queue")
        strict_queue = next(t for t in strict["tables"] if t["key"] == "first_piece_queue")
        self.assertEqual(len(strict_queue["rows"]), 24)
        self.assertEqual(
            [row["id"] for row in default_queue["rows"]],
            [row["id"] for row in strict_queue["rows"]],
        )
        self.assertEqual(
            sum(row["action"] != "常规抽检" for row in strict_queue["rows"]),
            strict["metrics"]["优先处理首件数"],
        )

    def test_six_tables_round_trip_through_csv_columns(self):
        import csv
        import io
        from src.utils.csv_files import write_rows
        result = analyze(demo_rows(), {})
        for table in result["tables"]:
            text = write_rows(table["columns"], table["rows"])
            reader = list(csv.DictReader(io.StringIO(text.removeprefix("﻿"))))
            self.assertEqual(len(reader), len(table["rows"]))
            self.assertEqual(list(reader[0].keys()), table["columns"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
