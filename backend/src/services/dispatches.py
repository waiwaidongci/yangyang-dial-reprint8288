"""Issue review books to the print shift and retain category bin locks.

Two review books can be handled concurrently.  The first dispatch locks the
frozen bin numbers for every category appearing in its pending list; a later
dispatch in the same open shift re-bins under those locks and is only issued
when a feasible within-four-tier partition exists.  Retries never re-issue a
book, and downloads reuse the bin numbers and bin scores frozen at issue time.
"""

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from src.constants.workflow import RunStatus, ShiftStatus
from src.domain.binning import InfeasibleBins
from src.domain.encoding import fit_history
from src.domain.project import build_feature_plans
from src.domain.reports import bin_scheme_table, frozen_codebook, review_queue
from src.domain.settings import FEATURES, parse_settings
from src.models.review import Review
from src.models.run import Run
from src.models.shift import CategoryLock, Dispatch, Shift
from src.services.catalog import get_dataset
from src.utils.time import utc_stamp

SNAPSHOT_TABLE_KEYS = ("first_piece_queue", "frozen_codebook", "bin_scheme")


def _open_shift(session):
    shift = session.scalar(select(Shift).where(Shift.status == ShiftStatus.OPEN))
    if shift is None:
        raise LookupError("当前没有进行中的交班，请先开始交班。")
    return shift


def current_shift(session):
    shift = session.scalar(select(Shift).where(Shift.status == ShiftStatus.OPEN))
    if shift is None:
        return None
    locks = session.scalars(
        select(CategoryLock).where(CategoryLock.shift_id == shift.id).order_by(CategoryLock.id)
    ).all()
    return {
        "id": shift.id, "status": shift.status, "opened_at": shift.opened_at,
        "closed_at": shift.closed_at, "note": shift.note,
        "locks": [
            {"feature": lock.feature, "code": lock.code, "bin_no": lock.bin_no,
             "run_id": lock.run_id, "locked_at": lock.locked_at}
            for lock in locks
        ],
    }


def begin_shift(session, actor, note=""):
    if session.scalar(select(Shift).where(Shift.status == ShiftStatus.OPEN)) is not None:
        raise HTTPException(409, "已有进行中的交班，不能重复开始。")
    shift = Shift(status=ShiftStatus.OPEN, opened_by=actor.id, opened_at=utc_stamp(), note=note)
    session.add(shift)
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        raise HTTPException(409, "交班已由其他复核负责人开始，请刷新后重试。")
    return current_shift(session)


def close_shift(session, actor, note):
    shift = _open_shift(session)
    shift.status = ShiftStatus.CLOSED
    shift.closed_at = utc_stamp()
    if note:
        shift.note = note
    session.commit()
    return current_shift(session)


def _lock_map(session, shift_id) -> dict[str, dict[str, int]]:
    locks = session.scalars(select(CategoryLock).where(CategoryLock.shift_id == shift_id)).all()
    map_by_feature: dict[str, dict[str, int]] = {field: {} for field in FEATURES}
    for lock in locks:
        map_by_feature[lock.feature][lock.code] = lock.bin_no
    return map_by_feature


def _pending_codes(run) -> dict[str, set[str]]:
    queue = next(table for table in run.result["tables"] if table["key"] == "first_piece_queue")
    in_scope = {field: set() for field in FEATURES}
    for row in queue["rows"]:
        for field in FEATURES:
            in_scope[field].add(row[field])
    return in_scope


def _rebuild_snapshot(dataset, run, plans):
    train = [row for row in dataset.rows if row["split"] == "train"]
    history = fit_history(train)
    options = parse_settings(run.settings)
    pending = [
        history.transform(row, options["smoothing"])
        for row in sorted(dataset.rows, key=lambda item: item["id"])
        if row["split"] == "pending"
    ]
    queue, _ = review_queue(pending, options["review_threshold"], plans)
    rebuilt = {
        "first_piece_queue": queue,
        "frozen_codebook": frozen_codebook(history, options["smoothing"], plans),
        "bin_scheme": bin_scheme_table(plans),
    }
    return {key: rebuilt[key] for key in SNAPSHOT_TABLE_KEYS}


def dispatch_info(session, dispatch: Dispatch):
    return {
        "run_id": dispatch.run_id,
        "shift_id": dispatch.shift_id,
        "dispatched_at": dispatch.dispatched_at,
        "snapshot_tables": list(dispatch.snapshot["tables"]),
        "locks": dispatch.snapshot["locks"],
    }


def get_dispatch(session, run_id) -> Dispatch:
    dispatch = session.get(Dispatch, run_id)
    if dispatch is None:
        raise LookupError("该运行尚未发册，请先执行交班发册。")
    return dispatch


def dispatch_run(session, run_id, actor):
    run = session.get(Run, run_id)
    if run is None:
        raise LookupError("找不到运行")
    if run.status != RunStatus.COMPLETED:
        raise HTTPException(409, "仅计算成功的运行可以发册。")
    existing = session.get(Dispatch, run_id)
    if existing is not None:
        # Retries return the same book; a book is never issued twice.
        return dispatch_info(session, existing), False

    shift = _open_shift(session)
    locks = _lock_map(session, shift.id)
    in_scope = _pending_codes(run)

    # Categories locked earlier must still be present in this frozen history.
    dataset = get_dataset(session, run.dataset_id)
    history_rows = [row for row in dataset.rows if row["split"] == "train"]
    history = fit_history(history_rows)
    known = {field: {code for (f, code) in history.categories if f == field} for field in FEATURES}
    for field in FEATURES:
        missing = set(locks[field]) - known[field]
        if missing:
            raise HTTPException(409, f"同班锁定的 {field} 类别 {'、'.join(sorted(missing))} 在本册历史中未见，无法沿用档号。")

    weight = parse_settings(run.settings)["smoothing"]
    try:
        plans = build_feature_plans(history, weight, locks)
    except InfeasibleBins as error:
        raise HTTPException(409, str(error))

    stamp = utc_stamp()
    for field in FEATURES:
        plan = plans[field]
        for code in sorted(in_scope[field]):
            label = plan.label_of(code)
            if label is None:
                # Unseen category: nothing to lock until the print shift confirms it.
                continue
            if code not in locks[field]:
                session.add(CategoryLock(shift_id=shift.id, feature=field, code=code, bin_no=label,
                                         run_id=run.id, locked_at=stamp))
    # Bin numbers and bin scores frozen at issue time; downloads always reuse them.
    snapshot = {
        "tables": _rebuild_snapshot(dataset, run, plans),
        "locks": {
            field: {code: plan.label_by_code[code] for code in plan.label_by_code}
            for field, plan in plans.items()
        },
    }
    dispatch = Dispatch(run_id=run.id, shift_id=shift.id, dispatched_by=actor.id,
                        dispatched_at=stamp, snapshot=snapshot)
    session.add(dispatch)
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        raise HTTPException(409, "并发发册冲突，档号已被先发册锁定，请刷新后重试。")
    return dispatch_info(session, dispatch), True


def require_dispatch_before_review(session, run_id):
    if session.get(Review, run_id) is not None:
        return
    if session.get(Dispatch, run_id) is None:
        raise HTTPException(409, "请先完成交班发册，再登记复核结论。")
