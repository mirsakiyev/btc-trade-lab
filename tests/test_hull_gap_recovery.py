"""One declared gap in a synthetic 4h Hull Suite history."""

import unittest
from calendar import timegm
from dataclasses import replace
from decimal import Decimal as D, localcontext
from fractions import Fraction
from typing import NamedTuple
from unittest.mock import patch

from btclab import hull_replay
from btclab.hull import hull_suite
from btclab.hull_replay import hull_instructions, run_hull_suite
from btclab.research import ConflictError, Levels, MinuteBar, ResearchError, Settlement, Trade
from btclab.supertrend_replay import run_supertrend_trades
from tests.test_gap_recovery import events, split
from tests.test_hull_replay import CONFIG, MINUTE, SPAN, bid, entry, snapshot, trace
from tests.test_supertrend_trades import CONFIG as TREND


T8, T10, T12, T16, T20 = (timegm((2024, 3, 11, h, 0, 0)) * 1000 for h in (8, 10, 12, 16, 20))
START, HIT, END = (T12 - n * MINUTE for n in (3, 2, 1))
REPAIR = T12 + 1000
QTY = D(".0965")
HULL = replace(CONFIG, quantity=QTY, gap_allowance="12.34")
OPEN = entry(1, T8, 100479, 100470)
LATER = [bid("out", T16 + 200, 98690), *entry(2, T20, 104000, 103990)]
PAYMENTS = [
    Settlement("first", "BTC", T10, T10, "-1.20"),
    Settlement("during", "BTC", START + 30000, END + 10000, ".80"),
    Settlement("last", "BTC", END + 20000, END + 20000, "-.50"),
]


class Case(NamedTuple):
    minute: tuple
    repaired_cash: D
    reference: int | None
    price: D
    fee: D
    funds: D
    budget: D
    qty: D
    stop: D
    cash: D


QUIET = Case((98800, 98800, 98500, 98600), D("9994.2523225"), None, D(98690), D("4.7617925"),
             D("9817.72053"), D("245.44301325"), D(".0943"), D("101512.4"), D("9812.8174015"))
TOUCH = Case((98800, 98800, 98000, 98300), D("9750.4728208"), 98000, D("97987.6"), D("4.7279017"),
             D("9750.4728208"), D("243.76182052"), D(".0937"), D("101513.7"), D("9745.6008893"))
THROUGH = Case((97500, 98400, 97400, 98300), D("9702.2469458"), 97500, D("97487.6"), D("4.7037767"),
               D("9702.2469458"), D("242.556173645"), D(".0932"), D("101512.7"), D("9697.4010118"))


def identity(end):
    return f"hull:BTC:4h:{end - SPAN}"


def history(closes, prefix=(), special=None):
    """Move on the last minute of each candle, except for specified OHLC bars."""
    rows = list(prefix)
    previous = rows[-1][0].close if rows else 100000
    for close in closes:
        for i in range(240):
            start = T8 - 63 * SPAN + len(rows) * MINUTE
            price = close if i == 239 else previous
            prices = previous, max(previous, price), min(previous, price), price
            if special and start in special:
                prices = special[start]
            bar = MinuteBar(str(start), "BTC", "last", start, *prices, 1, True)
            rows.append((bar, bar.end))
            previous = bar.close
    return rows


def simulate(rows, gap, market=()):
    run = run_hull_suite("r", HULL, 10000, rows, market, recovery=gap)
    run.advance(run.clock + 1000)
    return run


class HullGapRecoveryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.prefix = history([100000] * 62)

    def example(self, case, later=False):
        special = {
            T8: (100479, 100479, 100470, 100479),
            START: (100479, 100479, 98700, 98800),
            HIT: case.minute,
            END: (case.minute[-1], 98600, min(case.minute[-1], 98510), 98510),
            T12: (98510, 98510, 97900 if case.reference else 98500, 98510),
            T16: (98700, 98700, 98690, 98700),
        }
        closes = [100479, 98510, 98700, 104000] if later else [100479, 98510]
        return split(history(closes, self.prefix, special), 64 * 240 - 3, REPAIR, 2)

    def check_repair(self, case, market):
        rows, gap = self.example(case)
        run = run_hull_suite("r", HULL, 10000, rows, market, recovery=gap)
        self.assertEqual((run.clock, run.status, run.position, run.protection, run.cash),
                         (REPAIR, "RECOVERING", QTY, Levels(98000), D("9993.9523225")))
        self.assertEqual(events(run, "REPAIRED"), [])
        run.advance(REPAIR)
        self.assertEqual(events(run, "GAP_START", "source_id"), [(START, "start")])
        self.assertEqual(events(run, "GAP_END", "source_id", "interval"), [(END, "end", (START, END))])
        self.assertEqual(events(run, "REPAIRED", "source_id", "interval", "bar_ids"),
                         [(REPAIR, "repair", (START, END), (str(START), str(HIT)))])
        self.assertEqual(events(run, "SKIPPED", "request_id", "decided_at", "reason"),
                         [(REPAIR, identity(T12), T12, "RECOVERING")])
        self.assertEqual(events(run, "DEFERRED", "source_id", "reason"),
                         [(END + 10000, "during", "GAP"), (END + 20000, "last", "GAP")])
        paid = [(T10, "first", T10, D("-1.20"), D("9993.9523225")),
                (REPAIR, "during", START + 30000, D(".80"), D("9994.7523225"))]
        order = ["SKIPPED", "REPAIRED"]
        if case.reference is None:
            paid.append((REPAIR, "last", END + 20000, D("-.50"), case.repaired_cash))
            order += ["NO_HIT", "FUNDING", "FUNDING"]
            self.assertEqual(events(run, "NO_HIT", "interval"), [(REPAIR, (START, END))])
            self.assertEqual((run.position, run.protection), (QTY, Levels(98000)))
        else:
            order += ["TRIGGER", "FUNDING", "FILL", "EXCLUDED"]
            self.assertEqual(events(run, "EXCLUDED", "source_id", "effective_at", "amount", "reason"),
                             [(REPAIR, "last", END + 20000, D("-.50"), "AFTER_EXIT")])
            self.assertEqual(events(run, "TRIGGER", "reason", "interval", "bar_id", "order_id"),
                             [(REPAIR, "STOP", (HIT, END), str(HIT), "r:1:exit")])
            self.assertEqual(events(run, "FILL", "reference", "adjustment", "rounding", "fee_rate")[1],
                             (REPAIR, case.reference, D("-12.34"), D("-.06"), D(".0005")))
            exit_fill = trace(run, "FILL")[1].data
            self.assertEqual(tuple(exit_fill[k] for k in ("reason", "basis", "bar_id", "minute", "interval",
                                                          "discovered_at", "order_id")),
                             ("STOP", "last", str(HIT), HIT, (HIT, END), REPAIR, "r:1:exit"))
            self.assertEqual((run.position, run.protection), (0, None))
        self.assertEqual([r.kind for r in run.trace if r.time == REPAIR and r.kind != "MARGIN"], order)
        self.assertEqual(events(run, "FUNDING", "source_id", "effective_at", "amount", "cash"), paid)
        self.assertEqual((run.status, run.cash, run.pending_exit), ("HEALTHY", case.repaired_cash, None))

    def test_complete_example(self):
        market = OPEN + PAYMENTS + [bid("missed", REPAIR, 98510)]
        for case in (QUIET, TOUCH, THROUGH):
            with self.subTest(minute=case.minute):
                self.check_repair(case, market)
                self.check_later(case, market)

    def check_later(self, case, market):
        later = market + LATER
        skipped = [(REPAIR, identity(T12), "RECOVERING")]
        if case.reference:
            later += [Trade("again", "BTC", "last", REPAIR + 1, REPAIR + 1, 97900),
                      bid("again-out", REPAIR + 201, 97890)]
            skipped.append((T16, identity(T16), "FLAT"))
            at, evidence = REPAIR, "RECONSTRUCTED_ESTIMATE"
        else:
            at, evidence = T16 + 200, "QUOTE_BASED"
        run = simulate(*self.example(case, later=True), later)
        self.assertEqual(events(run, "SKIPPED", "request_id", "reason"), skipped)
        if case.reference:
            self.assertEqual(events(run, "TRIGGER", "reason"), [(REPAIR, "STOP")])
        else:
            self.assertEqual(events(run, "TRIGGER", "reason", "request_id", "eligible_at"),
                             [(T16, "STRATEGY", identity(T16), at)])
        self.assertEqual(events(run, "DECISION", "signal_id", "side"),
                         [(T8, identity(T8), "long"), (T20, identity(T20), "long")])
        first = QTY, 10000, 250, 98000, "derived"
        next_buy = case.qty, case.funds, case.budget, case.stop, "derived"
        self.assertEqual(events(run, "PRETRADE", "price", "requested", "quantity", "funds",
                                "risk_budget", "stop", "stop_source"), [
            (T8, 100479, QTY, *first), (T8 + 210, 100470, QTY, *first),
            (T20, 104000, QTY, *next_buy), (T20 + 210, 103990, case.qty, *next_buy)])
        fee = Fraction(case.qty) * 103990 / 2000
        self.assertEqual(events(run, "FILL", "side", "quantity", "price", "fee", "cash", "evidence", "posted_at"), [
            (T8 + 210, "buy", QTY, 100470, D("4.8476775"), D("9995.1523225"), "QUOTE_BASED", T8 + 210),
            (at, "sell", QTY, case.price, case.fee, case.funds, evidence, at),
            (T20 + 210, "buy", case.qty, 103990, fee, case.cash, "QUOTE_BASED", T20 + 210)])
        self.assertEqual((run.status, run.position, run.protection, run.cash, run.pending_exit),
                         ("HEALTHY", case.qty, Levels(case.stop), case.cash, None))

    def test_missed_buy_then_fresh_buy_then_ignored(self):
        at = T8 + 1000
        market = entry(1, at, 100479) + entry(2, T12, 100500) + entry(3, T16, 101000)
        for offset, reason in ((2, "RECOVERING"), (1, "GAP")):
            with self.subTest(reason=reason):
                rows = history([100479, 100500, 101000], self.prefix)
                run = simulate(*split(rows, 63 * 240 - offset, at), market)
                self.assertEqual(events(run, "MISSED", "signal_id", "reason", "bar_id"),
                                 [(at, identity(T8), reason, str(T8 - MINUTE))])
                self.assertEqual(events(run, "DECISION", "signal_id"), [(T12, identity(T12))])
                self.assertEqual(events(run, "FILL", "side", "price"), [(T12 + 210, "buy", 100500)])
                self.assertEqual(events(run, "IGNORED", "signal_id", "reason"),
                                 [(T16, identity(T16), "POSITION_OPEN")])
                self.assertEqual((run.status, run.position), ("HEALTHY", QTY))
                del rows, run

    def test_sell_while_flat(self):
        rows = history([99500], self.prefix)
        run = simulate(*split(rows, len(rows) - 1, T8 + 1000), [bid("out", T8 + 1000, 99500)])
        self.assertEqual(events(run, "SKIPPED", "request_id", "reason"), [(T8 + 1000, identity(T8), "FLAT")])
        self.assertEqual((run.position, run.cash, run.account.events), (0, 10000, ()))

    def test_hma_across_two_missed_buys(self):
        # Only close 63 differs from 100000. Its weight falls by one each candle
        # in both inner WMAs. The outer WMA gives the newest difference weight 7.
        changes = [479 * (2 * Fraction(27 - i, 378) - Fraction(55 - i, 1540)) for i in range(4)]
        averages = [100000, 100000]
        with localcontext() as ctx:
            ctx.prec = 50
            for n in range(1, 5):
                value = 100000 + sum((7 - i) * x for i, x in enumerate(reversed(changes[:n]))) / 28
                averages.append(D(value.numerator) / D(value.denominator))

        for missing in (0, 1, 2):
            with self.subTest(missing=missing):
                self.check_history(missing, averages)

    def check_history(self, missing, averages):
        observed = []

        def inspect(candles):
            results = hull_suite(candles)
            observed.extend(zip(candles[62:], results[62:], strict=True))
            return results

        rows = history([100479, 100000, 100000, 100000], self.prefix)
        # With only 07:59 missing, the noon candle is on time but its HMA waits.
        # With 08:00 missing too, both candles wait for the repair.
        live, gap = split(rows, 63 * 240 - 1, REPAIR, missing) if missing else (rows, ())
        with patch.object(hull_replay, "hull_suite", new=inspect):
            run = simulate(live, gap, entry(1, REPAIR, 100000) + entry(2, T16, 100000))
        times = (T8, T12, T16, T20)
        closes = (100000, 100479, 100000, 100000, 100000)
        for i, (t, (c, r)) in enumerate(zip(times, observed, strict=True)):
            opening, close = closes[i:i + 2]
            candle_at = REPAIR if i < missing else t
            signal_at = REPAIR if missing and i < 2 else t
            self.assertEqual((c.start, c.end, c.available_at, c.open, c.high, c.low, c.close, c.volume),
                             (t - SPAN, t, candle_at, opening, max(opening, close), 100000, close, 240))
            self.assertEqual((r.end, r.available_at, r.hma, r.earlier, r.comparison, r.signal),
                             (t, signal_at, averages[i + 2], averages[i], "above", "buy"))
        if missing:
            self.assertEqual(events(run, "MISSED", "signal_id", "reason"),
                             [(REPAIR, identity(T8), "GAP"), (REPAIR, identity(T12), "RECOVERING")])
            self.assertEqual(events(run, "FILL", "signal_id"), [(T16 + 210, identity(T16))])
            self.assertEqual(events(run, "IGNORED", "signal_id", "reason"),
                             [(T20, identity(T20), "POSITION_OPEN")])

    def test_repair_before_at_or_after_close(self):
        for at in (T12 - 1, T12, REPAIR):
            with self.subTest(at=at):
                rows = history([100479, 98510], self.prefix)
                market = OPEN + [bid("out", max(at, T12), 98510)]
                run = simulate(*split(rows, len(rows) - 2, at), market)
                self.assertEqual(events(run, "NO_HIT"), [(at,)])
                if at < T12:
                    self.assertEqual(events(run, "TRIGGER", "request_id"), [(T12, identity(T12))])
                    self.assertEqual(events(run, "FILL", "side")[-1], (T12 + 200, "sell"))
                    self.assertEqual(run.position, 0)
                else:
                    self.assertEqual(events(run, "SKIPPED", "request_id", "reason"),
                                     [(at, identity(T12), "RECOVERING")])
                    self.assertEqual((run.position, run.protection, run.pending_exit), (QTY, Levels(98000), None))
                del rows, run

    def test_same_minute_merely_late_and_empty_recovery(self):
        rows = history([100479, 98510], self.prefix)
        minute, _ = rows.pop(-2)
        market = OPEN + [bid("out", REPAIR, 98510)]
        with self.assertRaisesRegex(ResearchError, "missing final minute"):
            run_hull_suite("r", HULL, 10000, rows, market)
        rows.append((minute, REPAIR))
        run = run_hull_suite("r", HULL, 10000, rows, market)
        run.advance(REPAIR + 1000)
        self.assertEqual(events(run, "TRIGGER", "request_id", "event_time", "eligible_at"),
                         [(REPAIR, identity(T12), T12, REPAIR + 200)])
        self.assertEqual(events(run, "FILL", "side", "price")[-1], (REPAIR + 200, "sell", 98510))
        expected = snapshot(run)
        del run
        self.assertEqual(snapshot(simulate(rows, [], market)), expected)

    def test_stop_still_works_after_skipped_sell(self):
        market = OPEN + [bid("missed", REPAIR, 98510), Trade("stop", "BTC", "last", REPAIR + 1, REPAIR + 1, 98000),
                         bid("out", REPAIR + 201, 97990)]
        run = simulate(*self.example(QUIET), market)
        self.assertEqual(events(run, "TRIGGER", "reason", "trade_id"), [(REPAIR + 1, "STOP", "stop")])
        self.assertEqual(events(run, "FILL", "price", "evidence")[-1], (REPAIR + 201, 97990, "QUOTE_BASED"))
        self.assertEqual((run.status, run.position, run.protection), ("HEALTHY", 0, None))

    def assert_frozen(self, run, at, reason, cash):
        self.assertEqual(events(run, "UNRESOLVED", "reason"), [(at, reason)])
        self.assertEqual(events(run, "FILL"), [(T8 + 210,)])
        self.assertEqual(events(run, "SKIPPED", "request_id", "reason")[-1], (T16, identity(T16), "UNRESOLVED"))
        self.assertEqual(events(run, "MISSED", "signal_id", "reason"), [(T20, identity(T20), "UNRESOLVED")])
        self.assertEqual((run.status, run.position, run.protection, run.cash),
                         ("UNRESOLVED", QTY, Levels(98000), cash))

    def test_partial_touch_minute(self):
        rows, (start, end, repair) = self.example(TOUCH, later=True)
        run = simulate(rows, (start, replace(end, at=END - 1), repair), OPEN + LATER)
        self.assert_frozen(run, REPAIR, "PARTIAL", D("9995.1523225"))
        self.assertEqual(events(run, "UNRESOLVED", "bar_id", "interval"), [(REPAIR, str(HIT), (HIT, END))])
        self.assertIsNone(run.pending_exit)

    def test_payment_in_touch_minute_vetoes_estimate(self):
        tied = Settlement("tied", "BTC", HIT + 30000, END + 5000, "1")
        run = simulate(*self.example(TOUCH, later=True), OPEN + PAYMENTS + [tied] + LATER)
        self.assert_frozen(run, REPAIR, "FUNDING", D("9994.7523225"))
        self.assertEqual(events(run, "FUNDING", "source_id"), [(T10, "first"), (REPAIR, "during")])
        self.assertEqual(events(run, "EXCLUDED", "source_id", "reason"),
                         [(REPAIR, "tied", "FILL_TIME"), (REPAIR, "last", "UNRESOLVED")])
        self.assertIsNone(run.pending_exit)

    def test_gap_starts_when_accepted_sell_is_due(self):
        rows = history([100479, 98510, 98700, 104000], self.prefix)
        live, (start, end, repair) = split(rows, 64 * 240, T12 + MINUTE)
        due = T12 + 200
        run = simulate(live, (replace(start, at=due), end, repair), OPEN + [bid("due", due, 98510)] + LATER)
        self.assert_frozen(run, due, "PENDING_EXIT", D("9995.1523225"))
        self.assertEqual(events(run, "TRIGGER", "request_id", "reason", "eligible_at"),
                         [(T12, identity(T12), "STRATEGY", due)])
        self.assertEqual(run.pending_exit, trace(run, "TRIGGER")[0])

    def test_refused_repairs(self):
        # Input validation also applies before there is enough history for a signal.
        rows, gap = split(self.prefix[:5], 1, self.prefix[4][1], 2)
        start, end, repair = gap
        first, second = repair.bars
        missing = replace(repair, bars=(first,))
        conflict = replace(second, source_id="live", volume=2)
        late = rows[:-1] + [(rows[-1][0], repair.discovered_at + 1)]
        trade = Trade("bad", "BTC", "last", second.start, repair.discovered_at + 1, 99999)
        another = "only one gap and one repair are supported"
        cases = [
            (rows, (start, end, missing), [], ResearchError, "missing final minute"),
            (rows + [(second, second.end)], (start, end, missing), [], ResearchError, "incomplete gap"),
            (rows + [(conflict, second.end)], gap, [], ConflictError, "competing minute bars"),
            (rows, (*gap, missing), [], ConflictError, "source ID has different content"),
            (rows, gap, [replace(trade, source_id="start", price=100000)], ConflictError,
             "source ID has different content"),
            (rows, gap, [trade], ResearchError, "trade outside its repaired minute"),
            (late, gap, [], ResearchError, "incomplete history at the repair"),
            (rows, (*gap, replace(start, source_id="other", at=start.at + 1)), [], ResearchError, another),
            (rows, (*gap, replace(repair, source_id="other")), [], ResearchError, another),
        ]
        for record in gap:
            cases.append((rows, (), [record], ResearchError, "expected a market record"))
        for i, (live, recovery, market, error, message) in enumerate(cases):
            with self.subTest(case=i):
                with self.assertRaises(error) as caught:
                    run_hull_suite("r", HULL, 10000, live, market, recovery=recovery)
                self.assertIs(type(caught.exception), error)
                self.assertEqual(str(caught.exception), message)

    def test_recovery_ids_are_strategy_specific(self):
        rows, (start, end, repair) = split(self.prefix[:5], 1, self.prefix[4][1])
        for name, reject, bad, accept, good in (
            ("hull:", run_hull_suite, HULL, run_supertrend_trades, TREND),
            ("supertrend:", run_supertrend_trades, TREND, run_hull_suite, HULL),
        ):
            bar = replace(repair.bars[0], source_id=name + "minute")
            for gap, message in (
                ((replace(start, source_id=name + "start"), end, repair), "reserved market ID"),
                ((start, end, replace(repair, bars=(bar,))), "reserved minute ID"),
            ):
                with self.subTest(prefix=name, error=message):
                    with self.assertRaises(ResearchError) as caught:
                        reject("r", bad, 10000, rows, [], recovery=gap)
                    self.assertIs(type(caught.exception), ResearchError)
                    self.assertEqual(str(caught.exception), message)
                    run = accept("r", good, 10000, rows, [], recovery=gap)
                    run.advance(repair.discovered_at)
                    self.assertEqual(events(run, "REPAIRED"), [(repair.discovered_at,)])
                    del run

    def test_reordered_and_repeated_records(self):
        rows, gap = self.example(TOUCH, later=True)
        repair = gap[2]
        market = OPEN + PAYMENTS + [bid("missed", REPAIR, 98510)] + LATER
        once = simulate(rows, gap, market)
        expected = once.clock, snapshot(once)
        del once
        later = replace(repair, discovered_at=T16, bars=repair.bars[::-1])
        repeated = [later, *gap[::-1], replace(repair, bars=repair.bars * 2), *gap]
        run = simulate(rows[::-1] + [rows[0], rows[-1]], repeated, market[::-1] + market)
        self.assertEqual((run.clock, snapshot(run)), expected)
        rows.extend((bar, REPAIR) for bar in repair.bars)
        instructions = hull_instructions(rows, contract="BTC")
        for record in [*repeated, *market[::-1], *(item.record for item in reversed(instructions))]:
            self.assertEqual(run.process(record), "duplicate")
        self.assertEqual((run.clock, snapshot(run)), expected)
