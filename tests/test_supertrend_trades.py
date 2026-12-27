"""Consecutive SuperTrend trades from synthetic final minutes."""

import unittest
from calendar import timegm
from dataclasses import replace
from decimal import Decimal as D
from fractions import Fraction
from typing import NamedTuple
from unittest.mock import patch

from btclab import supertrend_replay
from btclab.ledger import Fill, Funding, OrderRejection
from btclab.research import (
    Backfill, Config, ConflictError, GapEnd, GapStart, Levels, Mark, MinuteBar, PreTrade, Quote,
    ResearchError, ResearchRun, Settlement, Signal, Trade,
)
from btclab.supertrend_replay import run_supertrend, run_supertrend_trades, strategy_signals


MINUTE, SPAN = 60000, 300000
CONFIG = Config("BTC", ".2", ".0001", ".0001", ".1", ".0005", 0,
                long=Levels(None), short=Levels(None), pretrade=PreTrade("day", "2.5", ".005"),
                consecutive=True, reversals=True)
SINGLE = replace(CONFIG, consecutive=False, reversals=False)
START = timegm((2024, 3, 1, 12, 0, 0)) * 1000
QUIET = [(100000, 100100, 99900, 100000)] * 10
DOWN = (100000, 100000, 98900, 99000)
PRICES = QUIET + [
    DOWN,
    (99000, 99100, 97900, 98000),
    (98000, 98100, 96900, 97000),
    (97000, 97100, 95900, 96000),
    (96000, 98300, 96000, 98200),
    (98200, 99300, 98100, 99200),
    (99200, 100300, 99100, 100200),
    (100200, 101300, 100100, 101200),
    (101200, 101400, 101000, 101200),
    (101200, 101400, 101000, 101200),
    (101200, 101200, 98500, 98600),
    (98600, 98700, 98400, 98600),
    (98600, 98700, 98400, 98600),
    (98600, 102400, 98600, 102300),
    (102300, 102600, 102200, 102500),
]
T11, T15, T21, T24 = (START + n * SPAN for n in (11, 15, 21, 24))
STOP = T24 - SPAN + 30000


class Example(NamedTuple):
    candle: int
    side: str
    close: int
    budget: D
    qty: D
    stop: D
    entry: int
    entry_fee: D
    payment: D
    exit: int | None
    exit_fee: D | None
    net: D | None
    cash: D


EXAMPLE = (
    Example(11, "short", 99000, D(250), D(".1009"), D("101377.5"), 99000, D("4.99455"),
            D("-1.20"), 98210, D("4.9546945"), D("68.5617555"), D("10068.5617555")),
    Example(15, "long", 98200, D("251.7140438875"), D(".1024"), D("95838.9"), 98190, D("5.027328"),
            D(".75"), 98590, D("5.047808"), D("31.634864"), D("10100.1966195")),
    Example(21, "short", 98600, D("252.5049154875"), D(".1023"), D("100968.4"), 98600, D("5.04339"),
            D(0), 101000, D("5.16615"), D("-255.72954"), D("9844.4670795")),
    Example(24, "long", 102300, D("246.1116769875"), D(".0961"), D("99840.1"), 102290, D("4.9150345"),
            D(0), None, None, None, D("9839.552045")),
)


def minutes(start, prices):
    rows = []
    for opening, high, low, close in prices:
        # The last minute has no color. Only the explicit direction can identify the side.
        parts = [(opening, high, low, close)] + [(close,) * 4] * 3 + [(close, high, low, close)]
        for part in parts:
            i = len(rows)
            bar = MinuteBar(f"m{i}", "BTC", "last", start + i * MINUTE, *part, 1, True)
            rows.append((bar, bar.end))
    return rows


# End of the first candle inside the signal window. For a long first, the short is outside it.
T = timegm((2018, 9, 1, 0, 0, 0)) * 1000 + SPAN
U, V = T + SPAN, T + 2 * SPAN
SIDES = (("short", 99000, "long", 101000), ("long", 101000, "short", 99000))


