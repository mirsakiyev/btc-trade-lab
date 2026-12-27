"""SuperTrend recovery with a position open at the start of the gap."""

import unittest
from dataclasses import replace
from decimal import Decimal as D
from fractions import Fraction
from typing import NamedTuple

from btclab.research import ConflictError, Levels, Mark, MinuteBar, ResearchError, Settlement, Trade
from btclab.supertrend_replay import run_supertrend_trades, strategy_signals
from tests.test_gap_recovery import events, simulate, split
from tests.test_supertrend_trades import (
    CONFIG, DOWN, EXAMPLE, MINUTE, PRICES, QUIET, SPAN, START, entry, example_market, minutes,
    quote, signal_id, snapshot, trace,
)


T10, T12, T13, T14, T15, T20, T25 = (START + m * MINUTE for m in (10, 12, 13, 14, 15, 20, 25))
REPAIR = T15 + 1000
WINDOW = (T13, T14)
FEE = Fraction(1, 2000)


class Example(NamedTuple):
    side: str
    close: int
    price: int
    qty: D
    fee: D
    stop: int
    turn: int
    next_close: int
    next_price: int
    budget: D
    next_stop: D

    @property
    def config(self):
        return replace(CONFIG, quantity=self.qty, gap_allowance="12.34")

    @property
    def opening(self):
        return entry(1, T10, self.side, self.close, self.price)

    @property
    def sign(self):
        return 1 if self.side == "long" else -1

    @property
    def basis(self):
        return "bid" if self.side == "long" else "ask"

    @property
    def opposite(self):
        return "short" if self.side == "long" else "long"


LONG = Example("long", 100479, 100470, D(".0965"), D("4.8476775"), 98000, 98510,
               101500, 101490, D("243.76182052"), D("99073.5"))
SHORT = Example("short", 99509, 99515, D(".096"), D("4.77672"), 102000, 101490,
                98900, 98910, D("243.75440712"), D("101326.5"))


class Outcome(NamedTuple):
    minute: tuple
    cash: D
    reference: int | None = None
    price: D | None = None
    fee: D | None = None
    net: D | None = None


CASES = {
    (LONG, "quiet"): Outcome((99000, 99000, 98500, 98600), D("9994.2523225")),
    (LONG, "touch"): Outcome((99000, 99000, 98000, 98300), D("9750.4728208"),
                             98000, D("97987.6"), D("4.7279017"), D("-249.1271792")),
    (LONG, "through"): Outcome((97500, 98400, 97400, 98300), D("9702.2469458"),
                               97500, D("97487.6"), D("4.7037767"), D("-297.3530542")),
    (SHORT, "quiet"): Outcome((101000, 101500, 101000, 101400), D("9994.32328")),
    (SHORT, "touch"): Outcome((101000, 102000, 101000, 101700), D("9750.1762848"),
                              102000, D("102012.4"), D("4.8965952"), D("-249.4237152")),
    (SHORT, "through"): Outcome((102500, 102600, 101600, 101700), D("9702.1522848"),
                                102500, D("102512.4"), D("4.9205952"), D("-297.4477152")),
}


