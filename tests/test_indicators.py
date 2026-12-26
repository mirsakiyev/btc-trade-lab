"""Synthetic candle histories and independent indicator expectations."""

import unittest
from collections import Counter
from dataclasses import FrozenInstanceError, replace
from decimal import ROUND_HALF_EVEN, ROUND_UP, Context, Decimal as D, Inexact, Rounded, localcontext
from fractions import Fraction
from functools import partial
from unittest.mock import patch

from btclab.candles import Candle, aggregate
from btclab.indicators import Reading, atr, hma, true_range, wma
from btclab.research.records import MinuteBar, ResearchError


SPAN = 300_000
WMA4 = partial(wma, length=4)
FUNCTIONS = (true_range, atr, WMA4, hma)


def candles(closes, frame="5m", span=SPAN):
    bars = []
    for i, price in enumerate(map(D, closes), 1):
        end = i * span
        bars.append(Candle("BTC", "last", frame, end - span, end, end, price, price, price, price, None))
    return bars


def readings(bars, values, times=None):
    if times is None:
        times = [b.end for b in bars]
    return tuple(Reading(b.end, value, None if value is None else at)
                 for b, value, at in zip(bars, values, times, strict=True))


def rounded(value, digits=50):
    with localcontext(Context(prec=digits, rounding=ROUND_HALF_EVEN)):
        return D(value.numerator) / D(value.denominator)


def hull(closes):
    def average(window):
        weights = range(1, len(window) + 1)
        return sum(w * Fraction(p) for w, p in zip(weights, window)) / sum(weights)

    differences = [2 * average(closes[i - 27:i]) - average(closes[i - 55:i])
                   for i in range(len(closes) - 6, len(closes) + 1)]
    return rounded(average(differences))


