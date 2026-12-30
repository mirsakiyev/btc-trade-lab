"""Synthetic XBTUSDTM observations only."""

import sys
import time
import unittest
from contextlib import ExitStack
from dataclasses import replace
from decimal import Decimal as D, localcontext
from importlib import import_module
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from btclab import hull_replay, kucoin_replay as k, supertrend_replay
from btclab.hull_restart import resume_hull_suite, start_hull_suite
from btclab.kucoin_replay import Book, Candle, Loss, MarkPrice, Match, Repair, Restored, convert
from btclab.research import (
    Backfill, ConflictError, GapEnd, GapStart, Levels, Mark, MinuteBar, Quote, ResearchError,
    ResearchRun, RunJournal, Settlement, Trade,
)
from btclab.supertrend_restart import resume_supertrend_trades, start_supertrend_trades
from tests import test_hull_replay as hull, test_open_gap_recovery as opened
from tests.test_gap_recovery import events
from tests.test_supertrend_trades import CONFIG, MINUTE, PRICES, QUIET, SPAN, START, T, flips, minutes, snapshot, trace


def settings(base=CONFIG):
    return dict(quantity=base.quantity, taker_fee_rate=base.taker_fee_rate, gap_allowance=base.gap_allowance,
                long=base.long, short=base.short, pretrade=base.pretrade, consecutive=True, reversals=base.reversals)


TREND = k.config(**settings())
HULL = k.config(**settings(hull.CONFIG))
BID, ASK = (99000, 1000), (99001, 2000)
DUE = T + 710
SYMBOL = "XBTUSDTM"


def candles(rows):
    return [Candle(b.end, b.end, at, b.open, b.high, b.low, b.close, 1000) for b, at in rows]


def entry(delay=500):
    rows = candles(flips(count=1))
    at = T + delay
    rows[-1] = replace(rows[-1], received_at=T + 1, available_at=at)
    return rows + [MarkPrice(at - 2, at - 1, at, 99000), Book(at, at + 2, at + 10, 8, BID, ASK)]


def simulate(rows, through=None, cfg=TREND, strategy="supertrend"):
    run = k.replay("r", cfg, 10000, rows, strategy=strategy)
    if through is not None:
        run.advance(through)
    return run


def open_gap():
    rows, (start, end, backfill) = opened.example(opened.SHORT)
    a, b, at, t = start.at, end.at, backfill.discovered_at, opened.T10
    return candles(rows + [(bar, at) for bar in backfill.bars]) + [
        MarkPrice(t, t, t, 99509), Book(t, t, t + 210, 1, (99515, 96), None),
        Loss(a, a, a), Restored(b, b, b), Repair(at - 2, at - 1, at, a, b),
    ]


def short_gap(price=99000):
    a, b = T + MINUTE, T + 2 * MINUTE
    return entry() + [Candle(a, a, a, 99000, 99000, 99000, 99000, 1), Loss(a, a, a),
                      Candle(b, b, b, price, price, price, price, 1), Repair(b, b, b, a, b)]


def stop_gap():
    a, b = T + MINUTE, T + 2 * MINUTE
    rows = entry() + [Candle(a, a, a, 99000, 99000, 99000, 99000, 10),
                      Loss(a, a, a), Restored(b, b, b), Repair(b, b, b, a, b)]
    candle = Candle(b, b, b, 99000, 103000, 99000, 99000, 3)
    trades = [Match(a + i, b, b, str(i), 99000, 1) for i in (1, 3, 5)]
    return rows, candle, trades


def invalid_ends():
    first, loss, last, repair = short_gap()[-4:]
    a = loss.event_time
    end = Restored(a + 2, a + 2, a + 5)
    for name, gap in (("no loss", [end]), ("second end", [loss, end, replace(end, event_time=a + 1)]),
                      ("predates loss", [loss, replace(end, event_time=a - 1)]),
                      ("invalid times", [loss, replace(end, received_at=a + 1)]),
                      ("wrong symbol", [loss, replace(end, symbol="BTC")])):
        yield name, [first, last, *gap]
        yield name + " with repair", [first, last, *gap, repair]


