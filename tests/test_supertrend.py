"""Synthetic 5m histories and independent SuperTrend expectations."""

import unittest
from calendar import timegm
from dataclasses import FrozenInstanceError, replace
from decimal import ROUND_UP, Decimal as D, Inexact, Rounded, localcontext
from functools import partial

from btclab.candles import Candle, aggregate
from btclab.research.records import MINUTE, MinuteBar, ResearchError
from btclab.supertrend import SuperTrend, supertrend


SPAN = 5 * MINUTE
START = timegm((2020, 1, 1, 0, 0, 0)) * 1000
FLAT = (100, 100, 100, 100)
EXAMPLE = [(100, 101, 99, 100)] * 10 + [
    (100, 100, 94, 94), (94, 95, 93, 93), (93, 103, 93, 102), (102, 103, 101, 102),
]
VALUES = [
    (2, 94, 106, 1, None),
    ("2.4", 94, "104.2", 1, None),
    ("2.36", "86.92", "101.08", -1, "short"),
    ("3.124", "88.628", "101.08", 1, "long"),
    ("3.0116", "92.9652", "111.0348", 1, None),
]


def candles(prices, start=START):
    bars = []
    for i, row in enumerate(prices, 1):
        end = start + i * SPAN
        bars.append(Candle("BTC", "last", "5m", end - SPAN, end, end, *map(D, row), None))
    return bars


def expected(bars, rows=(), times=None):
    if times is None:
        times = [b.end for b in bars]
    result = [SuperTrend(b.end, None, None, None, None, None, None, None) for b in bars[:9]]
    for bar, at, row in zip(bars[9:], times[9:], rows, strict=True):
        value, lower, upper, trend, flip = row
        result.append(SuperTrend(bar.end, at, D(value), D(lower), D(upper), trend, flip, flip))
    return tuple(result)


