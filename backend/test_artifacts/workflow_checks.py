"""Service-level checks using an in-memory fake ORM (no third-party packages).

The harness injects minimal stub modules for SQLAlchemy/Pydantic and mimics the
small ORM surface used by the services, so the shift/dispatch workflow can be
exercised in a plain Python 3.11 interpreter.

Run from the backend directory:

    PYTHONPATH=. python3 test_artifacts/workflow_checks.py -v
"""

import os
import sys
import threading
import types
import unittest
from collections import defaultdict

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "test_stubs"))


class FakeSelect:
    def __init__(self, *entities):
        self._fake_model = entities[0]
        self._fake_where = None
        self._fake_order = None

    def where(self, clause):
        self._fake_where = clause
        return self

    def order_by(self, key):
        if hasattr(key, "reverse"):  # stub _Order descriptor
            self._fake_order = lambda row: getattr(row, key.name)
            self._fake_reverse = key.reverse
        else:
            self._fake_order = lambda row: getattr(row, key.name)
            self._fake_reverse = False
        return self


class FakeIntegrityError(Exception):
    """Stand-in for sqlalchemy.exc.IntegrityError in the in-memory harness."""


def _install_stub_packages():
    if "sqlalchemy" in sys.modules:
        return

    sqlalchemy = types.ModuleType("sqlalchemy")
    sqlalchemy.select = lambda *entities: FakeSelect(*entities)
    sqlalchemy.IntegrityError = FakeIntegrityError
    sqlalchemy.String = sqlalchemy.Text = sqlalchemy.JSON = sqlalchemy.ForeignKey = \
        sqlalchemy.Index = type("SQLType", (), {"__call__": lambda self, *a, **k: None})()
    sqlalchemy.text = lambda statement: statement
    sqlalchemy.create_engine = lambda *a, **k: types.SimpleNamespace(dialect=types.SimpleNamespace(name="sqlite"))

    class _Event:
        def listens_for(self, *a, **k):
            return lambda func: func

    sqlalchemy.event = _Event()

    orm = types.ModuleType("sqlalchemy.orm")

    class _Mapped:
        def __class_getitem__(cls, item):
            return cls

    class _DeclarativeBase:
        def __init__(self, **kwargs):
            for key, value in kwargs.items():
                setattr(self, key, value)

    orm.Mapped = _Mapped
    orm.DeclarativeBase = _DeclarativeBase
    orm.sessionmaker = lambda *a, **k: None

    class Clause:
        def __init__(self, left, op=None, right=None):
            self.left, self.op, self.right = left, op, right

        def _column_name(self):
            return self.left.name if isinstance(self.left, Column) else self.left

        def evaluate(self, row):
            name = self._column_name()
            value = getattr(row, name)
            if self.op is None:
                return bool(value)
            if self.op == "in":
                return value in self.right
            return {"eq": value == self.right, "ne": value != self.right}[self.op]

        def __eq__(self, other):
            return Clause(self, "eq", other)

        def __ne__(self, other):
            return Clause(self, "ne", other)

    class Column(Clause):
        def __init__(self):
            super().__init__(self)
            self.name = None
            self.op = None

        def __set_name__(self, owner, name):
            self.name = name

        def in_(self, values):
            return Clause(self, "in", list(values))

        def desc(self):
            return _Order(self.name, reverse=True)

        def asc(self):
            return _Order(self.name, reverse=False)

    class _Order:
        def __init__(self, name, reverse):
            self.name, self.reverse = name, reverse

    orm.mapped_column = lambda *args, **kwargs: Column()
    orm.Clause = Clause
    orm.Column = Column

    exc = types.ModuleType("sqlalchemy.exc")
    exc.IntegrityError = FakeIntegrityError

    pydantic = types.ModuleType("pydantic")

    class BaseModel:
        def __init__(self, **kwargs):
            for key, value in kwargs.items():
                setattr(self, key, value)

    pydantic.BaseModel = BaseModel
    pydantic.Field = lambda *a, **k: None
    pydantic.ConfigDict = dict

    sys.modules.update({
        "sqlalchemy": sqlalchemy, "sqlalchemy.orm": orm, "sqlalchemy.exc": exc,
        "pydantic": pydantic,
    })


_install_stub_packages()

from src.constants.workflow import Decision, Role, RunStatus  # noqa: E402
from src.domain.fixtures import demo_rows  # noqa: E402
from src.services import dispatches, reviews, runs  # noqa: E402
from src.services.execution import calculate  # noqa: E402


class FakeStore:
    def __init__(self):
        self.tables = defaultdict(dict)
        self.counters = defaultdict(int)

    def reset(self):
        self.tables.clear()
        self.counters.clear()


STORE = FakeStore()


class FakeInstance:
    def __init__(self, model, **kwargs):
        self.__dict__["_fake_model_class"] = model
        for key, value in kwargs.items():
            self.__dict__[key] = value


