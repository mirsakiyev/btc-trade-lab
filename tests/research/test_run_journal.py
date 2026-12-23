"""Run journal identity, continuity, validation and live failure handling."""

import sqlite3
import sys
import tempfile
from contextlib import closing
from copy import copy, deepcopy
from dataclasses import replace
from decimal import Decimal as D, localcontext
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from btclab.ledger import Funding, Journal, JournalError, OrderRejection, WriterBusyError
from btclab.research import (
    Backfill, ConflictError, ContinuityError, GapEnd, GapStart, Operation, ResearchError,
    ResearchRun, RunJournal, Settlement, journal,
)
from tests.research.fixtures import BASE, C, M, bar, quote, rows, signal, snapshot, trade


def stored(db):
    return tuple(db.execute(f"SELECT * FROM {table} ORDER BY 1").fetchall()
                 for table in ("metadata", "operations", "events", "checkpoint"))


def visible(j):
    return (j.sequence, j.last_operation, j.run_id, j.config, j.opening_cash, j.engine_version,
            j.account.average_entry, snapshot(j))


class JournalCase(TestCase):
    def unchanged(self, j, attempt, error=None):
        before = j._path.read_bytes(), visible(j), j.paused, stored(j._db)
        if error:
            with self.assertRaises(error):
                attempt()
        else:
            self.assertEqual(attempt(), "duplicate")
        self.assertEqual((j._path.read_bytes(), visible(j), j.paused, stored(j._db)), before)


