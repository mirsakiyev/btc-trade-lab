"""Single-writer SQLite journal for one offline account."""

import sqlite3
from collections.abc import Callable
from decimal import Decimal, localcontext
from pathlib import Path
from threading import Lock
from typing import Literal, NamedTuple, Self

from .account import Account, _Record
from .events import Event, Fill, Funding, OrderRejection
from .money import ARITHMETIC, Number

_FORMAT = "btclab.ledger"
_VERSION = 1
_SCHEMA = (
    """CREATE TABLE metadata (
        id INTEGER PRIMARY KEY CHECK (id = 1),
        format TEXT NOT NULL, schema_version INTEGER NOT NULL, opening_cash TEXT NOT NULL
    ) STRICT""",
    """CREATE TABLE events (
        seq INTEGER PRIMARY KEY, event_id TEXT UNIQUE NOT NULL, kind TEXT NOT NULL,
        side TEXT, quantity TEXT, price TEXT, fee_rate TEXT, role TEXT, intent TEXT,
        amount TEXT, reason TEXT
    ) STRICT""",
    """CREATE TABLE checkpoint (
        id INTEGER PRIMARY KEY CHECK (id = 1),
        seq INTEGER NOT NULL, event_id TEXT, cash TEXT NOT NULL, position TEXT NOT NULL,
        fees TEXT NOT NULL, funding TEXT NOT NULL, gross_realized_pnl TEXT NOT NULL
    ) STRICT""",
)

_Hook = Callable[[str], None]


class JournalError(Exception):
    """The journal cannot be used safely."""


class WriterBusyError(JournalError):
    """Another connection holds the journal lock."""


class Checkpoint(NamedTuple):
    """Committed prefix. Sequence zero has no event ID."""

    seq: int
    event_id: str | None
    cash: Decimal
    position: Decimal
    fees: Decimal
    funding: Decimal
    gross_realized_pnl: Decimal


def _stored(*values) -> tuple:
    # Decimal's spelling of the exponent depends on the context's capitals.
    with localcontext(ARITHMETIC):
        return tuple(str(v) if isinstance(v, Decimal) else v for v in values)


def _event_row(seq: int, record: _Record) -> tuple:
    if record.kind is Fill:
        return _stored(seq, record.event_id, "fill", *record.values, None, None)
    no_fill = (None,) * 6
    if record.kind is Funding:
        return _stored(seq, record.event_id, "funding", *no_fill, *record.values, None)
    if record.kind is OrderRejection:
        return _stored(seq, record.event_id, "rejection", *no_fill, None, *record.values)
    raise TypeError("unsupported event kind")


def _decode(row: tuple) -> Event:
    _, event_id, kind, side, quantity, price, rate, role, intent, amount, reason = row
    if kind == "fill":
        return Fill(event_id, side, quantity, price, rate, role, intent)
    if kind == "funding":
        return Funding(event_id, amount)
    if kind == "rejection":
        return OrderRejection(event_id, reason)
    raise ValueError("unknown event kind")


def _summary(account: Account, seq: int, event_id: str | None) -> Checkpoint:
    return Checkpoint(
        seq, event_id, account.cash, account.position,
        account.fees, account.funding, account.gross_realized_pnl,
    )


def _verify_checkpoint(db: sqlite3.Connection, expected: tuple) -> None:
    if db.execute("SELECT * FROM checkpoint").fetchall() != [(1, *expected)]:
        raise JournalError("checkpoint does not match account")


def _initialize(db: sqlite3.Connection, account: Account) -> Checkpoint:
    for statement in _SCHEMA:
        db.execute(statement)
    metadata = _stored(_FORMAT, _VERSION, account.opening_cash)
    checkpoint = _summary(account, 0, None)
    summary = _stored(*checkpoint)
    db.execute("INSERT INTO metadata VALUES (1, ?, ?, ?)", metadata)
    db.execute("INSERT INTO checkpoint VALUES (1, ?, ?, ?, ?, ?, ?, ?)", summary)
    if db.execute("SELECT * FROM metadata").fetchall() != [(1, *metadata)]:
        raise JournalError("stored metadata differs from initial values")
    _verify_checkpoint(db, summary)
    return checkpoint