class FakeSession:
    def get(self, model, primary_key):
        return STORE.tables[model.__tablename__].get(primary_key)

    def add(self, instance):
        model = type(instance)
        table = STORE.tables[model.__tablename__]
        pk = model.__primary_key__
        current = instance.__dict__.get(pk)
        if current is None:
            STORE.counters[model.__tablename__] += 1
            current = STORE.counters[model.__tablename__]
            setattr(instance, pk, current)
        if pk in table and table[pk] is not instance:
            raise FakeIntegrityError("duplicate primary key")
        table[current] = instance

    def scalar(self, statement):
        rows = _execute(statement)
        return rows[0] if rows else None

    def scalars(self, statement):
        return _FakeScalarResult(_execute(statement))

    def execute(self, statement):
        return None

    def commit(self):
        pass

    def rollback(self):
        pass


def _execute(statement):
    table = STORE.tables[statement._fake_model.__tablename__]
    rows = list(table.values())
    if statement._fake_where is not None:
        where = statement._fake_where
        rows = [row for row in rows if where.evaluate(row)]
    if statement._fake_order is not None:
        rows.sort(key=statement._fake_order, reverse=getattr(statement, "_fake_reverse", False))
    return rows


class _FakeScalarResult:
    def __init__(self, rows):
        self._rows = rows

    def all(self):
        return list(self._rows)

    def __iter__(self):
        return iter(self._rows)


def patch_orm():
    from src.models import shift as shift_models
    from src.models import run as run_models
    from src.models import review as review_models
    from src.models import dataset as dataset_models
    from src.models import account as account_models

    for model, pk in (
        (shift_models.Shift, "id"), (shift_models.CategoryLock, "id"),
        (shift_models.Dispatch, "run_id"), (run_models.Run, "id"),
        (review_models.Review, "run_id"), (dataset_models.Dataset, "id"),
        (account_models.Account, "id"),
    ):
        model.__primary_key__ = pk

    import src.services.dispatches as dispatch_service
    import src.services.reviews as review_service
    import src.services.runs as run_service
    import src.services.catalog as catalog_service
    dispatch_service.select = FakeSelect
    review_service.select = FakeSelect
    run_service.select = FakeSelect
    catalog_service.select = FakeSelect


class Actor:
    def __init__(self, actor_id, role):
        self.id = actor_id
        self.role = role


def make_run(run_id, settings=None, rows=None):
    rows = rows or demo_rows()
    settings = settings or {"smoothing": 8, "review_threshold": 0.5}
    result, error = calculate(rows, settings)
    assert error is None, error
    from src.models.dataset import Dataset
    from src.models.run import Run
    STORE.tables[Dataset.__tablename__][run_id] = FakeInstance(
        Dataset, id=run_id, name=f"dataset-{run_id}", rows=rows, checksum=f"sum-{run_id}", created_by=1)
    STORE.tables[Run.__tablename__][run_id] = FakeInstance(
        Run, id=run_id, label=f"run-{run_id}", dataset_id=run_id, created_by=2,
        created_at="2026-11-27T08:00:00Z", settings=settings, result=result,
        error=None, status=RunStatus.COMPLETED)
    return STORE.tables[Run.__tablename__][run_id]


