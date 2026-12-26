"""Synthetic 4h histories and independent Hull Suite expectations."""

import unittest
from calendar import timegm
from dataclasses import FrozenInstanceError, astuple, replace
from decimal import ROUND_UP, Decimal as D, Inexact, Rounded, localcontext
from fractions import Fraction
from functools import partial
from unittest.mock import patch

from btclab.candles import Candle, aggregate
from btclab.hull import HullSuite, hull_suite
from btclab.indicators import Reading, hma
from btclab.research.records import MINUTE, MinuteBar, ResearchError


SPAN = 240 * MINUTE
START = timegm((2020, 1, 1, 0, 0, 0)) * 1000
RISING = [100 + 3 * i for i in range(65)]
FALLING = [400 - 3 * i for i in range(65)]
IRREGULAR = [101, 118, 97, 93, 88, 102, 105, 126, 117] * 8
UP = [
    (276, None, None, None), (279, None, None, None),
    (282, 276, "above", "buy"), (285, 279, "above", "buy"), (288, 282, "above", "buy"),
]
DOWN = [
    (224, None, None, None), (221, None, None, None),
    (218, 224, "below", "sell"), (215, 221, "below", "sell"), (212, 218, "below", "sell"),
]


def candles(closes, start=START):
    bars = []
    for i, close in enumerate(closes, 1):
        end = start + i * SPAN
        bars.append(Candle("BTC", "last", "4h", end - SPAN, end, end, *([D(close)] * 4), None))
    return bars


def expected(bars, rows, times=None):
    ready = bars[60:]
    if times is None:
        times = [b.end for b in ready]
    result = [HullSuite(b.end, None, None, None, None, None) for b in bars[:60]]
    for bar, at, row in zip(ready, times, rows, strict=True):
        value, earlier, comparison, signal = row
        result.append(HullSuite(bar.end, at, D(value), None if earlier is None else D(earlier),
                                comparison, signal))
    return tuple(result)


def exact_rows(closes):
    def weighted(values):
        total = sum(i * v for i, v in enumerate(values, 1))
        return Fraction(total, sum(range(1, len(values) + 1)))

    differences = [2 * weighted(closes[n - 27:n]) - weighted(closes[n - 55:n])
                   for n in range(55, len(closes) + 1)]
    values = [weighted(differences[n - 7:n]) for n in range(7, len(differences) + 1)]
    with localcontext() as context:
        context.prec = 50
        rounded = [D(v.numerator) / D(v.denominator) for v in values]
    rows = [(v, None, None, None) for v in rounded[:2]]
    for i, delta in enumerate((v - old for v, old in zip(values[2:], values)), 2):
        if delta == 0:
            pair = "equal", None
        else:
            pair = ("above", "buy") if delta > 0 else ("below", "sell")
        rows.append((rounded[i], rounded[i - 2], *pair))
    return rows


