"""Synthetic minute histories through the offline replay and ledger."""

import unittest
from calendar import timegm
from dataclasses import FrozenInstanceError, fields, replace
from decimal import Decimal as D
from fractions import Fraction
from typing import NamedTuple
from unittest.mock import patch

from btclab import supertrend_replay
from btclab.candles import Candle
from btclab.ledger import Fill, Funding, OrderRejection
from btclab.research import (
    Backfill, CloseRequest, Config, ConflictError, GapEnd, GapStart, Levels, Mark, MinuteBar, PreTrade, Quote,
    ResearchError, ResearchRun, Settlement, Signal, Trade,
)
from btclab.research.records import MINUTE
from btclab.supertrend import SuperTrend
from btclab.supertrend_replay import StrategySignal, run_supertrend, strategy_signals


SPAN = 5 * MINUTE
FIRST = timegm((2018, 9, 1, 0, 0, 0)) * 1000
AFTER = timegm((9999, 1, 2, 0, 0, 0)) * 1000
START = timegm((2024, 3, 1, 12, 0, 0)) * 1000
CONFIG = Config("BTC", ".2", ".0001", ".0001", ".1", ".0005", 0,
                long=Levels(None), short=Levels(None), pretrade=PreTrade("day", "2.5", ".005"))
# Open, high, low, close, open of the last minute. Candle 14 continues past the long exit.
PRICES = [(100000, 101000, 99000, 100000, 100000)] * 10 + [
    (100000, 100000, 94000, 94000, 95000),
    (94000, 95000, 92000, 93000, 92000),
    (93000, 103000, 93000, 102000, 103000),
    (102000, 102000, 99500, 100000, 100000),
]


class Example(NamedTuple):
    side: str
    start: int
    number: int
    close: int
    decision_mark: int
    entry_mark: int
    quantity: D
    stop: D
    entry: int
    entry_fee: D
    exit: int
    exit_fee: D
    pnl: D
    cash: D

    @property
    def end(self):
        return self.start + self.number * SPAN


LONG = Example("long", FIRST - 12 * SPAN, 13, 102000, 101995, 101985, D(".0979"), D("99547.2"),
               101990, D("4.9924105"), 99540, D("4.872483"), D("-239.855"), D("9750.2801065"))
SHORT = Example("short", START, 12, 93000, 93005, 93015, D(".1074"), D("95233.6"),
                93010, D("4.994637"), 95240, D("5.114388"), D("-239.502"), D("9750.388975"))


def minutes(start, prices=PRICES):
    rows = []
    for opening, high, low, close, last in prices:
        # The first minute covers the full range, including all post-signal trades and quotes.
        parts = [(opening, high, low, last)] + [(last,) * 4] * 3
        parts.append((last, max(last, close), min(last, close), close))
        for prices_1m in parts:
            i = len(rows)
            bar = MinuteBar(f"m{i}", "BTC", "last", start + i * MINUTE, *prices_1m, 1, True)
            rows.append((bar, bar.end))
    return rows


def expected(case):
    t, side = case.end, case.side
    opening, high, low, close, last = PRICES[case.number - 1]
    candle = Candle("BTC", "last", "5m", t - SPAN, t, t, *map(D, (opening, high, low, close)), D(5))
    bands = (3214, 88358, 100880, 1) if side == "long" else (2460, 86120, 100880, -1)
    result = SuperTrend(t, t, *bands, side, side)
    bar = MinuteBar(f"m{case.number * 5 - 1}", "BTC", "last", t - MINUTE, last,
                    max(last, close), min(last, close), close, 1, True)
    signal = Signal(f"supertrend:BTC:5m:{t - SPAN}", "BTC", bar, t, direction=side)
    return StrategySignal(candle, result, signal)


def market(case, delay=0):
    t = case.end + delay
    entry, exit_side, tick = ("ask", "bid", D(".1")) if case.side == "long" else ("bid", "ask", D("-.1"))
    return [
        Mark("decision", "BTC", t - 5, t - 5, case.decision_mark),
        Mark("entry", "BTC", t + 200, t + 200, case.entry_mark),
        Quote("in", "BTC", entry, t + 210, t + 210, case.entry, 1),
        Trade("near", "BTC", "last", t + 29999, t + 29999, case.stop + tick),
        Trade("stop", "BTC", "last", t + 30000, t + 30000, case.stop),
        Quote("out", "BTC", exit_side, t + 30200, t + 30200, case.exit, 1),
    ]


def events(case):
    first, last = ("buy", "sell") if case.side == "long" else ("sell", "buy")
    return (Fill("r:entry", first, case.quantity, case.entry, ".0005", "taker", "open"),
            Fill("r:exit", last, case.quantity, case.exit, ".0005", "taker", "reduce"))


