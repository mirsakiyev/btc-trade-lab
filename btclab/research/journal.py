"""Single-writer recovery by replay of a numbered stream of research calls."""

import json
import sqlite3
from contextlib import contextmanager
from dataclasses import fields, is_dataclass, replace
from decimal import Decimal, localcontext
from hashlib import sha256
from itertools import islice
from pathlib import Path
from types import MappingProxyType
from typing import NamedTuple

from btclab.ledger import Account, JournalError, WriterBusyError
from btclab.ledger.journal import _event_row, _stored
from btclab.ledger.money import ARITHMETIC

from .records import (
    Backfill, CloseRequest, Config, ConflictError, GapEnd, GapStart, Levels, Mark, MinuteBar,
    PreTrade, Quote, ResearchError, Settlement, Signal, Trade, millis, require,
)
from .run import ResearchRun, _record


class ContinuityError(ResearchError):
    """The caller has not confirmed the committed prefix."""


class Operation(NamedTuple):
    seq: int
    call: str
    value: object
    result: str


def _fingerprint():
    root = Path(__file__).resolve().parents[1]
    digest = sha256()
    for pattern in ("ledger/**/*.py", "research/**/*.py", "pretrade.py", "sizing.py", "margin.py"):
        for path in sorted(root.glob(pattern), key=Path.as_posix):
            digest.update(path.relative_to(root).as_posix().encode() + b"\0")
            digest.update(path.read_text(encoding="utf-8").encode() + b"\0")
    return digest.hexdigest()


_ENGINE_VERSION = _fingerprint()
_FORMAT = "btclab.research"
_VERSION = 1
_SCHEMA = (
    """CREATE TABLE metadata (
        id INTEGER PRIMARY KEY CHECK(id=1), format TEXT NOT NULL, schema_version INTEGER NOT NULL,
        engine_version TEXT NOT NULL, run_id TEXT NOT NULL, opening_cash TEXT NOT NULL, config TEXT NOT NULL
    ) STRICT""",
    """CREATE TABLE operations (
        seq INTEGER PRIMARY KEY, call TEXT NOT NULL, value TEXT NOT NULL, result TEXT NOT NULL
    ) STRICT""",
    """CREATE TABLE events (
        seq INTEGER PRIMARY KEY, event_id TEXT UNIQUE NOT NULL, kind TEXT NOT NULL,
        side TEXT, quantity TEXT, price TEXT, fee_rate TEXT, role TEXT, intent TEXT,
        amount TEXT, reason TEXT, operation_seq INTEGER NOT NULL
    ) STRICT""",
    """CREATE TABLE checkpoint (
        id INTEGER PRIMARY KEY CHECK(id=1), seq INTEGER NOT NULL, clock INTEGER, status TEXT NOT NULL,
        event_count INTEGER NOT NULL, cash TEXT NOT NULL, position TEXT NOT NULL, fees TEXT NOT NULL,
        funding TEXT NOT NULL, gross_realized_pnl TEXT NOT NULL, stop TEXT, target TEXT,
        pending_reason TEXT, eligible_at INTEGER, digest TEXT NOT NULL
    ) STRICT""",
)
_INPUTS = {t.__name__: t for t in (Config, Levels, PreTrade, MinuteBar, Signal, CloseRequest, Quote, Mark,
                                    Trade, Settlement, GapStart, GapEnd, Backfill)}


def _check_inputs(*values):
    # Surrogates can merge in JSON or fail later when a deferred source ID
    # becomes a ledger event ID in SQLite TEXT.
    try:
        for value in values:
            if type(value) is str:
                value.encode("utf-8")
            elif type(value) is int:
                require(-(2**60) <= value <= 2**60, "integer outside run input range")
    except UnicodeEncodeError as exc:
        raise ResearchError("invalid Unicode in run input") from exc