class IndicatorTests(unittest.TestCase):
    def refused(self, batch):
        for function in FUNCTIONS:
            with self.subTest(function=function):
                with self.assertRaises(ResearchError) as caught:
                    function(batch)
                self.assertIs(type(caught.exception), ResearchError)

    def test_true_ranges_seed_and_smoothing(self):
        bars = [replace(bar, high=D(100 + i)) for i, bar in enumerate(candles([100] * 12), 1)]
        self.assertEqual(true_range(bars), readings(bars, map(D, range(1, 13))))
        self.assertEqual(atr(bars), readings(bars, [None] * 9 + list(map(D, ("5.5", "6.05", "6.645")))))

    def test_jumps_up_and_down_in_seed_and_after_it(self):
        bars = [replace(b, open=b.close - 1, low=b.close - 1, high=b.close + 1)
                for b in candles([100, 110, 90] + [90] * 7 + [100, 80])]
        ranges = [2, 11, 21] + [2] * 7 + [11, 21]
        self.assertEqual(true_range(bars), readings(bars, map(D, ranges)))
        self.assertEqual(atr(bars), readings(bars, [None] * 9 + list(map(D, ("4.8", "5.42", "6.978")))))

    def test_wma_weights_and_lengths(self):
        bars = [replace(b, open=D(3), low=D(1), high=D(10)) for b in candles([1, 4, 7, 1, 9])]
        for length, values in ((1, [b.close for b in bars]), (6, [None] * 5),
                               (3, [None, None, D(5), D("3.5"), D(6)])):
            with self.subTest(length=length):
                self.assertEqual(wma(bars, length), readings(bars, values))

    def test_hull_first_two_bar_comparison(self):
        bars = candles(range(100, 289, 3))
        self.assertEqual(hma(bars), readings(bars, [None] * 60 + [D(276), D(279), D(282)]))

    def test_hull_exact_rational_windows_and_equal_results(self):
        # On the first two bars of output the oldest two prices have combined
        # weights proportional to (1, 4) and (0, 1). Both changes total +1.
        equal = [97, 101] + [100] * 60
        for closes in (equal, [(i * i * 37 + 13 * i) % 191 + 1 for i in range(76)]):
            bars = [replace(b, open=D(50), low=D(1), high=D(200)) for b in candles(closes)]
            expected = [None] * 60 + [hull(closes[:i]) for i in range(61, len(bars) + 1)]
            result = hma(bars)
            self.assertEqual(result, readings(bars, expected))
            if closes is equal:
                self.assertEqual(result[60].value, result[61].value)

    def test_missing_minute_and_late_repair_inside_seed_and_mid_history(self):
        rows = []
        for i in range(130 * 5):
            price = 100 + 3 * (i // 5)
            bar = MinuteBar(str(i), "BTC", "last", i * 60_000, price, price, price - 3, price, final=True)
            rows.append((bar, bar.end))
        build = partial(aggregate, contract="BTC", basis="last", timeframe="5m")
        complete, late = build(rows), 200 * SPAN
        for index in (4, 64):
            missing = 5 * index + 2
            rest = rows[:missing] + rows[missing + 1:]
            self.refused(build(rest))
            repaired = build(rest + [(rows[missing][0], late)])
            for function, warmup, window, values in (
                (true_range, 0, 2, [D(3)] * 130), (atr, 9, 130, [D(3)] * 130),
                (WMA4, 3, 4, [b.close - 3 for b in complete]),
                (hma, 60, 61, [b.close - 4 for b in complete]),
            ):
                with self.subTest(index=index, function=function):
                    values[:warmup] = [None] * warmup
                    times = [late if index <= i < index + window else b.end for i, b in enumerate(complete)]
                    self.assertEqual(function(complete), readings(complete, values))
                    self.assertEqual(function(repaired), readings(complete, values, times))

    def test_older_late_candle_dominates_until_it_leaves_each_window(self):
        bars = candles([100] * 64)
        later, earlier = 90 * SPAN, 80 * SPAN
        bars[1] = replace(bars[1], available_at=later)
        bars[2] = replace(bars[2], available_at=earlier)
        for function, warmup, value, start, delays in (
            (true_range, 0, D(0), 1, [later, later, earlier]),
            (atr, 9, D(0), 9, [later] * 55),
            (WMA4, 3, D(100), 3, [later, later, earlier]),
            (hma, 60, D(100), 60, [later, later, earlier]),
        ):
            times = [b.end for b in bars]
            times[start:start + len(delays)] = delays
            values = [None] * warmup + [value] * (64 - warmup)
            self.assertEqual(function(bars), readings(bars, values, times))

    def test_every_prefix_is_unchanged_by_future_extremes_and_late_candles(self):
        bars = candles([100 + i * i % 71 for i in range(64)] + ["9e18", "1e-18"])
        for i in (7, 64, 65):
            bars[i] = replace(bars[i], available_at=(150 + i) * SPAN)
        for function in FUNCTIONS:
            full = function(bars)
            for n in range(len(bars) + 1):
                with self.subTest(function=function, length=n):
                    self.assertEqual(function(tuple(bars[:n])), full[:n])

    def test_precision_exact_range_rounded_atr_state_and_unbounded_hull(self):
        large = D("9876543210987654321.123456789012345")
        small = D("1.234567890123456789012345678901234e-18")
        bars = candles([large] + [small] * 62)
        spread = Fraction(large) - Fraction(small)
        averages = [None] * 9 + [rounded(spread / 10)]
        while len(averages) < len(bars):
            averages.append(rounded(Fraction(averages[-1]) * 9 / 10))
        ranges = [D(0), rounded(spread, 80)] + [D(0)] * 61
        hulls = [None] * 60 + [rounded(Fraction(small) - spread / (1540 * 28)), small, small]
        weighted = [None, rounded(Fraction(small) + spread / 3)] + [small] * 61
        with localcontext() as context:
            context.prec, context.Emin, context.Emax = 2, -2, 2
            context.rounding = ROUND_UP
            context.traps[Inexact] = context.traps[Rounded] = True
            self.assertEqual(true_range(bars), readings(bars, ranges))
            self.assertEqual(atr(bars), readings(bars, averages))
            self.assertEqual(wma(bars, 2), readings(bars, weighted))
            self.assertEqual(hma(bars), readings(bars, hulls))
            self.assertEqual(context.prec, 2)

    def test_wma_fifty_digits_and_half_even(self):
        for prices, value in (([1, 2], "1." + "6" * 48 + "7"),
                              (["3e18", "1.500000000000075e-18"], "1000000000000000000." + "0" * 17 + "1")):
            bars = candles(prices)
            self.assertEqual(wma(bars, 2), readings(bars, [None, D(value)]))

    def test_aggregated_prices_with_over_a_million_trailing_zeros(self):
        # The oldest close changes the first HMA by -(43121 - 1) / (1540 * 28).
        for function, minute, price, values in (
            (atr, 0, "1", [None] * 9 + [D(0)]),
            (hma, 4, "43121", [None] * 60 + [D(0)]),
            (WMA4, 4, "43121", [None] * 3 + [D(4313), D(1)]),
        ):
            with self.subTest(function=function):
                extended = D(price + "." + "0" * 1_000_049)
                rows = []
                for i in range(5 * len(values)):
                    p = extended if i == minute else D(1)
                    bar = MinuteBar(str(i), "BTC", "last", i * 60_000, p, p, p, p, final=True)
                    rows.append((bar, bar.end))
                bars = aggregate(rows, contract="BTC", basis="last", timeframe="5m")
                self.assertEqual(function(bars), readings(bars, values))

    def test_atr_decay_below_ledger_exponent_limit_and_recovery(self):
        ranges = [D("1e-999999")] * 10 + [D(0)] * 24 + [D(10)]
        bars = candles([1] * len(ranges))
        # After n flat bars the seed is scaled by 9**n / 10**n exactly.
        # The final range contributes 1 and the tiny remainder rounds away.
        decay = [D(f"{9 ** n}e-{999999 + n}") for n in range(25)]
        with patch("btclab.indicators.true_range", return_value=readings(bars, ranges)):
            self.assertEqual(atr(bars), readings(bars, [None] * 9 + decay + [D(1)]))

    def test_all_timeframes_empty_batches_immutable_readings_and_unchanged_inputs(self):
        for function in FUNCTIONS:
            self.assertEqual(function([]), ())
            self.assertEqual(function(()), ())
            for frame, minutes in (("5m", 5), ("15m", 15), ("30m", 30), ("1h", 60),
                                   ("4h", 240), ("1d", 1440)):
                bars = candles([100] * 61, frame, minutes * 60_000)
                original = [replace(b) for b in bars]
                result = function(bars)
                self.assertEqual(bars, original)
                self.assertIs(type(result), tuple)
                self.assertIs(type(result[-1].value), D)
                end = bars[-1].end
                value = D(0) if function in (atr, true_range) else D(100)
                self.assertEqual(result[-1], Reading(end, value, end))
                with self.assertRaises(FrozenInstanceError):
                    result[-1].available_at = 0

    def test_fields_read_once_and_volume_ignored(self):
        bars = candles([100] * 61)
        bars[0] = replace(bars[0], volume=D("9" * 80))
        object.__delattr__(bars[1], "volume")
        expected = Counter((id(b), field) for b in bars for field in vars(b) if field != "volume")

        def read(bar, field):
            counts[id(bar), field] += 1
            return object.__getattribute__(bar, field)

        for function in FUNCTIONS:
            counts = Counter()
            with patch.object(Candle, "__getattribute__", read):
                result = function(bars)
            self.assertEqual(counts, expected)
            self.assertEqual(len(result), len(bars))

    def test_mixed_series_duplicates_wrong_order_and_gaps(self):
        a, b, c = candles([100, 101, 102])
        other_frame = candles([1, 2], "15m", 3 * SPAN)[1]
        for batch in ([a, replace(b, contract="other")], [a, replace(b, basis="mark")],
                      [a, b, c, other_frame], [a, a], [a, replace(a, high=D(101))],
                      [c, b, a], [a, c, b], [a, c]):
            self.refused(batch)

    def test_malformed_or_incomplete_candles_even_in_warmup(self):
        class Text(str):
            pass

        class Time(int):
            pass

        class Price(D):
            pass

        bar = candles([100])[0]
        self.refused([object.__new__(Candle)])
        self.refused([replace(bar, start=60_000, end=360_000, available_at=360_000)])
        for field, bad_values in (
            ("contract", ("", None, Text("BTC"))), ("basis", (" ", [], Text("last"))),
            ("timeframe", ("1m", "5M", [], Text("5m"))),
            ("start", (False, 0.0, Time(0), 1)), ("end", (SPAN - 1, float(SPAN), Time(SPAN))),
            ("available_at", (SPAN - 1, True, float(SPAN), Time(SPAN))),
            ("open", (D(99), "100", 100, Price(100))),
            ("high", (D(99), D("Infinity"), D("1e19"), D("1" * 19 + "." + "2" * 16), 100.0)),
            ("low", (D(0), D(-1), D("1e-19"), D(101), True, None)),
            ("close", (D(101), D("NaN"), D("sNaN"), "100", 100, Price(100))),
        ):
            incomplete = replace(bar)
            object.__delattr__(incomplete, field)
            self.refused([incomplete])
            for value in bad_values:
                with self.subTest(field=field, value=value):
                    damaged = replace(bar)
                    object.__setattr__(damaged, field, value)
                    self.refused([damaged])

    def test_invalid_batches_records_and_lengths(self):
        class Batch(list):
            pass

        class Sequence(tuple):
            pass

        class Record(Candle):
            pass

        class Length(int):
            pass

        bars = candles([100])
        for bad in (None, False, "", {}, set(), iter(bars), Batch(bars), Sequence(bars),
                    bars[0], [None], [vars(bars[0])], [Record(**vars(bars[0]))]):
            with self.subTest(batch=type(bad)):
                self.refused(bad)
        for length in (0, -1, True, 3.0, "3", None, Length(3)):
            with self.subTest(length=length), self.assertRaises(ResearchError):
                wma(bars, length)