class ConversionTests(unittest.TestCase):
    def test_offline_import(self):
        with patch.dict(sys.modules, {"btclab.kucoin_feed": None, "aiohttp": None}), patch.object(
                sys.modules["btclab"], "kucoin_replay", None):
            del sys.modules[k.__name__]
            fresh = import_module(k.__name__)
            self.assertIsNot(fresh, k)
            self.assertEqual(fresh.convert([]).market, ())

    def test_exact_contracts_and_three_times(self):
        n = 9007199254740993
        book = Book(2, 4, 7, 10, ("99000.1", n), (99001, D("1.00")))
        trade = Match(3, 5, 8, "x", D("99000.1"), str(n))
        mark = MarkPrice(4, 6, 9, "99000.123456789012345678901")
        c = Candle(MINUTE, MINUTE + 1, MINUTE + 2, 99000, "99000.1", 98999, 99000, n + 2)
        with localcontext() as ctx:
            ctx.prec = 4
            data = convert([c, mark, book, trade])
            with self.assertRaises(ConflictError):
                convert([trade, c, replace(trade, trade_id="one more", contracts=3)])
        btc = D("9007199254740.993")
        self.assertEqual(data.market, (
            Quote("kucoin:bid:10", SYMBOL, "bid", 2, 7, "99000.1", btc),
            Quote("kucoin:ask:10", SYMBOL, "ask", 2, 7, 99001, ".001"),
            Trade("kucoin:trade:x", SYMBOL, "last", 3, 8, "99000.1"),
            Mark("kucoin:mark:4", SYMBOL, 4, 9, mark.price)))
        self.assertEqual([r.available_at for r in data.market], [7, 7, 8, 9])
        self.assertEqual(data.minutes, ((MinuteBar("kucoin:minute:0", SYMBOL, "last", 0,
                                                  99000, "99000.1", 98999, 99000, D("9007199254740.995"), True),
                                        MINUTE + 2),))
        for r, original in zip([*data.market, data.minutes[0][0]], [book, book, trade, mark, c], strict=True):
            self.assertIs(data.originals[r.source_id], original)

    def test_contracts_for_distinct_candle_prices(self):
        prices = (10, 12, 9, 11)
        candle = Candle(MINUTE, MINUTE, MINUTE, *prices, 4)
        trades = [Match(i, i, i, str(i), p, 1) for i, p in enumerate(prices)]
        for missing in ((), (10,), (12,), (9,), (11,), (10, 11), prices):
            supplied = [m for m in trades if m.price not in missing]
            with self.subTest(missing=missing):
                convert([candle, *supplied])
                if missing:
                    with self.assertRaises(ConflictError):
                        convert([replace(candle, contracts=3), *supplied])
        two = replace(candle, low=10, close=10, contracts=2)
        convert([two])
        with self.assertRaises(ConflictError):
            convert([replace(two, contracts=1)])

    def test_late_price_coverage_by_event_minute(self):
        b, n = MINUTE, 10**19 - 2
        candle = Candle(b, b, b, 10, 11, 10, 10, n)
        trades = [Match(b - 1, b, b + 2, "last", 10, str(n)), Match(b, b, b, "next", 11, 2)]
        with localcontext() as ctx:
            ctx.prec = 4
            convert([replace(candle, contracts=n + 1), *trades])
            for tail in ([], [Loss(1, 1, 1)], [Loss(b + 1, b + 1, b + 1)]):
                with self.subTest(tail=tail), self.assertRaises(ConflictError):
                    convert([candle, *trades, *tail])

    def test_invalid_observations_before_simulation(self):
        c = Candle(MINUTE, MINUTE + 1, MINUTE + 2, 10, 11, 9, 10, 4)
        trade, book = Match(10, 11, 12, "x", 10, 2), Book(12, 13, 14, 1, BID, ASK)
        rows = [trade, book, MarkPrice(1, 2, 3, "9.91"), c, Loss(14, 15, 16),
                Restored(17, 18, 19), Repair(MINUTE, MINUTE + 2, MINUTE + 3, 0, MINUTE)]
        simulate(rows)
        with patch.object(supertrend_replay, "ResearchRun", wraps=ResearchRun) as create:
            for i, row in enumerate(rows):
                for change in (dict(received_at=row.event_time - 1), dict(available_at=row.received_at - 1),
                               dict(received_at=True), dict(event_time=1.0), dict(available_at="9"),
                               dict(symbol="BTC"), dict(event_time=-1)):
                    with self.subTest(kind=type(row), change=change), self.assertRaises(ResearchError):
                        simulate(rows[:i] + [replace(row, **change)] + rows[i + 1:])
            bad = [replace(trade, trade_id=" "), replace(book, sequence=True), replace(book, bid=(1,)),
                   replace(book, bid=ASK), replace(book, ask=(98999, 1)), replace(book, ask=[99001, 2]),
                   replace(c, low=11), replace(c, event_time=MINUTE - 1), replace(rows[-1], start=True),
                   replace(rows[-1], end=MINUTE + 1), object(), Settlement("f", SYMBOL, 0, 0, 1)]
            for v in (False, 1.0, 0, -1, "NaN", D("Infinity"), None, "bad"):
                bad.extend([replace(rows[2], price=v), replace(trade, price=v), replace(book, ask=(v, 1)),
                            replace(c, low=v), replace(c, contracts=v), replace(trade, contracts=v),
                            replace(book, bid=(99000, v))])
            for v in ("10.01", D("9.99")):
                bad.extend([replace(trade, price=v), replace(c, open=v), replace(book, bid=(v, 2)),
                            replace(trade, contracts=v), replace(book, ask=(99001, v)), replace(c, contracts=v)])
            for value in bad:
                with self.subTest(value=value), self.assertRaises(ResearchError) as caught:
                    simulate([value])
                self.assertIs(type(caught.exception), ResearchError)
            for batch in (None, iter(rows), {}, "string"):
                with self.assertRaises(ResearchError):
                    simulate(batch)
            create.assert_not_called()

    def test_late_conflicts_even_after_loss(self):
        m = Match(1, 2, 3, "x", 10, 2)
        b = Book(2, 3, 4, 8, BID, ASK)
        p = MarkPrice(3, 4, 5, 10)
        c = Candle(MINUTE, MINUTE, MINUTE, 10, 11, 9, 10, 5)
        rows = [m, m, b, p, c, Loss(6, 6, 6)]
        convert(rows)
        for late in (replace(m, contracts=1), replace(m, event_time=2), replace(m, price=9),
                     replace(b, ask=None), replace(b, bid=(99000, 999)), replace(b, event_time=1),
                     replace(b, sequence=7, event_time=3), replace(b, sequence=9, event_time=1),
                     replace(p, price=11), replace(c, close=11), replace(c, contracts=4),
                     replace(m, trade_id="y", contracts=4), replace(m, trade_id="y", price="8.9", contracts=1),
                     replace(m, trade_id="y", price="11.1", contracts=1)):
            late = replace(late, received_at=MINUTE + 1, available_at=MINUTE + 2)
            for batch in (rows + [late], [late] + rows):
                with self.subTest(late=late), self.assertRaises(ConflictError):
                    simulate(batch)
        convert(rows + [Match(MINUTE, MINUTE, MINUTE, "next", 12, 100)])

    def test_observation_bounds(self):
        last = 2**60
        fine = MarkPrice(0, 0, 0, "1e-18")
        book = Book(last, last, last, 2**64 - 1, ("0.1", 10**19 - 1), None)
        precise = MarkPrice(1, 1, 1, "1." + "2" * 33)
        self.assertEqual(len(convert([fine, book, precise]).market), 4)
        for bad in (replace(book, available_at=last + 1), replace(book, sequence=2**64),
                    replace(book, bid=(1, 10**19)), replace(fine, price="1e-19"),
                    replace(precise, price=precise.price + "1")):
            with self.subTest(bad=bad), self.assertRaises(ResearchError):
                convert([bad])
        with self.assertRaises(ResearchError):
            convert([Candle(t, t, t, 1, 1, 1, 1, 1) for t in (0, MINUTE)] + [
                Loss(0, 0, 0), Restored(1, 1, 1), Repair(MINUTE, MINUTE, MINUTE, -MINUTE, MINUTE)])

    def test_repeats_and_late_arrivals(self):
        m = Match(5, 20, 25, "m", 10, 1)
        p = MarkPrice(4, 21, 26, 10)
        b = Book(10, 12, 15, 2, BID, ASK)
        c = Candle(MINUTE, MINUTE + 2, MINUTE + 3, 10, 10, 10, 10, 2)
        early = [m, p, b, c]
        late = [replace(o, received_at=o.event_time, available_at=o.available_at + 5) for o in early]
        rows = late + early + [MarkPrice(11, 11, 11, 12), Match(12, 12, 12, "n", 10, 1)]
        data = convert(rows)
        self.assertEqual(data, convert(tuple(reversed(rows))))
        self.assertCountEqual(data.omitted, [(o, "repeat") for o in late])
        self.assertEqual([(r.event_time, r.available_at) for r in data.market],
                         [(11, 11), (12, 12), (10, 15), (10, 15), (5, 25), (4, 26)])
        self.assertEqual(data.minutes[0][1], MINUTE + 3)
        self.assertCountEqual(data.originals.values(), [*early, b, *rows[-2:]])

    def test_book_ties_and_withdrawals(self):
        rows = entry()
        book = Book(DUE - 5, DUE, DUE, 9, BID, None)
        withdrawn = replace(book, sequence=10, bid=None, ask=ASK, received_at=DUE - 1)
        old = replace(book, sequence=7, available_at=DUE + 1)
        # Same exchange time even for the stale book, so the engine alone cannot reject it.
        rows[-1] = replace(rows[-1], event_time=DUE - 5, received_at=DUE - 5, available_at=DUE - 5)
        batch = rows + [withdrawn, old, book, replace(book, available_at=DUE + 2)]
        for order in (batch, batch[::-1]):
            data = convert(order)
            self.assertEqual(len(data.market), 7)
            self.assertEqual([(q.side, q.price, q.size) for q in data.market[-4:]],
                             [("bid", 99000, 1), ("ask", None, None), ("bid", None, None), ("ask", 99001, 2)])
            self.assertIn((old, "older sequence"), data.omitted)
            self.assertEqual(events(simulate(order, DUE + 2), "MISSED", "reason"), [(DUE, "WITHDRAWN")])
        # Now move the withdrawal and the stale book to just before eligibility.
        late = [replace(withdrawn, available_at=DUE - 1), replace(old, available_at=DUE)]
        run = simulate(rows + late, DUE)
        self.assertEqual(events(run, "MISSED", "reason", "quote_id"), [(DUE, "WITHDRAWN", "kucoin:bid:10")])

    def test_fixed_settings_and_caller_options(self):
        fixed = dict(contract=SYMBOL, tick=D(".1"), minimum_quantity=D(".001"), quantity_step=D(".001"),
                     quote_age_ms=250, mark_age_ms=1500, signal_deadline_ms=5000, processing_ms=10, order_delay_ms=200)
        for key, value in fixed.items():
            self.assertEqual(getattr(TREND, key), value)
            with self.assertRaises(ResearchError):
                k.config(**settings(), **{key: value})
            other = "BTC" if key == "contract" else value - 1 if type(value) is int else value * 2
            with self.assertRaises(ResearchError):
                simulate([], cfg=replace(TREND, **{key: other}))
        with self.assertRaises(TypeError):
            k.config()
        with self.assertRaises(ResearchError):
            k.config(**dict(settings(), pretrade=None))
        with self.assertRaises(ResearchError):
            simulate([], cfg=replace(TREND, mark_age_ms=None))
        with self.assertRaises(ResearchError):
            simulate([], strategy="other")
        with self.assertRaises(ResearchError):
            simulate([], cfg=HULL)
        cfg = k.config(**dict(settings(), quantity=".05", taker_fee_rate=".001", gap_allowance=2))
        run = simulate(entry(), DUE, cfg)
        self.assertEqual((run.position, run.cash), (D("-.05"), D("9995.05")))
        expired = simulate(entry(), DUE, replace(cfg, entry_lifetime_ms=209))
        self.assertEqual(events(expired, "MISSED", "reason"), [(DUE - 1, "EXPIRED")])