def _encode(value):
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, type):  # Event kind in the account's private history.
        return value.__name__
    if is_dataclass(value):
        data = {f.name: getattr(value, f.name) for f in fields(value)}
        _check_inputs(*data.values())
        return {"type": type(value).__name__, **data}
    if isinstance(value, frozenset):
        return sorted(value, key=_dump)
    if isinstance(value, MappingProxyType):
        return dict(value)
    if isinstance(value, Account):
        return vars(value)  # Includes the unrounded cost basis.
    raise TypeError(f"unsupported journal value {type(value).__name__}")


def _dump(value):
    _check_inputs(value)  # JSON encodes a clock call without invoking _encode.
    with localcontext(ARITHMETIC):
        return json.dumps(value, default=_encode, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _construct(data):
    return _INPUTS[data.pop("type")](**data)


def _load(raw):
    value = json.loads(raw, object_hook=_construct)
    require(_dump(value) == raw, "noncanonical input")
    return value


def _operation(row):
    seq, call, raw, result = row
    require(call in ("process", "advance", "conclude"), "unknown call")
    return Operation(seq, call, _load(raw), result)


def _same(left, right):
    if type(left) is Backfill and type(right) is Backfill:
        return (left.source_id == right.source_id and left.contract == right.contract
                and frozenset(left.bars) == frozenset(right.bars))
    return left == right


def _metadata(s):
    _check_inputs(s.run_id)
    return _stored(1, _FORMAT, _VERSION, _ENGINE_VERSION, s.run_id, s.account.opening_cash, _dump(s.cfg))


def _new_events(s, count, seq):
    records = islice(s.account._events.values(), count, None)
    return [(*_event_row(i, record), seq) for i, record in enumerate(records, count+1)]


def _checkpoint(s, ops):
    a, p = s.account, s.pending
    levels = s.levels if a.position else None
    digest = sha256(_dump((ops, vars(s))).encode("ascii")).hexdigest()
    return _stored(1, len(ops), s.clock, s.status, len(a._events), a.cash, a.position, a.fees,
                   a.funding, a.gross_realized_pnl, levels and levels.stop, levels and levels.target,
                   p and p.reason, p and p.eligible_at, digest)


def _verify(db, s, ops, events, checkpoint):
    # Dictionary order is lost in the digest. Check the final history as
    # well as the events attributed to each operation as it was staged.
    history = [_event_row(i, r) for i, r in enumerate(s.account._events.values(), 1)]
    if history != [row[:-1] for row in events]:
        raise JournalError("inconsistent account history")
    # Check complete rows after all writes, including any SQLite adapter effects.
    for table, expected in (("metadata", [_metadata(s)]), ("operations", ops),
                            ("events", events), ("checkpoint", [checkpoint])):
        if db.execute(f"SELECT * FROM {table} ORDER BY 1").fetchall() != expected:
            raise JournalError(f"inconsistent run journal {table}")


def _versions(db):
    row = db.execute("SELECT format, schema_version FROM metadata").fetchone()
    if not row or row[0] != _FORMAT:
        raise JournalError("missing or foreign run metadata")
    if row[1] != _VERSION:
        raise JournalError("unsupported run schema version")
    if db.execute("SELECT engine_version FROM metadata").fetchone() != (_ENGINE_VERSION,):
        raise JournalError("different engine version")


def _replay(db):
    # A traceback retaining an unfinished cursor can outlive db.close() and
    # keep its file locked. Finish each query before iterating in Python.
    schema = db.execute("SELECT sql FROM sqlite_schema WHERE sql IS NOT NULL").fetchall()
    if {sql for sql, in schema} != set(_SCHEMA):
        raise JournalError("foreign or damaged run journal schema")
    _versions(db)
    if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
        raise JournalError("run journal failed SQLite integrity check")
    ops = db.execute("SELECT * FROM operations ORDER BY seq").fetchall()
    events = []
    where = "metadata"
    try:
        _, _, _, _, run_id, cash, config = db.execute("SELECT * FROM metadata").fetchone()
        run = ResearchRun(run_id, _load(config), cash)
        with run._call():
            for seq, row in enumerate(ops, 1):
                where = f"operation {seq}"
                op = _operation(row)
                require(op.seq == seq, "operation sequence gap")
                run._state, result = run._stage(op.call, op.value)
                require(result == op.result, "different operation result")
                events.extend(_new_events(run._state, len(events), seq))
    except (ValueError, KeyError, TypeError, ArithmeticError, RecursionError) as exc:
        raise JournalError(f"invalid {where}: {exc}") from exc
    _verify(db, run._state, ops, events, _checkpoint(run._state, ops))
    return run, ops, events


@contextmanager
def _file_errors():
    try:
        yield
    except (sqlite3.Error, OSError, UnicodeError, OverflowError) as exc:
        if getattr(exc, "sqlite_errorcode", None) in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            raise WriterBusyError("run journal already locked by another writer") from exc
        raise JournalError(f"run journal file error: {exc}") from exc


@_file_errors()
def _connect(path, new=None):
    uri = path.as_uri()
    db = None
    try:
        if new is None:
            path.stat()
            # A normal SQLite read can undo a hot transaction. Probe only the
            # pinned versions without recovery, then check again under the lock.
            db = sqlite3.connect(uri + "?mode=ro&immutable=1", uri=True)
            _versions(db)
            db.close()
        else:
            metadata = _metadata(new._state)
            with path.open("xb"):
                pass
        # An authorizer can compile BEGIN into a no-op. Do not reuse that
        # prepared statement on a corrected retry.
        db = sqlite3.connect(uri + "?mode=rw", uri=True, timeout=0, isolation_level=None,
                             cached_statements=0)
        if db.execute("PRAGMA locking_mode=EXCLUSIVE").fetchone() != ("exclusive",):
            raise JournalError("exclusive SQLite locking is unavailable")
        db.execute("PRAGMA synchronous=FULL")
        _begin(db, "BEGIN EXCLUSIVE")
        if db.execute("PRAGMA journal_mode").fetchone() != ("delete",):
            raise JournalError("expected SQLite rollback journal mode")
        if new is None:
            run, ops, events = _replay(db)
        else:
            run, ops, events = new, [], []
            for statement in _SCHEMA:
                db.execute(statement)
            checkpoint = _checkpoint(run._state, ops)
            db.execute("INSERT INTO metadata VALUES (?,?,?,?,?,?,?)", metadata)
            db.execute("INSERT INTO checkpoint VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", checkpoint)
            _verify(db, run._state, ops, events, checkpoint)
        _finish(db)
        return db, run, ops, events
    except BaseException:
        if db is not None:
            db.close()
        raise


def _begin(db, statement):
    db.execute(statement)
    if not db.in_transaction:
        raise JournalError("SQLite did not start the transaction")


def _finish(db):
    db.commit()
    if db.in_transaction:
        raise JournalError("SQLite did not finish the transaction")


class RunJournal:
    """Create a run or open it paused. Only numbered calls reach the test boundaries."""

    def __init__(self, path, new, hook):
        self._path, self._test_hook = Path(path).absolute(), hook
        self._paused = new is None
        self._db, self._run, self._ops, self._events = _connect(self._path, new)

    @classmethod
    def create(cls, path, run_id, config, opening_cash, *, _test_hook=None):
        _check_inputs(opening_cash)
        return cls(path, ResearchRun(run_id, config, opening_cash), _test_hook)

    @classmethod
    def open(cls, path, *, _test_hook=None):
        return cls(path, None, _test_hook)

    def __copy__(self):
        raise TypeError("a run journal cannot be copied")

    def __deepcopy__(self, memo):
        raise TypeError("a run journal cannot be copied")

    def __enter__(self):
        self._live()
        return self

    def __exit__(self, *exc):
        self.close()

    def close(self):
        with self._run._call(), _file_errors():
            db = self._db
            if db is not None:
                try:
                    self._db = None
                    db.close()
                except BaseException:
                    # An interrupt can land between invalidation and close.
                    if self._db is None:
                        db.close()
                    raise

    def _live(self):
        if self._db is None:
            raise JournalError("run journal is closed")
        return self._run

    status = property(lambda self: self._live().status)
    clock = property(lambda self: self._live().clock)
    account = property(lambda self: self._live().account)
    cash = property(lambda self: self._live().cash)
    position = property(lambda self: self._live().position)
    protection = property(lambda self: self._live().protection)
    pending_exit = property(lambda self: self._live().pending_exit)
    trace = property(lambda self: self._live().trace)
    run_id = property(lambda self: self._live()._state.run_id)
    config = property(lambda self: replace(self._live()._state.cfg))
    opening_cash = property(lambda self: self._live()._state.account.opening_cash)

    @property
    def engine_version(self):
        self._live()
        return _ENGINE_VERSION

    @property
    def paused(self):
        self._live()
        return self._paused

    @property
    def sequence(self):
        self._live()
        return len(self._ops)

    @property
    def last_operation(self):
        return _operation(self._ops[-1]) if self.sequence else None

    def resume(self, seq):
        with self._live()._call():
            if type(seq) is not int or seq != self.sequence:
                raise ContinuityError("resume requires the last committed sequence")
            self._paused = False

    def process(self, seq, record):
        return self._apply(seq, "process", record)

    def advance(self, seq, at):
        return self._apply(seq, "advance", at)

    def conclude(self, seq, at):
        return self._apply(seq, "conclude", at)

    def _apply(self, seq, call, value):
        with self._live()._call():
            require(type(seq) is int and 0 < seq <= self.sequence + 1, "invalid operation sequence")
            if seq > self.sequence and self._paused:
                raise ContinuityError("resume before sending new calls")
            if call == "process":
                value = _record(value)
            else:
                millis(value)
            raw = _dump(value)
            if seq <= self.sequence:
                old = _operation(self._ops[seq-1])
                if call != old.call or not _same(old.value, value):
                    raise ConflictError("operation has different content")
                return "duplicate"

            state, result = self._run._stage(call, _load(raw))
            row = (seq, call, raw, result)
            ops = self._ops + [row]
            events = self._events + _new_events(state, len(self._events), seq)
            with _file_errors():
                self._commit(state, ops, events)
            return result

    def _boundary(self, db, name):
        if self._test_hook is not None:
            # The hook can inspect the old state. _call still bars mutations.
            try:
                self._db = db
                self._test_hook(name)
            finally:
                self._db = None

    def _commit(self, state, ops, events):
        checkpoint = _checkpoint(state, ops)
        # Keep ownership in the calling frame, even across interrupts at
        # the handler boundaries in _write. The same guard owns any reload.
        db = self._db
        try:
            self._db = None
            error = self._write(db, state, ops, events, checkpoint)
            if error is None:
                self._db = db
                return
            db.close()
            db, run, stored, history = _connect(self._path)
            # Another writer could have intervened while the lock was released.
            if _metadata(run._state) != _metadata(state) or stored not in (ops, ops[:-1]):
                raise JournalError("run changed during commit recovery") from error
            self._run._state, self._ops, self._events = run._state, stored, history
            self._db = db
            if not isinstance(error, Exception) or stored != ops:
                raise error
        finally:
            if self._db is None:
                db.close()

    def _write(self, db, state, ops, events, checkpoint):
        """Raise on a failed write. Return an uncertain commit error for reload."""
        try:
            self._boundary(db, "before_write")
            _begin(db, "BEGIN IMMEDIATE")
            db.execute("INSERT INTO operations VALUES (?,?,?,?)", ops[-1])
            db.executemany("INSERT INTO events VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", events[len(self._events):])
            db.execute("""UPDATE checkpoint SET seq=?, clock=?, status=?, event_count=?, cash=?,
                          position=?, fees=?, funding=?, gross_realized_pnl=?, stop=?, target=?,
                          pending_reason=?, eligible_at=?, digest=? WHERE id=1""", checkpoint[1:])
            self._boundary(db, "before_commit")
            _verify(db, state, ops, events, checkpoint)
        except BaseException:
            self._db = None
            if db.in_transaction:
                db.rollback()
            if not db.in_transaction:
                self._db = db
            raise

        try:
            _finish(db)
            self._boundary(db, "after_commit")
            self._run._state, self._ops, self._events = state, ops, events
        except BaseException as exc:
            self._db = None
            return exc
