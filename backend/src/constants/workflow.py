from enum import StrEnum


class Role(StrEnum):
    ADMIN = 'admin'
    ANALYST = 'analyst'
    VIEWER = 'viewer'


class RunStatus(StrEnum):
    COMPLETED = 'completed'
    FAILED = 'failed'


class ShiftStatus(StrEnum):
    OPEN = 'open'
    CLOSED = 'closed'


class Decision(StrEnum):
    APPROVED = 'approved'
    REJECTED = 'rejected'