class TimingTests(unittest.TestCase):
    def test_supertrend_entry_and_order(self):
        rows = entry()
        run = simulate(rows, DUE)
        self.assertIs(type(run), ResearchRun)
        self.assertEqual(events(run, "DECISION", "side"), [(DUE - 210, "short")])
        self.assertEqual(events(run, "CREATED", "eligible_at"), [(DUE - 200, DUE)])
        self.assertEqual(events(run, "FILL", "side", "price", "quantity", "fee"),
                         [(DUE, "sell", 99000, D(".100"), D("4.95"))])
        self.assertEqual((run.status, run.position, run.cash), ("HEALTHY", D("-.100"), D("9995.05")))
        self.assertIsNotNone(run.protection.stop)
        self.assertEqual(len(run.account.events), 1)
        self.assertEqual(snapshot(run), snapshot(simulate(rows[::-1] * 2, DUE)))
        # The two trades touch the stop in the same millisecond. Event time breaks the tie.
        trades = [Match(DUE + i, DUE + 5, DUE + 6, str(i), 102000, 1) for i in (2, 1)]
        forward = simulate(rows + trades)
        self.assertEqual(events(forward, "TRIGGER", "trade_id"), [(DUE + 6, "kucoin:trade:1")])
        self.assertEqual(snapshot(forward), snapshot(simulate(trades[::-1] + rows[::-1])))

    def test_no_mark(self):
        rows = entry()
        for extra in ([], [replace(rows[-2], available_at=T + 501)]):
            run = simulate(rows[:-2] + rows[-1:] + extra, DUE)
            self.assertEqual(events(run, "REJECTED", "reason"), [(T + 500, "NO_MARK")])
            self.assertEqual((run.cash, run.position, trace(run, "FILL")), (10000, 0, []))

    def test_freshness_and_deadline(self):
        for extra in (0, 1):
            rows = entry()
            rows[-1] = replace(rows[-1], event_time=DUE - 250 - extra)
            quote_run = simulate(rows, DUE)
            rows = entry()
            rows[-2] = replace(rows[-2], event_time=DUE - 1500 - extra)
            mark_run = simulate(rows, DUE)
            signal_run = simulate(entry(5000 + extra), T + 5210 + extra)
            for run, reason, t in ((quote_run, "STALE", DUE), (mark_run, "STALE_MARK", DUE),
                                   (signal_run, "LATE", T + 5001)):
                with self.subTest(limit=reason, extra=extra):
                    self.assertEqual(events(run, "MISSED", "reason"), [(t, reason)] if extra else [])
                    self.assertEqual(run.position, 0 if extra else D("-.100"))
                    self.assertEqual(len(trace(run, "FILL")), 1 - extra)

    def test_trade_then_withdrawal(self):
        trade = Match(DUE - 2, DUE - 2, DUE - 2, "last", 99000, 1)
        for dt in (-1, 0, 1):
            t = DUE + dt
            rows = entry() + [trade, Book(DUE - 2, DUE - 1, t, 9, None, ASK)]
            run = simulate(rows, DUE + 1)
            self.assertEqual(events(run, "MISSED", "reason"), [(DUE, "WITHDRAWN")] if dt <= 0 else [])
            self.assertEqual(events(run, "FILL"), [(DUE,)] if dt > 0 else [])

    def test_trade_then_loss(self):
        trade = Match(DUE - 2, DUE - 2, DUE - 2, "last", 99000, 1)
        for dt in (-1, 0, 1):
            t = DUE + dt
            rows = entry() + [trade, Loss(DUE - 2, DUE - 1, t)]
            run = simulate(rows[::-1])
            self.assertEqual((run.clock, events(run, "GAP_START")), (t, [(t,)]))
            self.assertEqual(events(run, "MISSED", "reason"), [(t, "GAP")] if dt <= 0 else [])
            self.assertEqual(events(run, "FILL"), [(DUE,)] if dt > 0 else [])
            self.assertEqual(run.status, "UNRESOLVED" if dt > 0 else "RECOVERING")

    def test_two_ms_consumer(self):
        origin = T - MINUTE
        at = origin + 60709
        self.assertEqual(DUE, origin + 60710)
        trade = Match(at, at, at, "last", 99000, 1)

        def consume(rows, step):
            now, calls, arrivals = origin, [], []

            def wrap(method):
                def advance_clock(*args):
                    nonlocal now
                    if method.__name__ == "_decode":
                        now = max(now, args[0].available_at)
                        arrivals.append(now)
                    elif method.__name__ == "process":
                        if not calls:
                            now = origin
                        record = args[1]
                        now = max(now, record.at if type(record) is GapStart else record.available_at)
                        calls.append((record.source_id, now))
                    result = method(*args)
                    now += step
                    return result
                return advance_clock

            with ExitStack() as stack:
                clocks = []
                for name in ("time", "monotonic", "perf_counter", "process_time", "thread_time"):
                    for suffix, scale in (("", .001), ("_ns", 1000000)):
                        source = getattr(time, name + suffix)
                        clock = stack.enter_context(patch.object(time, name + suffix,
                                                                 side_effect=lambda s=scale: now * s))
                        for alias, bound in vars(k).items():
                            if bound is source:
                                stack.enter_context(patch.object(k, alias, clock))
                        clocks.append(clock)
                for owner, names in ((k, ("_decode",)), (ResearchRun, ("process", "advance", "conclude"))):
                    for name in names:
                        stack.enter_context(patch.object(owner, name, wrap(getattr(owner, name))))
                run = simulate(rows, DUE)
                self.assertGreaterEqual(len(calls), 6)
                self.assertEqual(arrivals[-2:], [at, at + step])
                self.assertEqual([ms for _, ms in calls if ms >= at][:2], [at, at + step])
                for clock in clocks:
                    clock.assert_not_called()
                return run.clock, snapshot(run)

        for record, reason in ((Book(at, at, at, 9, None, ASK), "WITHDRAWN"), (Loss(at, at, at), "GAP")):
            rows = entry() + [trade, record]
            fast = consume(rows, 0)
            self.assertEqual(consume(rows, 2), fast)
            self.assertEqual(events(simulate(rows, DUE), "MISSED", "reason"),
                             [(at if reason == "GAP" else DUE, reason)])

    def test_no_lookahead(self):
        rows = entry()
        prefix = simulate(rows, DUE)
        self.assertEqual(len(trace(prefix, "FILL")), 1)
        after = [Book(DUE - 3, DUE - 2, DUE + 1, 9, None, None),
                 MarkPrice(DUE - 2, DUE - 1, DUE + 1, 102000),
                 Match(DUE, DUE, DUE + 2, "late", 102000, 1)]
        gap = [Loss(DUE - 1, DUE, DUE + 1), Restored(T + MINUTE, T + MINUTE, T + MINUTE),
               Candle(T + MINUTE, T + MINUTE, T + MINUTE, 99000, 102000, 99000, 99000, 2),
               Repair(T + MINUTE, T + MINUTE, T + MINUTE, T, T + MINUTE)]
        for later in (after, gap[:1], gap, after + gap):
            all_rows = rows + later
            run = simulate(all_rows[::-1], T + MINUTE)
            earlier = simulate([o for o in all_rows if o.available_at <= DUE], DUE)
            self.assertEqual(snapshot(earlier), snapshot(prefix))
            self.assertEqual(tuple(e for e in run.trace if e.time <= DUE), earlier.trace)
            self.assertEqual(run.account.events[:1], earlier.account.events)
        with self.assertRaises(ConflictError):
            simulate(rows + [replace(rows[-1], available_at=DUE + 1, bid=None)])

    def test_late_prepend_cannot_erase_a_fill(self):
        rows = entry()
        earlier = candles(minutes(T - 12 * SPAN, QUIET[:1]))
        self.assertEqual(events(simulate(rows + earlier, DUE), "FILL"), [(DUE,)])
        with self.assertRaisesRegex(ResearchError, "retract"):
            simulate(rows + [replace(o, available_at=T + 6000) for o in earlier])

    def test_partial_history_before_repair(self):
        prior = candles(minutes(T - 12 * SPAN, QUIET[:1]))
        cut, end = DUE + 1, T + MINUTE
        rows = entry() + [Loss(cut, cut, cut), Restored(end, end, end),
                          Candle(end, end, end, 99000, 99000, 99000, 99000, 1)]
        repair = Repair(end, end, end, T, end)
        for mask in range(32):
            with self.subTest(on_time=mask):
                older = [o if mask & (1 << i) else replace(o, available_at=T + 6000)
                         for i, o in enumerate(prior)]
                before = simulate(older + rows)
                # Minute zero puts the whole preceding candle in the simulated span.
                filled = not mask & 1 or mask == 31
                self.assertEqual(events(before, "FILL", "side", "quantity"),
                                 [(DUE, "sell", D(".100"))] if filled else [])
                if not mask & 1:
                    with self.assertRaisesRegex(ResearchError, "retract"):
                        simulate(older + rows + [repair])
                else:
                    after = simulate(older + rows + [repair], end)
                    self.assertEqual(after.status, "HEALTHY")
                    self.assertEqual((after.position, after.protection, after.account.events),
                                     (before.position, before.protection, before.account.events))
                    self.assertEqual(trace(after, "DECISION"), trace(before, "DECISION"))

    def test_history_change_at_last_dependency(self):
        prior = candles(minutes(T - 12 * SPAN, QUIET[:1]))
        change = T + 501
        older = [o if i == 3 else replace(o, available_at=change) for i, o in enumerate(prior)]
        for delay in (-1, 0, 1):
            rows = entry()
            rows[8] = replace(rows[8], available_at=change + delay)
            batch = older + rows + [Loss(T + 1000, T + 1000, T + 1000)]
            if delay < 0:
                with self.assertRaisesRegex(ResearchError, "retract"):
                    simulate(batch)
            else:
                self.assertEqual(events(simulate(batch), "FILL"), [(change + delay + 210,)])

    def test_conversion_guards_direct_and_journal_runs(self):
        prior = candles(minutes(T - 12 * SPAN, QUIET[:1]))
        rows = entry() + [replace(o, available_at=T + 6000) for o in prior]
        with TemporaryDirectory(dir=".") as folder:
            path = Path(folder) / "run.sqlite"
            with patch.object(supertrend_replay, "ResearchRun", side_effect=AssertionError) as create:
                for op in (start_supertrend_trades, resume_supertrend_trades):
                    with self.subTest(op=op), self.assertRaisesRegex(ResearchError, "retract"):
                        data = convert(rows)
                        with op(path, "r", TREND, 10000, data.minutes, data.market, recovery=data.recovery):
                            pass
                with self.assertRaisesRegex(ResearchError, "retract"):
                    data = convert(rows, strategy="supertrend")
                    supertrend_replay.run_supertrend_trades("r", TREND, 10000, data.minutes, data.market)
                create.assert_not_called()
            self.assertFalse(path.exists())
            with self.assertRaises(ResearchError):
                convert(rows, strategy="other")
            data = convert(rows, strategy="hull")
            for op in (start_hull_suite, resume_hull_suite):
                with op(path, "r", HULL, 10000, data.minutes, data.market, recovery=data.recovery) as journal:
                    direct = k.replay(journal.run_id, HULL, 10000, rows, strategy="hull")
                    self.assertEqual((journal.clock, snapshot(journal)), (direct.clock, snapshot(direct)))

    def test_late_prepend_signal_deadline(self):
        older = [replace(o, available_at=T + 6000) for o in candles(minutes(T - 12 * SPAN, QUIET[:1]))]
        # Delay the first minute, then a later ATR input. The final minute arrives promptly.
        for index in (0, 5):
            rows = entry()
            rows[index] = replace(rows[index], available_at=T + 5000)
            self.assertEqual(events(simulate(rows), "DECISION"), [(T + 5000,)])
            with self.assertRaisesRegex(ResearchError, "retract"):
                simulate(older + rows)
            rows[index] = replace(rows[index], available_at=T + 5001)
            self.assertEqual(events(simulate(rows), "MISSED", "reason"), [(T + 5001, "LATE")])
            run = simulate(older + rows)
            self.assertEqual(events(run, "MISSED", "reason"), [(T + 6000, "LATE")])
            self.assertEqual((events(run, "DECISION"), run.account.events), ([], ()))

    def test_expired_history_newest_page_first(self):
        history = candles(minutes(START, QUIET * 2 + PRICES + [(102500,) * 4] * 24))
        loaded = history[-1].event_time + MINUTE
        pages = [replace(o, received_at=loaded, available_at=loaded + i // 5)
                 for i, o in enumerate(reversed(history))]
        # After four expired flips, the first live candle can still open a short.
        live = candles(minutes(history[-1].event_time, [(102500, 102500, 98900, 99000)]))
        t = live[-1].event_time
        rows = pages + live + [MarkPrice(t, t, t, 99000), Book(t, t, t, 1, BID, ASK)]
        data = convert(rows)
        direct = supertrend_replay.run_supertrend_trades("r", TREND, 10000, data.minutes, data.market)
        direct.advance(t + 210)
        self.assertEqual([e.data["reason"] for e in trace(direct, "MISSED")], ["LATE"] * 4)
        self.assertEqual(events(direct, "FILL", "side"), [(t + 210, "sell")])
        self.assertEqual(snapshot(simulate(rows, t + 210)), snapshot(direct))


class RecoveryTests(unittest.TestCase):
    def test_repair_needs_a_contract_for_the_stop(self):
        rows, candle, trades = stop_gap()
        b = candle.event_time
        bad = rows + [candle] + trades
        late = [replace(m, available_at=b + 1) for m in trades]
        with patch.object(supertrend_replay, "ResearchRun", wraps=ResearchRun) as create:
            for batch in (bad, bad[::-1], bad + trades, rows + [candle] + late):
                with self.assertRaises(ConflictError):
                    convert(batch)
                with self.assertRaises(ConflictError):
                    simulate(batch, b + 1)
            create.assert_not_called()
        good = rows + [replace(candle, contracts=4)] + trades
        run = simulate(good, b)
        self.assertEqual(events(run, "FILL", "evidence"),
                         [(DUE, "QUOTE_BASED"), (b, "RECONSTRUCTED_ESTIMATE")])
        self.assertEqual((run.position, run.cash), (0, D("9750.00001")))
        self.assertEqual(snapshot(simulate(good + trades, b)), snapshot(run))

    def test_unrepaired_end_availability(self):
        for state, a in (("open", T + MINUTE), ("flat", T), ("pending", DUE - 4)):
            cut = a + 4
            rows = entry() + [Loss(a, a, cut)]
            baseline, data = simulate(rows), convert(rows)
            self.assertEqual(baseline.clock, cut)
            if state == "open":
                self.assertEqual((baseline.status, baseline.position, baseline.protection.stop, baseline.cash),
                                 ("UNRESOLVED", D("-.100"), D("101399.8"), D("9995.05")))
                self.assertEqual(events(baseline, "FILL"), [(DUE,)])
                self.assertEqual(len(baseline.account.events), 1)
            else:
                self.assertEqual((baseline.status, baseline.position, baseline.account.events), ("RECOVERING", 0, ()))
                self.assertEqual(events(baseline, "MISSED", "reason"), [(cut, "GAP")] if state == "pending" else [])
            for offset in (-1, 0, 1):
                with self.subTest(state=state, offset=offset):
                    end = Restored(a + 2, a + 2, cut + offset)
                    run = simulate(rows + [end])
                    self.assertEqual((run.clock, snapshot(run)), (baseline.clock, snapshot(baseline)))
                    actual = convert([end, *rows])
                    self.assertEqual(actual[:-1], data[:-1])
                    self.assertCountEqual(actual.omitted, [*data.omitted, (end, "unrepaired loss")])
                    if state != "open":
                        run.advance(DUE + 1)
                        self.assertEqual(snapshot(run), snapshot(baseline))

    def test_repaired_end_availability(self):
        first, loss, last, repair = short_gap()[-4:]
        a, b = loss.event_time, repair.end
        cut = a + 4
        loss = replace(loss, available_at=cut)
        for prefix in (entry(), []):
            rows = prefix + [first, last, loss, repair]
            for offset in (-1, 0):
                bad = rows + [Restored(a + 2, a + 2, cut + offset)]
                with self.subTest(open=bool(prefix), offset=offset), self.assertRaises(ResearchError):
                    convert(bad)
                with patch.object(supertrend_replay, "ResearchRun", side_effect=AssertionError):
                    with self.assertRaises(ResearchError):
                        simulate(bad)
            data = convert(prefix + [first, last])
            recovery = (GapStart(f"kucoin:loss:{a}", SYMBOL, cut), GapEnd(f"kucoin:end:{a + 2}", SYMBOL, cut + 1),
                        Backfill(f"kucoin:repair:{b}", SYMBOL, b, (data.minutes[-1][0],)))
            direct = supertrend_replay.run_supertrend_trades("r", TREND, 10000, data.minutes, data.market,
                                                             recovery=recovery)
            direct.advance(b)
            run = simulate(rows + [Restored(a + 2, a + 2, cut + 1)], b)
            self.assertEqual(events(run, "REPAIRED", "interval"), [(b, (cut, cut + 1))])
            self.assertEqual(run.position, D("-.100") if prefix else 0)
            self.assertEqual((run.clock, snapshot(run)), (b, snapshot(direct)))

    def test_invalid_ends_with_and_without_repair(self):
        with patch.object(supertrend_replay, "ResearchRun", side_effect=AssertionError):
            for name, rows in invalid_ends():
                with self.subTest(case=name), self.assertRaises(ResearchError):
                    simulate(rows)

    def test_restored_event_cannot_predate_loss(self):
        a = T - 40 * MINUTE
        b = a + MINUTE
        loss = Loss(a + 2, a + 3, a + 4)
        end = Restored(a + 2, a + 11, a + 12)
        repair = Repair(b, b + 1, b + 2, a, b)
        for tail in ([], [repair]):
            rows = entry() + [loss] + tail
            self.assertEqual(events(simulate(rows + [end], DUE), "FILL"), [(DUE,)] if tail else [])
            for t in (a - MINUTE, a + 1):
                with self.subTest(repaired=bool(tail), event=t), self.assertRaises(ResearchError):
                    simulate(rows + [replace(end, event_time=t)])

    def test_repair_event_must_cover_last_minute(self):
        a = T - 40 * MINUTE
        b = a + MINUTE
        rows = entry() + [Loss(a + 2, a + 3, a + 4), Restored(a + 4, a + 11, a + 12)]
        for end in (b, b + MINUTE):
            good = Repair(end, end, end + 2, a, end)
            self.assertEqual(events(simulate(rows + [good], DUE), "FILL"), [(DUE,)])
            for event, receipt in ((a + 5, a + 13), (end - 1, end + 1)):
                with self.subTest(end=end, event=event), self.assertRaises(ResearchError):
                    simulate(rows + [Repair(event, receipt, end + 2, a, end)])

    def test_repair_boundaries_and_sources(self):
        a, b = T, T + MINUTE
        c = Candle(b, b + 1, b + 2, 10, 11, 9, 10, 4)
        loss = Loss(a, a + 1, b - 1)
        end = Restored(b, b, b)
        repair = Repair(b, b + 1, b + 2, a, b)
        rows = [loss, end, repair, c]
        later = [replace(o, available_at=b + 10) for o in rows]
        data = convert(later + rows[::-1])
        self.assertEqual([type(r) for r in data.recovery], [GapStart, GapEnd, Backfill])
        start, finish, batch = data.recovery
        self.assertEqual((start.at, finish.at, batch.discovered_at), (b - 1, b, b + 2))
        self.assertEqual(batch.bars, (data.minutes[0][0],))
        for record, original in zip((*data.recovery, *batch.bars), rows, strict=True):
            self.assertTrue(record.source_id.startswith("kucoin:"))
            self.assertIs(data.originals[record.source_id], original)
        self.assertCountEqual(data.omitted, [(o, "repeat") for o in later])
        run = simulate(later + rows, b + 2)
        self.assertEqual(events(run, "REPAIRED", "interval"), [(b + 2, (b - 1, b))])
        for bad in ([replace(loss, event_time=a - 1), end, repair, c],
                    [loss, Restored(b - 1, b - 1, b - 1), repair, c],
                    [loss, Restored(b + 1, b + 1, b + 1), repair, c],
                    [loss, end, repair, replace(c, available_at=b + 3)],
                    [loss, end, replace(repair, available_at=b + MINUTE), c],
                    [loss, end, replace(repair, start=a - MINUTE), c],
                    [loss, end, replace(repair, end=a), c],
                    [loss, end, repair], [loss, repair, c], [end], [repair], [end, repair, c],
                    [*rows, Loss(b, b, b)], [*rows, Restored(b + 1, b + 1, b + 1)],
                    [*rows, replace(repair, event_time=b + 1)]):
            with self.subTest(bad=bad), self.assertRaises(ResearchError):
                simulate(bad)
        for bad in (Match(a, b, b + 3, "late", 12, 1), Match(a, b, b + 3, "late", 10, 5)):
            with self.assertRaises(ConflictError):
                simulate(rows + [bad])

    def test_late_end_cannot_reclassify_a_stop_or_hide_a_breach(self):
        a, b = T + MINUTE, T + 2 * MINUTE
        baseline = simulate(entry() + [Loss(a, a, a)])
        for price, observation, reason in (
            (103000, Match(b - 1, b - 1, b - 1, "only", 103000, 1), "PARTIAL"),
            (99000, MarkPrice(b - 1, b + 1, b + 1, 220000), "MARGIN"),
        ):
            rows = short_gap(price) + [observation]
            end = Restored(b - 2, b - 1, b - 1)
            run = simulate(rows + [end], b + 1)
            self.assertEqual((run.status, run.position, run.cash), ("UNRESOLVED", D("-.100"), baseline.cash))
            self.assertEqual(events(run, "FILL"), [(DUE,)])
            self.assertEqual(events(run, "UNRESOLVED", "reason"), [(max(b, observation.available_at), reason)])
            if reason == "MARGIN":
                self.assertIn((b + 1, "BREACH"), events(run, "MARGIN", "result"))
            late = rows + [replace(end, available_at=b)]
            with self.subTest(reason=reason), self.assertRaises(ResearchError):
                simulate(late)
            held = simulate([o for o in late if type(o) is not Repair])
            self.assertEqual((held.clock, snapshot(held)), (a, snapshot(baseline)))

    def test_late_end_minute_boundaries(self):
        a = T - 40 * MINUTE
        b, last = a + MINUTE, a + 2 * MINUTE
        rows = entry() + [Loss(a, a, a), Repair(last, last, last, a, last)]
        for c, e in ((b, b), (b + 1, last - 1)):
            end = Restored(c, c, e)
            data = convert(rows + [end])
            self.assertEqual(data.recovery[1].at, e)
            self.assertIs(data.originals[data.recovery[1].source_id], end)
            run = simulate(rows + [end], DUE)
            self.assertEqual(events(run, "REPAIRED", "interval"), [(last, (a, e))])
            self.assertEqual(events(run, "FILL"), [(DUE,)])
            immediate = simulate(rows + [Restored(c, c, c)], DUE)
            self.assertEqual(snapshot(run)[:-1], snapshot(immediate)[:-1])  # Gap times in the trace differ.
            for kind in ("DECISION", "FILL"):
                self.assertEqual(trace(run, kind), trace(immediate, kind))
        for c, e in ((b, b + 1), (b - 1, b), (b - 1, b + 1)):
            with self.subTest(c=c, e=e), self.assertRaises(ResearchError):
                convert(rows + [Restored(c, c, e)])

    def test_late_end_market_event_boundaries(self):
        b = T + 2 * MINUTE
        c, e = b - 12, b - 6
        rows = short_gap() + [Restored(c, c + 1, e)]
        for t in (c - 1, c, e - 1, e):
            for obs in (Book(t, b, b + 1, 9, BID, ASK), Book(t, b, b + 1, 9, None, None),
                        MarkPrice(t, b, b + 1, 99000)):
                with self.subTest(obs=obs):
                    if c <= t < e:
                        with self.assertRaises(ResearchError):
                            convert(rows + [obs])
                        held = simulate([o for o in rows if type(o) is not Repair] + [obs])
                        self.assertEqual(events(held, "UNRESOLVED", "reason"), [(T + MINUTE, "UNREPAIRED")])
                    else:
                        data = convert(rows + [obs])
                        self.assertIs(data.originals[data.market[-1].source_id], obs)
                        self.assertEqual((data.market[-1].event_time, data.market[-1].available_at), (t, b + 1))
        for t in (c, e - 1):
            trades = short_gap(103000) + [Match(t, t, t, "stop", 103000, 1)]
            immediate = simulate(trades + [Restored(c, c, c)], b)
            late = simulate(trades + [Restored(c, c + 1, e)], b)
            self.assertEqual(events(late, "UNRESOLVED", "reason"), [(b, "PARTIAL")])
            self.assertEqual(snapshot(late)[:-1], snapshot(immediate)[:-1])

    def test_breach_between_gap_end_and_repair(self):
        b = T + 2 * MINUTE
        rows = short_gap() + [Restored(b - 10, b - 9, b - 8), MarkPrice(b - 6, b - 4, b - 3, 220000)]
        run = simulate(rows, b)
        self.assertIn((b - 3, "BREACH", b - 6), events(run, "MARGIN", "result", "mark_time"))
        self.assertEqual(events(run, "UNRESOLVED", "reason"), [(b - 3, "MARGIN")])
        self.assertEqual((run.status, run.position), ("UNRESOLVED", D("-.100")))

    def test_supertrend_repair_and_signal_order(self):
        rows = open_gap()
        cfg = k.config(**settings(opened.SHORT.config))
        run = simulate(rows[::-1], opened.REPAIR, cfg)
        self.assertEqual(events(run, "FILL", "price", "evidence"),
                         [(opened.T10 + 210, 99515, "QUOTE_BASED"),
                          (opened.REPAIR, D("102012.4"), "RECONSTRUCTED_ESTIMATE")])
        self.assertEqual(events(run, "MISSED", "reason"), [(opened.REPAIR, "RECOVERING")])
        self.assertEqual((run.status, run.position, run.cash), ("HEALTHY", 0, D("9750.5762848")))
        self.assertEqual(len(run.account.events), 2)
        data = convert(rows)
        direct = supertrend_replay.run_supertrend_trades("r", cfg, 10000, data.minutes, data.market,
                                                         recovery=data.recovery)
        direct.advance(opened.REPAIR)
        self.assertEqual(snapshot(run), snapshot(direct))
        before = simulate(rows[:-1], opened.T12, cfg)
        self.assertEqual(events(before, "FILL"), [(opened.T10 + 210,)])
        self.assertEqual(trace(before, "FILL"), trace(run, "FILL")[:1])

    def test_unrepaired_open_and_same_millisecond_market(self):
        cut = DUE + 3
        loss = Loss(T - 1, T, cut)
        late = [Restored(cut + 1, cut + 1, cut + 1), Match(cut + 1, cut + 1, cut + 1, "stop", 103000, 1),
                Book(cut + 2, cut + 2, cut + 201, 12, None, (103000, 1000))]
        before = simulate(entry(), cut - 1)
        for tail in ([], late):
            rows = entry() + [loss] + tail
            run = simulate(rows[::-1])
            self.assertEqual((run.clock, run.status, run.position, run.protection, run.cash, run.account.events),
                             (cut, "UNRESOLVED", before.position, before.protection, before.cash, before.account.events))
            self.assertEqual(events(run, "UNRESOLVED", "reason"), [(cut, "UNREPAIRED")])
            self.assertEqual(run.trace[:len(before.trace)], before.trace)
            self.assertCountEqual(convert(rows).omitted, [(o, "unrepaired loss") for o in tail])
            self.assertEqual(events(run, "FILL"), [(DUE,)])
            # An entry tie is visible even in the very millisecond of GapStart.
            tied = Match(DUE, cut - 1, cut, "tie", 103000, 1)
            run = simulate(rows + [tied])
            self.assertEqual([(e.time, e.kind, e.data.get("reason")) for e in run.trace[-3:]],
                             [(cut, "GAP_START", None), (cut, "UNRESOLVED", "ENTRY_TIE"),
                              (cut, "UNRESOLVED", "UNREPAIRED")])

    def test_last_millisecond_before_loss(self):
        cut = DUE + 10
        stop = Match(DUE + 1, cut - 2, cut - 1, "stop", 103000, 1)
        rows = entry() + [stop]
        expected = simulate(rows)
        self.assertEqual(events(expected, "TRIGGER", "reason"), [(cut - 1, "STOP")])
        expected.process(GapStart(f"kucoin:loss:{cut}", SYMBOL, cut))
        expected.conclude(cut)
        later = Book(cut, cut, cut + 1, 9, None, (103000, 1000))
        run = simulate([later, Loss(cut, cut, cut), *rows])
        self.assertEqual((run.clock, snapshot(run)), (cut, snapshot(expected)))
        self.assertIsNotNone(run.pending_exit)
        self.assertEqual(events(run, "FILL"), [(DUE,)])

    def test_missing_minutes_outside_unrepaired_history(self):
        extra = candles(flips()[55:])
        cut = T + 90000
        rows = entry() + [extra[0], Loss(cut, cut, cut)]
        expected = simulate(rows)
        self.assertEqual((expected.clock, expected.status, expected.position), (cut, "UNRESOLVED", D("-.100")))
        self.assertIsNotNone(expected.protection.stop)
        old = replace(rows[0], event_time=rows[0].event_time - 2 * MINUTE, available_at=cut + 1)
        later = extra[3:]
        restored = Restored(cut + 1, cut + 1, cut + 1)
        for tail in (later, [restored, *later], [old], [replace(old, available_at=cut)], [old, *later]):
            with self.subTest(ends=[o.event_time for o in tail]):
                batch = tail[::-1] + rows
                self.assertCountEqual(convert(batch).omitted, [(o, "unrepaired loss") for o in tail])
                run = simulate(batch)
                self.assertEqual((run.clock, snapshot(run)), (cut, snapshot(expected)))
        self.assertEqual(snapshot(simulate([rows[-1], old, *later])), snapshot(simulate([rows[-1]])))
        # A declared repair still needs all the minutes in its interval.
        end = later[-1].event_time
        repair = Repair(end, end, end, T, end)
        for broken in (rows[:-1] + later, rows[:1] + rows[2:] + later, rows + later + [restored, repair]):
            with self.assertRaisesRegex(ResearchError, "missing"):
                convert(broken)
        t = later[-1].event_time - 1
        with self.assertRaises(ConflictError):
            simulate(rows + later + [Match(t, t, t, "outside", 1, 1)])
        with self.assertRaises(ResearchError):
            simulate(rows + later + [replace(old, contracts=0)])

    def test_flat_cutoff_and_out_of_order_minute(self):
        cut = T + 500
        loss = Loss(T, T + 1, cut)
        run = simulate(entry() + [loss], DUE)
        self.assertEqual((run.status, run.position, run.account.events), ("RECOVERING", 0, ()))
        self.assertEqual([e.kind for e in run.trace], ["GAP_START"])
        rows = entry()
        rows[-4] = replace(rows[-4], available_at=DUE + 2)
        with_loss = rows + [Loss(DUE, DUE, DUE + 1)]
        run = simulate(with_loss)
        self.assertEqual([e.kind for e in run.trace], ["GAP_START"])
        self.assertIn((rows[-4], "unrepaired loss"), convert(with_loss).omitted)
        for batch in (rows, with_loss):
            with self.assertRaisesRegex(ResearchError, "missing"):
                simulate([o for o in batch if o is not rows[-4]])
        # Neither an internal hole after entry nor a late leading minute cancels a valid fill.
        extra = candles(flips()[55:58])
        extra[1] = replace(extra[1], available_at=extra[2].available_at + 2)
        earlier = [replace(o, available_at=extra[1].available_at) for o in candles(minutes(T - 12 * SPAN, QUIET[:1]))]
        at = extra[2].available_at + 1
        loss = Loss(at, at, at)
        prefix = simulate(entry() + [loss])
        self.assertEqual(events(prefix, "FILL"), [(DUE,)])
        self.assertEqual(snapshot(simulate(earlier + entry() + extra + [loss])), snapshot(prefix))

    def test_hull_warmup_and_recovery(self):
        t = hull.T
        rows = candles(hull.minutes(hull.CLOSES[:63]))
        prices = [MarkPrice(t, t, t, 101000), Book(t, t, t + 210, 7, None, (101000, 1000))]
        a, b = t + MINUTE, t + 2 * MINUTE
        gap = [Candle(a, a, a, 101000, 101000, 101000, 101000, 1000),
               Loss(a, a, a), Restored(b, b, b), Candle(b, b, b, 101000, 101000, 95000, 100000, 1000),
               Repair(b, b, b, a, b)]
        run = simulate((rows + prices + gap)[::-1], b, HULL, "hull")
        self.assertEqual(events(run, "DECISION", "side"), [(t, "long")])
        self.assertEqual(events(run, "FILL", "side", "quantity", "evidence"),
                         [(t + 210, "buy", D(".098"), "QUOTE_BASED"),
                          (b, "sell", D(".098"), "RECONSTRUCTED_ESTIMATE")])
        self.assertEqual((run.status, run.position), ("HEALTHY", 0))
        held = simulate(rows + prices + gap[:-1], cfg=HULL, strategy="hull")
        self.assertEqual((held.clock, held.status, held.position), (a, "UNRESOLVED", D(".098")))
        self.assertEqual(trace(held, "FILL"), trace(run, "FILL")[:1])
        without_end = rows + prices + [gap[0], gap[1], gap[3]]
        for tail in ([], [Restored(a, a, a)]):
            actual = simulate(without_end + tail, cfg=HULL, strategy="hull")
            self.assertEqual((actual.clock, snapshot(actual)), (a, snapshot(held)))
        cold = simulate(rows[240:] + prices, t + 210, HULL, "hull")
        self.assertEqual((cold.trace, cold.account.events), ((), ()))

    def test_hull_exits_against_independent_records(self):
        t, u, v = hull.T, hull.U, hull.V
        a, b = t + MINUTE, t + 2 * MINUTE
        prices = hull.CLOSES[:63] + (101000, 90000)
        bars = [(replace(bar, source_id=f"kucoin:minute:{bar.start}"), at)
                for bar, at in hull.minutes(prices, contract=SYMBOL, lows={b: 90000})]
        repair = next(bar for bar, _ in bars if bar.start == a)
        recovery = (GapStart(f"kucoin:loss:{a}", SYMBOL, a), GapEnd(f"kucoin:end:{b}", SYMBOL, b),
                    Backfill(f"kucoin:repair:{b}", SYMBOL, b, (repair,)))
        rows = candles(bars) + [Loss(a, a, a), Restored(b, b, b), Repair(b, b, b, a, b),
                                Match(b, b, b, "stop", 90000, 1)]
        market = [Trade("kucoin:trade:stop", SYMBOL, "last", b, b, 90000)]
        for at in (t, t + 400, u):
            rows.append(MarkPrice(at, at, at, 101000))
            market.append(Mark(f"kucoin:mark:{at}", SYMBOL, at, at, 101000))
        # Seal entry before the next mark and repair before the withdrawal of a pending exit's bid.
        bids = [(t, 100999), (t + 211, 100999), (b + 1, 90000), (b + 199, None),
                (b + 240, 90010), (u, 100999), (v + 200, 90000)]
        for seq, (at, bid) in enumerate(bids):
            rows.append(Book(at, at, at, seq, None if bid is None else (bid, 1000), (101000, 1000)))
            market.extend([Quote(f"kucoin:bid:{seq}", SYMBOL, "bid", at, at, bid, 1 if bid else None),
                           Quote(f"kucoin:ask:{seq}", SYMBOL, "ask", at, at, 101000, 1)])
        direct = hull_replay.run_hull_suite("r", HULL, 12000, bars, market, recovery=recovery)
        actual = k.replay("r", HULL, 12000, rows[::-1], strategy="hull")
        for run in (direct, actual):
            run.advance(v + 200)
        self.assertEqual(events(direct, "TRIGGER", "reason"), [(b, "STOP"), (v, "STRATEGY")])
        self.assertEqual(events(direct, "FILL"), [(t + 210,), (b + 240,), (u + 210,), (v + 200,)])
        self.assertIn((t + 400,), events(direct, "MARGIN"))
        self.assertEqual(snapshot(actual), snapshot(direct))

    def test_stored_runs_match_replay(self):
        trend = entry()
        trend[-1] = replace(trend[-1], event_time=DUE - 251)
        trend.append(MarkPrice(DUE + 1, DUE + 1, DUE + 1, 99000))
        t = hull.T
        suite = candles(hull.minutes(hull.CLOSES[:63])) + [
            MarkPrice(t, t, t, 101000), Book(t, t, t + 210, 7, None, (101000, 1000)),
            MarkPrice(t + 211, t + 211, t + 211, 101000)]
        for strategy, cfg, rows in (("supertrend", TREND, trend), ("hull", HULL, suite)):
            with self.subTest(strategy=strategy), TemporaryDirectory(dir=".") as folder:
                path = Path(folder) / "run.sqlite"
                with k.start(path, "r", cfg, 12000, rows, strategy=strategy) as journal:
                    direct = k.replay(journal.run_id, cfg, 12000, rows, strategy=strategy)
                    expected = direct.clock, snapshot(direct)
                    self.assertEqual((journal.clock, snapshot(journal)), expected)
                    if strategy == "supertrend":
                        self.assertEqual(events(journal, "MISSED", "reason"), [(DUE, "STALE")])
                    else:
                        self.assertEqual(events(journal, "FILL"), [(t + 210,)])
                with k.resume(path, "r", cfg, 12000, rows[::-1], strategy=strategy) as journal:
                    self.assertEqual((journal.clock, snapshot(journal)), expected)
                    self.assertFalse(journal.paused)

    def test_stored_refusals_precede_simulation_and_file_access(self):
        changes = dict(contract="BTC", tick=".2", minimum_quantity=".002", quantity_step=".002",
                       quote_age_ms=251, mark_age_ms=1501, signal_deadline_ms=4999,
                       processing_ms=11, order_delay_ms=201)
        rows = entry()
        rows[-1] = replace(rows[-1], event_time=DUE - 251)
        b = T + 2 * MINUTE
        for strategy, cfg in (("supertrend", TREND), ("hull", HULL)):
            # Empty input isolates the contract check from the engine's market symbol check.
            cases = [(key, replace(cfg, **{key: value}), [] if key == "contract" else rows, strategy)
                     for key, value in changes.items()]
            cases.extend([("unrepaired", cfg, rows + [Loss(DUE, DUE, DUE)], strategy),
                          ("late end", cfg, short_gap() + [Restored(b - 2, b - 1, b)], strategy),
                          ("unknown", cfg, rows, "other"),
                          ("mismatch", HULL if cfg is TREND else TREND, rows, strategy)])
            cases.extend((name, cfg, bad, strategy) for name, bad in invalid_ends())
            prefix, candle, trades = stop_gap()
            cases.append(("price coverage", cfg, prefix + [candle] + trades, strategy))
            first, loss, last, repair = short_gap()[-4:]
            a = loss.event_time
            for offset in (-1, 0, 1):
                gap = [first, last, replace(loss, available_at=a + 4), Restored(a + 2, a + 2, a + 4 + offset)]
                cases.append((f"unrepaired end {offset}", cfg, gap, strategy))
                if offset <= 0:
                    cases.append((f"repair end {offset}", cfg, gap + [repair], strategy))
            with TemporaryDirectory(dir=".") as folder, ExitStack() as stack:
                new, existing = Path(folder) / "new.sqlite", Path(folder) / "run.sqlite"
                with k.start(existing, "r", cfg, 10000, rows, strategy=strategy):
                    pass
                before = existing.read_bytes()
                for module in (supertrend_replay, hull_replay):
                    stack.enter_context(patch.object(module, "ResearchRun", side_effect=AssertionError))
                for method in ("create", "open"):
                    stack.enter_context(patch.object(RunJournal, method, side_effect=AssertionError))
                for case, config, observations, name in cases:
                    for op, path in ((k.start, new), (k.resume, existing)):
                        with self.subTest(strategy=strategy, case=case, op=op.__name__):
                            with self.assertRaises(ConflictError if case == "price coverage" else ResearchError):
                                op(path, "r", config, 10000, observations, strategy=name)
                            self.assertFalse(new.exists())
                            self.assertEqual(existing.read_bytes(), before)

    def test_resume_journal(self):
        rows = open_gap()
        cfg = k.config(**settings(opened.SHORT.config))
        original = RunJournal.process

        def pause(journal, sequence, record):
            if type(record) is Backfill:
                raise InterruptedError
            return original(journal, sequence, record)

        with TemporaryDirectory(dir=".") as folder:
            path = Path(folder) / "run.sqlite"
            with patch.object(RunJournal, "process", pause), self.assertRaises(InterruptedError):
                k.start(path, "r", cfg, 10000, rows, strategy="supertrend")
            with RunJournal.open(path) as journal:
                self.assertTrue(journal.paused)
                self.assertEqual((journal.status, journal.position), ("RECOVERING", D("-.096")))
            with k.resume(path, "r", cfg, 10000, rows[::-1], strategy="supertrend") as journal:
                journal.advance(journal.sequence + 1, opened.REPAIR)
                expected = k.replay(journal.run_id, cfg, 10000, rows, strategy="supertrend")
                expected.advance(opened.REPAIR)
                self.assertEqual(snapshot(journal), snapshot(expected))
                self.assertEqual(events(journal, "REPAIRED"), [(opened.REPAIR,)])
