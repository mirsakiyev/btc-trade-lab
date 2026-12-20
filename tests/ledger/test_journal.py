"""SQLite persistence, replay, and in-process failure cases."""

import copy
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import closing
from dataclasses import replace
from decimal import Decimal, localcontext
from functools import partial
from pathlib import Path
from textwrap import dedent
from unittest.mock import patch

from btclab.ledger import (
    Account, Checkpoint, Fill, Funding, Journal, JournalError, OrderRejection, WriterBusyError,
)
from btclab.ledger.account import _Record
from btclab.ledger.journal import _event_row


ENTRY = Fill("entry", "buy", "0.01", 60000, "0.0005", "taker", "open")
DEBIT = Funding("funding", "-0.06")
CLOSE = Fill("close", "sell", "0.01", 59450, "0.0005", "maker", "reduce")


def rows(db):
    return (
        db.execute("SELECT * FROM metadata").fetchall(),
        db.execute("SELECT * FROM events ORDER BY seq").fetchall(),
        db.execute("SELECT * FROM checkpoint").fetchall(),
    )


def snapshot(journal):
    return (
        journal.events, journal.checkpoint, journal.average_entry, journal.equity(60500),
        rows(journal._db),
    )


class JournalTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "paper #1.sqlite"

    def seed(self, *events):
        with Journal.create(self.path, 10000) as journal:
            for event in events:
                self.assertEqual(journal.apply(event), "accepted")

    def edit(self, statement, params=()):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute(statement, params)

    def assert_refused(self, reason):
        before = self.path.read_bytes()
        with self.assertRaisesRegex(JournalError, reason):
            with Journal.open(self.path):
                self.fail("inconsistent journal opened")
        self.assertEqual(self.path.read_bytes(), before)

    def test_explicit_create_and_open(self):
        with self.assertRaises(FileNotFoundError):
            Journal.open(self.path)
        with self.assertRaises(ValueError):
            Journal.create(self.path, "NaN")
        self.assertFalse(self.path.exists())
        self.seed()
        with self.assertRaises(FileExistsError):
            Journal.create(self.path, 5000)
        with Journal.open(self.path) as journal:
            self.assertEqual(journal.opening_cash, 10000)
            self.assertEqual(journal.events, ())
            self.assertEqual(journal.checkpoint, Checkpoint(0, None, 10000, 0, 0, 0, 0))
            self.assertEqual(journal._db.execute("PRAGMA journal_mode").fetchone(), ("delete",))
            self.assertEqual(journal._db.execute("PRAGMA synchronous").fetchone(), (2,))
        journal.close()
        with self.assertRaisesRegex(JournalError, "closed"):
            journal.apply(DEBIT)

    def test_foreign_empty_and_damaged_files_are_unchanged(self):
        self.path.touch()
        self.assert_refused("schema")
        self.edit("CREATE TABLE other (id INTEGER)")
        self.assert_refused("schema")
        with self.assertRaises(FileExistsError):
            Journal.create(self.path, 10000)
        self.path.write_bytes(b"damaged file" * 100)
        self.assert_refused("SQLite")

    def test_extra_schema_object_is_refused(self):
        self.seed(ENTRY)
        self.edit("CREATE INDEX extra ON events (kind)")
        self.assert_refused("schema")

    def test_journal_cannot_be_copied(self):
        with Journal.create(self.path, 10000) as journal:
            for clone in (copy.copy, copy.deepcopy):
                with self.subTest(copy=clone.__name__), self.assertRaises(TypeError):
                    clone(journal)
            self.assertEqual(journal.apply(DEBIT), "accepted")
        with Journal.open(self.path) as journal:
            self.assertEqual(journal.events, (DEBIT,))

    def test_event_row_refuses_unknown_kind(self):
        class Unknown(OrderRejection):
            pass

        with self.assertRaises(TypeError):
            _event_row(1, _Record(Unknown, "x", ("reason",)))

    def test_second_writer_refused_in_this_and_another_process(self):
        program = dedent("""
            import sys
            from btclab.ledger import Journal, WriterBusyError
            try:
                with Journal.open(sys.argv[1]):
                    raise AssertionError("second writer opened")
            except WriterBusyError:
                print("refused")
        """)
        with Journal.create(self.path, 10000) as first:
            with self.assertRaises(WriterBusyError):
                Journal.open(self.path)
            first.apply(ENTRY)
        with Journal.open(self.path) as first:
            with self.assertRaises(WriterBusyError):
                Journal.open(self.path)
            first.apply(DEBIT)
            result = subprocess.run(
                [sys.executable, "-B", "-c", program, str(self.path)],
                capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.strip(), "refused")
            self.assertEqual(first.apply(CLOSE), "accepted")
        with Journal.open(self.path) as next_writer:
            self.assertEqual(next_writer.events, (ENTRY, DEBIT, CLOSE))

    def test_a1_repeated_restarts_and_duplicate_close(self):
        self.seed(ENTRY)
        with Journal.open(self.path) as journal:
            self.assertEqual(journal.checkpoint.fees, Decimal("0.30000"))
            journal.apply(DEBIT)
        with Journal.open(self.path) as journal:
            self.assertEqual(journal.average_entry, 60000)
            self.assertEqual(journal.apply(CLOSE), "accepted")
        for _ in range(3):
            with Journal.open(self.path) as journal:
                self.assertEqual(journal.events, (ENTRY, DEBIT, CLOSE))
                self.assertIsNone(journal.average_entry)
                self.assertEqual(journal.equity(60500), Decimal("9993.84275"))
                self.assertEqual(journal.checkpoint, Checkpoint(
                    3, "close", Decimal("9993.84275"), Decimal(0),
                    Decimal("0.59725"), Decimal("-0.06"), Decimal("-5.50"),
                ))
                before = snapshot(journal)
                self.assertEqual(journal.apply(CLOSE), "duplicate")
                self.assertEqual(journal.apply(Funding("funding", "-0.0600")), "duplicate")
                self.assertEqual(snapshot(journal), before)

    def test_rejection_conflicts_and_invalid_events(self):
        rejected = OrderRejection("reject", "can't fill \u20ac")
        self.seed(rejected, DEBIT)
        with Journal.open(self.path) as journal:
            before = snapshot(journal)
            self.assertEqual(journal.apply(rejected), "duplicate")
            for conflict in (replace(rejected, reason="new"), replace(CLOSE, event_id="reject"),
                             Funding("funding", "-0.060000001")):
                with self.assertRaisesRegex(ValueError, "different content"):
                    journal.apply(conflict)
            with self.assertRaisesRegex(ValueError, "reduction"):
                journal.apply(CLOSE)
            malformed = replace(ENTRY)
            object.__setattr__(malformed, "price", Decimal("NaN"))
            with self.assertRaises(ValueError):
                journal.apply(malformed)
            self.assertEqual(snapshot(journal), before)
            self.assertEqual(journal.apply(ENTRY), "accepted")
            self.assertEqual(journal.apply(CLOSE), "accepted")
        with Journal.open(self.path) as journal:
            self.assertEqual(journal.events, (rejected, DEBIT, ENTRY, CLOSE))
            self.assertEqual(journal.checkpoint.cash, Decimal("9993.84275"))

    def test_exact_decimal_text_and_scale_under_different_contexts(self):
        digits = "1." + "2" * 33 + "000"
        entry = Fill("entry", "sell", digits, "9e18", "0.0005000", "maker", "open")
        credit = Funding("credit", "1.000e-18")
        with localcontext() as context:
            context.prec = 2
            context.capitals = 0
            with Journal.create(self.path, "10000.000") as journal:
                journal.apply(entry)
                journal.apply(credit)
                checkpoint = journal.checkpoint
        with closing(sqlite3.connect(self.path)) as db:
            metadata, events, stored = rows(db)
            self.assertEqual(metadata, [(1, "btclab.ledger", 1, "10000.000")])
            self.assertEqual(events, [
                (1, "entry", "fill", "sell", digits, "9E+18", "0.0005000",
                 "maker", "open", None, None),
                (2, "credit", "funding", None, None, None, None, None, None, "1.000E-18", None),
            ])
            self.assertEqual(stored, [(1, 2, "credit", *map(str, checkpoint[2:]))])
        with Journal.open(self.path) as journal:
            self.assertEqual(journal.checkpoint, checkpoint)
            fill, funding = journal.events
            for actual, expected in (
                (journal.opening_cash, Decimal("10000.000")),
                (fill.quantity, entry.quantity), (fill.price, entry.price),
                (fill.fee_rate, entry.fee_rate), (funding.amount, credit.amount),
            ):
                self.assertEqual(actual.as_tuple(), expected.as_tuple())

    def test_string_adapter_cannot_change_event_identity(self):
        self.seed()
        program = dedent("""
            import sqlite3
            import sys
            from btclab.ledger import Funding, Journal, JournalError

            sqlite3.register_adapter(str, str.strip)
            with Journal.open(sys.argv[1]) as journal:
                try:
                    journal.apply(Funding(" x ", 42))
                except JournalError:
                    if journal.events or journal.checkpoint.seq or journal._db.in_transaction:
                        raise AssertionError("failed event changed the writer")
                else:
                    raise AssertionError("adapter silently changed event ID")
        """)
        result = subprocess.run(
            [sys.executable, "-B", "-c", program, str(self.path)],
            capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        with Journal.open(self.path) as journal:
            self.assertEqual(journal.events, ())
            self.assertEqual(journal.checkpoint, Checkpoint(0, None, 10000, 0, 0, 0, 0))
            self.assertEqual(journal.apply(Funding(" x ", 42)), "accepted")
            self.assertEqual(journal.apply(Funding("x", 42)), "accepted")

    def test_create_verifies_metadata_and_checkpoint_before_commit(self):
        program = dedent("""
            import sqlite3
            import sys
            from btclab.ledger import Journal, JournalError

            def adapt(value):
                return value + "0" if value == sys.argv[2] else value

            sqlite3.register_adapter(str, adapt)
            try:
                with Journal.create(sys.argv[1], 10000):
                    raise AssertionError("created a journal with changed values")
            except JournalError as exc:
                print(exc)
        """)
        for table, value in (("metadata", "btclab.ledger"), ("checkpoint", "0")):
            with self.subTest(table=table):
                path = self.path.with_name(table + ".sqlite")
                result = subprocess.run(
                    [sys.executable, "-B", "-c", program, str(path), value],
                    capture_output=True, text=True, timeout=30,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(table, result.stdout)
                with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True)) as db:
                    self.assertEqual(db.execute("SELECT * FROM sqlite_schema").fetchall(), [])

    def test_verify_each_row_after_both_writes(self):
        for table, change in (
            ("events", "UPDATE events SET amount='-0.060'"),
            ("checkpoint", "UPDATE checkpoint SET cash='9999.940'"),
        ):
            with self.subTest(table=table):
                path = self.path.with_name(table + ".sqlite")
                with Journal.create(path, 10000) as journal:
                    db = journal._db
                    before = snapshot(journal)
                    # Change only scale, after both writes have executed.
                    db.execute(f"""CREATE TEMP TRIGGER change AFTER UPDATE OF seq ON checkpoint
                                   BEGIN {change}; END""")
                    with self.assertRaises(JournalError):
                        journal.apply(DEBIT)
                    self.assertFalse(db.in_transaction)
                    self.assertEqual(snapshot(journal), before)
                    db.execute("DROP TRIGGER change")
                    self.assertEqual(journal.apply(DEBIT), "accepted")
                with Journal.open(path) as reopened:
                    self.assertEqual(reopened.events, (DEBIT,))

    def test_event_staging_precedes_writes_and_publication_follows_commit(self):
        observations = []
        incoming = replace(DEBIT)

        def observe(boundary):
            if boundary == "before_write":
                object.__setattr__(incoming, "amount", Decimal(99))
            db = journal._db
            _, events, checkpoints = rows(db)
            observations.append((
                boundary, db.in_transaction, len(events), checkpoints[0][1],
                journal.events, journal.checkpoint.seq,
            ))

        with Journal.create(self.path, 10000, _test_hook=observe) as journal:
            self.assertEqual(journal.apply(incoming), "accepted")
            self.assertEqual(journal.events, (DEBIT,))
            self.assertEqual(journal.checkpoint.cash, Decimal("9999.94"))
            self.assertEqual(journal.apply(DEBIT), "duplicate")
        self.assertEqual(observations, [
            ("before_write", False, 0, 0, (), 0),
            ("before_commit", True, 1, 1, (), 0),
            ("after_commit", False, 1, 1, (), 0),
        ])
        with Journal.open(self.path) as journal:
            self.assertEqual(journal.events, (DEBIT,))

    def test_caught_reentrant_apply_cannot_undo_outer_transaction(self):
        errors = []
        nested_sql = []

        def reenter(boundary):
            if boundary == "before_commit":
                journal._db.set_trace_callback(nested_sql.append)
                try:
                    journal.apply(Funding("nested", 42))
                except (JournalError, sqlite3.Error) as exc:
                    errors.append(exc)
                finally:
                    journal._db.set_trace_callback(None)

        with Journal.create(self.path, 10000, _test_hook=reenter) as journal:
            self.assertEqual(journal.apply(DEBIT), "accepted")
            self.assertEqual(journal.events, (DEBIT,))
            checkpoint = journal.checkpoint
        with Journal.open(self.path) as reopened:
            self.assertEqual(reopened.events, (DEBIT,))
            self.assertEqual(reopened.checkpoint, checkpoint)
            self.assertEqual(reopened.apply(DEBIT), "duplicate")
        self.assertEqual(len(errors), 1)
        self.assertIsInstance(errors[0], JournalError)
        self.assertEqual(nested_sql, [])

    def test_failed_begin_immediate_leaves_id_available(self):
        denied = []

        def deny_begin(action, arg, *_):
            if action == sqlite3.SQLITE_TRANSACTION and arg == "BEGIN":
                denied.append(arg)
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK

        self.seed(ENTRY)
        with Journal.open(self.path) as journal:
            before = snapshot(journal)
            journal._db.set_authorizer(deny_begin)
            with self.assertRaises(sqlite3.DatabaseError):
                journal.apply(DEBIT)
            journal._db.set_authorizer(None)
            self.assertEqual(denied, ["BEGIN"])
            self.assertFalse(journal._db.in_transaction)
            self.assertEqual(snapshot(journal), before)
            self.assertEqual(journal.apply(DEBIT), "accepted")
        with Journal.open(self.path) as reopened:
            self.assertEqual(reopened.events, (ENTRY, DEBIT))

    def test_failed_rollback_closes_writer(self):
        denied = []

        def deny_rollback(action, arg, *_):
            if action == sqlite3.SQLITE_TRANSACTION and arg == "ROLLBACK":
                denied.append(arg)
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK

        def fail_write(boundary):
            if boundary == "before_commit":
                raise OSError("abort before commit")

        self.seed(ENTRY)
        with Journal.open(self.path, _test_hook=fail_write) as journal:
            journal._db.set_authorizer(deny_rollback)
            with self.assertRaises(sqlite3.DatabaseError):
                journal.apply(DEBIT)
            self.assertEqual(denied, ["ROLLBACK"])
            with self.assertRaisesRegex(JournalError, "closed"):
                journal.apply(DEBIT)
        with Journal.open(self.path) as reopened:
            self.assertEqual(reopened.events, (ENTRY,))
            self.assertEqual(reopened.apply(DEBIT), "accepted")

    def test_failed_checkpoint_write_rolls_back_event_and_reuses_id(self):
        self.seed(ENTRY)
        with Journal.open(self.path) as journal:
            db = journal._db
            db.execute("""CREATE TEMP TRIGGER fail BEFORE UPDATE ON checkpoint
                          BEGIN SELECT RAISE(ABORT, 'failed write'); END""")
            before = snapshot(journal)
            with self.assertRaisesRegex(sqlite3.IntegrityError, "failed write"):
                journal.apply(DEBIT)
            self.assertFalse(db.in_transaction)
            self.assertEqual(snapshot(journal), before)
            with self.assertRaises(WriterBusyError):
                Journal.open(self.path)
            db.execute("DROP TRIGGER fail")
            self.assertEqual(journal.apply(Funding("funding", 42)), "accepted")
        with Journal.open(self.path) as journal:
            self.assertEqual(journal.events, (ENTRY, Funding("funding", 42)))

    def test_commit_call_fails_without_committing(self):
        def deny_commit(action, arg, *_):
            if action == sqlite3.SQLITE_TRANSACTION and arg == "COMMIT":
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK

        self.seed(ENTRY)
        with Journal.open(self.path) as journal:
            before = snapshot(journal)
            connection = journal._db
            connection.set_authorizer(deny_commit)
            with self.assertRaises(sqlite3.DatabaseError):
                journal.apply(DEBIT)
            self.assertIsNot(journal._db, connection)
            self.assertEqual(snapshot(journal), before)
            self.assertEqual(journal.apply(DEBIT), "accepted")
        with Journal.open(self.path) as journal:
            self.assertEqual(journal.events, (ENTRY, DEBIT))

    def test_commit_call_raises_after_sqlite_committed(self):
        class LostResult(sqlite3.Connection):
            fail = False

            def commit(self):
                super().commit()
                if self.fail:
                    raise sqlite3.OperationalError("commit result lost")

        connect = sqlite3.connect

        def connect_with_fault(*args, **kwargs):
            return connect(*args, factory=LostResult, **kwargs)

        self.seed(ENTRY)
        with patch("btclab.ledger.journal.sqlite3.connect", connect_with_fault):
            journal = Journal.open(self.path)
        with journal:
            connection = journal._db
            connection.fail = True
            self.assertEqual(journal.apply(DEBIT), "accepted")
            self.assertIsNot(journal._db, connection)
            self.assertEqual(journal.events, (ENTRY, DEBIT))
            self.assertEqual(journal.apply(DEBIT), "duplicate")
            self.assertEqual(journal.apply(CLOSE), "accepted")
        with Journal.open(self.path) as journal:
            self.assertEqual(journal.checkpoint.cash, Decimal("9993.84275"))

    def test_error_after_commit_replays_before_acceptance(self):
        def lose_ack(boundary):
            if boundary == "after_commit":
                raise OSError("lost acknowledgment")

        self.seed(ENTRY)
        with Journal.open(self.path, _test_hook=lose_ack) as journal:
            connection = journal._db
            self.assertEqual(journal.apply(CLOSE), "accepted")
            self.assertIsNot(journal._db, connection)
            self.assertEqual(journal.apply(CLOSE), "duplicate")
            self.assertEqual(journal.checkpoint.position, 0)
            self.assertEqual(journal.apply(DEBIT), "accepted")
            self.assertEqual(journal.checkpoint.cash, Decimal("9993.84275"))
        with Journal.open(self.path) as journal:
            self.assertEqual(journal.events, (ENTRY, CLOSE, DEBIT))

    def test_failed_reload_disables_writer(self):
        def lose_ack(boundary):
            if boundary == "after_commit":
                raise OSError("lost acknowledgment")

        with Journal.create(self.path, 10000, _test_hook=lose_ack) as journal:
            with patch("btclab.ledger.journal._connect", side_effect=JournalError("reload failed")):
                with self.assertRaisesRegex(JournalError, "reload failed"):
                    journal.apply(DEBIT)
            with self.assertRaisesRegex(JournalError, "closed"):
                journal.apply(ENTRY)
        with Journal.open(self.path) as journal:
            self.assertEqual(journal.events, (DEBIT,))
            self.assertEqual(journal.apply(DEBIT), "duplicate")

    def test_recovery_installs_account_and_checkpoint_before_connection(self):
        installed = []

        class ObservedJournal(Journal):
            def __setattr__(self, name, value):
                if name == "_db" and value is not None and hasattr(self, "_db"):
                    installed.append((self._account.events, self._checkpoint))
                super().__setattr__(name, value)

        def lose_ack(boundary):
            if boundary == "after_commit":
                raise OSError("lost acknowledgment")

        with ObservedJournal.create(self.path, 10000, _test_hook=lose_ack) as journal:
            self.assertEqual(journal.apply(DEBIT), "accepted")
            self.assertEqual(installed, [((DEBIT,), journal.checkpoint)])
            self.assertEqual(journal.checkpoint.seq, 1)

    def test_failing_close_during_recovery_invalidates_writer(self):
        handles_at_close = []

        class FailingClose(sqlite3.Connection):
            def close(self):
                handles_at_close.append(journal._db)
                super().close()
                raise sqlite3.OperationalError("close failed")

        def lose_ack(boundary):
            if boundary == "after_commit":
                raise OSError("lost acknowledgment")

        self.seed(ENTRY)
        connect = partial(sqlite3.connect, factory=FailingClose)
        with patch("btclab.ledger.journal.sqlite3.connect", connect):
            journal = Journal.open(self.path, _test_hook=lose_ack)
        with self.assertRaisesRegex(sqlite3.OperationalError, "close failed"):
            journal.apply(DEBIT)
        with self.assertRaisesRegex(JournalError, "closed"):
            journal.apply(ENTRY)
        self.assertEqual(handles_at_close, [None])
        journal.close()
        with Journal.open(self.path) as reopened:
            self.assertEqual(reopened.events, (ENTRY, DEBIT))
            self.assertEqual(reopened.apply(DEBIT), "duplicate")

    def test_inconsistent_journals_refused_without_repair(self):
        cases = (
            ("UPDATE metadata SET schema_version=2", "version"),
            ("UPDATE metadata SET format='other'", "metadata"),
            ("UPDATE metadata SET opening_cash='1E+19'", "opening cash"),
            ("DELETE FROM metadata", "metadata"),
            ("UPDATE events SET amount='-0.60' WHERE seq=2", "checkpoint"),
            ("DELETE FROM events WHERE seq=2", "sequence gap"),
            ("DELETE FROM events WHERE seq=3", "checkpoint"),
            ("UPDATE events SET side='sell' WHERE seq=1", "invalid event"),
            ("UPDATE events SET reason='extra' WHERE seq=2", "inconsistent event"),
            ("UPDATE events SET kind='unknown' WHERE seq=1", "invalid event"),
            ("UPDATE events SET intent='open' WHERE seq=3", "invalid event"),
            ("UPDATE checkpoint SET seq=2", "checkpoint"),
            ("UPDATE checkpoint SET event_id='wrong'", "checkpoint"),
            ("UPDATE checkpoint SET cash='9993.84275'", "checkpoint"),  # Wrong scale.
            ("UPDATE checkpoint SET position='0.01'", "checkpoint"),
            ("UPDATE checkpoint SET funding='0'", "checkpoint"),
            ("UPDATE checkpoint SET fees='0'", "checkpoint"),
            ("UPDATE checkpoint SET gross_realized_pnl='0'", "checkpoint"),
            ("DELETE FROM checkpoint", "checkpoint"),
            ("DROP TABLE checkpoint", "schema"),
        )
        for statement, reason in cases:
            with self.subTest(statement=statement):
                self.seed(ENTRY, DEBIT, CLOSE)
                self.edit(statement)
                self.assert_refused(reason)
                self.path.unlink()

    def test_stored_numbers_revalidated_even_if_posting_would_not_change(self):
        for value in ("NaN", "Infinity", "9E-19", "1E+19", "1." + "2" * 34):
            with self.subTest(value=value):
                self.seed(Funding("x", 0))
                self.edit("UPDATE events SET amount=?", (value,))
                self.assert_refused("invalid event")
                self.path.unlink()

    def test_subminimum_position_is_preserved(self):
        self.seed(replace(ENTRY, quantity="0.0100000000000000001"), CLOSE)
        with Journal.open(self.path) as journal:
            self.assertEqual(journal.checkpoint.position.as_tuple(), Decimal("1E-19").as_tuple())
            self.assertEqual(journal.average_entry, 60000)
            before = snapshot(journal)
            with self.assertRaises(ValueError):
                replace(CLOSE, event_id="too-small", quantity="1e-19")
            with self.assertRaisesRegex(ValueError, "reduction"):
                journal.apply(replace(CLOSE, event_id="too-big", quantity="1e-18"))
            self.assertEqual(snapshot(journal), before)

    def test_long_partial_sequence(self):
        entry = replace(ENTRY, quantity="0.0200", fee_rate=0)
        close = replace(CLOSE, quantity="0.0200", price=60000, fee_rate=0)
        uninterrupted = Account(10000)
        uninterrupted.apply(entry)
        with Journal.create(self.path, 10000) as journal:
            journal.apply(entry)
            self.apply_pairs(journal, uninterrupted, 0, 100)
        with Journal.open(self.path) as journal:
            self.assertEqual(journal.average_entry, uninterrupted.average_entry)
            self.apply_pairs(journal, uninterrupted, 100, 200)

        size = self.path.stat().st_size
        start = time.perf_counter()
        with Journal.open(self.path) as journal:
            elapsed = time.perf_counter() - start
            print(f"401-event reopen and replay {elapsed:.6f} s, journal {size} bytes",
                  file=sys.stderr)
            self.assertEqual(journal.events, uninterrupted.events)
            self.assertEqual(journal.average_entry, uninterrupted.average_entry)
            self.assertEqual(journal.equity(60500), uninterrupted.equity(60500))
            self.assertEqual(journal.apply(close), "accepted")
            self.assertEqual(journal.checkpoint.cash, Decimal("10000.02000000"))
        with Journal.open(self.path) as journal:
            self.assertEqual(journal.checkpoint, Checkpoint(
                402, "close", Decimal("10000.02000000"), 0, 0, 0, Decimal("0.02000000"),
            ))
            self.assertEqual(journal.equity(60000), Decimal("10000.02000000"))

    def apply_pairs(self, journal, uninterrupted, start, stop):
        for i in range(start, stop):
            for event in (
                Fill(f"add-{i}", "buy", "0.0001", 60001 + i, 0, "maker", "open"),
                Fill(f"reduce-{i}", "sell", "0.0001", 60002 + i, 0, "taker", "reduce"),
            ):
                self.assertEqual(journal.apply(event), "accepted")
                uninterrupted.apply(event)