class HullSuiteTests(unittest.TestCase):
    def test_example(self):
        bars = candles([100] * 67)
        readings = [Reading(b.end, None, None) for b in bars[:60]]
        values = (100, 99, 101, 100, 101, 99, 100)
        readings.extend(Reading(b.end, D(v), b.end) for b, v in zip(bars[60:], values, strict=True))
        rows = [
            (100, None, None, None), (99, None, None, None),
            (101, 100, "above", "buy"), (100, 99, "above", "buy"), (101, 101, "equal", None),
            (99, 100, "below", "sell"), (100, 101, "below", "sell"),
        ]
        with patch("btclab.hull.hma", return_value=tuple(readings)):
            self.assertEqual(hull_suite(bars), expected(bars, rows))

    def test_warmup_and_first_comparison(self):
        for n in (0, 1, 60, 61, 62, 63):
            with self.subTest(length=n):
                bars = candles(RISING[:n])
                self.assertEqual(hull_suite(bars), expected(bars, UP[:max(0, n - 60)]))

    def test_repeats_equality_and_sell_without_prior_buy(self):
        flat = [(100, None, None, None)] * 2 + [(100, 100, "equal", None)] * 3
        for closes, rows in ((RISING, UP), (FALLING, DOWN), ([100] * 65, flat)):
            with self.subTest(first=closes[:2]):
                bars = candles(closes)
                result = hull_suite(bars)
                self.assertEqual(result, expected(bars, rows))
                for record in result:
                    self.assertNotIn("short", astuple(record))

    def test_irregular_closes_only(self):
        bars = candles(IRREGULAR)
        want = expected(bars, exact_rows(IRREGULAR))
        self.assertEqual({r.signal for r in want}, {None, "buy", "sell"})
        self.assertEqual(hull_suite(bars), want)
        varied = [replace(b, open=b.close + 1, high=b.close + 2 + i, low=b.close - 3,
                          volume="ignored") for i, b in enumerate(bars)]
        self.assertEqual(hull_suite(varied), want)

    def test_window_uses_open_time_for_both_signals(self):
        for date, inside in (((2015, 12, 31, 20), False), ((2016, 1, 1, 0), True),
                             ((2030, 12, 30, 0), True), ((2030, 12, 30, 4), False)):
            for closes, rows in ((RISING, UP), (FALLING, DOWN)):
                with self.subTest(date=date, signal=rows[2][-1]):
                    start = timegm((*date, 0, 0)) * 1000 - 62 * SPAN
                    bars = candles(closes[:63], start)
                    want = expected(bars, rows[:3])
                    if not inside:
                        want = want[:-1] + (replace(want[-1], signal=None),)
                    self.assertEqual(hull_suite(bars), want)

    def test_late_arrivals_in_either_or_both_readings(self):
        original = candles(RISING)
        a, b, c, d, e = (bar.end for bar in original[60:])
        late = e + 2
        for numbers, times in (
            ((1,), (late, b, late, d, e)),
            ((2,), (late, late, late, late, e)),
            ((32,), (late,) * 5),
            ((65,), (a, b, c, d, late)),
            ((1, 63), (late, b, late, late - 1, late - 1)),
        ):
            with self.subTest(numbers=numbers):
                bars = original.copy()
                for offset, n in enumerate(numbers):
                    bars[n - 1] = replace(bars[n - 1], available_at=late - offset)
                if numbers == (2,):
                    # HMA 63 and 64 are on time but their signals wait for candle 2.
                    # Both HMA and signal are on time on bar 65.
                    self.assertEqual(hma(bars)[62:], (Reading(c, D(282), c), Reading(d, D(285), d),
                                                      Reading(e, D(288), e)))
                self.assertEqual(hull_suite(bars), expected(original, UP, times))

    def test_missing_minute_and_late_restoration_of_candle_two(self):
        rows = []
        for b in candles(RISING):
            for t in range(b.start, b.end, MINUTE):
                minute = MinuteBar(str(t), "BTC", "last", t, b.open, b.high, b.low, b.close, final=True)
                rows.append((minute, minute.end))
        build = partial(aggregate, contract="BTC", basis="last", timeframe="4h")
        complete = build(rows)
        self.assertEqual(hull_suite(complete), expected(complete, UP))
        missing, _ = rows.pop(240 + 17)
        with self.assertRaises(ResearchError):
            hull_suite(build(rows))
        late = complete[-1].end + 1
        repaired = build(rows + [(missing, late)])
        self.assertEqual(hull_suite(repaired), expected(complete, UP, [late] * 4 + [complete[-1].end]))

    def test_every_prefix_and_later_start_with_extreme_and_late_candles(self):
        closes = IRREGULAR + [1_000_000, 1, 200]
        bars = candles(closes)
        late = bars[-1].end + 1
        bars[-3] = replace(bars[-3], available_at=late)
        want = expected(bars, exact_rows(closes), [b.end for b in bars[60:-3]] + [late] * 3)
        for n in range(len(bars) + 1):
            with self.subTest(length=n):
                self.assertEqual(hull_suite(tuple(bars[:n])), want[:n])
        self.assertEqual(hull_suite(bars[4:])[62:], want[66:])

    def test_refused_batches(self):
        a, b, c = candles(RISING[:3])
        end = a.start + 60 * MINUTE
        for batch in (
            [replace(a, timeframe="1h", end=end, available_at=end)], [replace(a, basis="mark")],
            [a, replace(b, contract="other")], [a, replace(b, basis="mark")],
            [a, c], [a, a], [c, b, a], [replace(a, available_at=a.end - 1)],
            [replace(a, close=D(101))], [replace(a, low=99)], [object.__new__(Candle)],
            [None], None, {}, iter([a]),
        ):
            with self.subTest(batch=type(batch)), self.assertRaises(ResearchError):
                hull_suite(batch)

    def test_caller_context_and_immutable_records(self):
        bars = candles(IRREGULAR)
        original = [replace(b) for b in bars]
        want = expected(original, exact_rows(IRREGULAR))
        with localcontext() as context:
            context.prec, context.Emin, context.Emax = 2, -2, 2
            context.rounding = ROUND_UP
            context.traps[Inexact] = context.traps[Rounded] = True
            result = hull_suite(bars)
            self.assertEqual(context.prec, 2)
        self.assertEqual(result, want)
        self.assertEqual(bars, original)
        with self.assertRaises(FrozenInstanceError):
            result[-1].signal = None
