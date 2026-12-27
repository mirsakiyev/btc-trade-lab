"""One declared gap in the offline SuperTrend simulation, with a flat account."""

import unittest
from calendar import timegm
from dataclasses import replace
from decimal import Decimal as D
from fractions import Fraction
from unittest.mock import patch

from btclab import supertrend_replay
from btclab.research import (
    Backfill, ConflictError, GapEnd, GapStart, Levels, Mark, MinuteBar, Quote, ResearchError, Settlement, Trade,
)
from btclab.supertrend import supertrend
from btclab.supertrend_replay import run_supertrend_trades
from tests.test_supertrend_trades import (
    CONFIG, MINUTE, PRICES, SIDES, SPAN, T, U, entry, flips, quote, signal_id, snapshot, trace,
)


START = timegm((2024, 3, 1, 11, 10, 0)) * 1000
T11, T15, T21 = (timegm((2024, 3, 1, 12, m, 0)) * 1000 for m in (5, 25, 55))
REPAIR = T11 + 1000


def history(count=11):
    rows = []
    for prices in PRICES[:count]:
        opening, _, _, close = prices
        for part in [(opening,) * 4] * 2 + [prices] + [(close,) * 4] * 2:
            i = len(rows)
            bar = MinuteBar(f"m{i}", "BTC", "last", START + i * MINUTE, *part, 1, True)
            rows.append((bar, bar.end))
    return rows


def split(rows, first=52, at=REPAIR, count=1):
    bars = tuple(bar for bar, _ in rows[first:first + count])
    contract = bars[0].contract
    recovery = (GapStart("start", contract, bars[0].start), GapEnd("end", contract, bars[-1].end),
                Backfill("repair", contract, at, bars))
    return rows[:first] + rows[first + count:], recovery


def simulate(rows, recovery, market=(), config=CONFIG):
    run = run_supertrend_trades("r", config, 10000, rows, market, recovery=recovery)
    run.advance(run.clock + 1000)
    return run


def events(run, kind, *keys):
    return [(row.time, *(row.data[key] for key in keys)) for row in trace(run, kind)]