def flips(first="short", count=2):
    prices = QUIET + [DOWN, (99000, 104000, 99000, 101000), (101000, 101000, 98000, 99000)]
    n = 11 if first == "short" else 12
    return minutes(T - n * SPAN, prices[:n + count - 1])


def signal_id(t):
    return f"supertrend:BTC:5m:{t - SPAN}"


def quote(name, at, basis, price):
    return Quote(name, "BTC", basis, at, at, price, 1)


def entry(n, at, side, close, price=None):
    price = close if price is None else price
    return [Mark(f"d{n}", "BTC", at, at, close),
            Mark(f"e{n}", "BTC", at + 200, at + 200, price),
            quote(f"in{n}", at + 210, "ask" if side == "long" else "bid", price)]


def example_market():
    return [
        *entry(1, T11, "short", 99000),
        Settlement("p1", "BTC", T11 + 1000, T11 + 1000, "-1.20"),
        quote("out1", T15 + 200, "ask", 98210),
        *entry(2, T15 + 200, "long", 98200, 98190),
        Settlement("p2", "BTC", T15 + 1000, T15 + 1000, ".75"),
        quote("out2", T21 + 200, "bid", 98590),
        *entry(3, T21 + 200, "short", 98600),
        Trade("stop", "BTC", "last", STOP, STOP, "100968.4"),
        quote("out3", STOP + 200, "ask", 101000),
        *entry(4, T24, "long", 102300, 102290),
    ]


def trace(run, kind):
    return [row for row in run.trace if row.kind == kind]


def snapshot(run):
    return run.status, run.position, run.protection, run.pending_exit, run.cash, run.account.events, run.trace


def simulate(rows, records, config=CONFIG):
    run = run_supertrend_trades("r", config, 10000, rows, records)
    run.advance(V + 10000)
    return run


