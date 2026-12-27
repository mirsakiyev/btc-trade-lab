"""Hull Suite from synthetic final minutes through consecutive long trades."""

import unittest
from calendar import timegm
from dataclasses import FrozenInstanceError, replace
from decimal import Decimal as D
from fractions import Fraction
from typing import NamedTuple
from unittest.mock import patch

from btclab import hull_replay
from btclab.candles import Candle
from btclab.hull import HullSuite
from btclab.hull_replay import HullInstruction, hull_instructions, run_hull_suite
from btclab.ledger import Fill, Funding
from btclab.research import (
    Backfill, CloseRequest, Config, ConflictError, GapEnd, GapStart, Levels, Mark, MinuteBar,
    PreTrade, Quote, ResearchError, ResearchRun, Settlement, Signal, Trade,
)


MINUTE, SPAN = 60000, 14400000
START = timegm((2024, 3, 1, 0, 0, 0)) * 1000
CONFIG = Config("BTC", ".2", ".0001", ".0001", ".1", ".0005", 0,
                long=Levels(None), pretrade=PreTrade("swing", "2.5", ".005"), consecutive=True)
CLOSES = (100000,) * 62 + (
    101000, 105500, 108000, 111500, 115500, 120000, 115500,
    111500, 107500, 102500, 101000, 101000, 103000,
    105500, 108500, 112500, 114500, 115500,
)


def end(n):
    return START + n * SPAN


def identity(n, contract="BTC"):
    return f"hull:{contract}:4h:{end(n - 1)}"


T, U, V = end(63), end(64), end(65)
STOP = end(78) + 3630000


class Example(NamedTuple):
    candle: int
    budget: D
    entry: int
    quantity: D
    stop: D
    entry_fee: D
    payment: D
    exit: int | None
    exit_fee: D | None
    net: D | None
    cash: D


EXAMPLE = (
    Example(63, D(250), 100990, D(".0989"), D(98572), D("4.9939555"), D("-1.20"),
            105480, D("5.215986"), D("432.6510585"), D("10432.6510585")),
    Example(78, D("260.8162764625"), 112490, D(".0926"), D("109794.6"), D("5.208287"), D(0),
            109780, D("5.082814"), D("-261.237101"), D("10171.4139575")),
    Example(79, D("254.2853489375"), 114500, D(".0887"), D("111746.4"), D("5.078075"), D(".75"),
            None, None, None, D("10167.0858825")),
)


def minutes(closes, prefix=(), contract="BTC", lows=None):
    rows = list(prefix)
    previous = rows[-1][0].close if rows else 100000
    for close in closes:
        for _ in range(240):
            i = len(rows)
            start = START + i * MINUTE
            low = min(previous, close)
            if lows:
                low = lows.get(start, low)
            bar = MinuteBar(f"m{i}", contract, "last", start, previous, max(previous, close), low, close, 1, True)
            rows.append((bar, bar.end))
            previous = close
    return rows


def entry(n, at, close, price=None, *, contract="BTC", delay=200):
    price = close if price is None else price
    ready = at + delay
    return [Mark(f"d{n}", contract, at, at, close),
            Mark(f"e{n}", contract, ready, ready, price),
            Quote(f"in{n}", contract, "ask", ready + 10, ready + 10, price, 1)]


def bid(name, at, price, contract="BTC"):
    return Quote(name, contract, "bid", at, at, price, 1)


def trace(run, kind):
    return [r for r in run.trace if r.kind == kind]


def snapshot(run):
    return run.status, run.position, run.protection, run.pending_exit, run.cash, run.account.events, run.trace


class HullReplayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.prefix = minutes(CLOSES[:62])
        cls.history = minutes([100500, 98500, 101500, 102500], cls.prefix)
        cls.example = minutes(CLOSES[62:], cls.prefix, lows={
            T: 100990, end(76): 105480, end(78): 112490, STOP - 30000: 109790,
        })
        cls.items = hull_instructions(cls.example, contract="BTC")

    def assert_data(self, row, **fields):
        self.assertEqual({k: row.data[k] for k in fields}, fields)

    def test_example_instructions(self):
        self.assertIs(type(self.items), tuple)
        self.assertEqual(len(self.items), 18)
        with self.assertRaises(FrozenInstanceError):
            self.items[0].record = None
        for n, item in enumerate(self.items, 63):
            t = end(n)
            opening, close = CLOSES[n - 2:n]
            low = {64: 100990, 77: 105480, 79: 109790}.get(n, min(opening, close))
            self.assertIs(type(item), HullInstruction)
            self.assertEqual(item.candle, Candle("BTC", "last", "4h", t - SPAN, t, t, D(opening),
                                                 D(max(opening, close)), D(low), D(close), D(240)))
            sell = n in (76, 77)
            result = item.result
            self.assertIs(type(result), HullSuite)
            self.assertEqual((result.end, result.available_at, item.record.available_at), (t, t, t))
            self.assertEqual((result.comparison, result.signal), ("below", "sell") if sell else ("above", "buy"))
            if sell:
                self.assertEqual(item.record, CloseRequest(identity(n), "BTC", t, t))
            else:
                last = MinuteBar(f"m{240 * n - 1}", "BTC", "last", t - MINUTE, close, close, close, close, 1, True)
                self.assertEqual(item.record, Signal(identity(n), "BTC", last, t, direction="long"))

    def test_complete_example(self):
        market = [
            *entry(1, T, 101000, 100990),
            Settlement("p1", "BTC", U, U, "-1.20"),
            bid("out1", end(76) + 200, 105480),
            *entry(2, end(78), 112500, 112490),
            Trade("stop", "BTC", "last", STOP, STOP, "109794.6"),
            bid("out2", STOP + 200, 109780),
            *entry(3, end(79), 114500),
            Settlement("p3", "BTC", end(80), end(80), ".75"),
        ]
        run = run_hull_suite("r", CONFIG, 10000, self.example, market[::-1])
        self.assertIs(type(run), ResearchRun)
        self.assertEqual((run.clock, run.cash), (end(80), D("10166.3358825")))
        run.advance(end(80))
        decisions, created, checks = (trace(run, k) for k in ("DECISION", "CREATED", "PRETRADE"))
        fills, triggers, payments = (trace(run, k) for k in ("FILL", "TRIGGER", "FUNDING"))
        self.assertEqual(list(map(len, (decisions, created, checks, fills, triggers, payments))), [3, 3, 6, 5, 2, 2])
        self.assertEqual([r.kind for r in run.trace if r.kind in ("MISSED", "REJECTED", "EXCLUDED")], [])
        self.assertEqual([(r.time, r.data["signal_id"], r.data["bar_id"], r.data["reason"])
                          for r in trace(run, "IGNORED")],
                         [(end(n), identity(n), f"m{240 * n - 1}", "POSITION_OPEN") for n in (*range(64, 76), 80)])
        skipped, = trace(run, "SKIPPED")
        self.assertEqual(skipped.time, end(77))
        self.assert_data(skipped, request_id=identity(77), decided_at=end(77), reason="FLAT")

        ledger, cash = [], D(10000)
        for i, case in enumerate(EXAMPLE):
            n, t, close = i + 1, end(case.candle), CLOSES[case.candle - 1]
            attempt, bar, source = f"r:{n}", f"m{240 * case.candle - 1}", identity(case.candle)
            self.assertEqual((decisions[i].time, created[i].time), (t, t + 10))
            self.assert_data(decisions[i], signal_id=source, bar_id=bar, interval=(t - MINUTE, t),
                             attempt_id=attempt, side="long", stop=None, target=None)
            self.assert_data(created[i], order_id=attempt + ":entry", eligible_at=t + 210, expires_at=t + 500)
            first, second = checks[2 * i:2 * i + 2]
            self.assertEqual((first.time, second.time), (t, t + 210))
            self.assert_data(first, check="DECISION", price=close, price_id=bar, basis="close",
                             requested=D(".2"), mark=close, mark_time=t, mark_id=f"d{n}", adjustments=("funds",))
            self.assert_data(second, check="ELIGIBILITY", price=case.entry, price_id=f"in{n}", basis="ask",
                             requested=case.quantity, mark=case.entry, mark_time=t + 200, mark_id=f"e{n}",
                             adjustments=())
            for check in (first, second):
                self.assert_data(check, signal_id=source, order_id=attempt + ":entry", side="long",
                                 funds=cash, risk_budget=case.budget, result="APPROVED", quantity=case.quantity,
                                 stop=case.stop, stop_source="derived", target=None)
            opening = fills[2 * i]
            self.assertEqual(opening.time, t + 210)
            self.assert_data(opening, event_id=attempt + ":entry", quote_id=f"in{n}", basis="ask",
                             side="buy", quantity=case.quantity, price=case.entry, fee=case.entry_fee,
                             cash=cash - case.entry_fee)
            ledger.append(Fill(attempt + ":entry", "buy", case.quantity, case.entry, ".0005", "taker", "open"))
            if case.payment:
                payment = payments[0 if n == 1 else 1]
                self.assertEqual(payment.time, t + SPAN)
                self.assert_data(payment, source_id=f"p{n}", attempt_id=attempt, effective_at=t + SPAN,
                                 amount=case.payment, cash=cash - case.entry_fee + case.payment)
                ledger.append(Funding(f"r:funding:p{n}", case.payment))
            if case.exit is not None:
                trigger, closing = triggers[i], fills[2 * i + 1]
                at, reason, origin = ((end(76), "STRATEGY", dict(request_id=identity(76))),
                                      (STOP, "STOP", dict(trade_id="stop")))[i]
                self.assertEqual((trigger.time, closing.time), (at, at + 200))
                self.assert_data(trigger, reason=reason, order_id=attempt + ":exit", event_time=at,
                                 eligible_at=at + 200, **origin)
                self.assert_data(closing, event_id=attempt + ":exit", quote_id=f"out{n}", basis="bid",
                                 side="sell", quantity=case.quantity, price=case.exit, fee=case.exit_fee,
                                 cash=case.cash, reason=reason, triggered_at=at, **origin)
                self.assertEqual(closing.data["cash"] - cash, case.net)
                ledger.append(Fill(attempt + ":exit", "sell", case.quantity, case.exit, ".0005", "taker", "reduce"))
            cash = case.cash

        self.assertEqual(run.account.events, tuple(ledger))
        self.assertEqual(len({r.data["quote_id"] for r in fills}), 5)
        self.assertEqual([r.data["side"] for r in fills], ["buy", "sell", "buy", "sell", "buy"])
        self.assertEqual((run.status, run.position, run.protection, run.pending_exit, run.cash),
                         ("HEALTHY", D(".0887"), Levels("111746.4"), None, D("10167.0858825")))
        before = snapshot(run)
        run.advance(end(80) + 365 * 86400000)
        self.assertEqual(snapshot(run), before)

    def test_example_with_fractions(self):
        cash, step, tick, fee = Fraction(10000), Fraction(1, 10000), Fraction(1, 10), Fraction(1, 2000)
        for case in EXAMPLE:
            close, budget = CLOSES[case.candle - 1], cash / 40
            qty = min(2000, cash // (step * close * (1 + fee))) * step
            # Each tick down increases the price loss and decreases the exit fee.
            ticks = (budget - 2 * qty * close * fee) // (qty * tick * (1 - fee))
            stop, paid = close - ticks * tick, qty * case.entry * fee
            self.assertEqual((budget, qty, stop, paid), (case.budget, case.quantity, case.stop, case.entry_fee))
            change = Fraction(case.payment) - paid
            if case.exit is not None:
                exit_fee = qty * case.exit * fee
                change += qty * (case.exit - case.entry) - exit_fee
                self.assertEqual((exit_fee, change), (case.exit_fee, case.net))
            cash += change
            self.assertEqual(cash, case.cash)

    def test_initial_sells_stay_flat_and_only_first_waits_for_candle_one(self):
        rows = minutes([99500, 99000], self.prefix)
        rows[0] = rows[0][0], T + 5001
        first, second = hull_instructions(rows, contract="BTC")
        for n, item, at in ((63, first, T + 5001), (64, second, U)):
            self.assertEqual((item.candle.available_at, item.result.available_at, item.record.available_at),
                             (end(n), at, at))
            self.assertEqual(item.record, CloseRequest(identity(n), "BTC", end(n), at))
        market = entry(1, T + 5001, 99500) + entry(2, U, 99000) + [bid("out", U + 200, 99000)]
        run = run_hull_suite("r", CONFIG, 10000, rows, market)
        run.advance(U + 1000)
        self.assertEqual([(r.time, r.kind, r.data["reason"], r.data["request_id"]) for r in run.trace],
                         [(T + 5001, "SKIPPED", "FLAT", identity(63)), (U, "SKIPPED", "FLAT", identity(64))])
        self.assertEqual((run.position, run.cash, run.account.events), (0, 10000, ()))

    def test_equal_hmas_and_a_low_minute_without_a_trade_leave_long_alone(self):
        # The two newest close weights in HMA(55) have ratio 31185:56564.
        # These changes from 100000 cancel at bar 64, after a buy at 63.
        rows = minutes([D("103118.5"), D("94343.6")], self.prefix)
        item, = hull_instructions(rows, contract="BTC")
        self.assertEqual((item.result.signal, item.candle.end), ("buy", T))
        run = run_hull_suite("r", CONFIG, 10000, rows, entry(1, T, "103118.5"))
        run.advance(U + 1000)
        self.assertGreater(run.position, 0)
        self.assertGreater(run.protection.stop, D("94343.6"))
        self.assertEqual((run.pending_exit, len(run.account.events)), (None, 1))
        self.assertTrue(all(r.time < U for r in run.trace))

    def test_stop_reentry_uses_settled_cash_and_late_payment_keeps_original_trade(self):
        rows = minutes([100500, 100500], self.prefix)
        market = [
            *entry(1, T, 100500), Settlement("first", "BTC", T + 500, T + 500, -20),
            Trade("stop", "BTC", "last", T + 1000, T + 1000, 97000), bid("out", T + 1200, 97000),
            *entry(2, U, 100500), Settlement("second", "BTC", U + 500, U + 500, 3),
            Settlement("late", "BTC", T + 600, U + 1000, -50),
            Mark("after", "BTC", U + 1001, U + 1001, 100500),
        ]
        run = run_hull_suite("r", CONFIG, 10000, rows, market)
        run.advance(U + 1001)
        fee, step = Fraction(1, 2000), Fraction(1, 10000)
        first = 994 * step
        cash = 10000 - 20 + first * (97000 - 100500 - (97000 + 100500) * fee)
        qty = (cash // (step * 100500 * (1 + fee))) * step
        self.assertEqual([r.time for r in trace(run, "FILL")], [T + 210, T + 1200, U + 210])
        self.assert_data(trace(run, "FILL")[1], reason="STOP", cash=cash)
        self.assert_data(trace(run, "PRETRADE")[2], funds=cash, risk_budget=cash / 40, quantity=qty,
                         requested=D(".2"), signal_id=identity(64))
        self.assertEqual([(r.time, r.data["attempt_id"], r.data["amount"]) for r in trace(run, "FUNDING")],
                         [(T + 500, "r:1", -20), (U + 500, "r:2", 3), (U + 1000, "r:1", -50)])
        self.assertEqual(run.account.events[-1], Funding("r:funding:late", -50))
        self.assertEqual((run.status, run.position, run.cash), ("HEALTHY", qty, cash - qty * 100500 * fee + 3 - 50))
        self.assert_data(trace(run, "MARGIN")[-1], confirmed_funding=3, quantity=qty)

    def test_first_exit_wins_even_in_same_millisecond(self):
        rows = self.history[:64 * 240]
        for offset, skipped in ((-201, "FLAT"), (-1, "EXIT_PENDING"), (0, "EXIT_PENDING"), (1, None)):
            with self.subTest(offset=offset):
                at = U + offset
                market = entry(1, T, 100500) + [
                    Trade("stop", "BTC", "last", at, at, 97000),
                    bid("out", at, 96990), bid("later", U + 500, 98000),
                ]
                run = run_hull_suite("r", CONFIG, 10000, rows, market[::-1])
                run.advance(U + 1000)
                when = min(at, U)
                reason, source = ("STOP", dict(trade_id="stop")) if offset <= 0 else (
                    "STRATEGY", dict(request_id=identity(64)))
                trigger, = trace(run, "TRIGGER")
                opening, closing = trace(run, "FILL")
                self.assertEqual((opening.time, trigger.time, closing.time), (T + 210, when, when + 200))
                self.assert_data(trigger, reason=reason, event_time=when, eligible_at=when + 200, **source)
                self.assert_data(closing, triggered_at=when, reason=reason, quote_id="out", price=96990, **source)
                self.assertEqual([(r.time, r.data["request_id"], r.data["reason"]) for r in trace(run, "SKIPPED")],
                                 [(U, identity(64), skipped)] if skipped else [])
                self.assertEqual((run.status, run.position, run.pending_exit, len(run.account.events)),
                                 ("HEALTHY", 0, None, 2))

    def test_deadlines_for_buys_and_sells(self):
        for limit in (5000, 320):
            config = replace(CONFIG, signal_deadline_ms=limit)
            for delay in (limit, limit + 1):
                with self.subTest(limit=limit, delay=delay):
                    rows = self.history[:65 * 240]
                    # Delay either the earlier HMA or the buy's own last minute.
                    index = 0 if limit == 5000 else 63 * 240 - 1
                    rows[index] = rows[index][0], T + delay
                    rows[64 * 240 - 1] = rows[64 * 240 - 1][0], U + limit + 1
                    rows[-1] = rows[-1][0], V + limit
                    market = entry(1, T + delay, 100500) + [
                        bid("late", U + limit + 1, 98500), bid("next", V + limit, 101500)]
                    run = run_hull_suite("r", config, 10000, rows, market)
                    run.advance(V + 10000)
                    if delay > limit:
                        missed, = trace(run, "MISSED")
                        self.assertEqual(missed.time, T + delay)
                        self.assert_data(missed, reason="LATE", signal_id=identity(63), interval=(T - MINUTE, T))
                        self.assertEqual((trace(run, "DECISION"), run.account.events), ([], ()))
                        continue
                    decision, = trace(run, "DECISION")
                    skipped, = trace(run, "SKIPPED")
                    trigger, = trace(run, "TRIGGER")
                    self.assertEqual((decision.time, skipped.time, trigger.time),
                                     (T + delay, U + limit + 1, V + limit))
                    self.assert_data(skipped, request_id=identity(64), reason="LATE", decided_at=U)
                    self.assert_data(trigger, request_id=identity(65), reason="STRATEGY", event_time=V,
                                     eligible_at=V + limit + 200)
                    self.assertEqual([(r.time, r.data["quote_id"]) for r in trace(run, "FILL")],
                                     [(T + delay + 210, "in1"), (V + limit + 200, "next")])
                    self.assertEqual((run.status, run.position, run.pending_exit), ("HEALTHY", 0, None))

    def test_only_buy_63_waits_for_candle_one_even_past_the_next_buy(self):
        rows = self.history.copy()
        late = end(66) + 1000
        rows[0] = rows[0][0], late
        items = hull_instructions(rows, contract="BTC")
        self.assertEqual([(i.candle.available_at, i.result.available_at, i.record.available_at)
                          for i in items], [(T, late, late), (U, U, U), (V, V, V), (end(66),) * 3])
        self.assertEqual((items[0].result.earlier, items[0].result.signal), (100000, "buy"))
        run = run_hull_suite("r", CONFIG, 10000, rows, entry(1, end(66), 102500))
        run.advance(late)
        self.assertEqual([(r.time, r.data["reason"]) for r in trace(run, "SKIPPED")], [(U, "FLAT"), (V, "FLAT")])
        fill, = trace(run, "FILL")
        missed, = trace(run, "MISSED")
        self.assertEqual((fill.time, missed.time), (end(66) + 210, late))
        self.assert_data(fill, signal_id=identity(66), side="buy")
        self.assert_data(missed, signal_id=identity(63), reason="LATE")

    def test_sell_waits_for_earlier_hma_while_long(self):
        # Open before the delayed 63-candle window. Candle 64 is needed by
        # HMA 124, but neither HMA 126 nor the next sell needs it.
        history = minutes([100500] + [100000] * 62 + [99500, 99000], self.prefix)
        for delay in (5000, 5001):
            with self.subTest(delay=delay):
                rows = history.copy()
                at = end(126) + delay
                rows[63 * 240] = rows[63 * 240][0], at
                market = entry(1, T, 100500) + [bid("first", at, 99500), bid("next", end(127), 99000)]
                run = run_hull_suite("r", CONFIG, 10000, rows, market)
                run.advance(end(127) + 1000)
                n, when, quote = (126, at, "first") if delay == 5000 else (127, end(127), "next")
                trigger, = trace(run, "TRIGGER")
                opening, closing = trace(run, "FILL")
                self.assertEqual((opening.time, trigger.time, closing.time), (T + 210, when, when + 200))
                self.assert_data(trigger, reason="STRATEGY", event_time=end(n), request_id=identity(n))
                self.assert_data(closing, quote_id=quote, reason="STRATEGY", triggered_at=when)
                skipped = [r for r in trace(run, "SKIPPED") if r.data["decided_at"] >= end(126)]
                self.assertEqual([(r.time, r.data["decided_at"], r.data["reason"]) for r in skipped],
                                 [(end(127), end(127), "FLAT")] if delay == 5000 else [(at, end(126), "LATE")])

    def test_redeliveries_red_last_minute_and_other_account_assumptions(self):
        config = replace(CONFIG, contract="XBT", order_delay_ms=350)
        rows = minutes([100000] * 62 + [100500, 98500], contract="XBT")
        index = 63 * 240 - 1
        red = replace(rows[index][0], source_id="a", open=100520, high=100530, low=100490, volume=7)
        rows[index] = red, T
        repeated = rows + [rows[0], rows[index], rows[-1], (red, U),
                           (replace(red, source_id="0"), T + 1), (replace(red, source_id="b"), T)]
        batch = tuple(reversed(repeated))
        buy, sell = hull_instructions(batch, contract="XBT")
        self.assertEqual(buy.record, Signal(identity(63, "XBT"), "XBT", red, T, direction="long"))
        self.assertEqual(sell.record, CloseRequest(identity(64, "XBT"), "XBT", U, U))
        self.assertEqual((buy.record.available_at, sell.record.available_at), (T, U))
        market = [
            *entry(1, T, 100500, contract="XBT", delay=350),
            Settlement("p", "XBT", T + 500, T + 500, 2),
            Trade("safe", "XBT", "last", T + 600, T + 600, 100500),
            bid("z", U + 200, 98000, "XBT"), bid("a1", U + 200, 98500, "XBT"),
        ]
        once = run_hull_suite("other", config, "8000", rows, market)
        repeats = tuple(market * 2 + [replace(r, available_at=U + 1000) for r in market])
        run = run_hull_suite("other", config, D(8000), batch, repeats)
        for result in (once, run):
            result.advance(U + 1000)
        opening, closing = trace(run, "FILL")
        self.assertEqual((opening.time, closing.time), (T + 360, U + 350))
        self.assert_data(trace(run, "DECISION")[0], signal_id=identity(63, "XBT"), bar_id="a", side="long")
        self.assert_data(trace(run, "PRETRADE")[0], funds=8000, risk_budget=200)
        self.assert_data(opening, side="buy", quantity=D(".0795"), event_id="other:1:entry")
        self.assert_data(closing, side="sell", quote_id="a1", price=98500, request_id=identity(64, "XBT"))
        for record in [buy.record, sell.record, *market]:
            self.assertEqual(run.process(record), "duplicate")
            self.assertEqual(run.process(replace(record, available_at=U + 2000)), "duplicate")
        self.assertEqual(snapshot(run), snapshot(once))

    def assert_refused(self, rows=(), market=(), *, config=CONFIG, cash=10000, error=ResearchError):
        with patch.object(hull_replay, "ResearchRun", wraps=ResearchRun) as create:
            with self.assertRaises(error):
                run_hull_suite("r", config, cash, rows, market)
            create.assert_not_called()

    def test_configuration_limits(self):
        options = [
            dict(consecutive=False), dict(reversals=True), dict(liquidation=True), dict(partial_exits=True),
            dict(entry_order="limit"), dict(trigger_basis="mark"), dict(signal_deadline_ms=5001),
            dict(pretrade=PreTrade("day", "2.5", ".005")), dict(pretrade=PreTrade("swing", "2.51", ".005")),
            dict(pretrade=None, consecutive=False, long=Levels(99000)), dict(long=None), dict(short=Levels(None)),
        ]
        for side in ("long", "short"):
            options.extend({side: levels} for levels in (Levels(99000), Levels(None, 110000),
                                                        Levels(None, target_order="limit")))
        for changes in options:
            with self.subTest(changes=changes):
                self.assert_refused(config=replace(CONFIG, **changes))
        bad = replace(CONFIG)
        object.__delattr__(bad.long, "target")
        self.assert_refused(config=bad)
        bad = replace(CONFIG)
        object.__setattr__(bad, "consecutive", 1)
        self.assert_refused(config=bad)
        self.assert_refused(config=object())

    def test_invalid_minutes_and_partial_edges(self):
        bar, at = self.prefix[0]
        incomplete, altered = replace(bar), replace(bar)
        object.__delattr__(incomplete, "volume")
        object.__setattr__(altered, "close", 100000)
        forming = replace(self.prefix[1][0], final=False)
        self.assertEqual(hull_instructions([self.prefix[0], (forming, at)], contract="BTC"), ())
        for rows in ([self.prefix[0], (forming, at), self.prefix[2]], [(replace(bar, contract="X"), at)],
                     [(replace(bar, basis="mark"), at)], [(replace(bar, source_id="hull:x"), at)],
                     [(replace(forming, source_id="hull:"), at)], [(bar, at - 1)], [(incomplete, at)],
                     [(altered, at)], [(bar, True)], [bar], [[bar, at]], iter(()), None):
            with self.subTest(rows=rows):
                with self.assertRaises(ResearchError):
                    hull_instructions(rows, contract="BTC")
                self.assert_refused(rows)
        self.assert_refused([(bar, at), (replace(bar, volume=2), at)], error=ConflictError)

    def test_invalid_market_records_ids_and_opening_cash(self):
        rows = self.prefix[:3]
        mark = Mark("m", "BTC", T, T, 100500)
        altered, incomplete = replace(mark), replace(mark)
        object.__setattr__(altered, "price", 1.5)
        object.__delattr__(incomplete, "available_at")
        for bad in (self.items[0], self.items[0].record, self.items[13].record, rows[0][0],
                    GapStart("g", "BTC", T), GapEnd("e", "BTC", U), Backfill("b", "BTC", U, ()),
                    Trade("t", "BTC", "mark", T, T, 100000), replace(mark, contract="X"),
                    replace(mark, source_id="hull:x"), altered, incomplete, object.__new__(Quote)):
            with self.subTest(kind=type(bad)):
                self.assert_refused(rows, [mark, bad])
        for bad in (replace(mark, source_id="m0"), replace(mark, price=100501, available_at=U),
                    bid("m", U, 98500)):
            with self.subTest(conflict=bad):
                self.assert_refused(rows, [mark, bad], error=ConflictError)
        for bad in (None, iter(()), {}):
            self.assert_refused(rows, bad)
        for bad in (True, 10000.0, None):
            self.assert_refused(cash=bad)
        for name, cash in (("", 10000), ("r", 0), ("r", "NaN")):
            with self.assertRaises(ResearchError):
                run_hull_suite(name, CONFIG, cash, [], [])