class RunJournalTests(JournalCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "run #1.sqlite"

    def create(self, **kwargs):
        return RunJournal.create(self.path, "r", BASE, 10000, **kwargs)

    def test_lifetime_and_empty_continuity(self):
        with self.assertRaises(JournalError):
            RunJournal.open(self.path)
        for args in (("", BASE, 1), ("r", None, 1), ("r", BASE, "NaN")):
            with self.assertRaises(ResearchError):
                RunJournal.create(self.path, *args)
            self.assertFalse(self.path.exists())
        with self.create() as j:
            self.assertEqual((j.sequence, j.last_operation, j.clock, j.paused, j.trace),
                             (0, None, None, False, ()))
            self.assertEqual((j.run_id, j.config, j.opening_cash), ("r", BASE, 10000))
            self.assertRegex(j.engine_version, r"^[0-9a-f]{64}$")
            for pragma, value in (("locking_mode", "exclusive"), ("synchronous", 2),
                                  ("journal_mode", "delete")):
                self.assertEqual(j._db.execute(f"PRAGMA {pragma}").fetchone(), (value,))
            self.unchanged(j, self.create, JournalError)
            self.unchanged(j, lambda: RunJournal.open(self.path), WriterBusyError)
            for clone in (copy, deepcopy):
                self.unchanged(j, lambda: clone(j), TypeError)
            initial = visible(j)
        with RunJournal.open(self.path) as j:
            self.assertTrue(j.paused)
            self.assertEqual(visible(j), initial)
            self.unchanged(j, lambda: j.resume(False), ContinuityError)
            self.unchanged(j, lambda: j.advance(1, 0), ContinuityError)
            j.resume(0)
            self.assertEqual(j.process(1, signal()), "accepted")
            self.unchanged(j, lambda: RunJournal.open(self.path), WriterBusyError)
            self.assertEqual(j.process(2, quote()), "accepted")
            final = visible(j)
        j.close()  # Safe even after the context manager closed it.
        before = self.path.read_bytes()
        for prop in ("run_id config opening_cash engine_version sequence last_operation paused "
                     "clock status account cash position protection pending_exit trace").split():
            with self.assertRaisesRegex(JournalError, "closed"):
                getattr(j, prop)
        for use in (j.__enter__, lambda: j.process(3, signal()), lambda: j.advance(3, 220),
                    lambda: j.conclude(3, 220), lambda: j.resume(2)):
            with self.assertRaisesRegex(JournalError, "closed"):
                use()
        self.assertEqual(self.path.read_bytes(), before)
        with RunJournal.open(self.path) as j:
            self.assertEqual(visible(j), final)
            j.resume(2)
            self.assertEqual(j.advance(3, 220), "accepted")

    def test_continuity_retries_and_sequence(self):
        with self.create() as j:
            for wrong in (False, True, 1.0, D(1), "1", None, -1, 0, 2):
                self.unchanged(j, lambda: j.process(wrong, signal()), ResearchError)
            self.unchanged(j, lambda: j.process(1, bar()), ResearchError)
            self.assertEqual(j.process(1, signal()), "accepted")
            self.unchanged(j, lambda: j.process(2, GapEnd("q", C, 300)), ResearchError)
            self.assertEqual(j.process(2, quote()), "accepted")
            self.assertEqual(j.advance(3, 220), "accepted")
            prior = visible(j)
        raw = self.path.read_bytes()
        for _ in range(3):
            with RunJournal.open(self.path) as j:
                self.assertTrue(j.paused)
                self.assertEqual(visible(j), prior)
                self.assertEqual((j.cash, j.position, j.protection), (D("9999.995"), D(".10"), BASE.long))
                for wrong in (2, 4, 3.0, True):
                    self.unchanged(j, lambda: j.resume(wrong), ContinuityError)
                for attempt in (lambda: j.process(4, signal()), lambda: j.advance(4, 221),
                                lambda: j.conclude(4, 221)):
                    self.unchanged(j, attempt, ContinuityError)
                self.unchanged(j, lambda: j.process(1, signal(at=2000)))
                self.unchanged(j, lambda: j.process(2, quote(221, "100.00", event=220)))
                self.unchanged(j, lambda: j.advance(3, 220))
                for conflict in (lambda: j.process(1, signal(short=True)),
                                 lambda: j.process(2, quote(name="other")),
                                 lambda: j.advance(3, 221), lambda: j.conclude(3, 220),
                                 lambda: j.process(3, signal())):
                    self.unchanged(j, conflict, ConflictError)
            self.assertEqual(self.path.read_bytes(), raw)
        with RunJournal.open(self.path) as j:
            j.resume(3)
            self.unchanged(j, lambda: j.process(4, quote(price=101)), ConflictError)
            self.unchanged(j, lambda: j.process(4, trade(220, 99)), ResearchError)
            self.unchanged(j, lambda: j.advance(4, True), ResearchError)
            self.assertEqual(j.process(4, quote()), "duplicate")
            self.assertEqual(j.last_operation, Operation(4, "process", quote(), "duplicate"))
            self.assertEqual(snapshot(j), prior[-1])
            self.assertEqual(j.process(5, trade(221, 99)), "accepted")

    def test_batch_retry_and_reserved_report_after_reopen(self):
        batch = Backfill("batch", C, 3*M, (bar(), bar(2*M, name="other")))
        repeat = replace(batch, source_id="again", discovered_at=4*M,
                         bars=batch.bars + (bar(3*M, name="extra"),))
        with self.create() as j:
            j.process(1, GapStart("g", C, M))
            j.process(2, GapEnd("e", C, 3*M))
            j.process(3, batch)
            j.advance(4, 3*M)
            self.assertEqual(j.process(5, repeat), "duplicate")
            self.assertEqual(j.clock, 3*M)
        with RunJournal.open(self.path) as j:
            self.unchanged(j, lambda: j.process(3, replace(batch, discovered_at=4*M,
                                                          bars=batch.bars[::-1])))
            self.unchanged(j, lambda: j.process(5, replace(repeat, bars=batch.bars)), ConflictError)
            j.resume(5)
            self.unchanged(j, lambda: j.process(6, trade(4*M, 100, name="again")), ConflictError)
            self.assertEqual(j.process(6, trade(4*M, 100, name="extra")), "accepted")

    def test_conclude_retry_and_new_number(self):
        with self.create() as j:
            j.process(1, signal())
            j.process(2, quote())
            j.process(3, GapStart("lost", C, M))
            j.conclude(4, 2*M)
        with RunJournal.open(self.path) as j:
            self.assertEqual(j.last_operation, Operation(4, "conclude", 2*M, "accepted"))
            self.assertEqual([t.data["reason"] for t in rows(j, "UNRESOLVED")], ["UNREPAIRED"])
            self.unchanged(j, lambda: j.conclude(4, 2*M))
            self.unchanged(j, lambda: j.advance(4, 2*M), ConflictError)
            j.resume(4)
            self.unchanged(j, lambda: j.conclude(4, 2*M+1), ConflictError)
            self.assertEqual(j.conclude(5, 2*M), "accepted")
            self.assertEqual(len(rows(j, "UNRESOLVED")), 2)

    def test_isolation_decimal_scale_and_ledger_replay(self):
        cfg = replace(BASE, quantity=".1000", taker_fee_rate=".0005000")
        incoming = signal()
        with localcontext() as ctx:
            ctx.prec, ctx.capitals = 2, 0
            with RunJournal.create(self.path, "r", cfg, "10000.000") as j:
                j.process(1, incoming)
                for obj in (incoming.bar, j.last_operation.value.bar):
                    object.__setattr__(obj, "close", D(50))
                for obj in (cfg.long, j.config.long):
                    object.__setattr__(obj, "stop", D(42))
                self.assertEqual(j.last_operation.value.bar.close, 100)
                self.assertEqual(j.config.long.stop, 98)
                j.process(2, quote(price="100.00"))
                j.process(3, Settlement("é", C, 230, 230, "1.000e-18"))
                object.__setattr__(j.protection, "stop", D(1))
                j.account.apply(Funding("change", 42))
                j.advance(4, 230)
                self.assertEqual((j.cash, j.protection), (D("9999.995"), BASE.long))
        with closing(sqlite3.connect(self.path)) as db:
            meta, ops, events, checks = stored(db)
            self.assertEqual(meta[0][5], "10000.000")
            self.assertIn('"quantity":"0.1000"', meta[0][6])
            self.assertTrue(ops[2][2].isascii())
            self.assertIn('"amount":"1.000E-18"', ops[2][2])
            self.assertEqual(events[0][4:7], ("0.1000", "100.00", "0.0005000"))
            self.assertEqual(events[1][9], "1.000E-18")
            self.assertEqual(checks[0][1:13], (4, 230, "HEALTHY", 2, "9999.99500000", "0.1000",
                                               "0.00500000", "0E-8", "0", "98", "104", None))
        ledger = self.path.with_name("ledger")
        with RunJournal.open(self.path) as j, Journal.create(ledger, j.opening_cash) as book:
            self.assertEqual(j.config.quantity.as_tuple(), D(".1000").as_tuple())
            a = j.account
            for event in a.events:
                self.assertEqual(book.apply(event), "accepted")
        with Journal.open(ledger) as book:
            self.assertEqual(book.events, a.events)
            self.assertEqual(book.average_entry, 100)
            self.assertEqual(book.checkpoint[2:], (a.cash, a.position, a.fees, a.funding,
                                                   a.gross_realized_pnl))

    def test_nested_mutations_refused_and_publication_follows_commit(self):
        observations = []
        record = signal()

        def observe(boundary):
            object.__setattr__(record.bar, "close", D(42))
            db = j._db
            observations.append((boundary, db.in_transaction, len(stored(db)[1]), j.sequence, j.clock))
            for attempt in (lambda: j.advance(1, 10), lambda: j.resume(0), j.close):
                self.unchanged(j, attempt, ResearchError)

        with self.create(_test_hook=observe) as j:
            self.assertEqual(j.process(1, record), "accepted")
            self.assertEqual(j.last_operation.value.bar.close, 100)
        self.assertEqual(observations, [
            ("before_write", False, 0, 0, None), ("before_commit", True, 1, 0, None),
            ("after_commit", False, 1, 0, None),
        ])
        with RunJournal.open(self.path) as j:
            self.assertEqual(j.clock, 10)
            j.resume(1)
            self.assertEqual(j.advance(2, 20), "accepted")

    def test_failed_write_and_readback_of_whole_rows(self):
        with self.create() as j:
            j.process(1, signal())
            j.process(2, quote())
            for action in ("SELECT RAISE(ABORT,'failed write')",
                           "UPDATE operations SET result='duplicate' WHERE seq=3",
                           "UPDATE operations SET value='221' WHERE seq=3",
                           "UPDATE events SET price='100.0'",
                           "UPDATE events SET operation_seq=2",
                           "UPDATE checkpoint SET target='104.0'"):
                with self.subTest(action=action):
                    j._db.execute(f"""CREATE TEMP TRIGGER fault AFTER UPDATE ON checkpoint
                                      BEGIN {action}; END""")
                    self.unchanged(j, lambda: j.advance(3, 220), JournalError)
                    self.assertFalse(j._db.in_transaction)
                    j._db.execute("DROP TRIGGER fault")
            self.assertEqual(j.advance(3, 220), "accepted")
            self.assertEqual((j.cash, j.position), (D("9999.995"), D(".10")))

    def test_sqlite_adapter_cannot_change_input_or_event_scale(self):
        with self.create() as j:
            j.process(1, signal())
            with patch.dict(sqlite3.adapters):
                sqlite3.register_adapter(str, lambda v: v.replace('"price":"100"', '"price":"99"'))
                self.unchanged(j, lambda: j.process(2, quote()), JournalError)
            self.assertEqual(j.process(2, quote()), "accepted")
            with patch.dict(sqlite3.adapters):
                sqlite3.register_adapter(str, lambda v: "100.00" if v == "100" else v)
                self.unchanged(j, lambda: j.advance(3, 220), JournalError)
            self.assertEqual(j.advance(3, 220), "accepted")
            self.assertEqual(j.account.average_entry, 100)

    def test_unrepresentable_id_cannot_change_identity_or_strand_funding(self):
        with self.create() as j:
            j.process(1, signal())
            j.process(2, quote())
            j.advance(3, 220)
            # JSON combines a surrogate pair into one code point. A lone
            # surrogate would only reach SQLite TEXT when the payment posts.
            for bad in ("\ud83d\ude80", "\ud83d"):
                payment = Settlement(bad, C, 230, 230, 1)
                self.unchanged(j, lambda: j.process(4, payment), ResearchError)
            self.assertEqual(j.process(4, Settlement("\U0001f680", C, 230, 230, 1)), "accepted")
            self.assertEqual(j.advance(5, 230), "accepted")
        with RunJournal.open(self.path) as j:
            self.assertEqual((j.cash, j.account.events[-1]), (D("10000.995"), Funding("r:funding:\U0001f680", 1)))

    def test_signed_integer_limits_in_calls_and_retries(self):
        low, high = -(2**60), 2**60
        with self.create() as j:
            for bad in (low-1, high+1, 10**5000):
                self.unchanged(j, lambda: j.advance(1, bad), ResearchError)
            self.assertEqual(j.advance(1, low), "accepted")
            self.assertEqual(j.clock, low)
            for bad in (low-1, -(10**5000)):
                self.unchanged(j, lambda: j.process(2, trade(0, 100, event=bad)), ResearchError)
            self.unchanged(j, lambda: j.process(2, signal(start=low // M * M)), ResearchError)
            tick = trade(0, 100, event=low)
            self.assertEqual(j.process(2, tick), "accepted")
            late = replace(tick, available_at=high+1)
            self.unchanged(j, lambda: j.process(2, late), ResearchError)
            self.unchanged(j, lambda: j.process(3, late), ResearchError)
            self.unchanged(j, lambda: j.process(2, replace(tick, available_at=high)))
            self.assertEqual(j.conclude(3, high), "accepted")
            expected = visible(j)
        with RunJournal.open(self.path) as j:
            self.assertEqual(j.clock, high)
            self.assertEqual(visible(j), expected)
        plain = ResearchRun("r", BASE, 10000)
        plain.advance(high+1)
        self.assertEqual(plain.clock, high+1)

    def test_configuration_and_derived_times_must_fit_before_write(self):
        high = 2**60
        for duration in (high+1, 10**5000):
            with self.assertRaises(ResearchError):
                with RunJournal.create(self.path, "r", replace(BASE, quote_age_ms=duration), 10000):
                    self.fail("accepted an out-of-range duration")
            self.assertFalse(self.path.exists())
        boundaries = []
        cfg = replace(BASE, entry_lifetime_ms=high)
        with RunJournal.create(self.path, "r", cfg, 10000, _test_hook=boundaries.append) as j:
            self.assertEqual(j.process(1, signal()), "accepted")
            j.process(2, quote())
            j.advance(3, 220)
            self.assertEqual(j.position, D(".10"))
            self.assertEqual(rows(j, "CREATED")[0].data["expires_at"], high+10)
            boundaries.clear()
            self.unchanged(j, lambda: j.process(4, trade(high+1, 98)), ResearchError)
            self.assertEqual(boundaries, [])
            self.assertEqual(j.process(4, trade(high, 98)), "accepted")
            self.assertEqual(j.pending_exit.data["eligible_at"], high+200)
            self.assertEqual(stored(j._db)[3][0][-2], high+200)
            expected = visible(j)
        with RunJournal.open(self.path) as j:
            self.assertEqual(visible(j), expected)
            self.assertEqual(j.pending_exit.data["eligible_at"], high+200)
            self.assertEqual((j.clock, j.position, j.cash), (high, D(".10"), D("9999.995")))

    def test_commit_returning_with_open_transaction_is_uncertain(self):
        class NoCommit(sqlite3.Connection):
            skip = False

            def commit(self):
                if not self.skip:
                    super().commit()

        connect = sqlite3.connect
        with patch("sqlite3.connect", lambda *a, **kw: connect(*a, factory=NoCommit, **kw)):
            j = self.create()
        with j:
            j.process(1, signal())
            j.process(2, quote())
            old = j._db
            old.skip = True
            self.unchanged(j, lambda: j.advance(3, 220), JournalError)
            self.assertIsNot(j._db, old)
            self.assertFalse(j._db.in_transaction)
            self.assertEqual(j.advance(3, 220), "accepted")
            self.assertEqual((j.position, j.cash), (D(".10"), D("9999.995")))

    def test_interrupt_each_line_of_close(self):
        with self.create() as j:
            j.advance(1, 10)
            prior = visible(j)
        raw = self.path.read_bytes()
        sites = set()

        def exercise(target):
            def trace(frame, event, arg):
                if frame.f_code is RunJournal.close.__code__ and event == "line":
                    sites.add(frame.f_lasti)
                    if frame.f_lasti == target:
                        raise KeyboardInterrupt
                return trace

            j = RunJournal.open(self.path)
            db = j._db
            try:
                previous = sys.gettrace()
                caught = None
                try:
                    sys.settrace(trace)
                    j.close()
                except KeyboardInterrupt as exc:
                    caught = exc
                finally:
                    sys.settrace(previous)
                self.assertEqual(caught is None, target is None)
                self.assertEqual(self.path.read_bytes(), raw)
                if j._db is None:
                    with RunJournal.open(self.path) as reopened:
                        self.assertEqual(visible(reopened), prior)
                else:
                    self.assertIsNotNone(caught)
                    self.assertFalse(db.in_transaction)
                    self.assertEqual(visible(j), prior)
            finally:
                try:
                    j.close()
                finally:
                    db.close()

        exercise(None)
        for site in sorted(sites):
            with self.subTest(site=site):
                exercise(site)

    def test_ignored_begin_and_rollback_preserve_the_committed_prefix(self):
        ignored = []

        def ignore(action, command, *_):
            if action == sqlite3.SQLITE_TRANSACTION and command == target:
                ignored.append(command)
                return sqlite3.SQLITE_IGNORE
            return sqlite3.SQLITE_OK

        def fail(boundary):
            if boundary == "before_commit" and target == "ROLLBACK":
                raise OSError("failed before commit")

        with self.create() as j:
            j.process(1, signal())
            j.process(2, quote())
            prior = visible(j), stored(j._db)
        original = self.path.read_bytes()
        target = "BEGIN"
        connect = sqlite3.connect

        def ignore_open(*args, **kwargs):
            db = connect(*args, **kwargs)
            db.set_authorizer(ignore)
            return db

        with patch("sqlite3.connect", ignore_open), self.assertRaises(JournalError):
            with RunJournal.open(self.path):
                self.fail("opened without an exclusive transaction")
        self.assertEqual(ignored, ["BEGIN"])
        self.assertEqual(self.path.read_bytes(), original)

        for target in ("BEGIN", "ROLLBACK"):
            with self.subTest(target=target):
                self.path.write_bytes(original)
                ignored.clear()
                with RunJournal.open(self.path, _test_hook=fail) as j:
                    j.resume(2)
                    j._db.set_authorizer(ignore)
                    with self.assertRaises(JournalError):
                        j.advance(3, 220)
                    self.assertEqual(ignored, [target])
                    self.assertEqual(self.path.read_bytes(), original)
                    if target == "BEGIN":
                        self.assertFalse(j._db.in_transaction)
                        self.assertEqual((visible(j), stored(j._db)), prior)
                        j._db.set_authorizer(None)
                        self.assertEqual(j.advance(3, 220), "accepted")
                    else:
                        with self.assertRaisesRegex(JournalError, "closed"):
                            _ = j.sequence
                        # Check lock release before the outer context calls close.
                        with RunJournal.open(self.path) as recovered:
                            self.assertEqual((visible(recovered), stored(recovered._db)), prior)
                            recovered.resume(2)
                            self.assertEqual(recovered.advance(3, 220), "accepted")
                with RunJournal.open(self.path) as recovered:
                    self.assertEqual((recovered.sequence, recovered.position, recovered.cash),
                                     (3, D(".10"), D("9999.995")))
                    self.assertEqual(len(recovered.account.events), 1)

    def test_interrupt_each_line_during_write_and_failure_handling(self):
        with self.create() as j:
            j.process(1, signal())
            j.process(2, quote())
            prior = visible(j), stored(j._db)
        original = self.path.read_bytes()
        with RunJournal.open(self.path) as j:
            j.resume(2)
            self.assertEqual(j.advance(3, 220), "accepted")
            self.assertEqual((j.position, j.cash, j.protection), (D(".10"), D("9999.995"), BASE.long))
            complete = visible(j), stored(j._db)
        committed = self.path.read_bytes()
        self.assertNotEqual(original, committed)

        connect = sqlite3.connect

        def exercise(failure, target=None):
            # Even a failing lock assertion must release all test connections.
            # Keep the traceback and connections alive through the assertions.
            connections = []

            def track(*args, **kwargs):
                db = connect(*args, **kwargs)
                connections.append(db)
                return db

            with patch("sqlite3.connect", track):
                try:
                    return interrupt(failure, target, connections)
                finally:
                    for db in connections:
                        db.close()

        def interrupt(failure, target, connections):
            self.path.write_bytes(original)
            sites = set()
            failed = interrupted = False

            def fail(boundary):
                nonlocal failed
                if boundary == failure and not failed:
                    failed = True
                    raise OSError("boundary failure")

            def trace(frame, event, arg):
                nonlocal interrupted
                if frame.f_globals is not vars(journal):
                    return None
                if event == "line" and (failure is None or failed):
                    # Include distinct paths through the same line, e.g. with
                    # block entry and cleanup, without repeating loop iterations.
                    site = (frame.f_lineno, frame.f_lasti)
                    sites.add(site)
                    if site == target:
                        interrupted = True
                        raise KeyboardInterrupt
                return trace

            j = RunJournal.open(self.path, _test_hook=fail)
            try:
                j.resume(2)
                previous = sys.gettrace()
                outcome = None
                try:
                    sys.settrace(trace)
                    outcome = j.advance(3, 220)
                except (KeyboardInterrupt, JournalError) as exc:
                    outcome = exc  # Keep the traceback alive through the reopen.
                finally:
                    sys.settrace(previous)
                self.assertEqual(failed, failure is not None)
                if target is not None:
                    self.assertTrue(interrupted)
                    self.assertIsInstance(outcome, KeyboardInterrupt)
                elif failure in ("before_write", "before_commit"):
                    self.assertIsInstance(outcome, JournalError)
                else:
                    self.assertEqual(outcome, "accepted")

                raw = self.path.read_bytes()
                accepted = raw == committed
                if not accepted:
                    self.assertTrue(raw == original, "partial transaction on disk")
                if failure is not None or target is None:
                    self.assertEqual(accepted, failure in (None, "after_commit"))
                for db in connections:
                    if db is not j._db:
                        with self.assertRaises(sqlite3.ProgrammingError):
                            _ = db.in_transaction
                if j._db is None:
                    self.assertIsNotNone(target, "ordinary failure closed the handle")
                    with self.assertRaisesRegex(JournalError, "closed"):
                        _ = j.sequence
                    j = RunJournal.open(self.path)
                    j.resume(j.sequence)
                self.assertFalse(j.paused)
                self.assertFalse(j._db.in_transaction)
                self.assertEqual((visible(j), stored(j._db)), complete if accepted else prior)
                self.assertEqual(j.advance(3, 220), "duplicate" if accepted else "accepted")
                self.assertEqual((visible(j), stored(j._db)), complete)
                self.assertFalse(j._db.in_transaction)
            finally:
                j.close()
            self.assertTrue(self.path.read_bytes() == committed)
            return sites

        for failure in (None, "before_write", "before_commit", "after_commit"):
            sites = exercise(failure)
            self.assertTrue(sites)
            for site in sorted(sites):
                with self.subTest(failure=failure, site=site):
                    exercise(failure, site)

    def test_uncertain_commit_both_outcomes_and_no_pause(self):
        def deny_commit(action, arg, *_):
            if action == sqlite3.SQLITE_TRANSACTION and arg == "COMMIT":
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK

        class LostResult(sqlite3.Connection):
            lose = False

            def commit(self):
                super().commit()
                if self.lose:
                    raise sqlite3.OperationalError("lost commit result")

        with self.create() as j:
            j.process(1, signal())
            j.process(2, quote())
            old = j._db
            old.set_authorizer(deny_commit)
            self.unchanged(j, lambda: j.advance(3, 220), JournalError)
            self.assertIsNot(j._db, old)
        connect = sqlite3.connect
        with patch("sqlite3.connect", lambda *a, **kw: connect(*a, factory=LostResult, **kw)):
            j = RunJournal.open(self.path)
        with j:
            j.resume(2)
            old = j._db
            old.lose = True
            self.assertEqual(j.advance(3, 220), "accepted")
            self.assertIsNot(j._db, old)
            self.assertFalse(j.paused)
            self.unchanged(j, lambda: j.advance(3, 220))
            self.assertEqual(j.process(4, Settlement("credit", C, 230, 230, 1)), "accepted")
            j.advance(5, 230)
            self.assertEqual(j.cash, D("10000.995"))

    def test_uncertain_reload_cannot_switch_runs(self):
        # Simulate a replacement in the interval between closing and reopening.
        # Even identical operations belong to a different account here.
        other = self.path.with_name("other")
        with RunJournal.create(other, "other", BASE, 5000) as replacement:
            replacement.advance(1, 10)
            expected = visible(replacement)
        raw = other.read_bytes()
        connect = journal._connect

        def switch(path):
            path.write_bytes(raw)
            return connect(path)

        def lost(boundary):
            if boundary == "after_commit":
                raise OSError("lost result")

        with self.create(_test_hook=lost) as j, patch.object(journal, "_connect", switch):
            with self.assertRaises(JournalError):
                j.advance(1, 10)
            with self.assertRaisesRegex(JournalError, "closed"):
                j.advance(2, 20)
        self.assertEqual(self.path.read_bytes(), raw)
        with RunJournal.open(self.path) as j:
            self.assertEqual(visible(j), expected)
            j.resume(1)
            self.assertEqual(j.advance(2, 20), "accepted")

    def test_lost_ack_of_duplicate_and_failed_reload(self):
        def fail(boundary):
            if boundary == "after_commit":
                raise OSError("lost ack")

        with self.create() as j:
            j.process(1, GapStart("g", C, M))
        with RunJournal.open(self.path, _test_hook=fail) as j:
            j.resume(1)
            self.assertEqual(j.process(2, GapStart("again", C, M)), "duplicate")
            self.assertEqual(j.sequence, 2)
            self.unchanged(j, lambda: j.process(3, trade(2*M, 100, name="again")), ConflictError)
            with patch("btclab.research.journal._connect", side_effect=JournalError("reload failed")):
                with self.assertRaisesRegex(JournalError, "reload failed"):
                    j.process(3, GapEnd("back", C, 2*M))
            with self.assertRaisesRegex(JournalError, "closed"):
                j.advance(4, 2*M)
        with RunJournal.open(self.path) as j:
            self.assertEqual(j.sequence, 3)
            self.unchanged(j, lambda: j.process(3, GapEnd("back", C, 2*M)))

    def test_foreign_files(self):
        for data in (b"", b"broken" * 100):
            self.path.write_bytes(data)
            with self.assertRaises(JournalError):
                RunJournal.open(self.path)
            self.assertEqual(self.path.read_bytes(), data)
        self.path.unlink()
        with Journal.create(self.path, 10000) as book:
            book.apply(Funding("f", 1))
            prior = book.events, book.checkpoint
        raw = self.path.read_bytes()
        with self.assertRaises(JournalError):
            RunJournal.open(self.path)
        self.assertEqual(self.path.read_bytes(), raw)
        with Journal.open(self.path) as book:
            self.assertEqual((book.events, book.checkpoint), prior)
            self.assertEqual(book.apply(Funding("next", 2)), "accepted")

    def test_final_account_event_order_must_match_operations(self):
        with self.create() as j:
            j.process(1, signal())
            j.process(2, quote())
            j.process(3, Settlement("f", C, 230, 230, 1))
            j.advance(4, 230)
            j.advance(5, 231)
            self.assertEqual([e.event_id for e in j.account.events], ["r:entry", "r:funding:f"])
            prior = visible(j)
        raw = self.path.read_bytes()
        stage = ResearchRun._stage

        def reorder(run, call, value):
            state, result = stage(run, call, value)
            if call == "advance" and value == 231:
                # All the events have already been emitted. Only the order
                # in the final account changes, leaving the digest intact.
                events = state.account._events
                events["r:entry"] = events.pop("r:entry")
            return state, result

        with patch.object(ResearchRun, "_stage", reorder), self.assertRaisesRegex(JournalError, "history"):
            with RunJournal.open(self.path):
                self.fail("accepted a reordered account")
        self.assertEqual(self.path.read_bytes(), raw)
        with RunJournal.open(self.path) as j:
            self.assertEqual(visible(j), prior)
            j.resume(5)
            self.assertEqual(j.advance(6, 232), "accepted")

    def test_state_digest_covers_trace_private_cost_and_new_fields(self):
        with self.create() as j:
            j.process(1, signal())
            j.process(2, quote())
            j.advance(3, 220)
            prior = visible(j)
        before = self.path.read_bytes()
        stage = ResearchRun._stage

        def changed(run, call, value):
            state, result = stage(run, call, value)
            if call == "advance":
                if change == "trace":
                    state.trace.pop()
                elif change == "basis":
                    a = state.account
                    a._position = replace(a._position, cost=D("10.000"))
                else:
                    state.future_field = 42
            return state, result

        for change in ("trace", "basis", "future"):
            with self.subTest(change=change), patch.object(ResearchRun, "_stage", changed):
                with self.assertRaisesRegex(JournalError, "checkpoint"):
                    RunJournal.open(self.path)
            self.assertEqual(self.path.read_bytes(), before)
            with RunJournal.open(self.path) as j:
                self.assertEqual(visible(j), prior)
                self.unchanged(j, lambda: j.advance(3, 220))

    def test_engine_fingerprint_ignores_location_and_line_endings(self):
        def fingerprint(place, newline, extra=b""):
            root = self.path.parent / place
            for folder in ("ledger", "research"):
                (root / folder).mkdir(exist_ok=True, parents=True)
                content = folder.encode() + newline + (extra if folder == "ledger" else b"")
                (root / folder / "sample.py").write_bytes(content)
            with patch.object(journal, "__file__", str(root / "research" / "sample.py")):
                return journal._fingerprint()

        version = fingerprint("one", b"\n")
        self.assertEqual(fingerprint("two", b"\r\n"), version)
        self.assertNotEqual(fingerprint("two", b"\r\n", b"changed"), version)

    def test_tampering_is_refused_without_repair(self):
        with RunJournal.create(self.path, "r", replace(BASE, long=None), 10000) as j:
            j.process(1, signal())
            self.assertEqual(j.account.events, (OrderRejection("r:entry", "NO_LEVELS"),))
            j.process(2, quote())
            j.process(3, trade(220, 100))
            j.advance(4, 220)
            prior = visible(j)
        original = self.path.read_bytes()
        for change in (
            "UPDATE metadata SET schema_version=2", "UPDATE metadata SET engine_version='other'",
            "UPDATE metadata SET format='other'", "DELETE FROM metadata",
            "UPDATE metadata SET config=config||' '", "UPDATE metadata SET opening_cash='10000.0'",
            "DELETE FROM operations WHERE seq=2", "DELETE FROM operations WHERE seq=4",
            "UPDATE operations SET seq=-seq WHERE seq IN(2,3); UPDATE operations SET seq=5+seq WHERE seq<0",
            "UPDATE operations SET call='conclude' WHERE seq=4",
            "UPDATE operations SET result='duplicate' WHERE seq=3",
            "UPDATE operations SET value=value||' ' WHERE seq=2",
            "UPDATE operations SET value=replace(value,'100','101') WHERE seq=2",
            "UPDATE operations SET value='not json' WHERE seq=1",
            "UPDATE operations SET value='true' WHERE seq=4",
            "UPDATE events SET operation_seq=2", "UPDATE events SET reason='TICK'",
            "UPDATE events SET amount='0'", "DELETE FROM events", "DELETE FROM checkpoint",
            "UPDATE checkpoint SET digest='x'", "UPDATE checkpoint SET cash='10000.0'",
            "UPDATE checkpoint SET event_count=0", "DROP TABLE operations",
            "CREATE INDEX extra ON operations(result)",
        ):
            with self.subTest(change=change):
                with closing(sqlite3.connect(self.path)) as db:
                    db.executescript(change)
                damaged = self.path.read_bytes()
                self.assertNotEqual(damaged, original)
                with self.assertRaises(JournalError):
                    RunJournal.open(self.path)
                self.assertEqual(self.path.read_bytes(), damaged)
                self.path.write_bytes(original)
                with RunJournal.open(self.path) as j:
                    self.assertEqual(visible(j), prior)
                    j.resume(4)
                    self.assertEqual(j.advance(5, 221), "accepted")
                self.path.write_bytes(original)