class SuperTrendTests(unittest.TestCase):
    def test_example(self):
        bars = candles(EXAMPLE)
        self.assertEqual(supertrend(bars), expected(bars, VALUES))

    def test_warmup_and_first_raw_band_fallback(self):
        for n in (0, 1, 9):
            bars = candles([FLAT] * n)
            self.assertEqual(supertrend(bars), expected(bars))
        for close, trend, flip in ((110, 1, None), (102, 1, None), (100, -1, "short")):
            with self.subTest(close=close):
                bars = candles([FLAT] * 9 + [(100, 110, 100, close)])
                self.assertEqual(supertrend(bars), expected(bars, [(1, 102, 108, trend, flip)]))

    def test_strict_reversals_and_band_resets_in_both_directions(self):
        # One unit in the 34th significant digit moves the flip one bar earlier.
        # On equality the next close crosses the old band but stays inside the new one.
        for low, high, early in ((94, "101.35", False),
                                 ("93." + "9" * 32, "101.35" + "0" * 28 + "1", True)):
            with self.subTest(low=low, high=high):
                bars = candles(EXAMPLE[:10] + [
                    (100, 100, 93, low), (93, 95, 93, 93),
                    (93, 102, 93, high), (102, 103, 101, 102),
                ])
                rows = VALUES[:1] + [
                    ("2.5", 94, 104, -1 if early else 1, "short" if early else None),
                    ("2.45", "86.65", "101.35", -1, None if early else "short"),
                    ("3.105", "88.185", "101.35", 1 if early else -1, "long" if early else None),
                    ("2.9945", "93.0165", "110.9835", 1, None if early else "long"),
                ]
                self.assertEqual(supertrend(bars), expected(bars, rows))

    def test_flip_before_window_then_steady_trend_and_consecutive_flips(self):
        first = timegm((2018, 9, 1, 0, 0, 0)) * 1000
        prices = [FLAT] * 9 + [(100, 110, 100, 100)] + [(100, 101, 100, 100)] * 100
        bars = candles(prices + [(100, 110, 100, 110), (110, 110, 90, 90), (90, 120, 90, 120)],
                       first - 10 * SPAN)
        rows = [(1, 102, 108, -1, "short")] + [(1, "97.5", "103.5", -1, None)] * 100 + [
            ("1.9", "99.3", "103.5", 1, "long"),
            ("3.71", "99.3", "111.13", -1, "short"),
            ("6.339", "85.983", "111.13", 1, "long"),
        ]
        want = list(expected(bars, rows))
        want[9] = replace(want[9], signal=None)
        self.assertEqual(supertrend(bars), tuple(want))

    def test_window_uses_open_time_for_both_flips(self):
        # Bar 12 opens at the given UTC time and bar 13 opens five minutes later.
        for date, short, long in (
            ((2018, 8, 31, 23, 50), None, None),
            ((2018, 8, 31, 23, 55), None, "long"),
            ((2018, 9, 1, 0, 0), "short", "long"),
            ((9999, 1, 1, 23, 50), "short", "long"),
            ((9999, 1, 1, 23, 55), "short", None),
            ((9999, 1, 2, 0, 0), None, None),
        ):
            with self.subTest(date=date):
                bars = candles(EXAMPLE, timegm((*date, 0)) * 1000 - 11 * SPAN)
                want = list(expected(bars, VALUES))
                want[11] = replace(want[11], signal=short)
                want[12] = replace(want[12], signal=long)
                self.assertEqual(supertrend(bars), tuple(want))

    def test_late_warmup_middle_flip_and_older_arrival_dominating(self):
        for indices in ((1,), (10,), (11,), (12,), (1, 11)):
            with self.subTest(indices=indices):
                bars = candles(EXAMPLE)
                late = bars[-1].end - 1
                for order, i in enumerate(indices):
                    bars[i] = replace(bars[i], available_at=late - order * SPAN)
                times = [b.end for b in bars]
                times[indices[0]:13] = [late] * (13 - indices[0])
                self.assertEqual(supertrend(bars), expected(bars, VALUES, times))

    def test_missing_minute_and_late_repair_of_flip_candle(self):
        rows = []
        for candle in candles(EXAMPLE):
            for t in range(candle.start, candle.end, MINUTE):
                bar = MinuteBar(str(t), "BTC", "last", t, candle.open, candle.high,
                                candle.low, candle.close, final=True)
                rows.append((bar, bar.end))
        build = partial(aggregate, contract="BTC", basis="last", timeframe="5m")
        complete = build(rows)
        self.assertEqual(supertrend(complete), expected(complete, VALUES))
        missing, _ = rows.pop(11 * 5 + 2)
        incomplete = build(rows)
        with self.assertRaises(ResearchError):
            supertrend(incomplete)
        late = complete[-1].end + 1
        repaired = build(rows + [(missing, late)])
        times = [b.end for b in complete[:11]] + [late] * 3
        self.assertEqual(supertrend(repaired), expected(complete, VALUES, times))

    def test_every_prefix_before_extreme_and_late_candles(self):
        bars = candles(EXAMPLE + [(102, 1_000_102, 102, 102), (2, 2, 2, 2)])
        bars[-2] = replace(bars[-2], available_at=bars[-1].end + 1)
        times = [b.end for b in bars[:-2]] + [bars[-2].available_at] * 2
        # The spike lifts the lower band above 102. Only the next bar tests that band.
        want = expected(bars, VALUES + [
            ("100002.71044", "200093.86868", "111.0348", 1, None),
            ("90012.439396", "-270035.318188", "111.0348", -1, "short"),
        ], times)
        for n in range(len(bars) + 1):
            with self.subTest(length=n):
                self.assertEqual(supertrend(tuple(bars[:n])), want[:n])

    def test_refused_batches(self):
        a, b, c = candles(EXAMPLE[:3])
        end = a.start + 3 * SPAN
        for batch in (
            [replace(a, timeframe="15m", end=end, available_at=end)], [replace(a, basis="mark")],
            [a, replace(b, contract="other")], [a, replace(b, basis="mark")],
            [a, c], [a, a], [c, b, a], [replace(a, available_at=a.end - 1)],
            [replace(a, close=D(102))], [replace(a, low=99)], [object.__new__(Candle)],
            [None], None, {}, iter([a]),
        ):
            with self.subTest(batch=type(batch)), self.assertRaises(ResearchError):
                supertrend(batch)

    def test_exact_bands_despite_caller_context_and_immutable_records(self):
        high, low = D("1e18"), D("1.000000000000001e-18")
        bars = candles([(high,) * 4] * 9 + [(high, high, low, low)])
        original = [replace(b) for b in bars]
        # The last 1 in low rounds away in ATR(10), but contributes 5e-34 to both bands.
        with localcontext() as context:
            context.prec = 60
            value = D("1e17") - D("1e-19")
            lower = D("2e17") + D("8e-19") + D("5e-34")
            upper = D("8e17") + D("2e-19") + D("5e-34")
        with localcontext() as context:
            context.prec, context.Emin, context.Emax = 2, -2, 2
            context.rounding = ROUND_UP
            context.traps[Inexact] = context.traps[Rounded] = True
            result = supertrend(bars)
            example = candles(EXAMPLE)
            self.assertEqual(supertrend(example), expected(example, VALUES))
            self.assertEqual(context.prec, 2)
        self.assertEqual(bars, original)
        self.assertEqual(result, expected(original, [(value, lower, upper, -1, "short")]))
        with self.assertRaises(FrozenInstanceError):
            result[-1].signal = None