def example(s, case="touch", through=T15, *, first=T12, end=T14, at=REPAIR):
    """Split the example's real minutes, optionally extending it through two more flips."""
    if s == LONG:
        before = QUIET + [DOWN, (99000, 100600, 99000, 100479)]
        parts = [(100479, 100500, 100300, 100400), (100400, 100400, 99600, 99700),
                 (99700, 99700, 98900, 99000)]
        after = [(98510, 101600, 98510, 101500), (101500, 101500, 96900, 97000)]
    else:
        before = [(100300, 100400, 100200, 100300)] * 10 + [(100300, 100300, 99400, 99509)]
        parts = [(99509, 99600, 99500, 99600), (99600, 100300, 99600, 100300),
                 (100300, 101100, 100300, 101000)]
        after = [(101490, 101490, 98800, 98900), (98900, 103100, 98900, 103000)]
    hit = CASES[s, case].minute
    last = hit[3], max(hit[3], s.turn), min(hit[3], s.turn), s.turn
    rows = minutes(T10 - len(before) * SPAN, before)
    index = len(rows) + (first - T10) // MINUTE
    for i, prices in enumerate([*parts, hit, last]):
        bar = MinuteBar(f"12:{10 + i}", "BTC", "last", T10 + i * MINUTE, *prices, 1, True)
        rows.append((bar, bar.end))
    for bar, arrived in minutes(T15, after[:(through - T15) // SPAN]):
        rows.append((replace(bar, source_id="later-" + bar.source_id), arrived))
    return split(rows, index, at, (end - first) // MINUTE)


def payments():
    return [Settlement("first", "BTC", T12 - 30000, T12 - 30000, "-1.20"),
            Settlement("during", "BTC", T12 + 30000, T14 + 10000, ".80"),
            Settlement("last", "BTC", T14 + 20000, T14 + 20000, "-.50")]


def opportunity(s, at=REPAIR):
    return [quote("ready", at, s.basis, s.turn), *entry("missed", at, s.opposite, s.turn)]


def with_touch(rows, start, stop):
    """Include the stop in the range of one minute without changing its close."""
    return [(replace(b, low=min(b.low, stop), high=max(b.high, stop)) if b.start == start else b, at)
            for b, at in rows]


def affordable(cash, price, requested):
    # One whole lot must fit with its entry fee at the decision price.
    lots = Fraction(cash) * 10000 // (price * (1 + FEE))
    return min(Fraction(requested), Fraction(lots, 10000))


class OpenGapRecoveryTests(unittest.TestCase):
    def assert_held(self, run, s, cash, status="HEALTHY"):
        self.assertEqual((run.status, run.cash, run.position, run.protection),
                         (status, cash, s.sign * s.qty, Levels(s.stop)))
        self.assertEqual(events(run, "FILL"), [(T10 + 210,)])

    def assert_flat(self, run, cash, status="HEALTHY"):
        self.assertEqual((run.status, run.cash, run.position, run.protection, run.pending_exit),
                         (status, cash, 0, None, None))
        self.assertEqual(len(trace(run, "FILL")), 2)

    def test_complete_example(self):
        for (s, case), outcome in CASES.items():
            with self.subTest(side=s.side, minute=case):
                market = s.opening + payments() + opportunity(s)
                rows, gap = example(s, case)
                received = [r for r in market if r.available_at <= REPAIR]
                run = run_supertrend_trades("r", s.config, 10000, rows, received, recovery=gap)
                first_cash = 10000 - s.fee - D("1.20")
                self.assertEqual(run.clock, REPAIR)
                self.assert_held(run, s, first_cash, "RECOVERING")
                self.assertEqual(trace(run, "REPAIRED"), [])
                run.advance(REPAIR)
                # The LONG history first flips short at 12:05. A rejected attempt counts (Task 1.13).
                attempt = "r:2" if s == LONG else "r:1"
                early = T10 - SPAN
                self.assertEqual(events(run, "REJECTED", "signal_id", "reason"),
                                 [(early, signal_id(early), "NO_MARK")] if s == LONG else [])
                self.assertEqual(events(run, "DECISION", "signal_id", "side", "attempt_id")[-1],
                                 (T10, signal_id(T10), s.side, attempt))
                checks = events(run, "PRETRADE", "check", "side", "price", "requested", "quantity",
                                "funds", "risk_budget", "stop", "stop_source", "result")
                terms = (s.qty, s.qty, 10000, 250, s.stop, "derived", "APPROVED")
                self.assertEqual([c for c in checks if c[0] >= T10], [
                    (T10, "DECISION", s.side, s.close, *terms),
                    (T10 + 210, "ELIGIBILITY", s.side, s.price, *terms)])
                buy, sell = ("buy", "sell") if s == LONG else ("sell", "buy")
                fills = events(run, "FILL", "signal_id", "side", "quantity", "price", "fee", "cash",
                               "evidence", "posted_at")
                self.assertEqual(fills[0], (T10 + 210, signal_id(T10), buy, s.qty, s.price, s.fee,
                                            10000 - s.fee, "QUOTE_BASED", T10 + 210))
                self.assertEqual(events(run, "GAP_START", "source_id"), [(T12, "start")])
                self.assertEqual(events(run, "GAP_END", "source_id", "interval"), [(T14, "end", (T12, T14))])
                self.assertEqual(events(run, "REPAIRED", "source_id", "interval", "bar_ids"),
                                 [(REPAIR, "repair", (T12, T14), ("12:12", "12:13"))])
                self.assertEqual(events(run, "MISSED", "signal_id", "reason", "bar_id", "interval"),
                                 [(REPAIR, signal_id(T15), "RECOVERING", "12:14", (T14, T15))])
                self.assertEqual([r.kind for r in run.trace if r.kind in ("MISSED", "REPAIRED", "NO_HIT", "TRIGGER")],
                                 ["MISSED", "REPAIRED", "NO_HIT" if case == "quiet" else "TRIGGER"])
                self.assertEqual(events(run, "DEFERRED", "source_id", "reason"),
                                 [(T14 + 10000, "during", "GAP"), (T14 + 20000, "last", "GAP")])
                posted = [(T12 - 30000, "first", T12 - 30000, D("-1.20"), first_cash),
                          (REPAIR, "during", T12 + 30000, D(".80"), first_cash + D(".80"))]
                self.assertIsNone(run.pending_exit)
                if case == "quiet":
                    posted.append((REPAIR, "last", T14 + 20000, D("-.50"), outcome.cash))
                    self.assertEqual(events(run, "NO_HIT", "interval"), [(REPAIR, (T12, T14))])
                    self.assertEqual(trace(run, "EXCLUDED"), [])
                    self.assert_held(run, s, outcome.cash)
                else:
                    self.assertEqual(events(run, "EXCLUDED", "source_id", "effective_at", "amount", "reason"),
                                     [(REPAIR, "last", T14 + 20000, D("-.50"), "AFTER_EXIT")])
                    self.assertEqual(events(run, "TRIGGER", "reason", "interval", "bar_id", "order_id"),
                                     [(REPAIR, "STOP", WINDOW, "12:13", attempt + ":exit")])
                    self.assertEqual(events(run, "FILL", "reference", "adjustment", "rounding", "fee_rate")[1],
                                     (REPAIR, outcome.reference, -s.sign * D("12.34"), -s.sign * D(".06"), FEE))
                    exit_fill = trace(run, "FILL")[1].data
                    self.assertEqual(tuple(exit_fill[k] for k in ("reason", "basis", "bar_id", "minute",
                                                                  "interval", "discovered_at", "order_id")),
                                     ("STOP", "last", "12:13", T13, WINDOW, REPAIR, attempt + ":exit"))
                    self.assertEqual(fills[1], (REPAIR, signal_id(T10), sell, s.qty, outcome.price, outcome.fee,
                                                outcome.cash, "RECONSTRUCTED_ESTIMATE", REPAIR))
                    self.assertEqual(run.cash - 10000 + D(".40"), outcome.net)
                    self.assert_flat(run, outcome.cash)
                self.assertEqual(events(run, "FUNDING", "source_id", "effective_at", "amount", "cash"), posted)

                market += entry(2, T20, s.side, s.next_close, s.next_price)
                later = simulate(*example(s, case, T20), market, s.config)
                if case == "quiet":
                    self.assertEqual(events(later, "IGNORED", "signal_id", "reason"),
                                     [(T20, signal_id(T20), "POSITION_OPEN")])
                    self.assert_held(later, s, outcome.cash)
                    continue
                qty = affordable(outcome.cash, s.next_close, s.qty)
                budget = Fraction(outcome.cash) / 40
                if case == "touch":
                    self.assertEqual((qty, budget, later.protection), (D(".096"), s.budget, Levels(s.next_stop)))
                self.assertEqual(events(later, "PRETRADE", "price", "funds", "risk_budget", "quantity")[-2:],
                                 [(T20, s.next_close, outcome.cash, budget, qty),
                                  (T20 + 210, s.next_price, outcome.cash, budget, qty)])
                fee = qty * s.next_price * FEE
                self.assertEqual(events(later, "FILL", "signal_id", "price", "fee", "evidence")[2:],
                                 [(T20 + 210, signal_id(T20), s.next_price, fee, "QUOTE_BASED")])
                self.assertEqual((later.status, later.position, later.cash),
                                 ("HEALTHY", s.sign * qty, Fraction(outcome.cash) - fee))

    def test_stop_boundary_and_open_at_stop(self):
        for s in (LONG, SHORT):
            rows, (start, end, repair) = example(s)
            first, hit = repair.bars
            near = s.stop + s.sign * D(".1")
            inside = replace(hit, low=near) if s == LONG else replace(hit, high=near)
            for bar in (inside, hit, replace(hit, open=s.stop)):
                with self.subTest(side=s.side, bar=bar):
                    gap = start, end, replace(repair, bars=(first, bar))
                    run = simulate(rows, gap, s.opening, s.config)
                    if bar == inside:
                        self.assertEqual(events(run, "NO_HIT"), [(REPAIR,)])
                        self.assert_held(run, s, 10000 - s.fee)
                    else:
                        expected = CASES[s, "touch"]
                        self.assertEqual(events(run, "FILL", "reference", "price")[1:],
                                         [(REPAIR, s.stop, expected.price)])
                        self.assert_flat(run, 10000 + expected.net)

    def test_other_costs_and_tick_single_estimate(self):
        for s in (LONG, SHORT):
            with self.subTest(side=s.side):
                config = replace(s.config, gap_allowance="17.01", tick=".25", taker_fee_rate=".0008")
                ref = CASES[s, "through"].reference
                price = ref - s.sign * D("17.25")
                qty, rate = Fraction(s.qty), Fraction(8, 10000)
                fees = qty * s.price * rate, qty * Fraction(price) * rate
                market = s.opening + [Trade("later", "BTC", "last", REPAIR + 1, REPAIR + 1, ref),
                                      quote("out", REPAIR + 201, s.basis, ref)]
                run = simulate(*example(s, "through"), market, config)
                self.assertEqual(events(run, "TRIGGER", "reason"), [(REPAIR, "STOP")])
                self.assertEqual(events(run, "FILL", "reference", "adjustment", "rounding", "price", "fee"), [
                    (T10 + 210, s.price, 0, 0, s.price, fees[0]),
                    (REPAIR, ref, -s.sign * D("17.01"), -s.sign * D(".24"), price, fees[1])])
                self.assertEqual(run.account.fees, sum(fees))
                self.assert_flat(run, 10000 + s.sign * qty * (Fraction(price) - s.price) - sum(fees))

    def test_funding_effective_and_receipt_boundaries(self):
        for s in (LONG, SHORT):
            for case in ("quiet", "touch"):
                data = example(s, case)
                for effective in (T12 - 1, T12, T13 - 1, T13, T13 + 30000, T14 - 1, T14, T14 + 1):
                    for received in (T14 + 10000, REPAIR, REPAIR + 1):
                        with self.subTest(side=s.side, case=case, effective=effective, received=received):
                            payment = Settlement("p", "BTC", effective, received, ".80")
                            run = simulate(*data, s.opening + [payment], s.config)
                            wait = effective >= T12 and received <= REPAIR
                            at = REPAIR if wait else received
                            self.assertEqual(events(run, "DEFERRED", "reason"), [(received, "GAP")] if wait else [])
                            posted = case == "quiet" or effective < T13
                            tied = case == "touch" and T13 <= effective < T14
                            self.assertEqual(events(run, "FUNDING", "amount"), [(at, D(".80"))] if posted else [])
                            reason = "FILL_TIME" if tied else "AFTER_EXIT"
                            self.assertEqual(events(run, "EXCLUDED", "reason"), [] if posted else [(at, reason)])
                            self.assertEqual(events(run, "UNRESOLVED", "reason", "interval"),
                                             [(at, "FUNDING", WINDOW)] if tied else [])
                            credit = D(".80") if posted else 0
                            status = "UNRESOLVED" if tied else "HEALTHY"
                            if case == "quiet" or (tied and received <= REPAIR):
                                self.assert_held(run, s, 10000 - s.fee + credit, status)
                            else:
                                self.assertEqual(events(run, "FILL")[1], (REPAIR,))
                                self.assert_flat(run, 10000 + CASES[s, case].net + credit, status)

    def test_example_payment_inside_the_exit_minute_vetoes_both_estimates(self):
        for s in (LONG, SHORT):
            for case in ("touch", "through"):
                with self.subTest(side=s.side, case=case):
                    first, during, last = payments()
                    market = s.opening + [first, replace(during, effective_at=T13 + 30000), last]
                    run = simulate(*example(s, case), market, s.config)
                    self.assertEqual(events(run, "UNRESOLVED", "reason"), [(REPAIR, "FUNDING")])
                    self.assertEqual(events(run, "EXCLUDED", "source_id", "reason"),
                                     [(REPAIR, "during", "FILL_TIME"), (REPAIR, "last", "UNRESOLVED")])
                    self.assert_held(run, s, 10000 - s.fee - D("1.20"), "UNRESOLVED")

    def test_ambiguous_evidence_freezes_even_with_later_signals(self):
        for s in (LONG, SHORT):
            rows, (start, end, repair) = example(s, "touch", T25)
            earlier = Trade("early", "BTC", "last", T12 - 1, T12 + 1, s.stop)
            for a, b, extra, reason in (
                (T13 + 1, T14, [], "PARTIAL"), (T12, T14 - 1, [], "PARTIAL"),
                (T12, T13, [], "OVERLAP"), (T12, T14, [earlier], "EARLIER_TRADE"),
            ):
                with self.subTest(side=s.side, reason=reason, start=a):
                    gap = replace(start, at=a), replace(end, at=b), repair
                    market = s.opening + extra + entry(2, T20, s.side, s.next_close)
                    market += [quote("exit", T25 + 200, s.basis, s.turn)] + entry(3, T25 + 200, s.opposite, s.turn)
                    live = with_touch(rows, T12 - MINUTE, s.stop) if extra else rows
                    run = simulate(live, gap, market, s.config)
                    self.assertEqual(events(run, "UNRESOLVED", "reason", "interval", "bar_id"),
                                     [(REPAIR, reason, WINDOW, "12:13")])
                    self.assertEqual(events(run, "MISSED", "signal_id", "reason")[-2:],
                                     [(t, signal_id(t), "UNRESOLVED") for t in (T20, T25)])
                    self.assertIsNone(run.pending_exit)
                    self.assert_held(run, s, 10000 - s.fee, "UNRESOLVED")

    def test_pending_stop_or_reversal_at_gap_start(self):
        for s in (LONG, SHORT):
            at = T15 + MINUTE
            rows, (start, end, repair) = example(s, "quiet", T20, first=T15, end=at, at=at)
            for reason in ("STOP", "REVERSAL"):
                with self.subTest(side=s.side, reason=reason):
                    trigger = T15 - 1 if reason == "STOP" else T15
                    due = trigger + 200
                    gap = replace(start, at=due), end, repair
                    market = s.opening + [quote("out", due, s.basis, s.turn)] + entry(2, due, s.opposite, s.turn)
                    if reason == "STOP":
                        market.append(Trade("stop", "BTC", "last", trigger, trigger, s.stop))
                    market += entry(3, at, s.opposite, s.turn)
                    live = with_touch(rows, T14, s.stop) if reason == "STOP" else rows
                    run = simulate(live, gap, market, s.config)
                    self.assertEqual(events(run, "TRIGGER", "reason", "eligible_at"), [(trigger, reason, due)])
                    self.assertEqual(events(run, "UNRESOLVED", "reason"), [(due, "PENDING_EXIT")])
                    self.assertEqual(run.pending_exit, trace(run, "TRIGGER")[0])
                    self.assert_held(run, s, 10000 - s.fee, "UNRESOLVED")

    def test_missed_signals_never_reverse_until_a_new_opposite_signal(self):
        for s in (LONG, SHORT):
            for long_gap in (False, True):
                with self.subTest(side=s.side, two_missed=long_gap):
                    at = T20 + 1000 if long_gap else REPAIR
                    end = T20 if long_gap else T14
                    data = example(s, "quiet", T25, end=end, at=at)
                    close = 97000 if s == LONG else 103000
                    market = s.opening + payments() + opportunity(s, at) + entry(2, T20, s.side, s.next_close)
                    market += [quote("out", T25 + 200, s.basis, close)] + entry(3, T25 + 200, s.opposite, close)
                    run = simulate(*data, market, s.config)
                    missed = [(at, signal_id(t), "GAP") for t in (T15, T20)] if long_gap else [
                        (at, signal_id(T15), "RECOVERING")]
                    self.assertEqual(events(run, "MISSED", "signal_id", "reason"), missed)
                    self.assertEqual(events(run, "IGNORED", "signal_id", "reason"),
                                     [] if long_gap else [(T20, signal_id(T20), "POSITION_OPEN")])
                    self.assertEqual(events(run, "TRIGGER", "reason", "reversal_id"),
                                     [(T25, "REVERSAL", signal_id(T25))])
                    pnl = Fraction(s.qty) * (s.sign * (close - s.price) - close * FEE)
                    cash = Fraction(CASES[s, "quiet"].cash) + pnl
                    qty = affordable(cash, close, s.qty)
                    self.assertEqual(events(run, "PRETRADE", "side", "funds", "risk_budget", "quantity")[-2],
                                     (T25 + 200, s.opposite, cash, cash / 40, qty))
                    self.assertEqual(events(run, "FILL", "quote_id", "quantity"),
                                     [(T10 + 210, "in1", s.qty), (T25 + 200, "out", s.qty), (T25 + 410, "in3", qty)])
                    self.assertEqual((run.status, run.position, run.cash),
                                     ("HEALTHY", -s.sign * qty, cash - qty * close * FEE))

    def test_protected_after_quiet_gap_and_kept_trade_before_repair(self):
        for s in (LONG, SHORT):
            rows, gap = example(s, "quiet")
            # A live minute alone cannot trigger a stop, even while waiting for the repair.
            rows = with_touch(rows, T14, s.stop)
            self.assert_held(simulate(rows, gap, s.opening, s.config), s, 10000 - s.fee)
            for event in (T14 + 1, REPAIR - 1, REPAIR + 1):
                with self.subTest(side=s.side, event=event):
                    trigger = max(REPAIR, event)
                    price = s.stop - 5 * s.sign
                    market = s.opening + [Trade("stop", "BTC", "last", event, event, s.stop),
                                          quote("out", trigger + 200, s.basis, price)]
                    run = simulate(rows, gap, market, s.config)
                    self.assertEqual(events(run, "NO_HIT"), [(REPAIR,)])
                    self.assertEqual(events(run, "TRIGGER", "reason", "trade_id", "event_time", "eligible_at"),
                                     [(trigger, "STOP", "stop", event, trigger + 200)])
                    self.assertEqual(events(run, "FILL", "quote_id", "evidence", "price")[1:],
                                     [(trigger + 200, "out", "QUOTE_BASED", price)])
                    pnl = Fraction(s.qty) * (s.sign * (price - s.price) - price * FEE)
                    self.assert_flat(run, 10000 - Fraction(s.fee) + pnl)

    def test_old_data_cannot_open_after_estimate_or_close_survivor(self):
        for s in (LONG, SHORT):
            closed, held = example(s, "touch", T20), example(s, "quiet", T25)
            fresh = entry(2, T20, s.side, s.next_close, s.next_price)
            for age in (250, 4 * SPAN):
                config = replace(s.config, quote_age_ms=age)
                for event, receipt in ((T12 - 1, T12 - 1), (T12, T12), (T12 - 1, T20), (T14 - 1, T20)):
                    with self.subTest(side=s.side, age=age, event=event, receipt=receipt):
                        mark = Mark("old", "BTC", event, receipt, s.next_close)
                        old = replace(fresh[2], event_time=event, available_at=receipt)
                        for records, kind, reason in (([mark, old], "REJECTED", "NO_MARK"),
                                                      ([mark, fresh[2]], "REJECTED", "NO_MARK"),
                                                      ([old, *fresh[:2]], "MISSED", "NO_QUOTE")):
                            run = simulate(*closed, s.opening + records, config)
                            self.assertEqual(events(run, kind, "signal_id", "reason")[-1][1:], (signal_id(T20), reason))
                            self.assert_flat(run, 10000 + CASES[s, "touch"].net)
                        market = s.opening + [mark, replace(old, side=s.basis)]
                        run = simulate(*held, market, config)
                        self.assert_held(run, s, 10000 - s.fee)
                        self.assertEqual(events(run, "TRIGGER", "reversal_id"), [(T25, signal_id(T25))])
                        self.assertIsNotNone(run.pending_exit)
                        late = T25 + 5001
                        run.process(quote("new", late, s.basis, s.turn))
                        run.advance(late)
                        self.assertEqual(events(run, "FILL", "quote_id")[1:], [(late, "new")])
                        self.assertEqual((run.position, run.pending_exit), (0, None))

    def test_duplicates_and_permutations(self):
        for s in (LONG, SHORT):
            for case in ("touch", "quiet"):
                with self.subTest(side=s.side, case=case):
                    rows, gap = example(s, case)
                    repair = gap[2]
                    later = replace(repair, bars=repair.bars[::-1], discovered_at=T20)
                    trade = Trade("last-price", "BTC", "last", T13 + 30000, REPAIR, s.turn)
                    market = s.opening + payments() + opportunity(s) + [trade]
                    once = simulate(rows, gap, market, s.config)
                    self.assertEqual(len(trace(once, "FILL")), 1 if case == "quiet" else 2)
                    repeated = [later, *gap[::-1], replace(repair, bars=repair.bars * 2), *gap]
                    run = simulate(rows[::-1] + rows, repeated, market[::-1] + market, s.config)
                    self.assertEqual((run.clock, snapshot(run)), (once.clock, snapshot(once)))
                    # The missed flip was opposite while the discovery millisecond was still open.
                    full = rows + [(b, REPAIR) for b in repair.bars]
                    flip = strategy_signals(full, contract="BTC")[-1].signal
                    self.assertEqual((flip.source_id, flip.direction, flip.available_at),
                                     (signal_id(T15), s.opposite, REPAIR))
                    for record in [*market, *repeated, replace(flip, reverse=True)]:
                        self.assertEqual(run.process(record), "duplicate")
                    self.assertEqual((run.clock, snapshot(run)), (once.clock, snapshot(once)))

    def test_invalid_repair_refuses_the_call(self):
        for s in (LONG, SHORT):
            rows, gap = example(s)
            start, end, repair = gap
            first, hit = repair.bars
            conflict = replace(hit, source_id="live", volume=2)
            missing = replace(repair, bars=(first,))
            extended = replace(repair, bars=(*repair.bars, rows[-1][0]))
            beside = Trade("beside", "BTC", "last", T14, REPAIR + 1, s.stop)
            cases = [
                (rows, (start, end, missing), [], ResearchError),
                (rows + [(hit, hit.end)], (start, end, missing), [], ResearchError),
                (rows + [(conflict, hit.end)], gap, [], ConflictError),
                (rows, (*gap, missing), [], ConflictError),
                (rows, gap, [replace(s.opening[0], price=s.turn)], ConflictError),
                (rows[:-1] + [(rows[-1][0], REPAIR + 1)], gap, [], ResearchError),
                (rows, (start, end, extended), [beside], ResearchError),
            ]
            for received in (T13, REPAIR, REPAIR + 1):
                trade = Trade("bad", "BTC", "last", T13, received, s.stop - s.sign)
                cases.append((rows, gap, [trade], ResearchError))
            for i, (live, recovery, extra, error) in enumerate(cases):
                with self.subTest(side=s.side, case=i):
                    with self.assertRaises(error) as caught:
                        run_supertrend_trades("r", s.config, 10000, live, s.opening + extra, recovery=recovery)
                    self.assertIs(type(caught.exception), error)

    def test_repair_during_a_later_trade(self):
        for number in (2, 3):
            trade = EXAMPLE[number - 1]
            with self.subTest(trade=number, side=trade.side):
                t = START + trade.candle * SPAN
                rows = minutes(START, PRICES[:trade.candle + 1])
                index = trade.candle * 5 + 1
                rows = with_touch(rows, t + MINUTE, trade.stop)
                arrived = t + 2 * MINUTE
                market = [r for r in example_market() if r.available_at <= t + 1000]
                run = simulate(*split(rows, index, arrived), market)
                self.assertEqual(events(run, "FILL", "order_id", "price", "evidence")[-2:], [
                    (t + 410, f"r:{number}:entry", trade.entry, "QUOTE_BASED"),
                    (arrived, f"r:{number}:exit", trade.stop, "RECONSTRUCTED_ESTIMATE")])
                net = Fraction(trade.qty) * (-abs(Fraction(trade.stop) - trade.entry) - Fraction(trade.stop) * FEE)
                cash = Fraction(EXAMPLE[number - 2].cash - trade.entry_fee + trade.payment) + net
                self.assertEqual((run.status, run.position, run.protection, run.cash), ("HEALTHY", 0, None, cash))
