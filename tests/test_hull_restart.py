"""Offline Hull Suite restart at numbered calls, commits and real process exits."""

import json
import subprocess
import sys
import unittest
from dataclasses import replace
from decimal import Decimal as D
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from btclab import hull_restart
from btclab.hull_replay import run_hull_suite
from btclab.hull_restart import resume_hull_suite as resume, start_hull_suite as start
from btclab.ledger import JournalError, WriterBusyError
from btclab.research import ContinuityError, Levels, Mark, ResearchError, RunJournal, Settlement, Trade
from btclab.research.journal import _dump
from btclab.supertrend_restart import resume_supertrend_trades, start_supertrend_trades
from tests.supertrend_restart_child import EXIT, interrupt
from tests.test_hull_gap_recovery import (
    END, HIT, HULL, LATER, OPEN, PAYMENTS, QTY, QUIET, REPAIR, START, T8, T10, T12, T16, T20,
    THROUGH, TOUCH, TREND, events, history, identity, split,
)
from tests.test_hull_replay import (
    CLOSES, CONFIG, EXAMPLE, STOP, T, U, bid, end, entry, minutes, snapshot, trace,
)
from tests.test_supertrend_restart import Interrupted, SHORT, gap, stop, trades


# The next record at a later time seals the preceding millisecond.
LAST_PAYMENT, BACKFILL, NOON_SELL, PENDING = 9, 11, 12, 13
COUNT, STOP_COUNT = 18, 20
PAID = D("9993.9523225")
AFTER_REPAIR = (Trade("again", "BTC", "last", REPAIR + 1, REPAIR + 1, 97900),
                bid("again-out", REPAIR + 201, 97890))


def example(case=QUIET, prefix=None):
    special = {
        T8: (100479, 100479, 100470, 100479),
        START: (100479, 100479, 98700, 98800),
        HIT: case.minute,
        END: (case.minute[-1], 98600, min(case.minute[-1], 98510), 98510),
        T12: (98510, 98510, 97900 if case.reference else 98500, 98510),
        T16: (98700, 98700, 98690, 98700),
    }
    if prefix is None:
        prefix = history([100000] * 62)
    rows = history([100479, 98510, 98700, 104000], prefix, special)
    live, recovery = split(rows, 64 * 240 - 3, REPAIR, 2)
    market = OPEN + PAYMENTS + [bid("missed", REPAIR, 98510)] + LATER
    if case.reference:
        market.extend(AFTER_REPAIR)
    return dict(run_id="r", config=HULL, opening_cash=10000, minutes=live, market=market, recovery=recovery)


def small():
    rows = history([100000])[:5]
    rows[-1] = replace(rows[-1][0], volume=0), rows[-1][1]
    first, last = rows[0][0].start, rows[-1][1]
    live, recovery = split(rows, 1, last, 2)
    market = [Mark("a", "BTC", first, first, 100000), bid("b", first, 99990),
              Trade("c", "BTC", "last", last - 1, last - 1, 100000)]
    return dict(run_id="r", config=HULL, opening_cash=10000, minutes=live, market=market, recovery=recovery)


def reference(data, run_id):
    run = run_hull_suite(**dict(data, run_id=run_id))
    before = snapshot(run), _dump(vars(run._state))
    run.advance(run.clock)
    return before, (snapshot(run), _dump(vars(run._state)))


def expected_id(name, data, ops):
    """Hash the original deliveries and the actual stored calls, independent of the configuration."""
    digest = sha256(f"{name}\n".encode())
    for bar, at in data["minutes"]:
        digest.update(f"{_dump(bar)}\n{at}\n".encode())
    for _, call, raw, _ in ops:
        digest.update(f'"{call}"\n{raw}\n'.encode())
    return "r:" + digest.hexdigest()


class HullRestartTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "run.sqlite"

    def cut(self, data, number, boundary="after_commit"):
        with self.assertRaises(Interrupted):
            interrupt(self.path, data, number, boundary, stop, (start, resume))

    def compare(self, j, data, count, expected=None):
        self.assertFalse(j.paused)
        self.assertRegex(j.run_id, r"^r:[0-9a-f]{64}$")
        self.assertEqual([(n, call) for n, call, _, _ in j._ops],
                         [(n, "process") for n in range(1, count + 1)])
        before, after = expected or reference(data, j.run_id)
        self.assertEqual((snapshot(j), _dump(vars(j._run._state))), before)
        j.advance(j.sequence + 1, j.clock)
        self.assertEqual((snapshot(j), _dump(vars(j._run._state))), after)
        self.assertTrue(all(e.event_id.startswith(j.run_id + ":") for e in j.account.events))

    def refused(self, data, error=ContinuityError, function=resume):
        before = self.path.read_bytes()
        with self.assertRaises(error) as caught, function(self.path, **data):
            self.fail("unexpectedly accepted the file")
        self.assertIs(type(caught.exception), error)
        self.assertEqual(self.path.read_bytes(), before)

    def test_uninterrupted_and_in_memory_only(self):
        data = small()
        with patch.object(RunJournal, "create", side_effect=AssertionError):
            run_hull_suite(**data)
        self.assertFalse(self.path.exists())
        with start(self.path, **data) as j:
            self.compare(j, data, 6)
            self.assertEqual(len(trace(j, "REPAIRED")), 1)

    def test_example_restart_at_115930(self):
        prefix = history([100000] * 62)
        for case, fee in ((QUIET, "4.9031285"), (TOUCH, "4.8719315"), (THROUGH, "4.845934")):
            with self.subTest(minute=case.minute):
                data = example(case, prefix)
                self.cut(data, LAST_PAYMENT)
                with RunJournal.open(self.path) as j:
                    self.assertEqual(j.sequence, LAST_PAYMENT)
                    self.assertEqual((j.clock, j.last_operation.value.source_id), (END + 20000, "last"))
                    self.assertEqual((j.status, j.cash, j.position, j.protection, j.pending_exit),
                                     ("RECOVERING", PAID, QTY, Levels(98000), None))
                    self.assertEqual(events(j, "FILL", "quantity", "price", "fee", "cash"),
                                     [(T8 + 210, QTY, 100470, D("4.8476775"), D("9995.1523225"))])
                    self.assertEqual(events(j, "FUNDING", "amount", "cash"), [(T10, D("-1.20"), PAID)])
                    self.assertEqual(events(j, "DEFERRED", "source_id"), [(END + 10000, "during")])
                    self.assertEqual(j._run._state.settlements, [PAYMENTS[-1]])
                if case == QUIET:
                    # Only the last buy is delayed, long after the stored calls.
                    rows = data["minutes"]
                    bar, at = rows[-1]
                    self.refused(dict(data, minutes=rows[:-1] + [(bar, at + 1)]))
                    del rows
                elif case == TOUCH:
                    self.refused(dict(data, market=data["market"][:-len(AFTER_REPAIR)]))
                with resume(self.path, **data) as j:
                    if case == QUIET:
                        self.assertEqual(j.run_id, expected_id("hull suite", data, j._ops))
                    else:
                        for n, record in enumerate(AFTER_REPAIR, NOON_SELL + 1):
                            self.assertEqual(j._ops[n - 1], (n, "process", _dump(record), "accepted"))
                            self.assertEqual(_dump(j._run._state.seen[record.source_id]), _dump(record))
                    self.compare(j, data, STOP_COUNT if case.reference else COUNT)
                    self.check_outcome(j, case, D(fee))
                self.path.unlink()
                del data

    def check_outcome(self, j, case, fee):
        self.assertEqual(events(j, "REPAIRED", "interval"), [(REPAIR, (START, END))])
        skipped = [(REPAIR, identity(T12), "RECOVERING")]
        paid = [(T10, D("-1.20"), PAID), (REPAIR, D(".80"), D("9994.7523225"))]
        if case.reference is None:
            paid.append((REPAIR, D("-.50"), case.repaired_cash))
            self.assertEqual(events(j, "NO_HIT"), [(REPAIR,)])
            at = T16 + 200
            self.assertEqual(events(j, "TRIGGER", "reason", "request_id", "eligible_at"),
                             [(T16, "STRATEGY", identity(T16), at)])
        else:
            at = REPAIR
            skipped.append((T16, identity(T16), "FLAT"))
            self.assertEqual(events(j, "TRIGGER", "reason"), [(REPAIR, "STOP")])
            self.assertEqual(events(j, "FILL", "reference", "cash")[1], (REPAIR, case.reference, case.repaired_cash))
            self.assertEqual(events(j, "EXCLUDED", "amount", "reason"), [(REPAIR, D("-.50"), "AFTER_EXIT")])
        self.assertEqual(events(j, "SKIPPED", "request_id", "reason"), skipped)
        self.assertEqual(events(j, "FUNDING", "amount", "cash"), paid)
        self.assertEqual(events(j, "FILL", "side", "quantity", "price", "fee", "cash")[1:], [
            (at, "sell", QTY, case.price, case.fee, case.funds),
            (T20 + 210, "buy", case.qty, 103990, fee, case.cash)])
        self.assertEqual(events(j, "PRETRADE", "price", "funds", "risk_budget", "quantity", "stop")[-2:], [
            (T20, 104000, case.funds, case.budget, case.qty, case.stop),
            (T20 + 210, 103990, case.funds, case.budget, case.qty, case.stop)])
        self.assertEqual((j.status, j.position, j.protection, j.pending_exit, j.cash),
                         ("HEALTHY", case.qty, Levels(case.stop), None, case.cash))

    def test_every_call_and_critical_writes(self):
        data = example()
        # Seal the final quote so that the second entry also posts on a numbered record.
        data["market"].append(bid("after", T20 + 211, 103980))
        prepared = hull_restart._prepare(**data)
        expected = reference(data, prepared[0][0])
        # First entry, first payment, repair, both sells, deferred payments, exit and second entry.
        critical = (5, 6, BACKFILL, NOON_SELL, PENDING, 15, COUNT + 1)
        with patch.object(hull_restart, "_prepare", new=lambda *args: prepared):
            for boundary, numbers in (("before_write", critical), ("before_commit", critical),
                                      ("after_commit", range(1, COUNT + 2))):
                for number in numbers:
                    with self.subTest(call=number, boundary=boundary):
                        self.cut(data, number, boundary)
                        with RunJournal.open(self.path) as j:
                            self.assertTrue(j.paused)
                            self.assertEqual(j.sequence, number if boundary == "after_commit" else number - 1)
                            if BACKFILL - 1 <= j.sequence <= NOON_SELL:
                                self.check_repair_and_sell(j, data["recovery"][2])
                            elif j.sequence == PENDING:
                                self.check_pending_exit(j)
                        with resume(self.path, **data) as j:
                            self.compare(j, data, COUNT + 1, expected)
                            self.check_outcome(j, QUIET, D("4.9031285"))
                        self.path.unlink()

    def check_repair_and_sell(self, j, repair):
        state = j._run._state
        self.assertEqual((j.clock, j.status, j.cash, j.position, j.protection, state.sealed),
                         (REPAIR, "RECOVERING", PAID, QTY, Levels(98000), False))
        self.assertEqual([s.source_id for s in state.deferred], ["during", "last"])
        self.assertFalse(trace(j, "REPAIRED"))
        if j.sequence < BACKFILL:
            self.assertIsNone(state.pending_repair)
        else:
            self.assertEqual(state.pending_repair[0], repair)
        self.assertEqual(events(j, "SKIPPED", "request_id", "reason"),
                         [(REPAIR, identity(T12), "RECOVERING")] if j.sequence == NOON_SELL else [])

    def check_pending_exit(self, j):
        self.assertEqual((j.clock, j.cash, j.position, j.protection),
                         (T16, QUIET.repaired_cash, QTY, Levels(98000)))
        self.assertEqual(j.pending_exit, trace(j, "TRIGGER")[0])
        self.assertEqual(events(j, "TRIGGER", "reason", "request_id", "eligible_at"),
                         [(T16, "STRATEGY", identity(T16), T16 + 200)])

    def test_unresolved_stays_frozen(self):
        data = example(TOUCH)
        a, b, repair = data["recovery"]
        data["recovery"] = a, replace(b, at=END - 1), repair
        data["market"].append(bid("after", REPAIR + 1, 98510))
        self.cut(data, NOON_SELL + 1)
        with RunJournal.open(self.path) as j:
            frozen = j.status, j.position, j.protection, j.cash, j.account.events
            self.assertEqual(frozen[:4], ("UNRESOLVED", QTY, Levels(98000), D("9994.7523225")))
            self.assertEqual(events(j, "UNRESOLVED", "reason"), [(REPAIR, "PARTIAL")])
        with resume(self.path, **data) as j:
            self.compare(j, data, STOP_COUNT + 1)
            self.assertEqual((j.status, j.position, j.protection, j.cash, j.account.events), frozen)
            self.assertEqual(events(j, "SKIPPED", "reason")[-1], (T16, "UNRESOLVED"))
            self.assertEqual(events(j, "MISSED", "reason"), [(T20, "UNRESOLVED")])

    def test_three_trades_across_several_interruptions(self):
        rows = minutes(CLOSES, lows={T: 100990, end(76): 105480, end(78): 112490, STOP - 30000: 109790})
        market = [
            *entry(1, T, 101000, 100990), Settlement("p1", "BTC", U, U, "-1.20"),
            bid("out1", end(76) + 200, 105480), *entry(2, end(78), 112500, 112490),
            Trade("stop", "BTC", "last", STOP, STOP, "109794.6"), bid("out2", STOP + 200, 109780),
            *entry(3, end(79), 114500), Settlement("p3", "BTC", end(80), end(80), ".75"),
        ]
        data = dict(run_id="r", config=CONFIG, opening_cash=10000, minutes=rows, market=market[::-1])
        for i, (number, at, reason) in enumerate(((18, end(76), "STRATEGY"), (25, STOP, "STOP"))):
            self.cut(data, number)
            with RunJournal.open(self.path) as j:
                self.assertEqual((j.clock, j.pending_exit.data["reason"], j.protection),
                                 (at, reason, Levels(EXAMPLE[i].stop)))
        with resume(self.path, **data) as j:
            self.compare(j, data, 32)
            self.assertEqual(events(j, "IGNORED", "reason"),
                             [(end(n), "POSITION_OPEN") for n in (*range(64, 76), 80)])
            self.assertEqual(events(j, "SKIPPED", "reason"), [(end(77), "FLAT")])
            self.assertEqual(events(j, "PRETRADE", "risk_budget", "quantity", "stop")[::2],
                             [(end(t.candle), t.budget, t.quantity, t.stop) for t in EXAMPLE])
            self.assertEqual([r.data["amount"] for r in trace(j, "FUNDING")], [t.payment for t in EXAMPLE if t.payment])
            fills = trace(j, "FILL")
            cash = D(10000)
            for i, t in enumerate(EXAMPLE):
                opening = fills[2 * i].data
                self.assertEqual((opening["price"], opening["quantity"], opening["fee"]),
                                 (t.entry, t.quantity, t.entry_fee))
                if t.exit is not None:
                    closing = fills[2 * i + 1].data
                    self.assertEqual((closing["price"], closing["fee"], closing["cash"], closing["cash"] - cash),
                                     (t.exit, t.exit_fee, t.cash, t.net))
                cash = t.cash
            self.assertEqual((j.cash, j.position, j.protection), (cash, EXAMPLE[-1].quantity, Levels(EXAMPLE[-1].stop)))

    def test_repeated_resume_with_and_without_caller_clocks(self):
        data = small()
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

    def test_input_identity_before_and_after_interruption(self):
        data = small()
        self.cut(data, 3)
        rows, market = data["minutes"], data["market"]
        (bar, at), rest = rows[0], rows[1:]
        a, b, repair = data["recovery"]
        first, last = repair.bars
        changes = [
            dict(run_id="other"), dict(run_id="R"), dict(opening_cash=9999),
            dict(config=replace(HULL, quote_age_ms=251)),
            dict(minutes=[(bar, at + 1), *rest]), dict(minutes=[(replace(bar, high=100001), at), *rest]),
            dict(minutes=[(replace(bar, volume=2), at), *rest]),
            dict(minutes=[(replace(bar, volume="1.0"), at), *rest]),
            dict(minutes=rows[::-1]), dict(minutes=rows + [rows[0]]),
            dict(market=market[:-1]), dict(market=market + [market[-1]]),
            dict(market=[market[1], market[0], market[2]]),
            dict(recovery=(replace(a, at=a.at + 1), b, repair)),
            dict(recovery=(a, replace(b, at=b.at - 1), repair)),
            dict(recovery=(a, b, replace(repair, discovered_at=repair.discovered_at + 1))),
            dict(recovery=(a, b, replace(repair, bars=repair.bars[::-1]))),
            dict(recovery=(a, b, replace(repair, bars=(first, replace(last, volume=2))))),
        ]
        for i in (0, 2):
            record = market[i]
            for fields in (dict(price=100001), dict(price="100000.0"), dict(available_at=record.available_at + 1)):
                changes.append(dict(market=market[:i] + [replace(record, **fields)] + market[i + 1:]))
        for index, change in enumerate(changes):
            with self.subTest(change=index):
                self.refused(data | change)
        repeat = replace(repair, discovered_at=repair.discovered_at + 1, bars=repair.bars[::-1])
        zero = replace(rows[-1][0], volume="0.00"), rows[-1][1]
        same = dict(data, opening_cash="10000.00", config=replace(HULL, quantity=".09650"),
                    minutes=(*rows[:-1], zero), market=(market[2], *market[:2]), recovery=(repeat, b, repair, a, a))
        with resume(self.path, **same) as j:
            self.compare(j, data, 6)

    def test_wrong_stored_call_or_extra_record(self):
        data = small()
        mark = data["market"][0]
        for wrong in (replace(mark, available_at=mark.available_at + 1), replace(mark, price="100000.0"), None):
            self.cut(data, 1, "before_write")
            with RunJournal.open(self.path) as j:
                j.resume(0)
                if wrong is None:
                    j.advance(1, mark.available_at)
                else:
                    j.process(1, wrong)
            self.refused(data)
            self.path.unlink()
        with start(self.path, **data) as j:
            j.conclude(j.sequence + 1, j.clock)
            self.assertEqual(j.process(j.sequence + 1, mark), "duplicate")
        self.refused(data)

    def test_strategies_with_identical_minutes_and_calls(self):
        data = small()
        runs = []
        for create, other, config, other_config in ((start, resume_supertrend_trades, HULL, TREND),
                                                     (start_supertrend_trades, resume, TREND, HULL)):
            with create(self.path, **dict(data, config=config)) as j:
                runs.append((j.run_id, j._ops))
            self.refused(dict(data, config=other_config), ContinuityError, other)
            # The other strategy rejects the original configuration before it can open the file.
            with patch.object(RunJournal, "open", side_effect=AssertionError):
                self.refused(dict(data, config=config), ResearchError, other)
            self.path.unlink()
        self.assertEqual(runs[0][1], runs[1][1])
        self.assertNotEqual(runs[0][0], runs[1][0])
        for name, (run_id, ops) in zip(("hull suite", "supertrend trades"), runs, strict=True):
            self.assertEqual(run_id, expected_id(name, data, ops))

    def test_invalid_input_before_file_access(self):
        data = small()
        a, b, repair = data["recovery"]
        for change in (dict(config=None), dict(run_id=""), dict(opening_cash=0), dict(minutes=None),
                       dict(market=[None]), dict(recovery=(a, b)), dict(recovery=(replace(a, at=a.at - 1), b, repair))):
            invalid = data | change
            with self.assertRaises(ResearchError) as original:
                run_hull_suite(**invalid)
            for function, method in ((start, "create"), (resume, "open")):
                with patch.object(RunJournal, method, side_effect=AssertionError), self.assertRaises(ResearchError) as err:
                    function(self.path, **invalid)
                self.assertIs(type(err.exception), type(original.exception))
                self.assertEqual(err.exception.args, original.exception.args)
                self.assertFalse(self.path.exists())

    def test_repeated_minute_delivery_time_range(self):
        data = small()
        rows = data["minutes"]
        for at in (2**60 + 1, 10**640):
            invalid = dict(data, minutes=[*rows, (rows[0][0], at)])
            run_hull_suite(**invalid)
            for function in (start, resume):
                with self.assertRaisesRegex(ResearchError, "outside run input range"):
                    function(self.path, **invalid)
                self.assertFalse(self.path.exists())
        rows.append((rows[0][0], 2**60))
        self.cut(data, 3)
        with resume(self.path, **data) as j:
            self.compare(j, data, 6)

    def test_missing_existing_and_busy_files(self):
        data = small()
        with self.assertRaises(JournalError):
            resume(self.path, **data)
        self.assertFalse(self.path.exists())
        with start(self.path, **data):
            self.refused(data, WriterBusyError)
        self.refused(data, JournalError, start)
        with resume(self.path, **data):
            self.refused(data, WriterBusyError)

    def test_supertrend_files_of_476074f(self):
        for fixture, run_id, count, digest in (
            (gap, "r:f147c78c364b41f7ed55ce3d8945c56d55f5417e28619fd4bd44110d329c3e8f", 21,
             "01bec560166852f0eb820caa45a5200a7d55a3f332381b2a73ccaeee36da1410"),
            (lambda: gap(SHORT), "r:75a46d049b7677406599b01a7b6a2cc1e938aa122a7ba9ce2200297eabeff435", 19,
             "5f4d161df90eac625aaa01e9767c4b99073edfa78783fd86599169053ddc9939"),
            (trades, "r:6723dac17373dca09c374cbe16afc0734a6802907d74814208329e20bdc25343", 24,
             "635aedf18623a5cf928bc9f5d4f877584e3c827893fdd46979e37f8299cf90be"),
        ):
            with self.subTest(count=count):
                data = fixture()
                with RunJournal.create(self.path, run_id, data["config"], 10000) as j:
                    first = data["market"][0]
                    if fixture is gap:  # Advance before the early rejected signal, five minutes before entry.
                        j.advance(1, first.available_at - 300000 - 1)
                    else:
                        j.process(1, first)
                with resume_supertrend_trades(self.path, **data) as j:
                    self.assertEqual((j.run_id, j.sequence, j.paused), (run_id, count, False))
                    rows = "\n".join(f"{n} {call} {value} {result}" for n, call, value, result in j._ops)
                    self.assertEqual(sha256(rows.encode()).hexdigest(), digest)
                self.path.unlink()

    def test_abrupt_exit_and_fresh_process(self):
        def child(*args):
            return subprocess.run([sys.executable, "-B", "-m", "tests.supertrend_restart_child",
                                   str(self.path), "hull", *args], capture_output=True, text=True, timeout=15)

        expected = None
        for number in (LAST_PAYMENT, BACKFILL, PENDING):
            with self.subTest(call=number):
                crash = child(str(number), "after_commit")
                self.assertEqual(crash.returncode, EXIT, crash.stderr)
                self.assertEqual(crash.stdout.strip(), f"{number} after_commit")
                result = child()
                self.assertEqual(result.returncode, 0, result.stderr)
                run_id, seq, state = json.loads(result.stdout)
                if expected is None:
                    run = run_hull_suite(**dict(example(), run_id=run_id))
                    run.advance(run.clock)
                    expected = run_id, COUNT + 1, json.loads(_dump(vars(run._state)))
                self.assertEqual((run_id, seq, state), expected)
                self.path.unlink()
