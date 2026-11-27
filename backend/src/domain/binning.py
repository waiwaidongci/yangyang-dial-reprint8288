"""Frozen four-tier binning for plate and ink target encodings.

The two category encodings are separately sorted ascending by their frozen
smoothed scores; categories with the same score share a bin.  Bin scores are
the means weighted by historical piece counts, and the boundaries minimize the
total weighted squared error with at most ``MAX_BINS`` non-empty bins.

Shift hand-over can pre-lock bin numbers for categories already dispatched in
the same shift.  A later run is re-binned under those locks; the constrained
search only returns a partition when a feasible binning exists.
"""

from dataclasses import dataclass
from math import inf

MAX_BINS = 4


class InfeasibleBins(Exception):
    """No binning within four tiers can satisfy the shift-locked bin numbers."""


@dataclass(frozen=True)
class CategoryScore:
    code: str
    score: float
    weight: int


@dataclass(frozen=True)
class BinPlan:
    items: tuple[CategoryScore, ...]
    label_by_code: dict[str, int]
    bin_score: dict[int, float]
    bin_count: int
    sse: float

    def label_of(self, code: str) -> int | None:
        return self.label_by_code.get(code)

    def score_of(self, code: str) -> float | None:
        label = self.label_by_code.get(code)
        return None if label is None else self.bin_score[label]


def _tie_groups(items: tuple[CategoryScore, ...]) -> list[list[int]]:
    """Indices of items sharing an identical score, in ascending score order."""
    groups: list[list[int]] = [[]]
    previous = None
    for index, item in enumerate(items):
        if groups[0] and item.score != previous:
            groups.append([])
        groups[-1].append(index)
        previous = item.score
    return groups


def _check_locks(items, locks: dict[str, int]) -> None:
    label_by_index: dict[int, int] = {}
    for index, item in enumerate(items):
        label = locks.get(item.code)
        if label is None:
            continue
        if not isinstance(label, int) or not 1 <= label <= MAX_BINS:
            raise InfeasibleBins(f"类别 {item.code} 锁定的档号须为 1 至 {MAX_BINS}。")
        label_by_index[index] = label
    if not label_by_index:
        return
    groups = _tie_groups(items)
    for group in groups:
        locked = {label_by_index[i] for i in group if i in label_by_index}
        if len(locked) > 1:
            codes = "、".join(items[i].code for i in group)
            raise InfeasibleBins(f"同分类别 {codes} 必须同档，锁定档号冲突。")
    # Locked bin numbers must follow the ascending score order.
    ordered = [(items[i].score, label_by_index[i]) for i in sorted(label_by_index)]
    for (_, left), (_, right) in zip(ordered, ordered[1:]):
        if right < left:
            raise InfeasibleBins("锁定档号与编码升序不一致，无法在四档内重算。")


def _segment_stats(items, prefix_weight, prefix_weighted, prefix_sse, start, end):
    """Weighted mean and weighted squared error for items[start:end]."""
    weight = prefix_weight[end] - prefix_weight[start]
    weighted = prefix_weighted[end] - prefix_weighted[start]
    mean = weighted / weight
    sse = (prefix_sse[end] - prefix_sse[start]) - weighted * weighted / weight
    return mean, sse


def _search(items, locks: dict[str, int]):
    """Tie-group dynamic program minimizing weighted squared error.

    Returns the bin count, per-item labels, bin scores and total SSE.
    Boundaries may only fall between tie groups, so equal scores never split.
    """
    groups = _tie_groups(items)
    group_count = len(groups)
    group_start = [group[0] for group in groups]
    group_end = [group[-1] + 1 for group in groups]
    # Locked label for a whole tie group, when any member is locked.
    locked_group: dict[int, int] = {}
    for group_index, group in enumerate(groups):
        for item_index in group:
            label = locks.get(items[item_index].code)
            if label is not None:
                locked_group[group_index] = label
                break

    prefix_weight = [0.0]
    prefix_weighted = [0.0]
    prefix_sse = [0.0]
    for item in items:
        prefix_weight.append(prefix_weight[-1] + item.weight)
        prefix_weighted.append(prefix_weighted[-1] + item.weight * item.score)
        prefix_sse.append(prefix_sse[-1] + item.weight * item.score * item.score)

    def segment(group_lo: int, group_hi: int):
        return _segment_stats(
            items, prefix_weight, prefix_weighted, prefix_sse,
            group_start[group_lo], group_end[group_hi - 1],
        )

    # dp[k][g]: minimum SSE for the first g groups split into k non-empty bins.
    dp = [[inf] * (group_count + 1) for _ in range(MAX_BINS + 1)]
    previous = [[-1] * (group_count + 1) for _ in range(MAX_BINS + 1)]
    dp[0][0] = 0.0
    for k in range(1, MAX_BINS + 1):
        for g in range(k, group_count + 1):
            segment_label_locked = locked_group.get(g - 1)
            if segment_label_locked is not None and segment_label_locked != k:
                continue
            best, best_cut = inf, -1
            for cut in range(k - 1, g):
                if dp[k - 1][cut] == inf:
                    continue
                _, sse = segment(cut, g)
                candidate = dp[k - 1][cut] + sse
                if candidate < best:
                    best, best_cut = candidate, cut
            dp[k][g], previous[k][g] = best, best_cut

    upper = min(MAX_BINS, group_count)
    candidates = [k for k in range(1, upper + 1) if dp[k][group_count] != inf]
    used_labels = set(locked_group.values())
    feasible = [k for k in candidates if used_labels.issubset(range(1, k + 1))]
    if not feasible:
        raise InfeasibleBins("锁定档号在四档以内没有可行分档。")
    bin_count = min(feasible, key=lambda k: (dp[k][group_count], k))

    labels = [0] * len(items)
    group_hi = group_count
    k = bin_count
    while k > 0:
        group_lo = previous[k][group_hi]
        for group_index in range(group_lo, group_hi):
            for item_index in groups[group_index]:
                labels[item_index] = k
        group_hi = group_lo
        k -= 1

    bin_score: dict[int, float] = {}
    for label in range(1, bin_count + 1):
        member_groups = [gi for gi in range(group_count) if labels[groups[gi][0]] == label]
        mean, _ = segment(member_groups[0], member_groups[-1] + 1)
        bin_score[label] = mean
    total_sse = dp[bin_count][group_count]
    return bin_count, labels, bin_score, total_sse


def build_bin_plan(categories: list[CategoryScore], locks: dict[str, int] | None = None) -> BinPlan:
    """Freeze a binning for one category field under optional shift locks."""
    locks = dict(locks or {})
    items = tuple(sorted(categories, key=lambda item: item.score))
    if not items:
        raise ValueError("没有可分档的历史类别。")
    _check_locks(items, locks)
    bin_count, labels, bin_score, sse = _search(items, locks)
    label_by_code = {item.code: label for item, label in zip(items, labels)}
    return BinPlan(items, label_by_code, bin_score, bin_count, sse)