def _replay(db: sqlite3.Connection) -> tuple[Account, Checkpoint]:
    # Check the complete versioned DDL, including constraints and absence of
    # extra triggers that could change an event or checkpoint during a write.
    schema = db.execute("SELECT sql FROM sqlite_schema WHERE sql IS NOT NULL")
    if {sql for sql, in schema} != set(_SCHEMA):
        raise JournalError("foreign or damaged journal schema")
    if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
        raise JournalError("journal failed SQLite integrity check")

    metadata = db.execute("SELECT * FROM metadata").fetchall()
    if len(metadata) != 1 or metadata[0][:2] != (1, _FORMAT):
        raise JournalError("missing or invalid journal metadata")
    _, _, version, opening = metadata[0]
    if version != _VERSION:
        raise JournalError(f"unsupported journal schema version {version}")
    try:
        account = Account(opening)
    except (ValueError, TypeError, ArithmeticError) as exc:
        raise JournalError("invalid opening cash") from exc
    if _stored(account.opening_cash) != (opening,):
        raise JournalError("invalid opening cash encoding")

    seq, event_id = 0, None
    for row in db.execute("SELECT * FROM events ORDER BY seq"):
        seq += 1
        if row[0] != seq:
            raise JournalError(f"event sequence gap at {seq}")
        try:
            staged = account._stage(_decode(row))
        except (ValueError, TypeError, ArithmeticError) as exc:
            raise JournalError(f"invalid event at sequence {seq}") from exc
        # Also reject stray fields, duplicate IDs and noncanonical decimal text.
        if staged is None or _event_row(seq, staged.record) != row:
            raise JournalError(f"inconsistent event at sequence {seq}")
        account._publish(staged)
        event_id = staged.record.event_id

    # Derived totals and residual positions can exceed the input bounds.
    # Compare their exact text directly with the replayed values.
    checkpoint = _summary(account, seq, event_id)
    _verify_checkpoint(db, _stored(*checkpoint))
    return account, checkpoint


def _connect(
    path: Path, new: Account | None = None,
) -> tuple[sqlite3.Connection, Account, Checkpoint]:
    path.stat()  # Distinguish a missing file. mode=rw also prevents implicit creation.
    try:
        db = sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, timeout=0, isolation_level=None)
        try:
            # Acquire immediately and retain the file lock between transactions.
            if db.execute("PRAGMA locking_mode=EXCLUSIVE").fetchone() != ("exclusive",):
                raise JournalError("exclusive SQLite locking is unavailable")
            db.execute("PRAGMA synchronous=FULL")
            db.execute("BEGIN EXCLUSIVE")
            if db.execute("PRAGMA journal_mode").fetchone() != ("delete",):
                raise JournalError("expected SQLite rollback journal mode")
            if new is None:
                account, checkpoint = _replay(db)
            else:
                account = new
                checkpoint = _initialize(db, account)
            db.commit()
            return db, account, checkpoint
        except BaseException:
            db.close()
            raise
    except sqlite3.Error as exc:
        if getattr(exc, "sqlite_errorcode", None) in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            raise WriterBusyError("journal already locked by another writer") from exc
        raise JournalError(f"cannot read or initialize SQLite journal: {exc}") from exc