class WorkflowChecks(unittest.TestCase):
    def setUp(self):
        STORE.reset()
        patch_orm()
        self.session = FakeSession()
        self.admin = Actor(1, Role.ADMIN)
        make_run(1)
        make_run(2)
        dispatches.begin_shift(self.session, self.admin)

    def test_dispatch_locks_bins_and_retry_does_not_reissue(self):
        info, created = dispatches.dispatch_run(self.session, 1, self.admin)
        self.assertTrue(created)
        self.assertEqual(sorted(info["snapshot_tables"]),
                         ["bin_scheme", "first_piece_queue", "frozen_codebook"])
        again, created_again = dispatches.dispatch_run(self.session, 1, self.admin)
        self.assertFalse(created_again)
        self.assertEqual(again["dispatched_at"], info["dispatched_at"])
        shift = dispatches.current_shift(self.session)
        locked_codes = {(item["feature"], item["code"]) for item in shift["locks"]}
        self.assertNotIn(("plate_code", "DP-N72"), locked_codes)
        self.assertNotIn(("ink_code", "INK-GRY"), locked_codes)
        self.assertIn(("plate_code", "DP-63"), locked_codes)

    def test_second_book_reuses_first_book_bin_numbers(self):
        dispatches.dispatch_run(self.session, 1, self.admin)
        info_2, created = dispatches.dispatch_run(self.session, 2, self.admin)
        self.assertTrue(created)
        shift = dispatches.current_shift(self.session)
        first_locks = [item for item in shift["locks"] if item["run_id"] == 1]
        self.assertTrue(first_locks)
        for item in first_locks:
            self.assertEqual(info_2["locks"][item["feature"]][item["code"]], item["bin_no"])

    def test_infeasible_lock_refuses_second_dispatch_without_changing_locks(self):
        from fastapi import HTTPException
        dispatches.dispatch_run(self.session, 1, self.admin)
        locks = self.session.scalars(FakeSelect(dispatches.CategoryLock))
        for lock in locks:
            if lock.feature == "plate_code" and lock.code == "DP-63":
                lock.bin_no = 1
        before = {(i.feature, i.code): i.bin_no
                  for i in self.session.scalars(FakeSelect(dispatches.CategoryLock))}
        with self.assertRaises(HTTPException) as context:
            dispatches.dispatch_run(self.session, 2, self.admin)
        self.assertEqual(context.exception.status_code, 409)
        after = {(i.feature, i.code): i.bin_no
                 for i in self.session.scalars(FakeSelect(dispatches.CategoryLock))}
        self.assertEqual(before, after)
        self.assertIsNone(self.session.get(dispatches.Dispatch, 2))

    def test_missing_locked_category_blocks_dispatch(self):
        from fastapi import HTTPException
        dispatches.dispatch_run(self.session, 1, self.admin)
        reduced = [row for row in demo_rows()
                   if not (row["split"] == "train" and row["plate_code"] == "DP-63")]
        make_run(3, rows=reduced)
        with self.assertRaises(HTTPException) as context:
            dispatches.dispatch_run(self.session, 3, self.admin)
        self.assertEqual(context.exception.status_code, 409)
        self.assertIn("DP-63", context.exception.detail)

    def test_review_requires_dispatch_and_happens_once(self):
        from fastapi import HTTPException
        payload = type("Payload", (), {"decision": Decision.APPROVED, "note": "同意发册结果"})()
        with self.assertRaises(HTTPException) as context:
            reviews.submit(self.session, 2, payload, self.admin)
        self.assertEqual(context.exception.status_code, 409)
        dispatches.dispatch_run(self.session, 2, self.admin)
        review = reviews.submit(self.session, 2, payload, self.admin)
        self.assertEqual(review["decision"], Decision.APPROVED)
        with self.assertRaises(HTTPException):
            reviews.submit(self.session, 2, payload, self.admin)

    def test_export_uses_snapshot_bins_after_approval(self):
        dispatches.dispatch_run(self.session, 1, self.admin)
        payload = type("Payload", (), {"decision": Decision.APPROVED, "note": "同意发册结果"})()
        reviews.submit(self.session, 1, payload, self.admin)
        run, _ = runs.get_run(self.session, 1, self.admin)
        snapshot_table = runs.export_table(self.session, 1, "first_piece_queue", self.admin)
        live_table = next(t for t in run.result["tables"] if t["key"] == "first_piece_queue")
        self.assertEqual(snapshot_table["rows"], live_table["rows"])
        dispatch = dispatches.get_dispatch(self.session, 1)
        self.assertIs(
            runs.export_table(self.session, 1, "bin_scheme", self.admin),
            dispatch.snapshot["tables"]["bin_scheme"],
        )
        comparison = runs.export_table(self.session, 1, "holdout_comparison", self.admin)
        self.assertEqual(comparison["key"], "holdout_comparison")

    def test_export_before_approval_is_refused(self):
        from fastapi import HTTPException
        dispatches.dispatch_run(self.session, 1, self.admin)
        with self.assertRaises(HTTPException):
            runs.export_table(self.session, 1, "first_piece_queue", self.admin)

    def test_shift_close_then_dispatch_is_refused_and_new_shift_drops_locks(self):
        from fastapi import HTTPException
        dispatches.dispatch_run(self.session, 1, self.admin)
        dispatches.close_shift(self.session, self.admin, "交班完成")
        # No open shift: the service raises LookupError, mapped to HTTP 404 by the app.
        with self.assertRaises(LookupError):
            dispatches.dispatch_run(self.session, 2, self.admin)
        dispatches.begin_shift(self.session, self.admin)
        info, _ = dispatches.dispatch_run(self.session, 2, self.admin)
        self.assertEqual(info["shift_id"], 2)
        shift = dispatches.current_shift(self.session)
        self.assertTrue(all(lock["run_id"] == 2 for lock in shift["locks"]))

    def test_concurrent_dispatches_serialize_locks(self):
        errors = []

        def worker(run_id):
            try:
                dispatches.dispatch_run(FakeSession(), run_id, self.admin)
            except Exception as exc:  # pragma: no cover - failure path
                errors.append(exc)

        threads = [threading.Thread(target=worker, args=(run_id,)) for run_id in (1, 2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertFalse(errors, errors)
        locks = dispatches.current_shift(self.session)["locks"]
        keys = [(item["feature"], item["code"]) for item in locks]
        self.assertEqual(len(keys), len(set(keys)))
        run_one = {key: item["bin_no"] for key, item in zip(keys, locks) if item["run_id"] == 1}
        run_two = {key: item["bin_no"] for key, item in zip(keys, locks) if item["run_id"] == 2}
        for key, bin_no in run_one.items():
            if key in run_two:
                self.assertEqual(run_two[key], bin_no)


if __name__ == "__main__":
    unittest.main(verbosity=2)
