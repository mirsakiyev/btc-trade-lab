"""Offline SuperTrend restart at numbered calls, commits and real process exits."""

import json
import subprocess
import sys
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import PropertyMock, patch

from btclab.ledger import JournalError, WriterBusyError
from btclab.research import ContinuityError, Levels, Mark, ResearchError, RunJournal
from btclab.research.journal import _dump
from btclab.supertrend_replay import run_supertrend_trades
from btclab.supertrend_restart import resume_supertrend_trades as resume, start_supertrend_trades as start
from tests.supertrend_restart_child import EXIT, interrupt
from tests.test_gap_recovery import events
from tests.test_open_gap_recovery import (
    CASES, LONG, REPAIR, SHORT, T10, T12, T13, T14, T20, T25, example, opportunity, payments,
)
from tests.test_supertrend_trades import (
    CONFIG, EXAMPLE, PRICES, START, STOP, T15, T21, entry, example_market, minutes, snapshot, trace,
)


def gap(side=LONG, case="touch", through=T20):
    rows, recovery = example(side, case, through)
    market = side.opening + payments() + opportunity(side)
    market += entry(2, T20, side.side, side.next_close, side.next_price)
    return dict(run_id="r", config=side.config, opening_cash=10000, minutes=rows, market=market, recovery=recovery)


def trades():
    return dict(run_id="r", config=CONFIG, opening_cash=10000, minutes=minutes(START, PRICES),
                market=example_market())


# Call numbers in the two fixtures, including advances before signals.
LAST_PAYMENT, REPAIR_CALL = 11, 14  # LONG has two extra calls for the early rejected signal.
STOP_CALL = 19
COUNTS = {"gap": 21, "trades": 24}
CASH = {LONG: (D("9995.1523225"), D("9993.9523225"), D("9745.6013008")),
        SHORT: (D("9995.22328"), D("9994.02328"), D("9745.4286048"))}


class Interrupted(BaseException):
    pass


def stop():
    raise Interrupted


class RestartTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "run.sqlite"

    def cut(self, data, seq, boundary="after_commit"):
        with self.assertRaises(Interrupted):
            interrupt(self.path, data, seq, boundary, stop)
        with RunJournal.open(self.path) as stored:
            self.assertTrue(stored.paused)
            self.assertEqual(stored.sequence, seq if boundary == "after_commit" else seq - 1)

    def compare(self, journal, data, count):
        self.assertFalse(journal.paused)
        self.assertRegex(journal.run_id, r"^r:[0-9a-f]{64}$")
        self.assertEqual([row[0] for row in journal._ops], list(range(1, count + 1)))
        run = run_supertrend_trades(**dict(data, run_id=journal.run_id))
        for advance in (False, True):
            if advance:
                run.advance(run.clock)
                journal.advance(journal.sequence + 1, run.clock)
            self.assertEqual(snapshot(journal), snapshot(run))
            self.assertEqual(_dump(vars(journal._run._state)), _dump(vars(run._state)))

    def test_uninterrupted_and_in_memory_only(self):
        data = trades()
        with patch.object(RunJournal, "create", side_effect=AssertionError):
            run_supertrend_trades(**data)
        self.assertFalse(self.path.exists())
        with start(self.path, **data) as j:
            self.assertEqual([(n, raw) for n, call, raw, _ in j._ops if call == "advance"],
                             [(6, str(T15 - 1)), (13, str(T21 - 1))])
            self.compare(j, data, COUNTS["trades"])
            self.assertTrue(all(e.event_id.startswith(j.run_id + ":") for e in j.account.events))
            self.assertEqual(j.cash, EXAMPLE[-1].cash)

    def test_example_restart_at_121430(self):
        for (side, case), outcome in CASES.items():
            with self.subTest(side=side.side, case=case):
                data = gap(side, case)
                entered, paid, next_cash = CASH[side]
                offset = 0 if side == LONG else 2
                self.cut(data, LAST_PAYMENT - offset)
                with RunJournal.open(self.path) as j:
                    self.assertEqual((j.clock, j.last_operation.value.source_id), (T14 + 20000, "last"))
                    self.assertEqual((j.status, j.cash, j.position, j.protection, j.pending_exit),
                                     ("RECOVERING", paid, side.sign * side.qty, Levels(side.stop), None))
                    self.assertEqual(events(j, "FILL", "price", "quantity", "fee", "cash"),
                                     [(T10 + 210, side.price, side.qty, side.fee, entered)])
                    self.assertEqual(events(j, "FUNDING", "amount", "cash"), [(T12 - 30000, D("-1.20"), paid)])
                    self.assertEqual(events(j, "DEFERRED", "source_id"), [(T14 + 10000, "during")])
                    self.assertEqual([r.source_id for r in j._run._state.settlements], ["last"])
                with resume(self.path, **data) as j:
                    self.assertEqual((j.status, j.cash), ("HEALTHY", outcome.cash))
                    self.assertEqual(events(j, "REPAIRED"), [(REPAIR,)])
                    posted = [(T12 - 30000, D("-1.20")), (REPAIR, D(".80"))]
                    if case == "quiet":
                        posted.append((REPAIR, D("-.50")))
                        self.assertEqual(events(j, "NO_HIT"), [(REPAIR,)])
                    else:
                        self.assertEqual(events(j, "FILL", "reference", "price", "fee", "cash")[1:],
                                         [(REPAIR, outcome.reference, outcome.price, outcome.fee, outcome.cash)])
                        self.assertEqual(events(j, "EXCLUDED", "amount"), [(REPAIR, D("-.50"))])
                    self.assertEqual(events(j, "FUNDING", "amount"), posted)
                    self.compare(j, data, COUNTS["gap"] - offset)
                    if case == "touch":
                        self.assertEqual(events(j, "FILL", "price", "quantity")[-1],
                                         (T20 + 210, side.next_price, D(".096")))
                        self.assertEqual((j.cash, j.position, j.protection),
                                         (next_cash, side.sign * D(".096"), Levels(side.next_stop)))
                        self.assertEqual(trace(j, "PRETRADE")[-1].data["risk_budget"], side.budget)
                    elif case == "quiet":
                        self.assertEqual((j.cash, j.position, j.protection),
                                         (outcome.cash, side.sign * side.qty, Levels(side.stop)))
                self.path.unlink()

    def test_every_call_and_both_sides_of_critical_commits(self):
        # A fill or payment often posts on the call that ends the previous millisecond.
        for case, fixture, critical in (
            ("gap", gap, (7, 8, REPAIR_CALL, 16)),
            ("trades", trades, (5, 6, 7, 10, 12, 13, 14, 17, STOP_CALL, 21)),
        ):
            data, count = fixture(), COUNTS[case]
            for boundary, numbers in (("before_write", (1,)), ("before_commit", critical),
                                      ("after_commit", range(1, count + 1))):
                for number in numbers:
                    with self.subTest(case=case, boundary=boundary, call=number):
                        self.cut(data, number, boundary)
                        with resume(self.path, **data) as j:
                            self.compare(j, data, count)
                            if case == "trades":
                                self.assertEqual(j.cash, EXAMPLE[-1].cash)
                                self.assertEqual([r.data["fee"] for r in trace(j, "FILL")],
                                                 [fee for t in EXAMPLE for fee in (t.entry_fee, t.exit_fee) if fee])
                                self.assertEqual([r.data["amount"] for r in trace(j, "FUNDING")],
                                                 [t.payment for t in EXAMPLE if t.payment])
                        self.path.unlink()

    def test_in_progress_across_several_interruptions(self):
        data = trades()
        for number, reason, at in ((7, "REVERSAL", T15), (STOP_CALL, "STOP", STOP)):
            self.cut(data, number)
            with RunJournal.open(self.path) as j:
                self.assertEqual((j.clock, j.pending_exit.data["reason"], j.pending_exit.data["eligible_at"]),
                                 (at, reason, at + 200))
                self.assertEqual(j.protection, Levels(EXAMPLE[0 if number == 7 else 2].stop))
            if reason == "REVERSAL":
                self.cut(data, 10)
                with RunJournal.open(self.path) as j:
                    self.assertEqual((j.cash, j.position, j.pending_exit, j._run._state.attempt),
                                     (EXAMPLE[0].cash, 0, None, T15 + 410))
        with resume(self.path, **data) as j:
            self.compare(j, data, COUNTS["trades"])

    def test_open_gap_then_accepted_repair_in_open_millisecond(self):
        data = gap()
        for number, at in ((8, T12), (REPAIR_CALL, REPAIR)):
            self.cut(data, number)
            with RunJournal.open(self.path) as j:
                state = j._run._state
                self.assertEqual((j.clock, j.status, j.cash, j.protection, state.sealed),
                                 (at, "RECOVERING", CASH[LONG][1], Levels(LONG.stop), False))
                self.assertFalse(trace(j, "REPAIRED"))
                if at == T12:
                    self.assertIsNone(state.end)
                else:
                    self.assertEqual(state.pending_repair[0], data["recovery"][2])
                    self.assertEqual([r.source_id for r in state.deferred], ["during", "last"])
        with resume(self.path, **data) as j:
            self.compare(j, data, COUNTS["gap"])

    def test_unresolved_stays_frozen(self):
        data = gap(through=T25)
        data["market"][4] = replace(payments()[1], effective_at=T13 + 30000)
        self.cut(data, 16)
        with RunJournal.open(self.path) as j:
            frozen = j.status, j.position, j.protection, j.cash, j.account.events
            self.assertEqual(frozen[:4], ("UNRESOLVED", LONG.qty, Levels(LONG.stop), CASH[LONG][1]))
        with resume(self.path, **data) as j:
            self.compare(j, data, COUNTS["gap"] + 2)
            self.assertEqual((j.status, j.position, j.protection, j.cash, j.account.events), frozen)
            self.assertEqual(events(j, "MISSED", "reason")[-2:], [(T20, "UNRESOLVED"), (T25, "UNRESOLVED")])

    def test_completed_and_caller_clock_calls_are_unchanged(self):
        data = gap()
        with start(self.path, **data) as j:
            expected = j.sequence, _dump(vars(j._run._state))
        for clocks in (False, True):
            if clocks:
                with resume(self.path, **data) as j:
                    j.advance(j.sequence + 1, j.clock)
                    j.conclude(j.sequence + 1, j.clock + 1000)
                    expected = j.sequence, _dump(vars(j._run._state))
            before = self.path.read_bytes()
            for _ in range(3):
                with patch.object(RunJournal, "_apply", side_effect=AssertionError), resume(self.path, **data) as j:
                    self.assertFalse(j.paused)
                    self.assertEqual((j.sequence, _dump(vars(j._run._state))), expected)
                self.assertEqual(self.path.read_bytes(), before)

    def refused(self, data, error=ContinuityError):
        before = self.path.read_bytes()
        with self.assertRaises(error), resume(self.path, **data):
            self.fail("unexpectedly resumed the journal")
        self.assertEqual(self.path.read_bytes(), before)

    def test_whole_input_pinned_even_before_repair(self):
        data = gap()
        self.cut(data, LAST_PAYMENT)
        rows, market = data["minutes"], data["market"]
        (bar, at), rest = rows[0], rows[1:]
        a, b, repair = data["recovery"]
        first, last = repair.bars
        changes = [
            dict(run_id="other"), dict(opening_cash=9999), dict(config=replace(LONG.config, quote_age_ms=251)),
            dict(minutes=[(bar, at + 1), *rest]), dict(minutes=[(replace(bar, high=100101), at), *rest]),
            dict(minutes=[(replace(bar, volume=2), at), *rest]),
            dict(minutes=[(replace(bar, volume="1.0"), at), *rest]),
            dict(minutes=rows[::-1]), dict(minutes=rows + [rows[0]]),
            dict(market=market[:-1]), dict(market=market + [market[-1]]),
            dict(market=market[:6] + [market[7], market[6]] + market[8:]),
            dict(recovery=(replace(a, at=a.at + 1), b, repair)),
            dict(recovery=(a, b, replace(repair, discovered_at=REPAIR + 1))),
            dict(recovery=(a, b, replace(repair, bars=repair.bars[::-1]))),
            dict(recovery=(a, b, replace(repair, bars=(first, replace(last, volume=2))))),
        ]
        for i in (0, len(market) - 1):
            record = market[i]
            for fields in (dict(price=record.price + 1), dict(price=str(record.price) + ".0"),
                           dict(available_at=record.available_at + 1)):
                changes.append(dict(market=market[:i] + [replace(record, **fields)] + market[i + 1:]))
        for index, change in enumerate(changes):
            with self.subTest(change=index):
                self.refused(data | change)
        # Reordering records at different times and repeating recovery reports leave the calls unchanged.
        repeat = replace(repair, discovered_at=T20, bars=repair.bars[::-1])
        same = dict(data, opening_cash="10000.00", config=replace(LONG.config, quantity=".09650"),
                    market=sorted(market, key=lambda r: -r.available_at),
                    recovery=(repeat, b, repair, a, a, repair))
        with resume(self.path, **same) as j:
            self.compare(j, data, COUNTS["gap"])

    def test_reordered_simultaneous_copies_of_the_signal_minute(self):
        data = gap()
        rows = data["minutes"]
        i = next(i for i, (_, at) in enumerate(rows) if at == T10)
        other = (replace(rows[i][0], volume="1.0"), T10)
        self.cut(dict(data, minutes=rows[:i + 1] + [other] + rows[i + 1:]), LAST_PAYMENT)
        self.refused(dict(data, minutes=rows[:i] + [other] + rows[i:]))

    def test_foreign_run_wrong_stored_call_and_extra_record(self):
        mark = Mark("m", "BTC", 0, 1, 2)
        data = dict(run_id="r", config=CONFIG, opening_cash=10000, minutes=[], market=[mark])
        with RunJournal.create(self.path, "r", CONFIG, 10000):
            pass
        self.refused(data)
        self.path.unlink()
        for other in (replace(mark, available_at=2), replace(mark, price="2.0"), None):
            self.cut(data, 1, "before_write")
            with RunJournal.open(self.path) as j:
                j.resume(0)
                if other is None:
                    j.advance(1, 1)
                else:
                    j.process(1, other)
            self.refused(data)
            self.path.unlink()
        with start(self.path, **data) as j:
            j.conclude(2, 2)
            self.assertEqual(j.process(3, mark), "duplicate")
        self.refused(data)

    def test_invalid_input_before_any_file_access(self):
        data = gap()
        a, b, repair = data["recovery"]
        for changes in (dict(config=None, minutes=None), dict(minutes=None, market=[None]),
                        dict(run_id=""), dict(opening_cash=0), dict(minutes=data["minutes"][1::2]),
                        dict(market=data["market"] + [replace(LONG.opening[0], price=1)]),
                        dict(recovery=(replace(a, at=a.at - 1), b, repair))):
            invalid = data | changes
            with self.assertRaises(ResearchError) as original:
                run_supertrend_trades(**invalid)
            for function, method in ((start, "create"), (resume, "open")):
                with (patch.object(RunJournal, method, side_effect=AssertionError),
                      self.assertRaises(ResearchError) as caught):
                    function(self.path, **invalid)
                if len(changes) == 1:
                    self.assertIs(type(caught.exception), type(original.exception))
                    self.assertEqual(caught.exception.args, original.exception.args)
                self.assertFalse(self.path.exists())

    def test_repeated_minute_delivery_time_range(self):
        data = gap()
        rows = data["minutes"]
        first = rows[0][0]
        for at in (2**60 + 1, 10**640):
            invalid = dict(data, minutes=[*rows, (first, at)])
            run_supertrend_trades(**invalid)
            for function in (start, resume):
                with self.assertRaises(ResearchError), function(self.path, **invalid):
                    self.fail("accepted an out-of-range delivery time")
                self.assertFalse(self.path.exists())

        valid = dict(data, minutes=[*rows, (first, 2**60)])
        self.cut(valid, LAST_PAYMENT)
        with resume(self.path, **valid) as j:
            self.compare(j, valid, COUNTS["gap"])

    def test_file_lifetime_and_exclusive_writer(self):
        data = gap()
        with self.assertRaises(JournalError):
            resume(self.path, **data)
        self.assertFalse(self.path.exists())
        with start(self.path, **data):
            self.refused(data, WriterBusyError)
        before = self.path.read_bytes()
        with self.assertRaises(JournalError):
            start(self.path, **data)
        self.assertEqual(self.path.read_bytes(), before)
        # Keep a reference so garbage collection cannot hide a leaked handle.
        with RunJournal.open(self.path) as held, patch.object(RunJournal, "open", return_value=held):
            with patch.object(RunJournal, "config", new_callable=PropertyMock, side_effect=Interrupted):
                self.refused(data, Interrupted)
            with self.assertRaises(JournalError):
                _ = held.sequence
        with resume(self.path, **data):
            self.refused(data, WriterBusyError)

    def test_abrupt_exit_and_fresh_process(self):
        def child(case, *args):
            return subprocess.run([sys.executable, "-B", "-m", "tests.supertrend_restart_child",
                                   str(self.path), case, *args], capture_output=True, text=True, timeout=10)

        for case, number, boundary in (
            ("gap", LAST_PAYMENT, "after_commit"), ("gap", REPAIR_CALL, "before_commit"),
            ("gap", REPAIR_CALL, "after_commit"), ("trades", STOP_CALL, "after_commit"),
        ):
            with self.subTest(case=case, call=number, boundary=boundary):
                crash = child(case, str(number), boundary)
                self.assertEqual(crash.returncode, EXIT, crash.stderr)
                self.assertEqual(crash.stdout.strip(), f"{number} {boundary}")
                result = child(case)
                self.assertEqual(result.returncode, 0, result.stderr)
                run_id, seq, state = json.loads(result.stdout)
                data = gap() if case == "gap" else trades()
                run = run_supertrend_trades(**dict(data, run_id=run_id))
                run.advance(run.clock)
                self.assertEqual(seq, COUNTS[case] + 1)
                self.assertEqual(state, json.loads(_dump(vars(run._state))))
                self.path.unlink()