def hide_field(record, name):
    metadata = dict(type(record).__dataclass_fields__)
    del metadata[name]
    object.__setattr__(record, "__dataclass_fields__", metadata)


class NotPlain:
    @property
    def __class__(self):
        raise AssertionError("unexpected read of __class__")


class SuperTrendReplayTests(unittest.TestCase):
    def assert_refused(self, rows, records, config=CONFIG, cash=10000):
        with patch.object(supertrend_replay, "ResearchRun", wraps=ResearchRun) as create:
            with self.assertRaises(ResearchError):
                run_supertrend("r", config, cash, rows, records)
            create.assert_not_called()

    def assert_flat(self, run, cash=10000, ledger=()):
        self.assertEqual((run.status, run.cash, run.position, run.protection, run.pending_exit,
                          run.account.events), ("HEALTHY", cash, 0, None, None, ledger))

    def assert_data(self, row, **fields):
        self.assertEqual({key: row.data[key] for key in fields}, fields)

    def test_complete_trades(self):
        for case in (LONG, SHORT):
            with self.subTest(side=case.side):
                t, qty, side = case.end, case.quantity, case.side
                rows = minutes(case.start)
                signals = strategy_signals(rows, contract="BTC")
                want = (expected(case),)
                if case == SHORT:
                    want += (expected(LONG._replace(start=START)),)
                self.assertEqual(signals, want)
                self.assertEqual([s.signal.available_at for s in signals], [s.candle.end for s in want])
                with self.assertRaises(FrozenInstanceError):
                    signals[0].signal = None
                signal = want[0].signal
                records = market(case)
                # Keep the minute containing the exit, stopping before the next flip.
                run = run_supertrend("r", CONFIG, 10000, rows[:case.number * 5 + 1], records[:3])
                self.assertIs(type(run), ResearchRun)
                self.assertEqual((run.clock, run.position), (t + 210, 0))
                run.advance(t + 210)
                position = qty if side == "long" else -qty
                for trade in records[3:5]:
                    self.assertEqual((run.position, run.protection, run.pending_exit, run.account.events),
                                     (position, Levels(case.stop), None, events(case)[:1]))
                    run.process(trade)
                run.process(records[5])
                self.assertEqual(run.protection, Levels(case.stop))
                run.advance(t + 30200)
                self.assert_flat(run, case.cash, events(case))
                account = run.account
                self.assertEqual((account.gross_realized_pnl, account.fees, account.equity(case.exit)),
                                 (case.pnl, case.entry_fee + case.exit_fee, case.cash))
                self.assertEqual([(r.time - t, r.kind) for r in run.trace], [
                    (0, "DECISION"), (0, "PRETRADE"), (10, "CREATED"), (210, "PRETRADE"),
                    (210, "FILL"), (30000, "TRIGGER"), (30200, "FILL")])
                decision, first, created, second, entry, trigger, exit_fill = run.trace
                self.assert_data(decision, signal_id=signal.source_id, bar_id=signal.bar.source_id,
                                 interval=(t - MINUTE, t), side=side, stop=None, target=None)
                self.assert_data(created, eligible_at=t + 210, expires_at=t + 500)
                self.assert_data(first, check="DECISION", price=case.close, basis="close",
                                 mark=case.decision_mark, mark_id="decision", mark_time=t - 5,
                                 price_id=signal.bar.source_id, requested=D(".2"), adjustments=("funds",))
                self.assert_data(second, check="ELIGIBILITY", price=case.entry, basis=records[2].side,
                                 mark=case.entry_mark, mark_id="entry", mark_time=t + 200,
                                 price_id="in", requested=qty, adjustments=())
                for check in (first, second):
                    self.assert_data(check, result="APPROVED", signal_id=signal.source_id, side=side,
                                     quantity=qty, stop=case.stop, stop_source="derived", target=None,
                                     risk_budget=250, funds=10000)
                self.assert_data(trigger, reason="STOP", trade_id="stop", event_time=t + 30000,
                                 eligible_at=t + 30200)
                self.assert_data(entry, price=case.entry, fee=case.entry_fee, cash=10000 - case.entry_fee,
                                 basis="ask" if side == "long" else "bid", quote_id="in")
                self.assert_data(exit_fill, price=case.exit, fee=case.exit_fee, cash=case.cash,
                                 basis="bid" if side == "long" else "ask", quote_id="out")

    def test_exact_arithmetic_of_examples(self):
        step, tick, fee = Fraction(1, 10000), Fraction(1, 10), Fraction(1, 2000)
        for case, sign in ((LONG, 1), (SHORT, -1)):
            with self.subTest(side=case.side):
                qty = (10000 // (step * case.close * (1 + fee))) * step
                # Each adverse tick changes both the price loss and the fee at the stop.
                remaining = 250 - 2 * case.close * qty * fee
                ticks = remaining // (qty * tick * (1 - sign * fee))
                stop = case.close - sign * ticks * tick
                paid_in, paid_out = qty * case.entry * fee, qty * case.exit * fee
                pnl = sign * qty * (case.exit - case.entry)
                self.assertEqual((qty, stop, paid_in, paid_out, pnl, 10000 + pnl - paid_in - paid_out),
                                 (case.quantity, case.stop, case.entry_fee, case.exit_fee, case.pnl, case.cash))

    def test_opposite_and_flat_last_minutes_keep_direction(self):
        for case, opposite in ((LONG, 103000), (SHORT, 92000)):
            for opening in (opposite, case.close):
                with self.subTest(side=case.side, opening=opening):
                    rows = minutes(case.start)[:case.number * 5 + 1]
                    bar, t = rows[-2]
                    rows[-2] = replace(bar, open=opening), t
                    item, = strategy_signals(rows, contract="BTC")
                    self.assertEqual((item.signal.bar, item.signal.direction), (rows[-2][0], case.side))
                    run = run_supertrend("r", CONFIG, 10000, rows, market(case)[:3])
                    run.advance(t + 210)
                    self.assertEqual(run.account.events, events(case)[:1])

    def test_flip_against_both_candle_colors(self):
        # Only the flip candle changes. Its close still crosses the previous upper
        # band of 100880 for the long or the previous lower band of 94000 for the short.
        for case, prices in ((LONG, (102500, 103000, 101500, 102000, 103000)),
                             (SHORT, (92500, 93500, 92000, 93000, 92000))):
            with self.subTest(side=case.side):
                history = PRICES.copy()
                history[case.number - 1] = prices
                rows = minutes(case.start, history)[:case.number * 5 + 1]
                item, = strategy_signals(rows, contract="BTC")
                self.assertEqual((item.candle.open, item.candle.close), (prices[0], case.close))
                self.assertEqual((item.signal.bar.open, item.signal.bar.close), (prices[4], case.close))
                self.assertEqual((item.result.flip, item.result.signal, item.signal.direction), (case.side,) * 3)
                run = run_supertrend("r", CONFIG, 10000, rows, market(case)[:3])
                run.advance(case.end + 210)
                self.assert_data(run.trace[0], side=case.side)
                self.assertEqual(run.account.events, events(case)[:1])

    def test_no_eligible_flip(self):
        for start, count in ((START, 9), (START, 11), (LONG.start, 12), (AFTER - 11 * SPAN, 13)):
            with self.subTest(start=start, count=count):
                rows = minutes(start, PRICES[:count])
                self.assertEqual(strategy_signals(rows, contract="BTC"), ())
                run = run_supertrend("r", CONFIG, 10000, rows, market(LONG._replace(start=start, number=count)))
                run.advance(start + count * SPAN + 30200)
                self.assertEqual(run.trace, ())
                self.assert_flat(run)

    def test_deadline_includes_all_history(self):
        t = LONG.end
        for index in (0, 32, 60, 61, 62, 64):
            for delay in (5000, 5001):
                with self.subTest(index=index, delay=delay):
                    rows = minutes(LONG.start)
                    rows[index] = rows[index][0], t + delay
                    signals = strategy_signals(rows[::-1], contract="BTC")
                    item, = signals
                    self.assertEqual(item.candle.available_at, t if index < 60 else t + delay)
                    self.assertEqual((item.result.available_at, item.signal.available_at), (t + delay,) * 2)
                    run = run_supertrend("r", CONFIG, 10000, rows[::-1], market(LONG, delay)[:3])
                    run.advance(t + delay + 210)
                    if delay == 5000:
                        self.assertEqual(run.account.events, events(LONG)[:1])
                        self.assertEqual((run.trace[0].time, run.trace[-1].time), (t + delay, t + delay + 210))
                    else:
                        missed, = run.trace
                        self.assertEqual((missed.time, missed.kind, missed.data["reason"]),
                                         (t + delay, "MISSED", "LATE"))
                        self.assert_flat(run)

    def test_late_short_leaves_attempt_for_long(self):
        rows = minutes(START)
        rows[2] = rows[2][0], SHORT.end + 5001
        signals = strategy_signals(rows, contract="BTC")
        case = LONG._replace(start=START)
        self.assertEqual([s.signal.available_at for s in signals], [SHORT.end + 5001, case.end])
        run = run_supertrend("r", CONFIG, 10000, rows, market(case))
        run.advance(case.end + 30200)
        self.assertEqual((run.trace[0].kind, run.trace[0].data["reason"]), ("MISSED", "LATE"))
        self.assert_data(run.trace[1], side="long", signal_id=expected(case).signal.source_id)
        self.assert_flat(run, LONG.cash, events(LONG))

    def test_missing_and_stale_marks(self):
        rows = minutes(LONG.start)
        mark, _, quote = market(LONG)[:3]
        for check, outcome, age in (("DECISION", "REJECTED", 251), ("ELIGIBILITY", "MISSED", 41)):
            for reason in ("NO_MARK", "STALE_MARK"):
                with self.subTest(check=check, reason=reason):
                    marks = [replace(mark, event_time=LONG.end - age)] if reason == "STALE_MARK" else []
                    if check == "ELIGIBILITY" and not marks:
                        run = run_supertrend("r", CONFIG, 10000, rows, [mark])
                        # As in test_run_pretrade, no gap-free input can remove an accepted mark.
                        del run._state.quotes["mark"]
                        run.process(quote)
                    else:
                        run = run_supertrend("r", CONFIG, 10000, rows, marks + [quote])
                    run.advance(LONG.end + 210)
                    self.assert_data(run.trace[-2], check=check, result=reason)
                    self.assertEqual((run.trace[-1].kind, run.trace[-1].data["reason"]), (outcome, reason))
                    ledger = (OrderRejection("r:entry", reason),) if outcome == "REJECTED" else ()
                    self.assert_flat(run, ledger=ledger)

    def test_redeliveries_and_last_minute_identity(self):
        rows = minutes(LONG.start)
        end = rows[-1][1]
        other = [(replace(bar, source_id="0" + bar.source_id), end + 1) for bar, _ in rows]
        bar, t = rows[64]
        earliest = replace(bar, source_id="a")
        batch = [pair for pair in rows for _ in range(2)] + [(earliest, t), (bar, t)]
        batch += [(b, end) for b, _ in rows] + other
        for deliveries in (batch, tuple(reversed(batch))):
            with self.subTest(container=type(deliveries)):
                signals = strategy_signals(deliveries, contract="BTC")
                item, = signals
                self.assertEqual((item.signal.bar, item.signal.available_at), (earliest, t))
                records = market(LONG)
                repeats = [r for r in records for _ in range(2)]
                repeats.extend(replace(r, available_at=end) for r in records)
                run = run_supertrend("r", CONFIG, 10000, deliveries, repeats[::-1])
                self.assertEqual(run.process(item.signal), "duplicate")
                self.assertEqual(run.process(replace(item.signal, available_at=end)), "duplicate")
                run.advance(end)
                before = run.trace
                for record in [item.signal] + records:
                    self.assertEqual(run.process(record), "duplicate")
                self.assertEqual(run.trace, before)
                self.assertEqual([r.kind for r in run.trace],
                                 ["DECISION", "PRETRADE", "CREATED", "PRETRADE", "FILL", "TRIGGER", "FILL"])
                self.assert_data(run.trace[0], bar_id="a")
                self.assert_flat(run, LONG.cash, events(LONG))
                self.assertEqual(run.account.fees, LONG.entry_fee + LONG.exit_fee)

    def test_opposite_signal_ignored_while_open_and_after_exit_in_any_input_order(self):
        rows = minutes(START)
        opposite_id = expected(LONG._replace(start=START)).signal.source_id
        for closed in (False, True):
            records = market(SHORT) if closed else market(SHORT)[:4]
            for batch in (records, tuple(reversed(records))):
                for stream in (rows, tuple(reversed(rows))):
                    with self.subTest(closed=closed, market=type(batch), minutes=type(stream)):
                        run = run_supertrend("r", CONFIG, 10000, stream, batch)
                        run.advance(SHORT.end + SPAN)
                        self.assertEqual(run.trace[-1].kind, "IGNORED")
                        self.assert_data(run.trace[-1], reason="ATTEMPTED", signal_id=opposite_id)
                        if closed:
                            self.assert_flat(run, SHORT.cash, events(SHORT))
                        else:
                            self.assertEqual((run.position, run.protection, run.pending_exit, run.account.events),
                                             (-SHORT.quantity, Levels(SHORT.stop), None, events(SHORT)[:1]))

    def test_equal_arrivals_keep_order_with_market_first(self):
        rows = minutes(START)
        t = SHORT.end + SPAN
        rows[3] = rows[3][0], t
        signals = strategy_signals(rows, contract="BTC")
        self.assertEqual([s.signal.available_at for s in signals], [t, t])
        records = [Mark("z", "BTC", t, t, 102000), Settlement("f", "BTC", t, t, 1),
                   Mark("a", "BTC", t, t, 102001)]
        short = replace(expected(SHORT).signal, available_at=t)
        long = expected(LONG._replace(start=START)).signal
        for batch in (records, records[::-1]):
            for stream in (rows, rows[::-1]):
                with patch.object(ResearchRun, "process", autospec=True, side_effect=ResearchRun.process) as process:
                    run = run_supertrend("r", CONFIG, 10000, stream, batch)
                self.assertEqual([c.args[1] for c in process.call_args_list], batch + [short, long])
                check, = (r for r in run.trace if r.kind == "PRETRADE")
                self.assert_data(check, mark_id=batch[-1].source_id, result="APPROVED")

    def test_later_delivery_cannot_supply_an_earlier_check(self):
        rows = minutes(LONG.start)
        for index, reason in ((0, "NO_MARK"), (2, "NO_QUOTE")):
            records = market(LONG)[:3]
            record = records[index]
            records[index] = replace(record, available_at=LONG.end + (1 if index == 0 else 211))
            run = run_supertrend("r", CONFIG, 10000, rows, records[::-1])
            run.advance(LONG.end + 211)
            self.assert_data(run.trace[-1], reason=reason)
            self.assert_flat(run, ledger=(OrderRejection("r:entry", reason),) if index == 0 else ())

    def test_payment_while_open_is_booked_once(self):
        t = LONG.end
        payment = Settlement("p", "BTC", t + 1000, t + 1000, "-1.25")
        records = market(LONG) + [payment, payment, replace(payment, available_at=t + 31000)]
        run = run_supertrend("r", CONFIG, 10000, minutes(LONG.start), records)
        run.advance(t + 31000)
        entry, exit_fill = events(LONG)
        self.assert_flat(run, LONG.cash - D("1.25"), (entry, Funding("r:funding:p", "-1.25"), exit_fill))
        self.assertEqual([r.time for r in run.trace if r.kind == "FUNDING"], [t + 1000])

    def test_entry_quote_withdrawn_at_eligibility(self):
        records = market(LONG)[:3]
        records.append(replace(records[-1], source_id="withdraw", price=None, size=None))
        run = run_supertrend("r", CONFIG, 10000, minutes(LONG.start), records)
        run.advance(LONG.end + 210)
        self.assertEqual(run.trace[-1].kind, "MISSED")
        self.assert_data(run.trace[-1], reason="WITHDRAWN", quote_id="withdraw")
        self.assert_flat(run)

    def test_future_extremes_and_late_arrivals_cannot_change_earlier_signals(self):
        spike = (102000, 1000000, 1, 102000, 102000)
        rows = minutes(START, PRICES[:13] + [spike])
        for n in (60, 65):
            want = (expected(SHORT), expected(LONG._replace(start=START)))[:1 if n == 60 else 2]
            for length in range(n, len(rows) + 1):
                batch = [(bar, at if i < n else at + 10 * SPAN)
                         for i, (bar, at) in enumerate(rows[:length])]
                signals = strategy_signals(batch, contract="BTC")
                self.assertEqual(tuple(s for s in signals if s.candle.end <= rows[n - 1][1]), want)
                self.assertEqual([s.signal.available_at for s in signals[:len(want)]],
                                 [s.candle.end for s in want])

    def test_partial_edges_and_forming_minutes(self):
        rows = minutes(START - SPAN, PRICES[:1] + PRICES)
        forming = [(replace(bar, source_id="forming" + bar.source_id, final=False), bar.start)
                   for bar, _ in rows]
        self.assertEqual(strategy_signals([], contract="BTC"), ())
        self.assertEqual(strategy_signals(forming, contract="BTC"), ())
        short = expected(SHORT)
        self.assertEqual(strategy_signals(rows[1:69] + forming, contract="BTC"),
                         (replace(short, signal=replace(short.signal, bar=rows[64][0])),))
        for index in (2, 25, 67):
            with self.subTest(missing=index), self.assertRaises(ResearchError):
                strategy_signals(rows[1:index] + rows[index + 1:-1] + forming, contract="BTC")

    def test_invalid_minutes(self):
        rows = minutes(START)
        bar, at = rows[-1]
        for invalid in ([(replace(bar, basis="mark"), at)], [(replace(bar, contract="other"), at)],
                        [(bar, at - 1)], [(bar, at), (replace(bar, volume=2), at)], [(bar, True)], [bar]):
            with self.assertRaises(ResearchError):
                strategy_signals(rows[:-1] + invalid, contract="BTC")
        for bad in (None, {}, iter(rows)):
            with self.assertRaises(ResearchError):
                strategy_signals(bad, contract="BTC")

    def test_last_minute_uses_class_fields(self):
        for name in ("final", "volume"):
            with self.subTest(hidden=name):
                rows = minutes(LONG.start)
                hide_field(rows[64][0], name)
                self.assertEqual(strategy_signals(rows, contract="BTC"), (expected(LONG),))
                run = run_supertrend("r", CONFIG, 10000, rows, market(LONG))
                run.advance(LONG.end + 30200)
                self.assert_flat(run, LONG.cash, events(LONG))

    def test_reserved_minute_ids(self):
        for index, source_id, final in ((64, expected(LONG).signal.source_id, True),
                                        (0, "supertrend:unrelated", True), (0, "supertrend:", False)):
            with self.subTest(index=index, source_id=source_id):
                rows = minutes(LONG.start)
                bar, at = rows[index]
                rows[index] = replace(bar, source_id=source_id, final=final), at
                with self.assertRaises(ResearchError):
                    strategy_signals(rows, contract="BTC")
                self.assert_refused(rows, market(LONG))

    def test_refusal_precedes_run_creation(self):
        class Batch(list):
            pass

        rows = minutes(LONG.start)
        records = market(LONG)
        existing = ResearchRun("prior", CONFIG, 10000)
        existing.process(GapStart("gap", "BTC", 0))
        for bad in (GapStart("g", "BTC", 0), GapEnd("e", "BTC", MINUTE),
                    Backfill("b", "BTC", MINUTE, ()), CloseRequest("c", "BTC", 0, 0),
                    replace(records[3], basis="mark"), object.__new__(Trade), existing, object()):
            with self.subTest(record=type(bad)):
                self.assert_refused(rows, records + [bad])
        for bad in (None, {}, iter(()), Batch()):
            self.assert_refused(bad, records)
            self.assert_refused(rows, bad)
        self.assert_refused(rows[:20] + rows[21:], records)
        self.assert_refused(rows, records, config=existing)
        with self.assertRaises(ResearchError):
            run_supertrend(existing, CONFIG, 10000, rows, records)
        self.assertFalse(hasattr(supertrend_replay, "replay"))

    def test_inspection_signals_are_never_inputs(self):
        rows = minutes(LONG.start)
        rows[0] = rows[0][0], LONG.end + 5001
        item, = strategy_signals(rows, contract="BTC")
        mark = market(LONG)[0]
        bad_signal = replace(item.signal)
        object.__setattr__(bad_signal, "available_at", True)
        bad_bar = replace(item.signal)
        object.__setattr__(bad_bar, "bar", mark)
        previous = expected(LONG._replace(start=LONG.start - SPAN))
        no_direction = replace(item.signal, direction=None)
        no_signal = replace(item.result, flip=None, signal=None)
        opposite = replace(item.signal, direction="short")
        hidden = replace(item.signal)
        hide_field(hidden, "direction")
        malformed = replace(item.signal)
        object.__setattr__(malformed.bar, "start", None)
        missing_end = replace(item.result)
        object.__delattr__(missing_end, "end")
        cases = (item, item.signal, object.__new__(StrategySignal),
                 replace(item, candle=mark), replace(item, result=mark), replace(item, signal=mark),
                 replace(item, candle=replace(item.candle, available_at=True)),
                 replace(item, result=replace(item.result, available_at=None)),
                 replace(item, signal=bad_signal), replace(item, signal=bad_bar),
                 replace(item, signal=object.__new__(Signal)), replace(item, signal=hidden),
                 replace(item, signal=no_direction), replace(item, signal=opposite),
                 replace(item, signal=opposite, result=replace(item.result, signal="short")),
                 replace(item, signal=replace(item.signal, available_at=LONG.end)),
                 replace(item, result=no_signal), replace(item, result=no_signal, signal=no_direction),
                 replace(item, signal=replace(item.signal, bar=previous.signal.bar)),
                 replace(item, result=previous.result), replace(item, candle=previous.candle),
                 replace(item, signal=malformed), replace(item, result=missing_end),
                 replace(item, candle=replace(item.candle, end=float(LONG.end))))
        for i, bad in enumerate(cases):
            with self.subTest(case=i):
                self.assert_refused(rows, [mark, bad])
                self.assert_refused([bad], [mark])
        # Even changing the inspection result in place cannot backdate the run.
        object.__setattr__(item.signal, "available_at", LONG.end)
        run = run_supertrend("r", CONFIG, 10000, rows, market(LONG))
        missed, = run.trace
        self.assertEqual((missed.time, missed.kind, missed.data["reason"]), (LONG.end + 5001, "MISSED", "LATE"))
        self.assert_flat(run)

    def test_config_limits(self):
        options = [
            dict(consecutive=True), dict(consecutive=True, reversals=True),
            dict(liquidation=True), dict(partial_exits=True),
            dict(pretrade=None, long=Levels(99000), short=Levels(96000)),
            dict(pretrade=replace(CONFIG.pretrade, preset="swing")),
            dict(pretrade=replace(CONFIG.pretrade, risk_percent="2.51")),
            dict(entry_order="limit"), dict(trigger_basis="mark"),
        ]
        for side in ("long", "short"):
            for levels in (None, Levels(100000), Levels(None, 105000), Levels(None, target_order="limit")):
                options.append({side: levels})
        for changes in options:
            with self.subTest(changes=changes):
                self.assert_refused([], [], config=replace(CONFIG, **changes))
        # Individually invalid even for Config's constructor.
        for name, value in (("pretrade", None), ("reversals", True), ("quantity", NotPlain())):
            config = replace(CONFIG)
            object.__setattr__(config, name, value)
            self.assert_refused([], [], config=config)

    def test_hidden_settings_still_count(self):
        config = replace(CONFIG, consecutive=True)
        hide_field(config, "consecutive")
        self.assert_refused([], [], config=config)
        config = replace(CONFIG, short=Levels(None, target=90000))
        hide_field(config.short, "target")
        self.assert_refused([], [], config=config)
        config = replace(CONFIG, pretrade=replace(CONFIG.pretrade, preset="swing"))
        hide_field(config.pretrade, "preset")
        self.assert_refused([], [], config=config)

    def test_deleted_settings_cannot_fall_back_to_class_defaults(self):
        config = replace(CONFIG, consecutive=True)
        object.__delattr__(config, "consecutive")
        self.assert_refused([], [], config=config)
        config = replace(CONFIG, long=Levels(None, target=105000))
        object.__delattr__(config.long, "target")
        self.assert_refused([], [], config=config)

    def test_opening_cash_and_other_simulation_assumptions(self):
        class Cash(int):
            pass

        for bad in (True, Cash(10000), 10000.0, NotPlain()):
            self.assert_refused([], [], cash=bad)
        config = replace(CONFIG, processing_ms=20, pretrade=PreTrade("day", "2.50", ".006"))
        for cash in (10000, "10000", D(10000)):
            run = run_supertrend("r", config, cash, minutes(LONG.start), market(LONG)[:3])
            run.advance(LONG.end + 220)
            self.assertEqual((run.trace[-1].time, run.account.events), (LONG.end + 220, events(LONG)[:1]))
        for run_id, cash in (("", 10000), ("r", 0), ("r", "NaN")):
            with self.assertRaises(ResearchError):
                run_supertrend(run_id, CONFIG, cash, [], [])

    def test_every_market_field_checked_before_creation(self):
        rows = minutes(LONG.start)
        t = LONG.end + 30000
        prefix = market(LONG)[:4]
        for record in (Mark("m", "BTC", t, t, 100000), Quote("q", "BTC", "bid", t, t, 100000, 1),
                       Trade("t", "BTC", "last", t, t, 100000), Settlement("p", "BTC", t, t, -1)):
            with self.subTest(kind=type(record)):
                for invalid in (replace(record, contract="other"), replace(record, source_id="supertrend:x")):
                    self.assert_refused(rows, prefix + [invalid])
            for field in fields(type(record)):
                for value in (None, True, 1.0, NotPlain()):
                    with self.subTest(kind=type(record), field=field.name, invalid=type(value)):
                        bad = replace(record)
                        if value is None:
                            object.__delattr__(bad, field.name)
                        else:
                            object.__setattr__(bad, field.name, value)
                        self.assert_refused(rows, prefix + [bad])

    def test_market_metadata_and_conflicting_ids(self):
        records = market(LONG)
        hide_field(records[0], "price")
        hide_field(records[2], "side")
        rows = minutes(LONG.start)
        run = run_supertrend("r", CONFIG, 10000, rows, records)
        run.advance(LONG.end + 30200)
        self.assert_flat(run, LONG.cash, events(LONG))
        conflict = replace(records[1], price=101999, available_at=LONG.end + 31000)
        with self.assertRaises(ConflictError):
            run_supertrend("r", CONFIG, 10000, rows, records + [conflict])

    def test_changing_minute_storage_is_refused(self):
        class ChangingFields(dict):
            def __contains__(self, name):
                self.update(self.replacement)
                return super().__contains__(name)

        for index, close in ((59, None), (64, 102500), (0, 100500)):
            for inspect in (True, False):
                with self.subTest(minute=index, inspect=inspect):
                    rows = minutes(START)
                    bar, at = rows[index]
                    stored = ChangingFields(vars(bar))
                    if index == 59:
                        # The short arrives at the next close. Changing to minute 64
                        # would give it the long's end time and a fresh deadline.
                        other, at = rows[64]
                        rows[index] = bar, at
                    else:
                        other = replace(bar, close=close)
                    stored.replacement = vars(other)
                    object.__setattr__(bar, "__dict__", stored)
                    if inspect:
                        with self.assertRaises(ResearchError):
                            strategy_signals(rows, contract="BTC")
                    else:
                        t = SHORT.end + SPAN
                        self.assert_refused(rows, [Mark("m", "BTC", t, t, 102000),
                                                   Quote("q", "BTC", "bid", t + 210, t + 210, 102000, 1)])

    def test_invalid_stored_fields_are_refused(self):
        class Hidden(dict):
            def __contains__(self, name):
                if name == "price":
                    raise KeyError(name)
                return True

        class PriceKey:
            def __hash__(self):
                return hash("price")

            def __eq__(self, other):
                return other == "price"

        for name in ("consecutive", "price", "key"):
            with self.subTest(field=name):
                config, mark = replace(CONFIG, consecutive=name == "consecutive"), market(LONG)[0]
                if name == "key":
                    stored = vars(mark)
                    stored[PriceKey()] = stored.pop("price")
                else:
                    record = config if name == "consecutive" else mark
                    object.__delattr__(record, name)
                    object.__setattr__(record, "__dict__", Hidden(vars(record)))
                self.assert_refused([], [mark], config=config)

    def test_copy_preserves_aggregate_refusals_for_stored_amounts(self):
        for field, value in (("close", 102000), ("volume", "1")):
            with self.subTest(field=field):
                rows = minutes(LONG.start)
                object.__setattr__(rows[64][0], field, value)
                with self.assertRaises(ResearchError):
                    strategy_signals(rows, contract="BTC")
                self.assert_refused(rows, market(LONG))

    def test_configured_deadline_is_inclusive_and_capped(self):
        rows = minutes(START)[:61]
        for limit in (5000, 4999, 0):
            config = replace(CONFIG, signal_deadline_ms=limit)
            for delay in (limit, limit + 1):
                with self.subTest(limit=limit, delay=delay):
                    t = SHORT.end + delay
                    rows[59] = rows[59][0], t
                    run = run_supertrend("r", config, 10000, rows, market(SHORT, delay)[:3])
                    run.advance(t + 210)
                    if delay == limit:
                        self.assertEqual((run.trace[-1].time, run.account.events), (t + 210, events(SHORT)[:1]))
                    else:
                        missed, = run.trace
                        self.assertEqual((missed.time, missed.kind, missed.data["reason"]), (t, "MISSED", "LATE"))
                        self.assert_flat(run)
        rows[59] = rows[59][0], SHORT.end + 5001
        for limit in (5001, 10000):
            with self.subTest(limit=limit):
                self.assert_refused(rows, market(SHORT, 5001), config=replace(CONFIG, signal_deadline_ms=limit))

    def assert_conflict_before_run(self, rows, records):
        with patch.object(supertrend_replay, "ResearchRun", wraps=ResearchRun) as create:
            with self.assertRaises(ConflictError):
                run_supertrend("r", CONFIG, 10000, rows, records)
            create.assert_not_called()

    def test_market_ids_cannot_reuse_any_minute_or_signal_id(self):
        rows = minutes(LONG.start)
        bar, t = rows[64]
        rows += [(replace(bar, source_id="later"), t + 1),
                 (replace(bar, source_id="forming", final=False), t - 1)]
        records = market(LONG)
        for source in ("m0", "m64", "m69", "later", "forming"):
            with self.subTest(source=source):
                self.assert_conflict_before_run(rows, [replace(records[0], source_id=source)] + records[1:])
        reserved = f"supertrend:BTC:5m:{FIRST}"
        self.assert_refused(rows, [replace(records[0], source_id=reserved)] + records[1:])
        self.assert_refused(rows + [(replace(bar, source_id=reserved), t + 1)], records)

    def test_later_market_conflicts_precede_run_creation(self):
        t = LONG.end
        rows = minutes(LONG.start)
        records = market(LONG) + [Settlement("p", "BTC", t + 1000, t + 1000, 1)]
        mark, _, quote, trade, _, _, payment = records
        for record, change in (
            (mark, dict(price=101996)), (mark, dict(event_time=t)),
            (quote, dict(price=101991)), (quote, dict(size=2)), (quote, dict(event_time=t + 211)),
            (trade, dict(price=99548)), (trade, dict(event_time=t + 30000)),
            (payment, dict(amount=2)), (payment, dict(effective_at=t + 1001)),
            (trade, dict(source_id=mark.source_id)),
        ):
            with self.subTest(kind=type(record), change=change):
                conflict = replace(record, available_at=t + 31000, **change)
                self.assert_conflict_before_run(rows, records + [conflict])

    def test_valid_redeliveries_keep_candle_and_trade(self):
        for case in (LONG, SHORT):
            with self.subTest(side=case.side):
                rows = minutes(case.start)
                end = rows[-1][1]
                rows += rows + [(bar, end + 1) for bar, _ in rows]
                signals = strategy_signals(rows, contract="BTC")
                self.assertEqual(len(signals), 1 if case == LONG else 2)
                for item in signals:
                    bar = item.signal.bar
                    self.assertEqual((bar.end, bar.close), (item.candle.end, item.candle.close))
                at = case.end - 10
                records = market(case) + [Settlement("flat", "BTC", at, at, 1)]
                records += records + [replace(record, available_at=end + 2) for record in records]
                run = run_supertrend("r", CONFIG, 10000, rows[::-1], records[::-1])
                run.advance(end + 2)
                self.assert_flat(run, case.cash, events(case))
                self.assertEqual([r.time for r in run.trace if r.kind == "EXCLUDED"], [at])