class GapRecoveryTests(unittest.TestCase):
    def test_complete_example(self):
        rows, recovery = split(history(21))
        self.assertEqual(rows[53][1], T11)
        self.assertEqual(min(bar.low for bar, _ in rows[50:54]), 99000)
        market = (entry(1, REPAIR, "short", 99000) + entry(2, T15, "long", 98200, 98190)
                  + [quote("out", T21 + 200, "bid", 98590)] + entry(3, T21 + 200, "short", 98600))
        run = run_supertrend_trades("r", CONFIG, 10000, rows[::-1], market[::-1], recovery=recovery[::-1])
        self.assertEqual((run.clock, run.position), (T21 + 410, 0))
        run.advance(T21 + 410)
        start, end = T11 - 3 * MINUTE, T11 - 2 * MINUTE
        self.assertEqual(events(run, "GAP_START", "source_id"), [(start, "start")])
        self.assertEqual(events(run, "GAP_END", "source_id", "interval"), [(end, "end", (start, end))])
        self.assertEqual(events(run, "REPAIRED", "source_id", "interval", "bar_ids"),
                         [(REPAIR, "repair", (start, end), ("m52",))])
        self.assertEqual(events(run, "MISSED", "signal_id", "reason", "bar_id", "interval"),
                         [(REPAIR, signal_id(T11), "RECOVERING", "m54", (T11 - MINUTE, T11))])
        self.assertEqual(events(run, "DECISION", "signal_id", "side"),
                         [(T15, signal_id(T15), "long"), (T21 + 200, signal_id(T21), "short")])
        self.assertEqual(events(run, "TRIGGER", "reason", "reversal_id", "eligible_at"),
                         [(T21, "REVERSAL", signal_id(T21), T21 + 200)])
        settled = D("10030.673737")
        long = (10000, 250, D(".1017"), D("95838.9"), "derived")
        short = (settled, D("250.766843425"), D(".1016"), D("100968.3"), "derived")
        self.assertEqual(events(run, "PRETRADE", "check", "result", "price", "funds", "risk_budget",
                                "quantity", "stop", "stop_source"), [
            (T15, "DECISION", "APPROVED", 98200, *long),
            (T15 + 210, "ELIGIBILITY", "APPROVED", 98190, *long),
            (T21 + 200, "DECISION", "APPROVED", 98600, *short),
            (T21 + 410, "ELIGIBILITY", "APPROVED", 98600, *short),
        ])
        self.assertEqual(events(run, "FILL", "side", "quote_id", "price", "quantity", "fee", "cash"), [
            (T15 + 210, "buy", "in2", 98190, D(".1017"), D("4.9929615"), D("9995.0070385")),
            (T21 + 200, "sell", "out", 98590, D(".1017"), D("5.0133015"), settled),
            (T21 + 410, "sell", "in3", 98600, D(".1016"), D("5.00888"), D("10025.664857")),
        ])
        self.assertEqual(trace(run, "FILL")[1].data["cash"] - 10000, D("30.673737"))
        self.assertEqual((run.status, run.cash, run.position, run.protection, run.pending_exit),
                         ("HEALTHY", D("10025.664857"), D("-.1016"), Levels("100968.3"), None))

    def test_indicator_history_and_availability(self):
        # Candle 10 starts with ten ranges of 200. Each subsequent ATR is
        # (9 * previous ATR + high - low) / 10 here, since each open is the previous close.
        bands = [(None, None, None)] * 9 + [
            ("200", "99400", "100600"), ("290", "99400", "100320"),
            ("381", "97357", "99643"), ("462.9", "97357", "98888.7"),
            ("536.61", "94890.17", "98109.83"), ("712.949", "95011.153", "98109.83"),
            ("761.6541", "96415.0377", "100984.9623"), ("805.48869", "97283.53393", "100984.9623"),
            ("844.939821", "98165.180537", "100984.9623"), ("800.4458389", "98798.6624833", "103601.3375167"),
            ("760.40125501", "98918.79623497", "103481.20376503"),
            ("954.361129509", "98918.79623497", "102713.083388527"),
        ]
        trends = [None] * 9 + [1] + [-1] * 4 + [1] * 6 + [-1]
        observed = []

        def inspect(candles):
            results = supertrend(candles)
            observed.append((candles, results))
            return results

        rows = history(21)
        with patch.object(supertrend_replay, "supertrend", side_effect=inspect):
            run_supertrend_trades("r", CONFIG, 10000, rows, [])
            simulate(*split(rows))
        self.assertEqual(len(observed), 2)
        for repaired, (candles, results) in enumerate(observed):
            for i, (c, r, prices, values, trend) in enumerate(
                    zip(candles, results, PRICES[:21], bands, trends, strict=True), 1):
                with self.subTest(repaired=repaired, candle=i):
                    end = START + i * SPAN
                    at = REPAIR if repaired and i == 11 else end
                    self.assertEqual((c.open, c.high, c.low, c.close), prices)
                    self.assertEqual((c.end, c.available_at, c.volume), (end, at, 5))
                    self.assertEqual((r.end, r.available_at), (end, at if i >= 10 else None))
                    self.assertEqual((r.atr, r.lower, r.upper), tuple(D(v) if v else None for v in values))
                    flip = {11: "short", 15: "long", 21: "short"}.get(i)
                    self.assertEqual((r.trend, r.flip, r.signal), (trend, flip, flip))

    def test_either_direction_missed_then_opposite_entry(self):
        for side, price, other, close in SIDES:
            with self.subTest(side=side):
                rows = flips(side)
                market = entry(1, T + 1000, side, price) + entry(2, U, other, close)
                run = simulate(*split(rows, len(rows) - 8, T + 1000), market)
                self.assertEqual(events(run, "MISSED", "signal_id", "reason"),
                                 [(T + 1000, signal_id(T), "RECOVERING")])
                self.assertEqual(events(run, "DECISION", "side", "signal_id"), [(U, other, signal_id(U))])
                self.assertEqual(events(run, "FILL", "side"), [(U + 210, "buy" if other == "long" else "sell")])

    def test_two_flips_in_one_gap(self):
        for first, second, following, side, price in ((11, 15, 21, "short", 98600), (15, 21, 24, "long", 102300)):
            with self.subTest(side=side):
                a, b, c = (START + n * SPAN for n in (first, second, following))
                # From the third minute of the first flip through the first minute after the second.
                at = b + MINUTE + 1
                rows, recovery = split(history(following), first * 5 - 3, at, (second - first) * 5 + 4)
                run = simulate(rows, recovery, entry(1, c, side, price))
                self.assertEqual(events(run, "MISSED", "signal_id", "reason"),
                                 [(at, signal_id(a), "GAP"), (at, signal_id(b), "GAP")])
                self.assertEqual(events(run, "FILL", "side"), [(c + 210, "buy" if side == "long" else "sell")])

    def test_each_minute_of_the_candle(self):
        for i in range(5):
            with self.subTest(minute=i):
                run = simulate(*split(history(), 50 + i), entry(1, REPAIR, "short", 99000))
                reason = "GAP" if i == 4 else "RECOVERING"
                self.assertEqual(events(run, "MISSED", "signal_id", "reason"), [(REPAIR, signal_id(T11), reason)])
                self.assertEqual((run.status, run.position, run.account.events), ("HEALTHY", 0, ()))

    def test_inclusive_end_and_ordinary_late_minute(self):
        for delay in (-1, 0, 1, 1000):
            at = max(T11, T11 + delay)
            rows, recovery = split(history(), at=T11 + delay)
            market = entry(1, at, "short", 99000)
            for declared in (False, True):
                with self.subTest(delay=delay, declared=declared):
                    if declared:
                        run = simulate(rows, recovery, market)
                        self.assertEqual(events(run, "REPAIRED"), [(T11 + delay,)])
                    else:
                        run = simulate(rows + [(recovery[2].bars[0], T11 + delay)], (), market)
                    missed = declared and delay >= 0
                    self.assertEqual(events(run, "MISSED", "reason"), [(at, "RECOVERING")] if missed else [])
                    self.assertEqual(events(run, "FILL", "side"), [] if missed else [(at + 210, "sell")])

    def test_ended_minutes_must_arrive_by_discovery(self):
        rows, recovery = split(history())
        early = replace(rows[0][0], source_id="partial", start=START - MINUTE)
        market = entry(1, REPAIR, "short", 99000)
        for bar, others in ((rows[-1][0], rows[:-1]), (rows[0][0], rows[1:]), (early, rows)):
            with self.subTest(minute=bar.source_id):
                run = simulate(others + [(bar, REPAIR)], recovery, market)
                self.assertEqual(events(run, "REPAIRED"), [(REPAIR,)])
                self.assertEqual(events(run, "MISSED", "reason"), [(REPAIR, "RECOVERING")])
                self.assertEqual(trace(run, "FILL"), [])
                self.assert_refused_before_run(others + [(bar, REPAIR + 1)], recovery, market)

    def test_history_must_include_latest_completed_minute(self):
        for at, count in ((T11 - 1, 54), (T11, 55), (REPAIR, 55), (T11 + MINUTE, 56)):
            with self.subTest(discovered_at=at):
                rows, recovery = split(history(12)[:count], at=at)
                self.assertEqual(events(simulate(rows, recovery), "REPAIRED"), [(at,)])
                self.assert_refused_before_run(rows[:-1], recovery)

    def test_minute_ending_after_repair_may_arrive_late(self):
        full = history(15)
        full[55] = full[55][0], T15 + 5000
        run = simulate(*split(full), entry(1, T15 + 5000, "long", 98200))
        self.assertEqual(events(run, "REPAIRED"), [(REPAIR,)])
        self.assertEqual(events(run, "MISSED", "signal_id", "reason"),
                         [(REPAIR, signal_id(T11), "RECOVERING")])
        self.assertEqual(events(run, "DECISION", "signal_id"), [(T15 + 5000, signal_id(T15))])
        self.assertEqual(events(run, "FILL", "side"), [(T15 + 5210, "buy")])

    def test_other_contract_and_shorter_deadline(self):
        config = replace(CONFIG, contract="ETH", signal_deadline_ms=137)
        full = [(replace(bar, contract="ETH"), at) for bar, at in history()]
        rows, recovery = split(full, at=T11 - 1)
        signal = f"supertrend:ETH:5m:{T11 - SPAN}"
        for delay in (137, 138):
            with self.subTest(delay=delay):
                at = T11 + delay
                market = [replace(r, contract="ETH") for r in entry(1, at, "short", 99000)]
                run = simulate(rows[:-1] + [(rows[-1][0], at)], recovery, market, config)
                self.assertEqual(events(run, "REPAIRED"), [(T11 - 1,)])
                self.assertEqual(events(run, "MISSED", "signal_id", "reason"),
                                 [] if delay == 137 else [(at, signal, "LATE")])
                self.assertEqual(events(run, "FILL", "signal_id", "side"),
                                 [(at + 210, signal, "sell")] if delay == 137 else [])

    def test_old_marks_and_quotes_do_not_survive(self):
        rows, recovery = split(history(), at=T11 - 1)
        start, end, _ = recovery
        config = replace(CONFIG, quote_age_ms=SPAN + 1000)
        for event, received in ((start.at - 1, start.at - 1), (start.at, start.at),
                                (end.at - 1, end.at - 1), (end.at - 1, T11)):
            mark = Mark("old", "BTC", event, received, 99000)
            bid = Quote("bid", "BTC", "bid", event, received, 99000, 1)
            fresh = entry(1, T11, "short", 99000)
            for market, kind, reason in (([mark, bid], "REJECTED", "NO_MARK"),
                                         ([mark, fresh[2]], "REJECTED", "NO_MARK"),
                                         ([bid, *fresh[:2]], "MISSED", "NO_QUOTE")):
                with self.subTest(event=event, received=received, reason=reason):
                    run = simulate(rows, recovery, market, config)
                    self.assertEqual([r.data["reason"] for r in trace(run, kind)], [reason])
                    self.assertEqual((run.position, trace(run, "FILL")), (0, []))
        for at in (end.at, T11):
            market = [Mark("new", "BTC", at, at, 99000), quote("new-bid", at, "bid", 99000)]
            self.assertEqual(events(simulate(rows, recovery, market, config), "FILL", "side"), [(T11 + 210, "sell")])

    def assert_refused(self, rows, recovery, market=(), error=ResearchError):
        with self.assertRaises(error) as caught:
            run_supertrend_trades("r", CONFIG, 10000, rows, market, recovery=recovery)
        self.assertIs(type(caught.exception), error)

    def assert_refused_before_run(self, rows, recovery, market=()):
        with patch.object(supertrend_replay, "ResearchRun", wraps=supertrend_replay.ResearchRun) as create:
            self.assert_refused(rows, recovery, market)
            create.assert_not_called()

    def test_gap_start_before_signal_or_pending_fill_in_the_same_millisecond(self):
        for side, price, _, _ in SIDES:
            full = flips(side)
            rows, (start, end, repair) = split(full, len(full) - 5, T + MINUTE)
            market = entry(1, T, side, price)
            for delay in (0, 1, 10, 210, 211):
                with self.subTest(side=side, delay=delay):
                    recovery = (replace(start, at=T + delay), end, repair)
                    run = simulate(rows, recovery, market)
                    if delay == 211:
                        position = D(".0989") if side == "long" else D("-.1009")
                        self.assertEqual(events(run, "UNRESOLVED", "reason"), [(T + MINUTE, "PARTIAL")])
                        self.assertEqual((run.status, run.position, events(run, "FILL")),
                                         ("UNRESOLVED", position, [(T + 210,)]))
                        continue
                    self.assertEqual(events(run, "MISSED", "signal_id", "reason"),
                                     [(T + delay, signal_id(T), "GAP" if delay else "RECOVERING")])
                    self.assertEqual((run.status, run.position, trace(run, "FILL")), ("HEALTHY", 0, []))

    def test_pending_exit_freezes_but_closed_account_uses_settled_cash(self):
        for side, price, other, close in SIDES:
            full = flips(side)
            rows, recovery = split(full, len(full) - 4, T + 2 * MINUTE)
            sign, stop, basis = (1, 98500, "bid") if side == "long" else (-1, 101400, "ask")
            for offset in (-1, 0, 1):
                with self.subTest(side=side, offset=offset):
                    trigger = T + MINUTE + offset - 200
                    market = entry(1, T, side, price) + [
                        Settlement("payment", "BTC", T + 500, T + 500, -12),
                        Trade("stop", "BTC", "last", trigger, trigger, stop),
                        quote("out", trigger, basis, stop),
                    ] + entry(2, U, other, close)
                    run = simulate(rows, recovery, market)
                    step, fee = Fraction(1, 10000), Fraction(1, 2000)
                    qty = (10000 // (price * step * (1 + fee))) * step
                    if offset >= 0:
                        self.assertEqual(events(run, "UNRESOLVED", "reason"), [(T + MINUTE, "PENDING_EXIT")])
                        self.assertEqual(events(run, "FILL", "quantity"), [(T + 210, qty)])
                        self.assertEqual((run.status, run.position, run.cash),
                                         ("UNRESOLVED", sign * qty, 10000 - 12 - qty * price * fee))
                        continue
                    cash = 10000 - 12 + qty * (sign * (stop - price) - (price + stop) * fee)
                    size = (cash // (close * step * (1 + fee))) * step
                    self.assertEqual(events(run, "FILL", "quantity"),
                                     [(T + 210, qty), (T + MINUTE - 1, qty), (U + 210, size)])
                    self.assertEqual(events(run, "PRETRADE", "funds", "risk_budget", "quantity")[2],
                                     (U, cash, cash / 40, size))
                    self.assertEqual((run.position, run.cash), (-sign * size, cash - size * close * fee))

    def test_repeats_in_any_order_do_not_change_the_run(self):
        rows, recovery = split(history(), 51, T11 - 1, 2)
        start, end, repair = recovery
        later = replace(repair, discovered_at=REPAIR, bars=repair.bars[::-1])
        market = entry(1, T11, "short", 99000)
        once = simulate(rows, recovery, market)
        self.assertEqual(events(once, "FILL", "side"), [(T11 + 210, "sell")])
        repeated = [later, end, start, replace(repair, bars=repair.bars * 2), *recovery]
        late = [(b, T21) for b, _ in rows] + [(b, T21) for b in repair.bars]
        forming = replace(rows[0][0], source_id="forming", final=False)
        run = simulate([(forming, T21), *late, *rows], repeated, market * 2)
        self.assertEqual(events(run, "REPAIRED", "source_id"), [(T11 - 1, "repair")])
        for record in [*repeated, replace(later, discovered_at=T21), *market]:
            self.assertEqual(run.process(record), "duplicate")
        self.assertEqual((run.clock, snapshot(run)), (once.clock, snapshot(once)))

    def test_repair_includes_minutes_also_delivered_live(self):
        full = history(15)
        rows, (start, end, repair) = split(full)
        bars = tuple(full[i][0] for i in (53, 52, 51))
        recovery = (start, end, replace(repair, bars=bars))
        run = simulate(rows, recovery, entry(1, T15, "long", 98200))
        self.assertEqual(events(run, "REPAIRED", "bar_ids"), [(REPAIR, ("m51", "m52", "m53"))])
        self.assertEqual(events(run, "MISSED", "signal_id"), [(REPAIR, signal_id(T11))])
        self.assertEqual(events(run, "FILL", "side"), [(T15 + 210, "buy")])
        # Both prices fit m52, but each trade contradicts its own extra minute.
        for i, price in ((51, 99000), (53, 100000)):
            with self.subTest(minute=i):
                trade = Trade("trade", "BTC", "last", full[i][0].start, REPAIR + 1, price)
                self.assert_refused_before_run(rows, recovery, [trade])

    def test_protective_stop_after_recovery(self):
        rows, recovery = split(history(15))
        at = T15 + 30000
        market = entry(1, T15, "long", 98200, 98190) + [Trade("stop", "BTC", "last", at, at, "95838.9")]
        bid = quote("out", at + 200, "bid", 95830)
        run = simulate(rows, recovery, market + [bid])
        self.assertEqual(events(run, "TRIGGER", "reason", "trade_id", "eligible_at"), [(at, "STOP", "stop", at + 200)])
        self.assertEqual(events(run, "FILL", "side", "price", "quantity"),
                         [(T15 + 210, "buy", 98190, D(".1017")), (at + 200, "sell", 95830, D(".1017"))])
        self.assertEqual((run.status, run.position, run.cash, run.protection), ("HEALTHY", 0, D("9750.122083"), None))

        # An undersized exit quote freezes the run before it is returned.
        small = replace(bid, size=".01")
        later = Mark("later", "BTC", at + 201, at + 201, 95830)
        frozen = run_supertrend_trades("r", CONFIG, 10000, rows, market + [small, later], recovery=recovery)
        self.assertEqual((frozen.status, frozen.position), ("UNRESOLVED", D(".1017")))
        self.assertEqual(events(frozen, "UNRESOLVED", "reason"), [(at + 200, "SIZE")])

    def test_missing_second_and_conflicting_records(self):
        rows, recovery = split(history())
        for i, record in enumerate(recovery):
            with self.subTest(kind=type(record)):
                self.assert_refused(rows, recovery[:i] + recovery[i + 1:])
                other = (replace(record, bars=(rows[51][0], *record.bars)) if i == 2
                         else replace(record, at=record.at + 1))
                self.assert_refused(rows, (*recovery, replace(other, source_id="second")))
                self.assert_refused(rows, (*recovery, other), error=ConflictError)
                for bad in (replace(record, contract="ETH"), replace(record, source_id="supertrend:x")):
                    self.assert_refused(rows, (*recovery[:i], bad, *recovery[i + 1:]))
                for shared in ("m0", "m52", "mark", recovery[i - 1].source_id):
                    bad = replace(record, source_id=shared)
                    self.assert_refused(rows, (*recovery[:i], bad, *recovery[i + 1:]),
                                        [Mark("mark", "BTC", T11, T11, 99000)], ConflictError)

    def test_invalid_history_and_repair(self):
        rows, (start, end, repair) = split(history())
        bar, = repair.bars
        gap = (start, end, repair)
        self.assert_refused(rows[:1] + rows[2:], gap)
        self.assert_refused(rows, (replace(start, at=start.at - 1), end, repair))
        self.assert_refused(rows, (start, replace(end, at=REPAIR + 1), repair))
        self.assert_refused(rows, (start, end, replace(repair, discovered_at=bar.end - 1)))
        self.assert_refused(rows + [(replace(bar, source_id="other", low=98000), bar.end)], gap, error=ConflictError)
        for bars in ((), (rows[50][0], bar), (replace(bar, final=False),), (replace(bar, contract="ETH"),),
                     (replace(bar, basis="mark"),), (replace(bar, source_id="supertrend:bar"),)):
            with self.subTest(bars=bars):
                complete = rows + [(replace(bar, source_id="ordinary"), bar.end)]
                self.assert_refused(complete, (start, end, replace(repair, bars=bars)))
        for shared in ("m0", "end", "mark"):
            batch = replace(repair, bars=(replace(bar, source_id=shared),))
            self.assert_refused(rows, (start, end, batch), [Mark("mark", "BTC", T11, T11, 99000)], ConflictError)

    def test_trade_outside_the_repaired_minute(self):
        rows, recovery = split(history())
        event = recovery[0].at
        for received in (event, REPAIR - 1, REPAIR, REPAIR + 1):
            with self.subTest(received=received):
                trade = Trade("trade", "BTC", "last", event, received, 98899)
                self.assert_refused_before_run(rows, recovery, [trade])
                run = simulate(rows, recovery, [replace(trade, price=98900)])
                self.assertEqual(run.status, "HEALTHY")

    def test_trades_on_either_side_of_a_gap_inside_one_minute(self):
        rows, (start, end, repair) = split(history(15))
        minute = start.at
        gap = (replace(start, at=minute + 20000), replace(end, at=minute + 40000), repair)
        market = entry(1, T15, "long", 98200, 98190)
        before, after = minute + 10000, minute + 50000
        for event, received in ((before, before), (before, minute + 30000), (before, REPAIR + 1),
                                (after, after), (after, REPAIR), (after, REPAIR + 1)):
            for price in (98000, 98900, 100000, 100001):
                with self.subTest(event=event, received=received, price=price):
                    records = [*market, Trade("trade", "BTC", "last", event, received, price)]
                    if price in (98000, 100001):
                        self.assert_refused_before_run(rows, gap, records)
                    else:
                        run = simulate(rows, gap, records)
                        self.assertEqual(events(run, "FILL", "side"), [(T15 + 210, "buy")])
        # Only the event time identifies the minute, even for a receipt inside the gap.
        neighbors = [Trade("prior", "BTC", "last", minute - 1, minute + 30000, 98000),
                     Trade("next", "BTC", "last", minute + MINUTE, REPAIR + 1, 100001)]
        run = simulate(rows, gap, market + neighbors)
        self.assertEqual(events(run, "FILL", "side"), [(T15 + 210, "buy")])

    def test_wrong_containers_and_damaged_records(self):
        rows, recovery = split(history())
        for bad in (None, {}, "", iter(recovery), (*recovery, rows[0][0]), (*recovery, object()),
                    (*recovery, Mark("mark", "BTC", T11, T11, 99000)), (*recovery, object.__new__(Backfill))):
            with self.subTest(container=type(bad)):
                self.assert_refused(rows, bad)
        for index, field, value in ((0, "at", True), (1, "contract", 1), (2, "bars", []),
                                    (2, "bars", (object(),)), (2, "discovered_at", 1.5),
                                    (3, "low", "98900"), (3, "volume", 1), (3, "final", 1)):
            for delete in (False, True):
                with self.subTest(index=index, field=field, delete=delete):
                    copies = [replace(record) for record in recovery]
                    record = copies[index] if index < 3 else copies[2].bars[0]
                    if delete:
                        object.__delattr__(record, field)
                    else:
                        object.__setattr__(record, field, value)
                    self.assert_refused(rows, copies)

    def test_empty_recovery_and_separate_market(self):
        rows = history()
        market = entry(1, T11, "short", 99000)
        ordinary = run_supertrend_trades("r", CONFIG, 10000, rows, market)
        ordinary.advance(T11 + 1210)
        for empty in ([], ()):
            self.assertEqual(snapshot(simulate(rows, empty, market)), snapshot(ordinary))
        missing, recovery = split(rows)
        for record in recovery:
            self.assert_refused(rows, (), [record])
            self.assert_refused(missing, recovery, [record])
