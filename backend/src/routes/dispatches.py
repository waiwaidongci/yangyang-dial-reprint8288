from fastapi import APIRouter

from src.controllers.dependencies import Admin, Db
from src.schemas.dispatches import DispatchInfo, ShiftClose, ShiftInfo, ShiftOpen
from src.services import dispatches

router = APIRouter(prefix='/shifts')


@router.get('/current', response_model=ShiftInfo | None)
def current(session: Db, actor: Admin):
    return dispatches.current_shift(session)


@router.post('/begin', response_model=ShiftInfo, status_code=201)
def begin(payload: ShiftOpen, session: Db, actor: Admin):
    return dispatches.begin_shift(session, actor, payload.note)


@router.post('/close', response_model=ShiftInfo)
def close(payload: ShiftClose, session: Db, actor: Admin):
    return dispatches.close_shift(session, actor, payload.note)


@router.post('/runs/{run_id}/dispatch', response_model=DispatchInfo, status_code=201)
def dispatch(run_id: int, session: Db, actor: Admin):
    info, _ = dispatches.dispatch_run(session, run_id, actor)
    return info
