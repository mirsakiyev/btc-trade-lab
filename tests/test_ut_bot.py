"""Hand-calculated UT Bot lines on synthetic ordinary candles."""

import unittest
from dataclasses import FrozenInstanceError, replace
from decimal import Decimal as D, Inexact, Rounded, localcontext

from btclab.candles import Candle
from btclab.indicators import atr
from btclab.research.records import ResearchError
from btclab.ut_bot import UTBot, ut_bot
from tests.test_indicators import candles


class UTBotTests(unittest.TestCase):
    def example(self):
        bars = candles([100] * 10 + [99, 98, 99, "99.81", 105, 100, 98, 110])
        for i in range(10):
            bars[i] = replace(bars[i], high=D(101), low=D(99))
        return bars

    def test_warmup_trailing_equality_from_both_sides_and_reversals(self):
        bars = self.example()
        # Seed range 2. The following true ranges are 1, 1, 1, .81, 5.19, 5, 2, 12.
        # The close lands on the previous line from above at 98 and below at 99.81.
        expected = [UTBot(b.end, None, None, None, None) for b in bars[:9]]
        for bar, (a, line, signal) in zip(bars[9:], [
            ("2", "98", None),
            ("1.9", "98", None),
            ("1.81", "99.81", "short"),
            ("1.729", "99.81", None),
            ("1.6371", "101.4471", None),
            ("1.99239", "103.00761", "long"),
            ("2.293151", "102.293151", "short"),
            ("2.2638359", "100.2638359", None),
            ("3.23745231", "106.76254769", "long"),
        ], strict=True):
            expected.append(UTBot(bar.end, bar.end, D(a), D(line), signal))
        with localcontext() as ctx:
            ctx.prec, ctx.Emin, ctx.Emax = 2, -2, 2
            ctx.traps[Inexact] = ctx.traps[Rounded] = True
            result = ut_bot(bars)
        self.assertEqual(result, tuple(expected))
        self.assertEqual([r.atr for r in result], [r.value for r in atr(bars)])
        with self.assertRaises(FrozenInstanceError):
            result[-1].line = D(0)

    def test_zero_seed_and_first_signal_on_eleven(self):
        for price, a, line, signal in ((100, 0, 100, None), (110, 1, 109, "long"), (90, 1, 91, "short")):
            bars = candles([100]*10 + [price])
            self.assertEqual(ut_bot(bars)[9:], (
                UTBot(bars[9].end, bars[9].end, D(0), D(100), None),
                UTBot(bars[10].end, bars[10].end, D(a), D(line), signal),
            ))

    def test_previous_close_equal_to_previous_line_never_clamps_a_reversal(self):
        # ATR 4 exceeds the distance to the previous line. Comparing the previous
        # close to today's line would miss both signals.
        for price, line, signal in ((101, 97, "long"), (99, 103, "short")):
            bars = candles([100]*10 + [price])
            bars[-1] = replace(bars[-1], high=D(120), low=D(80))
            self.assertEqual(ut_bot(bars)[-1], UTBot(bars[-1].end, bars[-1].end, D(4), D(line), signal))

    def test_first_line_clamped_at_zero_and_no_date_window(self):
        bars = candles([1]*10 + [10])
        bars[0] = replace(bars[0], high=D(21))
        self.assertEqual(ut_bot(bars)[9:], (
            UTBot(bars[9].end, bars[9].end, D(2), D(0), None),
            UTBot(bars[10].end, bars[10].end, D("2.7"), D("7.3"), None),
        ))
        bars = candles(["100.05"]*10 + ["100.04"])
        self.assertEqual(ut_bot(bars)[10], UTBot(bars[-1].end, bars[-1].end, D(".001"), D("100.041"), "short"))

    def test_prefixes_and_earlier_receipts(self):
        bars = self.example()
        late = bars[-2].end + 5
        bars[2] = replace(bars[2], available_at=late)
        bars[11] = replace(bars[11], available_at=late-1)
        original = [replace(b) for b in bars]
        result = ut_bot(bars)
        self.assertEqual([r.available_at for r in result], [None]*9 + [late]*8 + [bars[-1].end])
        for i in range(len(bars)+1):
            self.assertEqual(ut_bot(tuple(bars[:i])), result[:i])
        self.assertEqual(bars, original)
        self.assertEqual(ut_bot([replace(b, volume=object()) for b in bars]), result)

    def test_whole_input_checked_including_warmup_and_tail(self):
        a, b, c = candles([100, 100, 100])
        for bad in (None, {}, iter([a]), [None], [object.__new__(Candle)], [a, a], [a, c], [b, a],
                    candles([100], "15m", 900000), [replace(a, basis="mark")],
                    [a, replace(b, contract="other")], [replace(a, low=100)], [replace(a, low=D(0))],
                    [replace(a, high=D("NaN"))], [replace(a, close=D(101))],
                    [replace(a, available_at=a.end-1)], self.example() + [c]):
            with self.subTest(kind=type(bad)), self.assertRaises(ResearchError):
                ut_bot(bad)
