from pydantic import BaseModel, ConfigDict, Field


class ShiftOpen(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    note: str = Field(default='', max_length=1000)


class ShiftClose(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    note: str = Field(default='', max_length=1000)


class LockInfo(BaseModel):
    feature: str
    code: str
    bin_no: int
    run_id: int
    locked_at: str


class ShiftInfo(BaseModel):
    id: int
    status: str
    opened_at: str
    closed_at: str | None
    note: str
    locks: list[LockInfo]


class DispatchInfo(BaseModel):
    run_id: int
    shift_id: int
    dispatched_at: str
    snapshot_tables: list[str]
    locks: dict[str, dict[str, int]]
