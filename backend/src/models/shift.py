from sqlalchemy import JSON, ForeignKey, Index, String, Text, text
from sqlalchemy.orm import Mapped, mapped_column

from src.config.database import Base


class Shift(Base):
    """A hand-over window. Only one shift stays open; locks survive until close."""

    __tablename__ = 'shifts'
    __table_args__ = (
        Index('ux_shift_open', 'status', unique=True, sqlite_where=text("status = 'open'")),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    status: Mapped[str] = mapped_column(String(16), index=True)
    opened_by: Mapped[int] = mapped_column(ForeignKey('accounts.id'))
    opened_at: Mapped[str] = mapped_column(String(32))
    closed_at: Mapped[str | None] = mapped_column(String(32), nullable=True)
    note: Mapped[str] = mapped_column(Text, default='')


class CategoryLock(Base):
    """Bin numbers retained for categories dispatched earlier in the shift."""

    __tablename__ = 'category_locks'
    __table_args__ = (
        Index('ux_shift_feature_code', 'shift_id', 'feature', 'code', unique=True),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    shift_id: Mapped[int] = mapped_column(ForeignKey('shifts.id'), index=True)
    feature: Mapped[str] = mapped_column(String(32), index=True)
    code: Mapped[str] = mapped_column(String(64), index=True)
    bin_no: Mapped[int] = mapped_column()
    run_id: Mapped[int] = mapped_column(ForeignKey('analysis_runs.id'))
    locked_at: Mapped[str] = mapped_column(String(32))


class Dispatch(Base):
    """A review book handed to the print shift; snapshots frozen bins at issue."""

    __tablename__ = 'dispatches'

    run_id: Mapped[int] = mapped_column(ForeignKey('analysis_runs.id'), primary_key=True)
    shift_id: Mapped[int] = mapped_column(ForeignKey('shifts.id'), index=True)
    dispatched_by: Mapped[int] = mapped_column(ForeignKey('accounts.id'))
    dispatched_at: Mapped[str] = mapped_column(String(32))
    snapshot: Mapped[dict] = mapped_column(JSON)