class SuperTrendTradesTests(unittest.TestCase):
    def assert_data(self, row, **fields):
        self.assertEqual({key: row.data[key] for key in fields}, fields)

    def assert_outcome(self, run, kind, at, reason, signal):
        self.assertEqual([(r.time, r.data["reason"], r.data["signal_id"]) for r in trace(run, kind)],
                         [(at, reason, signal_id(signal))])

    def assert_flat(self, run):
        self.assertEqual((run.status, run.position, run.pending_exit, run.protection), ("HEALTHY", 0, None, None))
        self.assertEqual(len(trace(run, "FILL")), 2)

    def test_complete_example(self):
        rows = minutes(START, PRICES)
        signals = strategy_signals(rows, contract="BTC")
        self.assertEqual([s.candle.end for s in signals], [T11, T15, T21, T24])
        for item, case in zip(signals, EXAMPLE, strict=True):
            t = START + case.candle * SPAN
            self.assertEqual(item.signal, Signal(signal_id(t), "BTC", rows[case.candle * 5 - 1][0], t,
                                                 direction=case.side))
            self.assertEqual((item.signal.available_at, item.signal.bar.close, item.result.signal),
                             (t, case.close, case.side))

        run = run_supertrend_trades("r", CONFIG, 10000, rows, example_market()[::-1])
        self.assertIs(type(run), ResearchRun)
        self.assertEqual((run.clock, run.position, len(trace(run, "FILL"))), (T24 + 210, 0, 6))
        run.advance(T24 + 210)
        decisions, checks, created = (trace(run, k) for k in ("DECISION", "PRETRADE", "CREATED"))
        fills, triggers, payments = (trace(run, k) for k in ("FILL", "TRIGGER", "FUNDING"))
        self.assertEqual(list(map(len, (decisions, checks, created, fills, triggers, payments))), [4, 8, 4, 7, 3, 2])
        self.assertEqual([r.kind for r in run.trace if r.kind in ("REJECTED", "MISSED", "IGNORED")], [])
        ledger, cash = [], D(10000)
        for i, case in enumerate(EXAMPLE):
            n, t = i + 1, START + case.candle * SPAN
            decision = (T11, T15 + 200, T21 + 200, T24)[i]
            bar, attempt = f"m{case.candle * 5 - 1}", f"r:{n}"
            entry_side, exit_side = ("buy", "sell") if case.side == "long" else ("sell", "buy")
            basis, opposite = ("ask", "bid") if case.side == "long" else ("bid", "ask")
            self.assertEqual((decisions[i].time, created[i].time), (decision, decision + 10))
            self.assert_data(decisions[i], attempt_id=attempt, signal_id=signal_id(t), bar_id=bar,
                             interval=(t - MINUTE, t), side=case.side, stop=None, target=None)
            self.assert_data(created[i], order_id=attempt + ":entry", eligible_at=decision + 210,
                             expires_at=decision + 500)
            first, second = checks[2 * i:2 * i + 2]
            self.assertEqual((first.time, second.time), (decision, decision + 210))
            self.assert_data(first, check="DECISION", price=case.close, price_id=bar, basis="close",
                             requested=D(".2"), mark_id=f"d{n}", mark=case.close, mark_time=decision,
                             adjustments=("funds",))
            self.assert_data(second, check="ELIGIBILITY", price=case.entry, price_id=f"in{n}", basis=basis,
                             requested=case.qty, mark_id=f"e{n}", mark=case.entry, mark_time=decision + 200,
                             adjustments=())
            for check in (first, second):
                self.assert_data(check, result="APPROVED", signal_id=signal_id(t), side=case.side, funds=cash,
                                 quantity=case.qty, stop=case.stop, stop_source="derived", target=None,
                                 risk_budget=case.budget, order_id=attempt + ":entry")
            opening = fills[2 * i]
            self.assertEqual(opening.time, decision + 210)
            self.assert_data(opening, event_id=attempt + ":entry", quote_id=f"in{n}", basis=basis,
                             price=case.entry, side=entry_side, quantity=case.qty, fee=case.entry_fee,
                             cash=cash - case.entry_fee)
            ledger.append(Fill(attempt + ":entry", entry_side, case.qty, case.entry, ".0005", "taker", "open"))
            if case.payment:
                self.assertEqual(payments[i].time, t + 1000)
                self.assert_data(payments[i], attempt_id=attempt, source_id=f"p{n}", amount=case.payment,
                                 effective_at=t + 1000, cash=cash - case.entry_fee + case.payment)
                ledger.append(Funding(f"r:funding:p{n}", case.payment))
            if case.exit is not None:
                trigger, closing = triggers[i], fills[2 * i + 1]
                at = (T15, T21, STOP)[i]
                reason = "REVERSAL" if i < 2 else "STOP"
                source = dict(reversal_id=signal_id(at)) if i < 2 else dict(trade_id="stop")
                self.assertEqual((trigger.time, closing.time), (at, at + 200))
                self.assert_data(trigger, reason=reason, event_time=at, eligible_at=at + 200,
                                 order_id=attempt + ":exit", **source)
                self.assert_data(closing, event_id=attempt + ":exit", quote_id=f"out{n}", basis=opposite,
                                 price=case.exit, side=exit_side, quantity=case.qty, fee=case.exit_fee,
                                 reason=reason, triggered_at=at, cash=case.cash, **source)
                self.assertEqual(closing.data["cash"] - cash, case.net)
                ledger.append(Fill(attempt + ":exit", exit_side, case.qty, case.exit, ".0005", "taker", "reduce"))
            cash = case.cash

        self.assertEqual(run.account.events, tuple(ledger))
        self.assertEqual(len({r.data["quote_id"] for r in fills}), len(fills))
        position = D(0)
        for fill in fills:
            position += fill.data["quantity"] * (1 if fill.data["side"] == "buy" else -1)
            if fill.data["event_id"].endswith(":exit"):
                self.assertEqual(position, 0)
        self.assertEqual((run.status, run.position, run.protection, run.pending_exit, run.cash),
                         ("HEALTHY", D(".0961"), Levels("99840.1"), None, D("9839.552045")))
        before = snapshot(run)
        run.advance(T24 + 365 * 86400000)
        self.assertEqual(snapshot(run), before)

    def test_example_with_fractions(self):
        step, tick, fee = Fraction(1, 10000), Fraction(1, 10), Fraction(1, 2000)
        cash = Fraction(10000)
        for case in EXAMPLE:
            sign = 1 if case.side == "long" else -1
            budget = cash / 40
            qty = min(2000, cash // (step * case.close * (1 + fee))) * step
            # The adverse move changes both the loss and the exit fee at the stop.
            remaining = budget - 2 * qty * case.close * fee
            ticks = remaining // (qty * tick * (1 - sign * fee))
            stop = case.close - sign * ticks * tick
            paid = qty * case.entry * fee
            self.assertEqual((budget, qty, stop, paid), (case.budget, case.qty, case.stop, case.entry_fee))
            cash -= paid
            if case.exit is not None:
                exit_fee = qty * case.exit * fee
                proceeds = sign * qty * (case.exit - case.entry) + Fraction(case.payment) - exit_fee
                self.assertEqual((exit_fee, proceeds - paid), (case.exit_fee, case.net))
                cash += proceeds
            self.assertEqual(cash, case.cash)

    def test_mirrored_reversals_resize_after_gain_or_loss(self):
        for side, price, other, close in SIDES:
            sign = 1 if side == "long" else -1
            for change, payment in ((1000, -15), (-1000, 12)):
                with self.subTest(side=side, change=change):
                    exit_price = price + sign * change
                    records = entry(1, T, side, price) + [
                        Settlement("p", "BTC", T + 1000, U + 200, payment),
                        quote("out", U + 200, "bid" if sign == 1 else "ask", exit_price),
                    ] + entry(2, U + 200, other, close)
                    run = simulate(flips(side), records)
                    step, fee = Fraction(1, 10000), Fraction(1, 2000)
                    qty = (10000 // (price * step * (1 + fee))) * step
                    cash = 10000 + payment + qty * (change - (price + exit_price) * fee)
                    size = (cash // (close * step * (1 + fee))) * step
                    trigger, = trace(run, "TRIGGER")
                    self.assert_data(trigger, reason="REVERSAL", reversal_id=signal_id(U))
                    first, closing, opening = trace(run, "FILL")
                    self.assertEqual((first.time, closing.time, opening.time), (T + 210, U + 200, U + 410))
                    self.assert_data(closing, price=exit_price, quantity=qty, reason="REVERSAL")
                    self.assert_data(trace(run, "PRETRADE")[2], side=other, funds=cash, risk_budget=cash / 40,
                                     requested=D(".2"), quantity=size)
                    self.assertEqual((run.position, run.cash), (-sign * size, cash - size * close * fee))

    def test_stop_exit_relative_to_opposite_signal(self):
        for side, price, other, close in SIDES:
            stop, basis = (98500, "bid") if side == "long" else (101400, "ask")
            for offset in (-30000, -1, 0, 1, 200):
                with self.subTest(side=side, offset=offset):
                    at = U + offset - 200
                    # At -1, 0 and +1 nothing arrives between the stop and the signal.
                    # At +200 the stop itself arrives in the signal's millisecond.
                    mark_at = max(at, U - 250)
                    records = entry(1, T, side, price) + [
                        Trade("stop", "BTC", "last", at, at, stop), quote("out", at, basis, stop),
                        Mark("decision", "BTC", mark_at, mark_at, close),
                    ] + entry(2, U, other, close)[1:]
                    run = simulate(flips(side), records)
                    trigger, = trace(run, "TRIGGER")
                    self.assert_data(trigger, reason="STOP", eligible_at=U + offset)
                    fills = trace(run, "FILL")
                    self.assertEqual(fills[1].time, U + offset)
                    self.assert_data(fills[1], reason="STOP", quote_id="out")
                    if offset < 0:
                        self.assertEqual([r.time for r in trace(run, "DECISION")], [T, U])
                        self.assert_data(trace(run, "DECISION")[1], side=other, signal_id=signal_id(U))
                        self.assertEqual([r.time for r in fills], [T + 210, U + offset, U + 210])
                        self.assertEqual(run.position, D(".0964") if other == "long" else D("-.0983"))
                    else:
                        self.assert_outcome(run, "IGNORED", U, "EXIT_PENDING", U)
                        self.assert_flat(run)

    def test_failed_first_entry_leaves_opposite_signal_an_ordinary_entry(self):
        mark, fresh, bid = entry(1, T, "short", 99000)
        for records, kind, reason in (([fresh, bid], "REJECTED", "NO_MARK"),
                                      ([mark, fresh], "MISSED", "NO_QUOTE"),
                                      ([mark, fresh, replace(bid, price=98990)], "MISSED", "CHANGED")):
            with self.subTest(reason=reason):
                run = simulate(flips(), records + entry(2, U, "long", 101000))
                self.assert_outcome(run, kind, T if kind == "REJECTED" else T + 210, reason, T)
                self.assertEqual(trace(run, "TRIGGER"), [])
                self.assertEqual([d.time for d in trace(run, "DECISION")], [T, U])
                fill, = trace(run, "FILL")
                self.assert_data(fill, event_id="r:2:entry", side="buy", quantity=D(".0989"))
                self.assertEqual((fill.time, run.position), (U + 210, D(".0989")))

    def test_reversal_deadline_counts_from_candle_end(self):
        for limit, wait in ((5000, 5000), (5000, 5001), (320, 320), (320, 321), (5000, SPAN + 10000)):
            with self.subTest(limit=limit, wait=wait):
                rows = flips(count=3 if wait > SPAN else 2)
                rows[59] = rows[59][0], U + 100
                at = U + wait
                records = entry(1, T, "short", 99000) + [quote("out", at, "ask", 101000)]
                records += entry(2, at, "long", 101000)
                run = run_supertrend_trades("r", replace(CONFIG, signal_deadline_ms=limit), 10000, rows, records)
                run.advance(at + 1000)
                trigger, = trace(run, "TRIGGER")
                self.assertEqual(trigger.time, U + 100)
                self.assert_data(trigger, reason="REVERSAL", event_time=U, eligible_at=U + 300)
                fills = trace(run, "FILL")
                self.assertEqual(fills[1].time, at)
                self.assert_data(fills[1], reason="REVERSAL", quote_id="out")
                if wait == limit:
                    self.assertEqual([r.time for r in trace(run, "DECISION")], [T, at])
                    self.assertEqual([r.time for r in fills], [T + 210, at, at + 210])
                    self.assertGreater(run.position, 0)
                else:
                    self.assert_outcome(run, "MISSED", at, "LATE", U)
                    self.assert_flat(run)
                    if wait > SPAN:
                        self.assert_outcome(run, "IGNORED", V, "POSITION_OPEN", V)

    def test_opposite_entry_failure_stays_flat_until_next_flip(self):
        at = U + 200
        decision, fresh, ask = entry(2, at, "long", 101000)
        closing = quote("out", at, "ask", 101000)
        cases = (
            ([closing, fresh, ask], "REJECTED", "STALE_MARK"),
            ([closing, replace(decision, event_time=at - 41), ask], "MISSED", "STALE_MARK"),
            ([replace(closing, event_time=at - 41), decision, fresh], "MISSED", "STALE"),
            ([closing, decision, fresh], "MISSED", "OLD_QUOTE"),
            ([closing, decision, fresh, replace(ask, event_time=at)], "MISSED", "OLD_QUOTE"),
            ([closing, decision, fresh, replace(ask, price=101010)], "MISSED", "CHANGED"),
        )
        for i, (records, kind, reason) in enumerate(cases):
            with self.subTest(case=i, reason=reason):
                market = entry(1, T, "short", 99000) + records
                run = simulate(flips(), market)
                self.assert_outcome(run, kind, at if kind == "REJECTED" else at + 210, reason, U)
                self.assert_flat(run)
                self.assertEqual([r.time for r in trace(run, "FILL")], [T + 210, at])
                if kind == "REJECTED":
                    self.assertEqual(run.account.events[-1], OrderRejection("r:2:entry", reason))
                again = simulate(flips(count=3), market + entry(3, V, "short", 99000))
                self.assertEqual(again.trace[:len(run.trace)], run.trace)
                self.assertEqual([r.time for r in trace(again, "FILL")], [T + 210, at, V + 210])
                self.assert_data(again.trace[-1], event_id="r:3:entry", side="sell")
                self.assertLess(again.position, 0)

    def test_late_opposite_then_same_side_while_open(self):
        rows = flips(count=3)
        rows[55] = rows[55][0], U + 5001
        records = entry(1, T, "short", 99000) + entry(2, U + 5001, "long", 101000)
        run = simulate(rows, records + entry(3, V, "short", 99000))
        self.assert_outcome(run, "MISSED", U + 5001, "LATE", U)
        self.assert_outcome(run, "IGNORED", V, "POSITION_OPEN", V)
        _, late, same = strategy_signals(rows, contract="BTC")
        self.assertEqual(run.process(replace(late.signal, reverse=True)), "duplicate")
        self.assertEqual(run.process(same.signal), "duplicate")
        self.assertEqual((run.position, run.protection, run.pending_exit), (D("-.1009"), Levels("101377.5"), None))
        self.assertEqual((len(run.account.events), trace(run, "TRIGGER")), (1, []))

    def test_signal_while_entry_pending(self):
        config = replace(CONFIG, order_delay_ms=SPAN - 10, entry_lifetime_ms=SPAN)
        records = [Mark("d", "BTC", T, T, 99000), Mark("e", "BTC", U, U, 99000),
                   quote("in", U, "bid", 99000)]
        run = simulate(flips(), records, config)
        self.assert_outcome(run, "IGNORED", U, "ORDER_PENDING", U)
        fill, = trace(run, "FILL")
        self.assertEqual((fill.time, run.position, run.pending_exit), (U, D("-.1009"), None))

    def test_redeliveries_preserve_intents_and_bookings(self):
        rows, records = minutes(START, PRICES), example_market()
        end = T24 + SPAN
        repeated = rows * 2 + [(bar, end) for bar, _ in rows]
        market = records * 2 + [replace(r, available_at=end) for r in records]
        run = run_supertrend_trades("r", CONFIG, 10000, tuple(reversed(repeated)), tuple(reversed(market)))
        once = run_supertrend_trades("r", CONFIG, 10000, rows, records)
        once.advance(end)
        run.advance(end)
        for item, reverse in zip(strategy_signals(rows, contract="BTC"), (False, True, True, False), strict=True):
            signal = replace(item.signal, reverse=reverse)
            self.assertEqual(run.process(signal), "duplicate")
            self.assertEqual(run.process(replace(signal, available_at=end + 1)), "duplicate")
        self.assertEqual(snapshot(run), snapshot(once))

    def test_late_payment_changes_cash_only_for_the_earlier_trade(self):
        late = Settlement("late", "BTC", T11 + 2000, T15 + 2000, -20)
        records = [r for r in example_market() if r.available_at < T21]
        run = run_supertrend_trades("r", CONFIG, 10000, minutes(START, PRICES[:16]), records + [late])
        run.advance(T15 + 2000)
        self.assert_data(trace(run, "FUNDING")[-1], attempt_id="r:1", amount=-20, effective_at=T11 + 2000)
        self.assertEqual(run.account.events[-1], Funding("r:funding:late", -20))
        self.assertEqual((run.position, run.protection, run.cash),
                         (D(".1024"), Levels("95838.9"), D("10044.2844275")))
        run.process(Mark("after", "BTC", T15 + 2001, T15 + 2001, 98200))
        run.advance(T15 + 2001)
        self.assert_data(trace(run, "MARGIN")[-1], confirmed_funding=D(".75"), quantity=D(".1024"))

    def test_payment_at_reversal_fill_freezes_flat_account(self):
        at = U + 200
        records = entry(1, T, "short", 99000) + [quote("out", at, "ask", 101000),
                                                 Settlement("tie", "BTC", at, at, -1)]
        run = simulate(flips(), records + entry(2, at, "long", 101000))
        self.assertEqual((run.status, run.position, run.protection), ("UNRESOLVED", 0, None))
        self.assertEqual(len(run.account.events), 2)
        self.assertEqual([r.time for r in trace(run, "FILL")], [T + 210, at])
        self.assertEqual([r.time for r in trace(run, "DECISION")], [T])
        self.assert_data(trace(run, "EXCLUDED")[0], reason="FILL_TIME", source_id="tie")
        self.assert_data(trace(run, "UNRESOLVED")[0], reason="FUNDING", interval=(at, at + 1))
        self.assert_outcome(run, "MISSED", at, "UNRESOLVED", U)

    def assert_refused(self, rows, market, config=CONFIG, cash=10000, error=ResearchError):
        with patch.object(supertrend_replay, "ResearchRun", wraps=ResearchRun) as create:
            with self.assertRaises(error):
                run_supertrend_trades("r", config, cash, rows, market)
            create.assert_not_called()

    def test_approved_options_only(self):
        options = [dict(consecutive=False, reversals=False), dict(reversals=False), dict(liquidation=True),
                   dict(partial_exits=True), dict(signal_deadline_ms=5001), dict(entry_order="limit"),
                   dict(trigger_basis="mark"), dict(pretrade=PreTrade("swing", "2.5", ".005")),
                   dict(pretrade=PreTrade("day", "2.51", ".005"))]
        for side in ("long", "short"):
            for levels in (None, Levels(100000), Levels(None, 105000), Levels(None, target_order="limit")):
                options.append({side: levels})
        for changes in options:
            with self.subTest(changes=changes):
                self.assert_refused([], [], replace(CONFIG, **changes))
        # Config itself refuses reversals alone or consecutive trades without PreTrade.
        for name, value in (("consecutive", False), ("pretrade", None), ("reversals", 1)):
            bad = replace(CONFIG)
            object.__setattr__(bad, name, value)
            self.assert_refused([], [], bad)
        for config in (CONFIG, replace(CONFIG, reversals=False)):
            with self.assertRaises(ResearchError):
                run_supertrend("r", config, 10000, [], [])

    def test_complete_inputs_checked_before_run_creation(self):
        rows, records = flips(), entry(1, T, "short", 99000)
        item = strategy_signals(rows, contract="BTC")[0]
        bar, at = rows[-1]
        for bad in (item, item.signal, GapStart("g", "BTC", U), GapEnd("e", "BTC", U),
                    Backfill("b", "BTC", U, ()), Trade("t", "BTC", "mark", U, U, 101000),
                    replace(records[0], contract="other"), replace(records[2], source_id="supertrend:x"),
                    object.__new__(Settlement)):
            with self.subTest(record=type(bad)):
                self.assert_refused(rows, records + [bad])
        for bad in (replace(records[0], price=100001, available_at=U), replace(records[0], source_id=bar.source_id)):
            self.assert_refused(rows, records + [bad], error=ConflictError)
        for bad in (rows[:-2] + rows[-1:], rows[:-1] + [(replace(bar, source_id="supertrend:x"), at)],
                    rows[:-1] + [(bar, at - 1)], iter(rows)):
            self.assert_refused(bad, records)
        self.assert_refused(rows, iter(records))
        self.assert_refused(rows, records, cash=True)
        self.assert_refused(rows, records, config=object())
        for name, cash in (("", 10000), ("r", 0), ("r", "NaN")):
            with self.assertRaises(ResearchError):
                run_supertrend_trades(name, CONFIG, cash, rows, records)

    def test_one_trade_same_bookings_apart_from_ids(self):
        rows = flips(count=1)
        market = entry(1, T, "short", 99000) + [
            Settlement("p", "BTC", T + 500, T + 500, -2),
            Trade("stop", "BTC", "last", T + 1000, T + 1000, 101400),
            quote("out", T + 1200, "ask", 101400),
        ]
        single = run_supertrend("r", SINGLE, 10000, rows, market)
        several = run_supertrend_trades("r", CONFIG, 10000, rows, market)
        for run in (single, several):
            run.advance(T + 1200)
            self.assertEqual((run.status, run.position, len(run.account.events)), ("HEALTHY", 0, 3))
        self.assertEqual(several.cash, single.cash)
        self.assertEqual(tuple(replace(e, event_id=e.event_id.replace("r:1:", "r:")) for e in several.account.events),
                         single.account.events)