class Journal:
    """Use create or open, then apply events and close (or use a with block).

    The optional _test_hook is for fault injection only. It receives
    'before_write', 'before_commit' (both writes done), and 'after_commit'
    (before publication and acknowledgment). Reentrant apply calls are refused.
    By default no hook runs.
    """

    def __init__(
        self, path: Path, db: sqlite3.Connection, account: Account,
        checkpoint: Checkpoint, hook: _Hook | None,
    ):
        self._path = path
        self._db: sqlite3.Connection | None = db
        self._account = account
        self._checkpoint = checkpoint
        self._test_hook = hook
        self._applying = Lock()

    def __copy__(self):
        raise TypeError("a journal writer cannot be copied")

    def __deepcopy__(self, memo):
        raise TypeError("a journal writer cannot be copied")

    @classmethod
    def create(
        cls, path: str | Path, opening_cash: Number, *, _test_hook: _Hook | None = None,
    ) -> Self:
        account = Account(opening_cash)
        path = Path(path).absolute()
        with path.open("xb"):
            pass
        return cls(path, *_connect(path, account), _test_hook)

    @classmethod
    def open(cls, path: str | Path, *, _test_hook: _Hook | None = None) -> Self:
        path = Path(path).absolute()
        return cls(path, *_connect(path), _test_hook)

    def __enter__(self) -> Self:
        self._ensure_open()
        return self

    def __exit__(self, exc_type, exc, traceback) -> None:
        self.close()

    def close(self) -> None:
        db = self._db
        self._db = None
        if db is not None:
            db.close()

    def _ensure_open(self) -> sqlite3.Connection:
        if self._db is None:
            raise JournalError("journal is closed")
        return self._db

    def _boundary(self, name: str) -> None:
        if self._test_hook is not None:
            self._test_hook(name)

    def apply(self, event: Event) -> Literal["accepted", "duplicate"]:
        # A nested call must never enter the outer transaction's error handlers.
        if not self._applying.acquire(blocking=False):
            raise JournalError("reentrant journal apply")
        try:
            return self._apply(event)
        finally:
            self._applying.release()

    def _apply(self, event: Event) -> Literal["accepted", "duplicate"]:
        db = self._ensure_open()
        staged = self._account._stage(event)
        if staged is None:
            return "duplicate"
        seq = self._checkpoint.seq + 1
        checkpoint = Checkpoint(
            seq, staged.record.event_id, staged.cash, staged.position.quantity,
            staged.fees, staged.funding, staged.gross,
        )

        row = _event_row(seq, staged.record)
        summary = _stored(*checkpoint)
        try:
            self._boundary("before_write")
            db.execute("BEGIN IMMEDIATE")
            db.execute("INSERT INTO events VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", row)
            updated = db.execute(
                """UPDATE checkpoint SET seq=?, event_id=?, cash=?, position=?,
                   fees=?, funding=?, gross_realized_pnl=? WHERE id=1""",
                summary,
            )
            if updated.rowcount != 1:
                raise JournalError("missing checkpoint during write")
            self._boundary("before_commit")
            # Process-wide SQLite adapters can silently change bound values.
            # Compare both complete rows after all writes, before committing.
            if db.execute("SELECT * FROM events WHERE seq=?", (seq,)).fetchone() != row:
                raise JournalError("stored event differs from staged values")
            _verify_checkpoint(db, summary)
        except BaseException:
            try:
                if db.in_transaction:
                    db.rollback()
            except BaseException:
                self.close()
                raise
            raise

        try:
            db.commit()
            self._boundary("after_commit")
            self._account._publish(staged)
            self._checkpoint = checkpoint
        except BaseException as exc:
            # Closing rolls back any still-pending transaction. Never use a
            # possibly stale cache. If reopening fails, this handle stays closed.
            self.close()
            recovered, account, checkpoint = _connect(self._path)
            self._account = account
            self._checkpoint = checkpoint
            self._db = recovered
            if not isinstance(exc, Exception):
                raise
            stored = recovered.execute("SELECT * FROM events WHERE seq=?", (seq,)).fetchone()
            if stored != row:
                raise
        return "accepted"

    @property
    def checkpoint(self) -> Checkpoint:
        self._ensure_open()
        return self._checkpoint

    @property
    def events(self) -> tuple[Event, ...]:
        self._ensure_open()
        return self._account.events

    @property
    def opening_cash(self) -> Decimal:
        self._ensure_open()
        return self._account.opening_cash

    @property
    def average_entry(self) -> Decimal | None:
        self._ensure_open()
        return self._account.average_entry

    def equity(self, mark: Number) -> Decimal:
        self._ensure_open()
        return self._account.equity(mark)
