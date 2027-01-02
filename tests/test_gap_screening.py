"""Synthetic hour files, discontinuities and comparisons of accepted signals."""

import io
import sys
import unittest
import weakref
from calendar import timegm
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal as D, localcontext
from fractions import Fraction
from hashlib import sha256
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from btclab import gap_screening as gs, signal_report as sr, trade_import as ti
from btclab.candles import Candle
from btclab.hull import hull_suite
from btclab.research.records import MINUTE, ResearchError
from btclab.supertrend import supertrend


DAY = date(2026, 1, 31)
ONE = timedelta(days=1)
NS = 1_000_000
FREE = 2**31
MEMORY = "available physical memory or remaining commit capacity below 2 GiB or unknown"
FILE_ERROR = "cannot read trade files or digest record"
OUT_OF_MEMORY = "insufficient memory for signal report"


def midnight(day):
    return timegm(day.timetuple()) * 1000


def name(first, hour):
    day = first + (hour // 24) * ONE
    return f"binance_futures/{day}/{hour % 24:02}/BTCUSDT_trades.parquet"


def entry(first, hour, data):
    marker = "*" if hour % 2 else " "
    return f"{sha256(data).hexdigest()} {marker}{name(first, hour)}\r\n".encode()


def trade(time, number, *, price="100", qty="0.002", kind="MARKET", event=None, receipt=None):
    return (time * NS + 1 if receipt is None else receipt, time if event is None else event,
            "BTCUSDT", number, price, qty, time, True, kind)


def command(test, args, reason=None):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = gs.main(args)
    if reason is None:
        test.assertEqual((code, err.getvalue()), (0, ""))
    else:
        test.assertEqual((code, out.getvalue(), err.getvalue()), (1, "", reason + "\n"))
    return out.getvalue()


def classified(marks, calculate=supertrend):
    bars = tuple(m.candle for m in marks)
    return gs._classify(bars, marks, calculate(bars))


def comparison(marks):
    bars = tuple(m.candle for m in marks)
    signals, _ = classified(marks)
    return gs._comparisons(bars, marks, signals)


class Hours(unittest.TestCase):
    """One trade per minute by default. Changes are indexed by receipt file slot."""

    def setUp(self):
        self.memory = self.enterContext(patch.object(ti, "_free_memory", return_value=FREE))
        self.enterContext(patch.object(ti, "_folder", Path))
        self.enterContext(patch.object(Path, "open", lambda path, mode: self.record(path, mode)))
        self.enterContext(patch.object(ti, "_bytes", self.snapshot))
        self.enterContext(patch.object(ti, "read_trades", self.decode))
        self.period()

    def period(self, days=1, first=DAY):
        self.first, self.start = first, midnight(first)
        self.args = ["synthetic", "record", str(first), str(first + days * ONE)]
        self.files = {Path("synthetic") / name(first, h): h for h in range(-1, days * 24 + 2)}
        self.lines = [entry(first, h, str(h).encode()) for h in self.files.values()]
        self.reads, self.decodes = [], []
        self.changes, self.gaps, self.extra = {}, {}, {}
        self.omit = set()

    def record(self, path, mode):
        self.assertEqual((path, mode), (Path("record"), "rb"))
        return io.BytesIO(b"".join(self.lines))

    def snapshot(self, path):
        hour = self.files[path]
        self.reads.append(hour)
        return str(hour).encode()

    def decode(self, path, data):
        hour = self.files[path]
        self.assertEqual(data, str(hour).encode())
        self.decodes.append(hour)
        if hour == -1:
            self.number = 650000
        for i in range(hour * 60, hour * 60 + 60):
            if i in self.omit:
                continue
            self.number += 1 + self.gaps.get(i, 0)
            params = self.changes.get(i, {})
            yield trade(self.time(i) + params.get("ms", 0), self.number,
                        **{k: v for k, v in params.items() if k != "ms"})
            for skip, ms, extra in self.extra.get(i, ()):
                self.number += 1 + skip
                yield trade(self.time(i) + ms, self.number, **extra)

    def time(self, i):
        return self.start + i * MINUTE

    def build(self):
        return gs._build(*self.args)

    def check_marks(self, screen, minutes, hours, five, four):
        self.assertEqual([i for i, a in enumerate(screen.affected) if a], list(minutes))
        for marks, expected in ((screen.five, five), (screen.four, four)):
            self.assertEqual([i for i, m in enumerate(marks) if m.affected], list(expected))
            for m in marks:
                if m.candle is not None:
                    self.assertEqual(m.candle.volume is None, m.affected)
        quality = gs._quality(screen, (("Whole period", 0, 1),))
        self.assertIn(f"Affected minutes {len(minutes)} | affected hours {hours} |", quality)


class BoundaryTests(Hours):
    def test_two_inclusive_ends_and_clipping(self):
        for i, minutes, hours, five, four in (
            (-1, [], 0, [], []), (0, [0], 1, [0], [0]),
            (3, [2, 3], 1, [0], [0]), (5, [4, 5], 1, [0, 1], [0]),
            (60, [59, 60], 2, [11, 12], [0]), (240, [239, 240], 2, [47, 48], [0, 1]),
            (1440, [1439], 1, [287], [5]), (1441, [], 0, [], []),
        ):
            with self.subTest(i=i):
                self.gaps = {i: 3}
                screen = self.build()
                self.check_marks(screen, minutes, hours, five, four)
                self.assertEqual((screen.gaps.total(), screen.absent.total()), (1, 3) if minutes else (0, 0))
                for marks, width in ((screen.five, 5), (screen.four, 240)):
                    unconfirmed = [j for j, m in enumerate(marks) if not m.confirmed]
                    self.assertEqual(unconfirmed, [i // width - 1] if 0 < i <= 1440 and i % width == 0 else [])

    def test_discontinuity_ending_one_millisecond_after_end(self):
        self.changes[1439] = dict(ms=MINUTE-1)
        self.changes[1440] = dict(ms=1)
        self.gaps[1440] = 3
        screen = self.build()
        self.assertEqual((screen.gaps[0], screen.absent[0]), (1, 3))
        self.check_marks(screen, [1439], 1, [287], [5])
        self.assertFalse(screen.five[-1].confirmed)
        self.assertFalse(screen.four[-1].confirmed)
        text = command(self, self.args)
        for label in ("Whole period", "2026-01"):
            self.assertIn(f"{label} | discontinuities 1 | absent numbers 3\n"
                          "  Affected minutes 1 | affected hours 1", text)

    def test_last_millisecond_equal_execution_and_overlapping_marks(self):
        self.changes[4] = dict(ms=59999)
        self.gaps = {4: 2}
        self.extra[4] = [(1, 59999, dict(price="130")), (2, 59999, dict(price="90"))]
        screen = self.build()
        self.check_marks(screen, [3, 4], 1, [0], [0])
        self.assertEqual((screen.gaps[0], screen.absent[0]), (3, 5))
        self.assertTrue(screen.five[0].confirmed)
        self.assertEqual(screen.five[0].candle, Candle("BTCUSDT", "last", "5m", self.start,
                         self.time(5), self.time(5) + 1, D(100), D(130), D(90), D(90), None))
        self.gaps = {5: 1}
        self.extra.clear()
        screen = self.build()
        self.check_marks(screen, [4, 5], 1, [0, 1], [0])
        self.assertFalse(screen.five[0].confirmed)

    def test_single_millisecond_at_hour_boundary_after_confirming_trade(self):
        self.extra[240] = [(2, 0, dict(price="130"))]
        screen = self.build()
        self.check_marks(screen, [240], 1, [48], [1])
        self.assertEqual(screen.absent[0], 2)
        self.assertTrue(screen.four[0].confirmed and screen.four[0].next_minute)
        self.assertEqual(screen.four[1].candle.open, 100)
        self.assertEqual(screen.four[1].candle.high, 130)

    def test_gap_spans_empty_candles_and_minutes_outside_it(self):
        self.omit = set(range(232, 240)) | set(range(245, 253)) | {3}
        self.changes = {i: dict(kind="NA") for i in range(240, 245)}
        self.gaps = {240: 8, 253: 8}
        screen = self.build()
        self.check_marks(screen, [*range(231, 241), *range(244, 254)], 2, range(46, 51), [0, 1])
        self.assertEqual([i for i, m in enumerate(screen.five) if m.candle is None], [47, 48, 49])
        self.assertFalse(screen.four[0].confirmed)
        self.assertTrue(screen.four[1].confirmed)
        self.assertEqual(screen.five[46].candle.available_at, self.time(240) + 1)
        self.assertEqual(screen.five[0].candle.volume, D("0.008"))
        text = command(self, self.args)
        self.assertIn("minutes without a market trade 22", text)
        self.assertIn("5m candles 288 | affected 5 | without a market trade 3 | confirmed 284 | not confirmed 1", text)
        self.assertIn("SuperTrend (5m) | refused", text)
        self.assertIn("Hull Suite (4h, long only) | refused", text)

    def test_long_gap_without_intervening_executions(self):
        self.omit = set(range(4, 17))
        self.gaps[17] = 13
        screen = self.build()
        self.check_marks(screen, range(3, 18), 1, range(4), [0])
        self.assertFalse(screen.five[0].confirmed)
        self.assertTrue(screen.five[3].confirmed)
        self.assertTrue(all(m.confirmed for m in screen.four))
        text = command(self, self.args)
        self.assertIn("SuperTrend (5m) | refused | at least one 5m interval without a market trade", text)
        self.assertIn("Hull Suite (4h, long only) | unfinished pair none", text)

    def test_special_only_intervals_and_empty_minutes_are_not_filled(self):
        self.changes = {i: dict(kind="NA", price="0", qty="0") for i in range(240)}
        screen = self.build()
        self.assertIsNone(screen.four[0].candle)
        self.assertFalse(any(m.affected for m in screen.five))
        text = command(self, self.args)
        self.assertIn("4h candles 6 | affected 0 | without a market trade 1 | confirmed 5 | not confirmed 0", text)
        self.assertIn("4h interval without a market trade", text)
        self.assertIn("5m interval without a market trade", text)

    def test_last_market_of_four_hours_can_precede_an_empty_five_minutes(self):
        self.changes = {i: dict(kind="INSURANCE_FUND") for i in range(235, 240)}
        self.changes[234] = dict(price="116")
        for gap in (False, True):
            if gap:
                self.gaps[237] = 1
            screen = self.build()
            self.assertIsNone(screen.five[47].candle)
            self.assertEqual(screen.four[0].candle.close, 116)
            self.assertEqual(screen.four[0].confirmed, not gap)
            self.assertEqual(screen.four[0].next_minute, not gap)
            self.assertEqual(screen.four[0].candle.volume, None if gap else D("0.470"))

    def test_absent_extrema_and_same_time_observed_order(self):
        self.changes = {i: dict(price=p) for i, p in enumerate(("110", "900", "80", "5", "97"))}
        self.extra[4] = [(0, 0, dict(price="101"))]
        self.assertEqual(self.build().five[0].candle.high, 900)
        self.omit, self.gaps = {1, 3}, {2: 1, 4: 1}
        screen = self.build()
        self.check_marks(screen, range(5), 1, [0], [0])
        for marks in (screen.five, screen.four):
            bar = marks[0].candle
            self.assertEqual((bar.open, bar.high, bar.low, bar.volume), (110, 110, 80, None))
            self.assertTrue(marks[0].confirmed)
        self.assertEqual((screen.five[0].candle.close, screen.four[0].candle.close), (101, 100))

    def test_special_trades_before_at_and_after_boundary(self):
        self.changes[239] = dict(ms=59999, price="0", qty="0", kind="NA")
        self.changes[240] = dict(kind="INSURANCE_FUND", price="999", receipt=(self.time(240)+7)*NS)
        for gap, skip, confirmed, next_minute in (
            (None, 0, True, True), (239, 0, False, False), (240, 0, False, False),
            (None, 1, True, False), (238, 0, True, True), (241, 0, True, True),
        ):
            with self.subTest(gap=gap, skip=skip):
                self.gaps = {} if gap is None else {gap: 1}
                self.extra[240] = [(skip, 59999, dict(price="111"))]
                screen = self.build()
                for marks, i in ((screen.five, 47), (screen.four, 0)):
                    m = marks[i]
                    self.assertEqual((m.confirmed, m.next_minute), (confirmed, next_minute))
                    self.assertEqual((m.candle.close, m.candle.available_at), (100, self.time(240)+7))
                    self.assertEqual(marks[i+1].candle.open, 111)
                    self.assertEqual(marks[i+1].candle.high, 111)
                    event = sr._Signal(i, "long", "used", "long")
                    self.assertEqual(gs._next_minute([x.candle for x in marks], marks, event),
                                     "worse" if next_minute else "not available")

    def test_first_market_one_minute_too_late_or_outside_period(self):
        self.changes[5] = dict(kind="NA")
        self.changes[240] = dict(kind="NA")
        screen = self.build()
        for marks in (screen.five, screen.four):
            for i in (0, len(marks)-1):
                self.assertTrue(marks[i].confirmed)
                self.assertFalse(marks[i].next_minute)
                event = sr._Signal(i, "short", "used", "short")
                self.assertEqual(gs._next_minute([m.candle for m in marks], marks, event), "not available")

    def test_two_deadlines_and_prefix_from_an_earlier_special_trade(self):
        self.changes[1] = dict(kind="NA", receipt=(self.time(10)+5000)*NS + 1)
        self.changes[15] = dict(receipt=(self.time(15)+5000)*NS)
        self.changes[20] = dict(receipt=(self.time(20)+5001)*NS)
        self.changes[25] = dict(receipt=(self.time(25)+5001)*NS)
        self.gaps = {5: 1, 25: 1}
        # The last execution before 04:00 is received in the 04 file.
        self.changes[240] = dict(ms=-1, receipt=(self.time(240)+5000)*NS+1)
        self.extra[240] = [(0, 0, dict(receipt=(self.time(240)+5000)*NS))]
        screen = self.build()
        self.assertEqual([m.candle.available_at for m in screen.five[:4]],
                         [self.time(10)+5001]*2 + [self.time(15)+5000, self.time(20)+5001])
        self.assertEqual(screen.five[1].receipt_ns, self.time(10)*NS+1)
        self.assertEqual(screen.four[0].candle.available_at, self.time(240)+5001)
        self.assertEqual(screen.four[0].receipt_ns, (self.time(240)+5000)*NS)
        self.assertIn("confirming trade received late 1 | calculated availability late 3",
                      gs._counts("5m", screen.five))
        self.assertIn("confirming trade received late 0 | calculated availability late 1",
                      gs._counts("4h", screen.four))

    def test_confirming_receipt_one_nanosecond_over_deadline(self):
        for excess in (0, 1):
            receipt = (self.time(240)+5000)*NS + excess
            self.changes[240] = dict(receipt=receipt)
            screen = self.build()
            for frame, marks, i in (("5m", screen.five, 47), ("4h", screen.four, 0)):
                self.assertEqual(marks[i].receipt_ns, receipt)
                self.assertEqual(marks[i].candle.available_at, self.time(240)+5000+excess)
                self.assertIn(f"confirming trade received late {excess} | calculated availability late {excess}",
                              gs._counts(frame, marks))

    def test_approved_exception_marks_both_minutes_without_breaking_numbers(self):
        self.period(first=date(2026, 10, 8))
        self.changes[60] = dict(event=self.time(60)-1, price="175")
        screen = self.build()
        self.check_marks(screen, [59, 60], 2, [11, 12], [0])
        self.assertEqual(screen.gaps.total(), 0)
        self.assertTrue(all(m.confirmed for m in screen.five))
        self.assertEqual((screen.five[11].candle.close, screen.five[12].candle.open), (100, 175))
        text = command(self, self.args)
        self.assertEqual(text.count("approved timestamp exception used yes"), 1)

    def test_exception_still_requires_execution_strictly_before_receipt(self):
        self.period(first=date(2026, 10, 8))
        execution = self.time(61)
        self.changes[61] = dict(event=execution-1, receipt=execution*NS+1)
        self.assertTrue(self.build().exception_used)
        self.changes[61]["receipt"] = execution*NS
        command(self, self.args, "invalid trade times")

    def test_no_general_tolerance(self):
        for first, i, deviation, twice in (
            (date(2026, 10, 8), 60, 1, True), (date(2026, 10, 8), 60, 2, False),
            (date(2026, 10, 8), 120, 1, False), (date(2026, 10, 9), 60, 1, False),
        ):
            with self.subTest(first=first, i=i, ms=deviation, twice=twice):
                self.period(first=first)
                self.changes[i] = dict(event=self.time(i)-deviation)
                if twice:
                    self.changes[119] = dict(event=self.time(119)-1, kind="NA")
                command(self, self.args, "invalid trade times")

    def test_exception_depends_on_receipt_file_even_with_delayed_execution(self):
        self.period(first=date(2026, 10, 8))
        self.changes[60] = dict(ms=-1, event=self.time(60)-2, receipt=self.time(60)*NS)
        screen = self.build()
        self.check_marks(screen, [59], 1, [11], [0])
        self.assertTrue(screen.exception_used)
        self.assertEqual(screen.five[11].candle.available_at, self.time(61)+1)
        self.changes = {120: dict(ms=-1, event=self.time(120)-2, receipt=self.time(120)*NS)}
        command(self, self.args, "invalid trade times")
        self.changes = {1499: dict(event=self.time(1499)-1)}
        command(self, self.args, "invalid trade times")


class SignalTests(Hours):
    def prices(self, values, start=0):
        for i, value in enumerate(values, start):
            for j in range(5*i, 5*i+5):
                self.changes[j] = dict(price=str(value))

    def reversals(self):
        self.prices([80, 120, 60, 100, 30], 10)

    def test_exception_cannot_reach_back_into_a_completed_period(self):
        self.period(2, date(2026, 10, 7))
        self.prices([80, 40, 60], 285)
        # The 00 file confirms the last close. The 01 file receives the next trade at exactly 01:00.
        self.omit.update(range(1441, 1500))
        boundary, receipt = self.time(1440), self.time(1500)*NS
        self.extra[1500] = [(0, (i-60)*MINUTE, dict(receipt=receipt+i)) for i in range(1, 61)]
        self.args[-1] = "2026-10-08"
        short = self.build()
        self.assertEqual(self.decodes[-1], 24)
        self.assertEqual(comparison(short.five), {287: "initial"})

        self.args[-1] = "2026-10-09"
        self.changes[1500] = dict(ms=1-60*MINUTE, event=boundary, receipt=receipt)
        full = self.build()
        self.assertTrue(full.exception_used)
        self.assertEqual([i for i, flag in enumerate(full.affected) if flag], [1440])
        self.assertTrue(full.five[288].affected and full.four[6].affected)
        self.assertEqual([s for s in classified(full.five)[0] if s.index < 288], classified(short.five)[0])
        self.assertEqual(comparison(full.five)[287], "initial")

        self.changes[1500] = dict(ms=-60*MINUTE, event=boundary-1, receipt=receipt)
        command(self, self.args, "invalid trade times")
        # Even if both times are on the same day, it must be the approved day.
        self.changes[1440] = dict(ms=-2, receipt=boundary*NS)
        self.changes[1500] = dict(ms=-60*MINUTE-1, event=boundary-2, receipt=receipt)
        command(self, self.args, "invalid trade times")

    def test_pair_containing_both_late_and_unknown_signals_is_marked_once(self):
        self.reversals()
        self.prices([30]*273, 15)
        for late, unknown, kinds in ((60, 65, ["late", "unknown"]), (65, 60, ["unknown", "late"])):
            with self.subTest(late=late):
                self.gaps = {unknown: 1}
                self.changes[unknown]["receipt"] = self.time(unknown)*NS+1
                self.changes[late]["receipt"] = (self.time(late)+5001)*NS
                events, _ = classified(self.build().five)
                self.assertEqual([s.kind for s in events], ["used", *kinds, "used", "used"])
                self.assertEqual(events[3].completed, sr._Pair(10, "short", Fraction(5, 4), True))
                self.assertEqual(events[4].completed, sr._Pair(13, "long", Fraction(3, 10), False))
                self.assertIn("Completed pairs 2 | long 1 | short 1 | containing a late or unknown signal 1",
                              command(self, self.args))

    def test_unknown_before_late_and_before_ignored_and_no_delayed_pair(self):
        self.reversals()
        self.prices([30]*273, 15)
        self.gaps = {60: 1, 65: 1}
        self.changes[60]["receipt"] = (self.time(60)+5001)*NS
        marks = self.build().five[:15]
        events, active = classified(marks)
        self.assertEqual(events, [
            sr._Signal(10, "short", "used", "short"),
            sr._Signal(11, "long", "unknown"),
            sr._Signal(12, "short", "unknown"),
            sr._Signal(13, "long", "used", "long", sr._Pair(10, "short", Fraction(5, 4), True)),
            sr._Signal(14, "short", "used", "short", sr._Pair(13, "long", Fraction(3, 10), False)),
        ])
        self.assertEqual(active, events[-1])
        self.assertEqual(classified(marks[:14])[1], events[-2])
        text = command(self, self.args).split("\n2026-01 | candles")[0]
        self.assertIn("long signals 2 | used 1 | late 0 | unknown 1 | ignored 0", text)
        self.assertIn("short signals 3 | used 2 | late 0 | unknown 1 | ignored 0", text)
        self.assertIn("Completed pairs 2 | long 1 | short 1 | containing a late or unknown signal 1", text)
        self.assertIn("mean -47.5000% | median -47.5000%", text)
        self.assertIn("Next minute | openings 3", text)

    def test_unknown_opening_and_unknown_opposite_leave_no_entry_of_their_own(self):
        self.reversals()
        self.gaps[55] = 1
        marks = self.build().five
        self.assertEqual(classified(marks[:11]), ([sr._Signal(10, "short", "unknown")], None))
        self.assertEqual(classified(marks[:13])[0][-1].completed, sr._Pair(11, "long", Fraction(1, 2), False))
        self.gaps = {60: 1}
        marks = self.build().five
        self.assertEqual(classified(marks[:14])[0][1:], [
            sr._Signal(11, "long", "unknown"), sr._Signal(12, "short", "ignored"),
            sr._Signal(13, "long", "used", "long", sr._Pair(10, "short", Fraction(5, 4), True)),
        ])

    def test_signal_waits_for_prefix_even_through_an_unknown_close(self):
        self.reversals()
        self.gaps[5] = 1
        for ns, kind in ((0, "used"), (1, "late")):
            self.changes[2] = dict(receipt=(self.time(55)+5000)*NS+ns)
            marks = self.build().five
            self.assertEqual(marks[10].receipt_ns, self.time(55)*NS+1)
            self.assertEqual(classified(marks[:11])[0][0].kind, kind)
            text = command(self, self.args)
            self.assertIn("short signals 3 | used 3 | late 0" if not ns else
                          "short signals 3 | used 2 | late 1", text)

    def test_indicator_dependencies_and_inclusive_deadline_for_both_strategies(self):
        self.period(11)
        self.prices([80], 10)
        self.changes[63*240-1] = dict(price="101")
        screen = self.build()
        for marks, calculate, i in ((screen.five, supertrend, 10), (screen.four, hull_suite, 62)):
            for delay, expected in ((5000, "used"), (5001, "late")):
                rows = list(marks[:i+1])
                earlier = replace(rows[1].candle, available_at=rows[i].candle.end + delay)
                rows[1] = replace(rows[1], candle=earlier)
                events, _ = classified(rows, calculate)
                self.assertEqual([(e.index, e.kind) for e in events], [(i, expected)])

    def test_next_minute_opens_worse_equal_better_for_each_direction(self):
        self.reversals()
        for change, short, long in ((-1, "worse", "better"), (0, "equal", "equal"), (1, "better", "worse")):
            self.changes[55] = dict(price=str(80+change))
            self.changes[60] = dict(price=str(120+change))
            marks = self.build().five
            events, _ = classified(marks)
            self.assertEqual([gs._next_minute([m.candle for m in marks], marks, e)
                              for e in events[:2]], [short, long])
        self.changes[55] = dict(kind="NA")
        self.extra[55] = [(1, 1, dict(price="80"))]
        self.changes[60] = dict(kind="NA")
        self.prices([1], 287)
        text = command(self, self.args)
        self.assertIn("not available 3 (", text)

    def test_undamaged_and_first_stretch_then_pair_across_damage(self):
        self.prices([80, 40, 60, 120, 72, 144], 10)
        marks = self.build().five[:16]
        self.assertEqual(comparison(marks), {12: "initial", 14: "initial", 15: "initial"})
        self.gaps[67] = 1
        screen = self.build()
        self.assertEqual(comparison(screen.five[:16]), {12: "initial", 14: "affected", 15: "warm-up"})
        text = command(self, self.args)
        self.assertIn("completed pairs 3 | comparable 1 | reproduced 1 | not reproduced 0", text)
        self.assertIn("Not comparable | affected candle 1 | warm-up 1", text)
        self.assertIn("Reproduced pairs 1 | in the stretch starting with the period 1", text)
        self.assertIn("mean 25.0000% | median 25.0000% | above zero 100.0000%", text)
        self.assertIn("Break-even fee per side 14.2857%", text)

    def test_affected_at_either_end_and_priority_over_warmup(self):
        self.reversals()
        for i, outcomes in (
            (10, {11: "affected", 12: "warm-up", 13: "warm-up", 14: "warm-up"}),
            (12, {11: "initial", 12: "affected", 13: "affected", 14: "warm-up"}),
        ):
            self.gaps = {5*i+2: 1}
            self.assertEqual(comparison(self.build().five[:15]), outcomes)
        self.gaps = {52: 1, 62: 1}
        self.assertEqual(comparison(self.build().five[:13]), {11: "affected", 12: "affected"})

    def test_ninth_and_tenth_openings_in_a_stretch(self):
        self.gaps[47] = 1  # The stretch starts at index 10.
        self.prices([80, 120, 60], 18)
        marks = self.build().five[:21]
        self.assertEqual(comparison(marks), {19: "warm-up", 20: "not reproduced"})
        self.prices([100, 80, 120], 18)
        self.changes[96] = dict(price="120")  # Tenth candle closes below its own first lower band.
        self.assertEqual(comparison(self.build().five[:21]), {20: "reproduced"})

    def damage(self):
        self.gaps[52] = 1
        self.changes[51] = dict(price="150")
        self.changes[52] = dict(price="50")
        self.prices([60, 75, 95, 40] + [10]*20 + [20], 21)

    def test_same_opening_different_completion_then_damage_fades(self):
        self.damage()
        marks = self.build().five[:46]
        # At index 21 the restarted upper band is 72. The earlier range of 100
        # adds 30 * 0.9**11 to the continuous band, putting 75 below that band.
        self.assertEqual([s.index for s in classified(marks)[0]], [21, 23, 24, 45])
        self.assertEqual([11+s.index for s in classified(marks[11:])[0]], [21, 22, 24, 45])
        self.assertEqual(comparison(marks), {23: "not reproduced", 24: "not reproduced", 45: "reproduced"})
        self.changes.update({i: dict(price="20") for i in range(230, 1440)})
        text = command(self, self.args)
        self.assertIn("completed pairs 3 | comparable 3 | reproduced 1 | not reproduced 2", text)
        self.assertIn("in the stretch starting with the period 0", text)
        self.assertIn("mean -22.0760% | median -57.8947% | above zero 33.3333%", text)
        self.assertIn("mean 50.0000% | median 50.0000% | above zero 100.0000%", text)
        self.assertIn("Break-even fee per side 33.3333%", text)

    def test_restarted_pair_requires_direction_and_a_completion(self):
        self.reversals()
        marks = self.build().five[:13]
        bars = [m.candle for m in marks]
        events, _ = classified(marks)
        wrong = replace(events[1], completed=replace(events[1].completed, direction="long"))
        self.assertEqual(gs._comparisons(bars, marks, [wrong]), {11: "not reproduced"})
        for stop in (11, 12):
            delayed = list(bars)
            delayed[stop] = replace(bars[stop], available_at=bars[stop].end+5001)
            self.assertEqual(gs._comparisons(delayed, marks, [events[stop-10]]), {stop: "not reproduced"})

    def test_restarted_run_also_skips_late_reversal_and_keeps_original_entry(self):
        self.reversals()
        self.changes[60]["receipt"] = (self.time(60)+5001)*NS
        marks = self.build().five[:15]
        events, _ = classified(marks)
        self.assertEqual([e.kind for e in events], ["used", "late", "ignored", "used", "used"])
        self.assertEqual(events[3].completed, sr._Pair(10, "short", Fraction(5, 4), True))
        self.assertEqual(comparison(marks), {13: "initial", 14: "initial"})

    def test_every_prefix_and_a_shorter_period_keep_classes_pairs_and_comparisons(self):
        self.period(2)
        self.damage()
        self.gaps.update({350: 1, 701: 1, 1440: 1})
        self.prices([40, 200, 20, 250, 10], 68)
        self.prices([5, 300, 10, 350], 286)
        full = self.build().five
        events, _ = classified(full)
        outcomes = comparison(full)
        self.args[-1] = str(DAY + ONE)
        short = self.build().five
        self.assertEqual(short, full[:288])
        for prefix in [short] + [full[:n] for n in range(75)]:
            self.assertEqual(classified(prefix)[0], [s for s in events if s.index < len(prefix)])
            self.assertEqual(comparison(prefix), {i: v for i, v in outcomes.items() if i < len(prefix)})

    def test_hull_internal_discontinuity_then_unconfirmed_close(self):
        self.period(11)
        for i, close in enumerate((101, 102, 90, 130), 62):
            self.changes[(i+1)*240-1] = dict(price=str(close))
        self.changes[63*240] = dict(price="99")
        self.changes[62*240+7] = dict(price="990")
        heading = "Hull Suite (4h, long only)"
        clean = command(self, self.args).split(heading)[1]
        self.assertIn("Whole period | candles 66 | warm-up 62 | partly covered from 2026-02-10 08:00 UTC", clean)
        self.assertIn("buy signals 3 | used 2 | late 0 | unknown 0 | ignored 1", clean)
        self.assertIn("sell signals 1 | used 1", clean)
        self.assertIn("Completed pairs 1", clean)
        self.assertIn("mean -10.8911%", clean)
        self.assertIn("better 1 (50.0000%) | not available 1 (50.0000%)", clean)
        self.assertNotIn("short", clean)
        self.omit.add(62*240+7)
        self.gaps[62*240+8] = 1
        self.assertEqual(command(self, self.args).split(heading)[1], clean)
        self.gaps[240] = 1
        text = command(self, self.args)
        self.assertIn(heading + " | refused | at least one 4h close is not confirmed", text)
        self.assertIn("SuperTrend (5m) | unfinished pair", text)
        self.assertIn("4h candles 66 | affected 3 | without a market trade 0 | confirmed 65 | not confirmed 1", text)

    def test_unconfirmed_last_close_alone_refuses_hull(self):
        self.gaps[1440] = 1
        text = command(self, self.args)
        self.assertIn("4h candles 6 | affected 1 | without a market trade 0 | confirmed 5 | not confirmed 1", text)
        self.assertIn("Hull Suite (4h, long only) | refused | at least one 4h close is not confirmed", text)
        self.assertIn("SuperTrend (5m) | unfinished pair", text)

    def test_three_months_pair_by_completion_and_monthly_quality(self):
        self.period(30)
        march = 29 * 1440
        for day in (1, 29):
            self.prices([80, 40, 60], day*288-1)
        self.gaps = {0: 1, 1442: 2, march+8: 4}
        self.changes[march+6] = dict(kind="NA")
        for i in (1445, march+240):
            self.changes[i] = dict(price="60" if i == 1445 else "100", receipt=(self.time(i)+5001)*NS)
        text = command(self, self.args)
        quality, rest = text.split("\n\nSuperTrend (5m)")
        trend, hull = rest.split("\n\nHull Suite (4h, long only)")
        for label, days, gaps, absent, minutes, missing, late5, late4 in (
            ("Whole period", 30, 3, 7, 5, 1, 2, 1), ("2026-01", 1, 1, 1, 1, 0, 0, 0),
            ("2026-02", 28, 1, 2, 2, 0, 1, 0), ("2026-03", 1, 1, 4, 2, 1, 1, 1),
        ):
            block = quality.split(f"\n{label} | ")[1].splitlines()[:6]
            self.assertEqual(block, [
                f"discontinuities {gaps} | absent numbers {absent}",
                f"  Affected minutes {minutes} | affected hours {gaps} | minutes without a market trade {missing}",
                f"  5m candles {288*days} | affected {gaps} | without a market trade 0 "
                f"| confirmed {288*days} | not confirmed 0 | built {288*days}",
                f"    Among confirmed | confirming trade received late {late5} | calculated availability late {late5}",
                f"  4h candles {6*days} | affected {gaps} | without a market trade 0 "
                f"| confirmed {6*days} | not confirmed 0 | built {6*days}",
                f"    Among confirmed | confirming trade received late {late4} | calculated availability late {late4}",
            ])
            self.assertIn(f"{label} | candles {288*days} | warm-up", trend)
            self.assertIn(f"{label} | candles {6*days} | warm-up", hull)
        self.assertIn("2026-02 | candles 168 | warm-up 56 | partly covered from 2026-02-10 08:00 UTC", hull)
        self.assertIn("2026-03 | candles 6 | warm-up 0", hull)
        jan, rest = trend.split("\n2026-02 |")
        feb, mar = rest.split("\n2026-03 |")
        self.assertIn("Completed pairs 0", jan.split("\n2026-01 |")[1])
        self.assertIn("Completed pairs 2 | long 1 | short 1", feb)
        self.assertIn("Completed pairs 1 | long 0 | short 1", mar)
        self.assertIn("mean 25.0000% | median 25.0000%", mar)
        self.assertIn("Not comparable | affected candle 1 | warm-up 0", mar)

    def test_discontinuity_across_month_counts_once_in_first_month(self):
        self.period(2)
        self.gaps = {-1: 9, 0: 3, 1440: 4, 2880: 5, 2881: 8}
        text = command(self, self.args)
        self.assertIn("Whole period | discontinuities 3 | absent numbers 12", text)
        self.assertIn("2026-01 | discontinuities 2 | absent numbers 7\n  Affected minutes 2 | affected hours 2", text)
        self.assertIn("2026-02 | discontinuities 1 | absent numbers 5\n  Affected minutes 2 | affected hours 2", text)
        self.assertIn("4h candles 12 | affected 4 | without a market trade 0 | confirmed 10 | not confirmed 2", text)


class InputTests(Hours):
    def test_trade_types_and_values_including_special_trades(self):
        sample = trade(self.start, 650061)
        for column, value in enumerate(sample):
            for bad in (None, {int: True, bool: 0, str: 1}[type(value)]):
                self.bad_trade(0, column, bad)
        for column, invalid in (
            (2, ["OTHER"]), (3, [0, -1, 2**63, 650060, 650059]),
            (4, ["0", "0.00", "1.01"]), (5, ["0", "0.0000", "1.0001"]),
            (8, ["ADL", "", "market", "UNKNOWN"]),
        ):
            for value in invalid:
                self.bad_trade(0, column, value)
        for column in (4, 5):
            for bad in ("", "1.", ".1", "-1", "+1", " 1", "1\n", "1e1", "NaN", "Inf",
                        "١", "1_0", "1"*16, "0.0001"):
                self.bad_trade(0, column, bad, special=True)
        for i in (-60, 60, 1440, 1499):
            self.bad_trade(i, 8, "ADL")
        self.bad_trade(-60, 3, 0)
        self.bad_trade(-60, 3, True)
        self.bad_trade(60, 3, 650120, special=True)
        self.bad_trade(1499, 3, 2**63)

    def bad_trade(self, slot, column, value, special=False):
        def changed(path, data):
            for i, row in enumerate(self.decode(path, data), 60*int(data)):
                if i == slot:
                    row = list(row)
                    if special:
                        row[-1] = "INSURANCE_FUND"
                    row[column] = value
                yield row

        with self.subTest(i=slot, column=column, value=value), patch.object(ti, "read_trades", changed):
            with self.assertRaises(ResearchError):
                self.build()

    def test_execution_event_receipt_and_file_hour(self):
        earliest = midnight(date(2019, 9, 1))
        for i, params in (
            (-60, dict(ms=earliest-1-self.time(-60), receipt=self.time(-60)*NS+1)),
            (0, dict(receipt=self.start*NS)), (0, dict(event=self.start+1)),
            (0, dict(ms=-2, receipt=self.start*NS-1)),
            (0, dict(receipt=self.time(60)*NS)), (1, dict(ms=-MINUTE-1, receipt=self.time(1)*NS)),
            (60, dict(ms=-MINUTE-1, receipt=self.time(60)*NS, kind="NA")),
            (1499, dict(receipt=self.time(1500)*NS)),
        ):
            with self.subTest(i=i, params=params):
                self.changes = {i: params}
                command(self, self.args, "invalid trade times")
        self.changes = {-60: dict(ms=earliest-self.time(-60), receipt=self.time(-60)*NS+1),
                        0: dict(event=self.start+1, receipt=(self.start+1)*NS)}
        self.assertTrue(self.build().five[0].confirmed)

    def test_files_once_in_order_through_late_end_then_rechecked_and_released(self):
        self.omit.update(range(1441, 1500))
        self.changes[1440] = dict(ms=-1, price="108", receipt=self.time(1440)*NS)
        self.changes[1500] = dict(ms=-60*MINUTE, kind="NA", receipt=self.time(1500)*NS+1)

        class Snapshot(bytearray):
            pass

        pending = []

        def read(path):
            if pending:
                self.assertIsNone(pending.pop()())
            data = Snapshot(self.snapshot(path))
            pending.append(weakref.ref(data))
            return data

        def decode(path, data):
            self.assertIs(data, pending[0]())
            self.assertEqual(self.reads, list(range(-1, self.files[path]+1)))
            yield from self.decode(path, data)

        with patch.object(ti, "_bytes", read), patch.object(ti, "read_trades", decode):
            screen = self.build()
        self.assertEqual(self.decodes, list(range(-1, 26)))
        self.assertEqual(self.reads, self.decodes*2)
        self.assertIsNone(pending[0]())
        for marks in (screen.five, screen.four):
            self.assertEqual((marks[-1].candle.close, marks[-1].candle.available_at), (108, self.time(1500)+1))
        self.changes[1559] = dict(kind="ADL")
        command(self, self.args, "unknown trade type")

    def test_missing_empty_and_unreadable_hours(self):
        for h in (-1, 4, 24):
            self.omit = set(range(60*h, 60*h+60))
            command(self, self.args, "empty hour")
            self.omit.clear()

            def missing(path):
                if self.files[path] == h:
                    raise FileNotFoundError("private location")
                return self.snapshot(path)

            with patch.object(ti, "_bytes", missing):
                command(self, self.args, FILE_ERROR)

    def test_record_syntax_and_integrity_before_decoding(self):
        lines = self.lines
        first = lines[0]
        for line in (first[:64].upper()+first[64:], first[1:], b"0"+first, first[:64]+b" x"+first[66:],
                     first[:64]+b"\t*"+first[66:], first[:64]+b" !"+first[66:], first[:65]+first[66:],
                     b"private\n", first[:66]+b" "+first[66:], first[:66]+b"\n",
                     b"\n", b"\r\n", first[:-1], first[:-2]+b"\r\r\n", first[:-2]+b" \n",
                     first[:-2]+b"x"*256+b"\n", first[:-2]+b"\0\n"):
            self.lines = [*lines, line]
            with self.subTest(line=line):
                command(self, self.args, "invalid digest record")
        self.assertFalse(self.decodes)
        for index in (0, 5, 25):
            for replacement, reason in (
                ([], "missing hour digest"),
                ([b"f"*64 + lines[index][64:]], "hour file digest mismatch"),
            ):
                self.decodes.clear()
                self.lines = lines[:index] + replacement + lines[index+1:]
                command(self, self.args, reason)
                self.assertEqual(self.decodes, list(range(-1, index-1)))

    def test_record_refuses_other_paths_even_beside_the_correct_entry(self):
        lines = self.lines
        path = name(DAY, 0).encode()
        for other in (
            b"./"+path, b"/"+path, path.replace(b"/", b"/./", 1), path.replace(b"/", b"//", 1),
            path.replace(b"/", b"\\"), path.replace(b"/00/", b"/01/../00/"),
            path.lower(), path.upper(), path.replace(b"binance", b"Binance"), path.replace(b".", b"_"),
            path.replace(b"BTCUSDT", b"OTHER"), b"other",
            path.replace(b"/00/", b"/0/"), path.replace(b"/00/", b"/24/"),
            path.replace(b"01-31", b"1-31"), path.replace(b"01-31", b"02-29"),
        ):
            with self.subTest(path=other):
                self.lines = [*lines, b"0"*64+b"  "+other+b"\n"]
                command(self, self.args, "invalid digest record")
        self.assertFalse(self.reads)

    def test_record_refuses_repeated_used_and_unused_hours(self):
        lines = self.lines
        for index in (0, 5, 25, 26):
            for duplicate in (lines[index], b"0"*64+b"  "+lines[index][66:]):
                with self.subTest(index=index, duplicate=duplicate):
                    self.lines = [*lines, duplicate]
                    command(self, self.args, "repeated hour digest")
        self.assertFalse(self.reads)

    def test_record_requires_final_line_ending_for_used_and_unused_hours(self):
        # The unused hour's digest deliberately differs from its synthetic bytes.
        used, unused = self.lines[-2], entry(DAY, 25, b"unused")
        earlier = [line[:-2]+b"\n" for line in reversed(self.lines[:-2])]
        for first, last in ((unused, used), (used, unused)):
            for ending in (b"\n", b"\r\n", b"", b"\r"):
                with self.subTest(last_used=last == used, ending=ending):
                    self.lines = [first, *earlier, last[:-2]+ending]
                    self.reads.clear()
                    self.decodes.clear()
                    if ending in (b"\n", b"\r\n"):
                        command(self, self.args)
                        self.assertEqual(self.decodes, list(range(-1, 25)))
                        self.assertEqual(self.reads, self.decodes*2)
                    else:
                        command(self, self.args, "invalid digest record")
                        self.assertFalse(self.reads)
                        self.assertFalse(self.decodes)

    def test_changed_on_second_read_of_each_part_of_the_period(self):
        for hour in (-1, 12, 24):
            self.reads.clear()
            self.decodes.clear()

            def changed(path):
                data = self.snapshot(path)
                return data+b"!" if self.files[path] == hour and self.reads.count(hour) == 2 else data

            with patch.object(ti, "_bytes", changed):
                command(self, self.args, "hour file digest mismatch")
            self.assertEqual(self.decodes, list(range(-1, 25)))

    def test_low_or_unknown_memory_before_reads_rechecks_and_calculations(self):
        # One record, twice 26 hour files, continuous run, two stretches, Hull.
        self.gaps[252] = 1
        for passed, bad in ((0, None), (1, FREE-1), (26, OSError()), (27, FREE-1), (52, None),
                            (53, FREE-1), (54, None), (55, OSError()), (56, FREE-1)):
            self.reads.clear()
            self.memory.side_effect = [FREE]*passed + [bad] + [FREE]*10
            with self.subTest(passed=passed), patch.object(gs, "supertrend", wraps=supertrend) as trend, \
                    patch.object(gs, "hull_suite", wraps=hull_suite) as hull:
                command(self, self.args, MEMORY)
                self.assertEqual(len(self.reads), min(52, max(0, passed-1)))
                self.assertEqual(trend.call_count, max(0, passed-53))
                hull.assert_not_called()


class CommandTests(Hours):
    def test_statements_and_aggregates_even_if_both_sections_refused(self):
        self.changes = {i: dict(kind="NA") for i in range(240)}
        self.changes[241] = dict(price="123450.7")
        text = command(self, self.args)
        for statement in (
            "Signal-only screening | UTC [2026-01-31, 2026-02-01)",
            "No fills, no protective stop, no account result, no funding (unknown).",
            "Not an approval of a strategy. No parity with TradingView (A9 is INCOMPLETE).",
            "does not replace the strict screening of Task 1.36",
            "equal entry value per pair", "same rate on entry and exit values",
            "a diagnostic, not an executable price", "not available (N/A)",
            "adjacent observed trade numbers differ by more than one",
            "intervening numbers are absent", "No independent evidence confirms they were trades",
            "Unbroken numbers do not prove completeness", "includes both execution times",
            "conservative convention", "does not prove where anything is missing",
            "through the first trade of any type", "observed receipts only",
            "Receipts of absent trades are unknown", "indicator dependencies",
            "Late and unknown signals never open or complete a pair",
            "approximate and exploratory", "ATR, bands and trend for an unknown time",
            "Pairs across an affected candle can never be compared", "favours shorter pairs",
            "agreement says nothing", "no proof of accuracy", "no bound on the error",
            "Data quality | approved timestamp exception used no", "SuperTrend (5m) | refused",
            "Hull Suite (4h, long only) | refused",
        ):
            self.assertIn(statement, text)
        for detail in ("123450", "650302", "BTCUSDT", "synthetic", "parquet", str(self.start)):
            self.assertNotIn(detail, text)

    def test_arguments_and_dates(self):
        command(self, self.args[:-1], "expected RAW RECORD FIRST END")
        command(self, self.args+["extra"], "expected RAW RECORD FIRST END")
        command(self, self.args[:-1]+["bad date"], "invalid UTC date")
        command(self, self.args[:-1]+[str(DAY)], "invalid day range")
        command(self, self.args[:-1]+[str(DAY+101*ONE)], "period exceeds 100 days")
        self.assertFalse(self.reads)
        with patch.object(gs, "_entries", side_effect=OSError("private")):
            command(self, self.args[:-1]+[str(DAY+100*ONE)], FILE_ERROR)

    def test_fixed_reasons_before_and_after_decoding_and_during_formatting(self):
        for module, stage in (
            (ti, "_dates"), (ti, "_folder"), (gs, "_entries"), (ti, "_bytes"),
            (ti, "read_trades"), (gs, "_series"), (gs, "_quality"), (gs, "supertrend"),
            (gs, "_comparisons"), (gs, "_classify"), (gs, "hull_suite"), (sr, "_movements"),
            (gs, "report"),
        ):
            for error, reason in ((MemoryError, OUT_OF_MEMORY), (OSError, FILE_ERROR),
                                  (RuntimeError, "cannot build signal report")):
                with self.subTest(stage=stage, error=error), \
                        patch.object(module, stage, side_effect=error("private input: 78900.9")):
                    command(self, self.args, reason)
        for message in ("unexpected: bad value 123.4", "private: invalid trade times", "private\nrecord"):
            with patch.object(ti, "read_trades", side_effect=ResearchError(message)):
                command(self, self.args, "invalid trade data")

    def test_reason_selection_and_error_channel_failure_are_isolated(self):
        for kind in (MemoryError, OSError, RuntimeError):
            failure = kind("private reason")
            with patch.object(gs, "report", side_effect=ValueError("private input")), \
                    patch.object(gs, "_refusal", side_effect=failure):
                command(self, self.args, OUT_OF_MEMORY if kind is MemoryError else
                        "cannot determine why the signal report failed")
                self.assertIsNone(failure.__context__)
                output = io.StringIO()
                broken = OSError("private channel")
                with redirect_stdout(output), redirect_stderr(io.StringIO()) as err, \
                        patch.object(err, "write", side_effect=broken) as write:
                    self.assertEqual(gs.main(self.args), 1)
                write.assert_called_once()
                self.assertEqual(output.getvalue(), "")
                self.assertIsNone(broken.__context__)

    def test_failed_buffered_write_does_not_deliver_report_later(self):
        received = bytearray()
        attempts = []

        class Raw(io.RawIOBase):
            def writable(self):
                return True

            def write(self, data):
                attempts.append(len(data))
                if len(attempts) == 1:
                    raise OSError("private output")
                received.extend(data)
                return len(data)

        err = io.StringIO()
        with io.TextIOWrapper(io.BufferedWriter(Raw()), encoding="utf-8") as output, \
                redirect_stdout(output), redirect_stderr(err):
            self.assertEqual(gs.main(self.args), 1)
            output.flush()
        self.assertEqual((len(attempts), received, err.getvalue()), (1, b"", "cannot write signal report\n"))

    def test_strict_import_candles_and_complete_statistics(self):
        # Keep the importer's canonical month bytes in memory, including its footer.
        self.period(11, date(2026, 2, 1))
        self.changes = {i: dict(price=str((100, 80, 120, 70, 110)[i//240 % 5] + i%5))
                        for i in range(11*1440)}
        self.extra[0] = [(0, 0, dict(price="987654321098765.7000", qty="123456789012345.0010")),
                         (0, 0, dict(price="0", qty="0", kind="NA"))]
        self.changes[10]["receipt"] = (self.time(16)+100)*NS+1
        self.changes[240]["receipt"] = (self.time(240)+5001)*NS
        self.extra[240] = [(0, 2, dict(price="70.1", qty="0.0100"))]
        month = {}

        def write(path, rows, sources):
            month[path] = b"".join(ti._encoded(path, rows, sources))

        raw, _, first, end = self.args
        with patch.object(ti, "_write", write), patch.object(Path, "exists", return_value=False):
            ti.import_days(raw, "monthly", first, end)
        with localcontext() as ctx:
            ctx.prec = 3
            screen = self.build()
            text = command(self, self.args)
        self.assertIn("supported by consecutive trade numbers in the provider's files, "
                      "not independently confirmed. First possible signal on candle 63.", text)
        self.assertIn("Continuous run | approximate and exploratory", text)
        self.assertFalse(any(screen.affected))
        self.assertTrue(all(screen.market))
        trend, hull = text.split("\n\nHull Suite (4h, long only)")
        trend = trend[trend.index("SuperTrend (5m) |"):]
        hull = "Hull Suite (4h, long only)" + hull
        with patch.object(ti, "_months", return_value={p: self.first for p in month}), \
                patch.object(ti, "_size", lambda p, limit: len(month[p])), \
                patch.object(Path, "exists", return_value=True), \
                patch.object(Path, "open", lambda p, mode: io.BufferedReader(io.BytesIO(month[p]))):
            for frame, marks, section in (("5m", screen.five, trend), ("4h", screen.four, hull)):
                strict = ti.load_candles("monthly", first, end, frame)
                self.assertEqual(tuple(m.candle for m in marks), strict)
                for mark, bar in zip(marks, strict, strict=True):
                    for field in ("open", "high", "low", "close", "volume"):
                        self.assertEqual(getattr(mark.candle, field).as_tuple(), getattr(bar, field).as_tuple())
                self.assertTrue(all(m.confirmed for m in marks))
                expected = sr._strategy(strict, frame)
                self.assertNotIn("Completed pairs 0", expected)
                # Only extra labels, comparison lines and the new class differ.
                lines = []
                actual = iter(section.splitlines())
                for line in actual:
                    if line.startswith(("Continuous run", "Closes supported")):
                        continue
                    if line.startswith("  Restart comparison"):
                        self.assertIn(" | not reproduced 0", line)
                        self.assertEqual(next(actual), "  Not comparable | affected candle 0 | warm-up 0")
                        self.assertIn("in the stretch starting with the period", next(actual))
                        self.assertEqual(lines[-3:-1], [next(actual), next(actual)])
                        continue
                    lines.append(line.replace(" | unknown 0", "").replace("late or unknown", "late"))
                self.assertEqual(lines, expected.splitlines())
                self.assertEqual(section.count("2026-02 | candles"), 1)


class FileTests(unittest.TestCase):
    def test_both_inputs_outside_repository(self):
        repo = Path(__file__).resolve().parents[1]
        for raw, record in ((repo, "unused"), (repo.parent, repo / "unused")):
            command(self, [raw, record, str(DAY), str(DAY+ONE)], "folder inside repository")

    @unittest.skipUnless(find_spec("pyarrow"), "requires the import environment")
    def test_command_with_parquet_gap_across_hour_files(self):
        import pyarrow as pa
        import pyarrow.parquet as pq

        pa.set_cpu_count(1)
        pa.set_io_thread_count(1)
        names = ("received_time", "event_time", "symbol", "trade_id", "price", "quantity",
                 "trade_time", "is_buyer_maker", "order_type")
        types = {int: pa.int64(), str: pa.string(), bool: pa.bool_()}
        schema = pa.schema([pa.field(key, types[type(value)], nullable=False)
                            for key, value in zip(names, trade(0, 1), strict=True)])
        root = Path(self.enterContext(TemporaryDirectory()))
        raw, record = root / "hours", root / "record"
        lines = []
        for h in range(-1, 25):
            path = raw / name(DAY, h)
            path.parent.mkdir(parents=True)
            rows = []
            for i in range(60*h, 60*h+60):
                # Two absent numbers immediately after the first downward flip.
                price = "100" if i < 55 else "80" if i < 60 else "120"
                number = 10000 + i + (2 if i >= 60 else 0)
                row = trade(midnight(DAY)+i*MINUTE, number, price=price)
                rows.append(dict(zip(names, row, strict=True)))
            pq.write_table(pa.Table.from_pylist(rows, schema=schema), path, compression="zstd")
            lines.append(entry(DAY, h, path.read_bytes()))
        record.write_bytes(b"".join(lines))
        text = command(self, [str(raw), str(record), str(DAY), str(DAY+ONE)])
        self.assertIn("Whole period | discontinuities 1 | absent numbers 2", text)
        self.assertIn("Affected minutes 2 | affected hours 2 | minutes without a market trade 0", text)
        self.assertIn("5m candles 288 | affected 2 | without a market trade 0 | confirmed 287 | not confirmed 1", text)
        self.assertIn("4h candles 6 | affected 1 | without a market trade 0 | confirmed 6 | not confirmed 0", text)
        self.assertIn("short signals 1 | used 0 | late 0 | unknown 1 | ignored 0", text)
        self.assertIn("SuperTrend (5m) | unfinished pair long opened 2026-01", text)
        self.assertIn("Hull Suite (4h, long only) | unfinished pair none", text)

    def test_command_from_files_through_bounded_reader_interface(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        raw, record = root / "hours", root / "record"
        paths, lines = {}, []
        for h in range(-1, 25):
            path = raw / name(DAY, h)
            path.parent.mkdir(parents=True)
            paths[path] = str(h).encode()
            path.write_bytes(paths[path])
            lines.append(entry(DAY, h, paths[path]))
        record.write_bytes(b"".join(lines))
        args = [str(raw), str(record), str(DAY), str(DAY+ONE)]

        def decode(path, data):
            self.assertEqual(data, paths[path])
            for i in range(60*int(data), 60*int(data)+60):
                yield trade(midnight(DAY)+i*MINUTE, 10000+i, price="95" if i >= 1435 else "110")

        with patch.object(ti, "_free_memory", return_value=FREE), patch.object(ti, "read_trades", decode), \
                patch.object(sys, "argv", ["gap_screening", *args]):
            text = command(self, None)
            self.assertIn("SuperTrend (5m) | unfinished pair short opened 2026-01", text)
            self.assertIn("Next minute | openings 1", text)
            self.assertIn("not available 1 (100.0000%)", text)
            self.assertIn("Hull Suite (4h, long only) | unfinished pair none", text)
            self.assertEqual(record.read_bytes(), b"".join(lines))
            self.assertEqual({p: p.read_bytes() for p in paths}, paths)
            next(iter(paths)).write_bytes(b"altered")
            command(self, args, "hour file digest mismatch")


class PriceExceptionTests(Hours):
    day = date(2026, 11, 21)

    def setUp(self):
        super().setUp()
        self.period(first=self.day)

    def refused(self):
        command(self, self.args, "invalid price or quantity")

    def check_prices(self, bar, *expected):
        for value, price in zip((bar.open, bar.high, bar.low, bar.close), expected, strict=True):
            self.assertIs(type(value), D)
            self.assertEqual(value.as_tuple(), D(price).as_tuple())

    def test_exact_open_high_low_close_for_both_frames_and_strict_refusal(self):
        for i, price in ((0, "100.02000"), (1, "101.19"), (2, "99.950"), (4, "100.05"), (239, "100.0500")):
            self.changes[i] = dict(price=price)
        with localcontext() as ctx:
            ctx.prec = 3
            screen = self.build()
        for marks, volume in ((screen.five, "0.010"), (screen.four, "0.480")):
            self.check_prices(marks[0].candle, "100.02", "101.19", "99.95", "100.05")
            self.assertEqual(marks[0].candle.volume, D(volume))
            self.assertTrue(marks[0].confirmed)
            self.assertFalse(any(m.affected for m in marks))
        self.assertEqual((screen.gaps.total(), screen.absent.total(), sum(screen.affected)), (0, 0, 0))
        text = command(self, self.args)
        self.assertIn("Approved price exception | trades 5 | hour files 2", text)
        self.assertIn("5m candles containing a price exception 2 | open 1 | high 2 | low 1 | close 2", text)
        self.assertIn("4h candles containing a price exception 1 | open 1 | high 1 | low 1 "
                      "| 4h closes with a second decimal 1", text)
        with patch.object(ti, "_write") as write, self.assertRaisesRegex(ResearchError, "invalid price or quantity"):
            ti.import_days(self.args[0], "monthly", *self.args[2:])
        write.assert_not_called()

    def test_fifteen_digits_close_extrema_and_long_padding(self):
        # These adjacent prices cannot be distinguished reliably in binary floating point.
        for i, suffix in enumerate(("91", "92", "89", "90", "88")):
            self.changes[i] = dict(price="999999999999999."+suffix+"0"*200)
        self.changes[5] = dict(price="0.01"+"0"*200)
        self.changes[239] = dict(price="123456789012345.01")
        screen = self.build()
        self.check_prices(screen.five[0].candle, "999999999999999.91", "999999999999999.92",
                          "999999999999999.88", "999999999999999.88")
        self.check_prices(screen.four[0].candle, "999999999999999.91", "999999999999999.92",
                          "0.01", "123456789012345.01")
        text = command(self, self.args)
        self.assertIn("Approved price exception | trades 6 | hour files 2", text)
        self.assertNotIn("999999999999999", text)
        self.assertNotIn("123456789012345", text)

    def test_ordinary_prices_keep_one_decimal_and_do_not_use_the_exception(self):
        for i, price in enumerate(("100", "101.30", "99.000", "100.1", "100.200")):
            self.changes[i] = dict(price=price)
        self.changes[239] = dict(price="123456789012345.0"+"0"*200)
        self.changes[240] = dict(price="0.00", qty="0.000", kind="NA")
        screen = self.build()
        self.check_prices(screen.five[0].candle, "100.0", "101.3", "99.0", "100.2")
        self.check_prices(screen.four[0].candle, "100.0", "123456789012345.0", "99.0", "123456789012345.0")
        text = command(self, self.args)
        self.assertEqual(text.count("Approved price exception | trades 0 | hour files 0"), 1)
        self.assertEqual(text.count("candles containing a price exception 0 | open 0 | high 0 | low 0"), 4)
        self.assertEqual(text.count("4h closes with a second decimal 0"), 2)
        self.assertIn("used exactly as observed", text)
        self.assertIn("reason for their second decimal is unknown", text)
        self.assertIn("no statement about the tick size", text)

    def test_supertrend_reading_movement_next_minute_and_stretch(self):
        # Ten flat candles at 100. The first drop gives ATR 19.96 / 10 and bands 80.04 +/- 5.988.
        for i in range(50, 71):
            if i <= 54:
                price = "80.04"
            elif i == 55:
                price = "80.03"
            elif i < 65:
                price = "40"
            else:
                price = "60.03" if i < 70 else "60.04"
            self.changes[i] = dict(price=price)
        marks = self.build().five
        bars = tuple(m.candle for m in marks)
        readings = supertrend(bars)
        flip = readings[10]
        self.assertEqual((flip.atr, flip.lower, flip.upper, flip.signal),
                         (D("1.996"), D("74.052"), D("86.028"), "short"))
        signals, _ = gs._classify(bars, marks, readings)
        self.assertEqual([s.index for s in signals], [10, 13])
        self.assertEqual(signals[1].completed, sr._Pair(10, "short", Fraction(3, 4), False))
        self.assertEqual([gs._next_minute(bars, marks, s) for s in signals], ["worse", "worse"])
        self.assertEqual(comparison(marks), {13: "initial"})
        with patch.object(gs, "supertrend", wraps=supertrend) as trend:
            text = command(self, self.args)
        self.assertEqual(trend.call_count, 2)
        for call in trend.call_args_list:
            self.assertEqual(call.args[0], bars)
        # 60.03 / 80.04 = 3/4. The short move is 1/4 and the break-even fee is 1/7.
        self.assertIn("mean 25.0000% | median 25.0000% | above zero 100.0000%", text)
        self.assertIn("Break-even fee per side 14.2857%", text)
        self.assertIn("Next minute | openings 2 | worse 2 (100.0000%)", text)
        self.assertIn("Reproduced pairs 1 | in the stretch starting with the period 1", text)

    def test_hull_reads_the_exact_four_hour_close(self):
        self.period(11, self.day-10*ONE)
        end = 63*240
        self.changes[end-1] = dict(price="100.0700")
        self.changes[end] = dict(price="100.08")
        self.changes[end+239] = dict(price="90")
        marks = self.build().four
        bars = tuple(m.candle for m in marks)
        self.assertEqual(bars[62].close, D("100.07"))
        # The newest close has weight (2*27/378 - 55/1540)*7/28 = 3/112.
        # After 62 closes of 100, the increase is 0.07 * 3/112 = 0.001875.
        reading = hull_suite(bars)[62]
        self.assertEqual((reading.earlier, reading.hma, reading.signal), (100, D("100.001875"), "buy"))
        events, _ = classified(marks, hull_suite)
        self.assertEqual(events[1].completed, sr._Pair(62, "long", Fraction(9000, 10007), False))
        self.assertEqual(gs._next_minute(bars, marks, events[0]), "worse")
        with patch.object(gs, "hull_suite", wraps=hull_suite) as hull:
            text = command(self, self.args)
        hull.assert_called_once_with(bars)
        self.assertIn("4h closes with a second decimal 1", text)
        section = text.split("Hull Suite (4h, long only)")[1]
        self.assertIn("Completed pairs 1", section)
        self.assertIn("Next minute | openings 1 | worse 1 (100.0000%)", section)

    def test_limits_on_trades_and_distinct_receipt_files(self):
        # Include many trades with the same time and price in the first file.
        self.extra[0] = [(0, 0, dict(price="100.01")) for _ in range(42)]
        self.changes[60] = dict(price="100.02")
        self.changes[1439] = dict(price="100.03", ms=59999)
        text = command(self, self.args)
        self.assertEqual(text.count("Approved price exception | trades 44 | hour files 3\n"), 1)
        self.assertIn("5m candles containing a price exception 3 | open 1 | high 3 | low 0 | close 1", text)
        self.assertIn("4h candles containing a price exception 2 | open 0 | high 2 | low 0 "
                      "| 4h closes with a second decimal 1", text)
        self.extra[1439] = [(0, 59999, dict(price="100.04"))]
        self.refused()
        self.extra.clear()
        self.changes[0] = self.changes[120] = dict(price="100.01")
        self.refused()

    def test_day_of_receipt_file_and_execution(self):
        for slot, offset, receipt in ((-1, 59999, self.start*NS-1), (0, -1, self.start*NS),
                                      (1440, -1, self.time(1440)*NS), (1440, 0, None)):
            with self.subTest(slot=slot, offset=offset):
                self.changes = {slot: dict(price="100.01", ms=offset, receipt=receipt)}
                self.refused()
        self.changes = {0: dict(price="0.01"),
                        1439: dict(price="100.09", ms=59999, receipt=self.time(1440)*NS-1)}
        self.assertIn("Approved price exception | trades 2 | hour files 2", command(self, self.args))

    def test_invalid_trade_type_price_and_quantity(self):
        for kind in ("INSURANCE_FUND", "NA", "ADL", None):
            with self.subTest(kind=kind):
                self.changes[0] = dict(price="100.01", kind=kind)
                self.refused()
        for price in ("", ".01", "1.", "-1.01", "+1.01", " 1.01", "1.01 ", "1.01\n",
                      "1,01", "1x01", "1.01e0", "1_0.01", "NaN", "Infinity",
                      "0000000000000001.01", "1.001", "1.019", "1.01001", "1.01"+"0"*200+"1",
                      "\u0661.01", "1.\u06601", "1.0\u0661", "1.01\u0660", D("1.01"), 1, None):
            with self.subTest(price=price):
                self.changes[0] = dict(price=price)
                self.refused()
        for qty in ("0.0001", "0.0021", "0000000000000001", ".002", "-1", "1e0", "", 1, None):
            with self.subTest(qty=qty):
                self.changes[0] = dict(price="100.01", qty=qty)
                self.refused()
        self.changes[0] = dict(price="100.01", qty="0.000")
        command(self, self.args, "zero market price or quantity")

    def test_run_counts_include_files_outside_the_candles(self):
        for first, slots in ((self.day-ONE, (1440, 1499)), (self.day+ONE, (-60, -1))):
            with self.subTest(first=first):
                self.period(first=first)
                self.changes = {i: dict(price="100.01") for i in slots}
                text = command(self, self.args)
                self.assertEqual(text.count("Approved price exception | trades 2 | hour files 1\n"), 1)
                self.assertEqual(text.count("candles containing a price exception 0 |"), 4)
                self.changes = {i: dict(price="100.01") for i in range(slots[0], slots[0]+45)}
                self.refused()

    def test_count_files_by_receipt_and_candles_by_execution(self):
        self.changes[240] = dict(price="100.01", ms=-1, receipt=self.time(240)*NS)
        self.changes[241] = dict(price="99.02")
        text = command(self, self.args)
        self.assertIn("Approved price exception | trades 2 | hour files 1", text)
        self.assertIn("5m candles containing a price exception 2 | open 1 | high 1 | low 1 | close 1", text)
        self.assertIn("4h candles containing a price exception 2 | open 1 | high 1 | low 1 "
                      "| 4h closes with a second decimal 1", text)

    def test_interior_price_still_counts_when_strategy_sections_are_refused(self):
        self.changes[1] = dict(price="101")
        self.changes[2] = dict(price="100.01")
        for i in range(240, 480):
            self.changes[i] = dict(kind="NA")
        text = command(self, self.args)
        self.assertEqual(text.count("| refused |"), 2)
        self.assertEqual(text.count("Approved price exception | trades 1 | hour files 1\n"), 1)
        self.assertEqual(text.count("candles containing a price exception 1 | open 0 | high 0 | low 0"), 4)
        self.assertEqual(text.count("4h closes with a second decimal 0"), 2)
        self.assertIn("used exactly as observed", text)
        self.assertIn("reason for their second decimal is unknown", text)
        self.assertIn("no statement about the tick size", text)

    def test_price_counts_by_field_frame_and_month_apart_from_gaps(self):
        self.period(32, date(2026, 10, 31))
        start = 21*1440
        # Minute 22 is inside both ranges and contributes to neither open nor close.
        prices = {1: "102.02", 2: "98.03", 3: "99.04", 4: "101.05", 5: "101.11",
                  11: "101.12", 16: "101.13", 21: "101.0", 22: "100.03", 26: "99.01",
                  421: "110.02", 479: "99.07", 661: "103.16", 664: "100.39", 665: "99.32", 670: "90"}
        self.changes = {start+i: dict(price=p) for i, p in prices.items()}
        self.gaps[start+3] = 2
        text = command(self, self.args)
        self.assertEqual(text.count("Approved price exception | trades 14 | hour files 3\n"), 1)
        for label in ("Whole period", "2026-10", "2026-11", "2026-12"):
            with self.subTest(label=label):
                lines = text.split(f"\n{label} | discontinuities ")[1].splitlines()
                if label in ("Whole period", "2026-11"):
                    self.assertEqual(lines[0], "1 | absent numbers 2")
                    self.assertIn("Affected minutes 2 | affected hours 1", lines[1])
                    self.assertIn("| affected 1 |", lines[2])
                    self.assertIn("| affected 1 |", lines[4])
                    five = "10 | open 2 | high 6 | low 4 | close 3"
                    four = "3 | open 0 | high 3 | low 2 | 4h closes with a second decimal 1"
                else:
                    self.assertEqual(lines[0], "0 | absent numbers 0")
                    five = "0 | open 0 | high 0 | low 0 | close 0"
                    four = "0 | open 0 | high 0 | low 0 | 4h closes with a second decimal 0"
                self.assertEqual(lines[6], "  5m candles containing a price exception " + five)
                self.assertEqual(lines[7], "  4h candles containing a price exception " + four)

    def test_padded_prices_and_a_one_cent_supertrend_pair(self):
        for i in range(50, 55):
            self.changes[i] = dict(price="000000000000080.0400")
        for i in range(55, 65):
            self.changes[i] = dict(price="40")
        for i in range(65, 70):
            self.changes[i] = dict(price="00080.03")
        marks = self.build().five
        self.assertEqual((marks[10].candle.close, marks[13].candle.close), (D("80.04"), D("80.03")))
        signals, _ = classified(marks)
        self.assertEqual(signals[1].completed, sr._Pair(10, "short", Fraction(8003, 8004), False))
        # Movement 1/8004 and fee 1/(8004+8003). Both disappear at one decimal.
        text = command(self, self.args)
        self.assertEqual(text.count("mean 0.0125% | median 0.0125% | above zero 100.0000%"), 4)
        self.assertEqual(text.count("Break-even fee per side 0.0062%"), 4)

    def test_fifteen_digits_in_pair_and_next_minute(self):
        for i in range(50, 55):
            self.changes[i] = dict(price="80")
        for i in range(55, 60):
            self.changes[i] = dict(price="999999999999999.91")
        self.changes[60] = dict(price="999999999999999.92")
        marks = self.build().five
        signals, _ = classified(marks)
        self.assertEqual((signals[1].index, signals[1].opens), (11, "long"))
        self.assertEqual(signals[1].completed, sr._Pair(10, "short", Fraction(99999999999999991, 8000), False))
        self.assertEqual(gs._next_minute(tuple(m.candle for m in marks), marks, signals[1]), "worse")

    def test_all_44_in_one_file_and_one_candle(self):
        self.extra[4] = [(0, i, dict(price="100.01")) for i in range(44)]
        text = command(self, self.args)
        self.assertIn("Approved price exception | trades 44 | hour files 1", text)
        self.assertIn("5m candles containing a price exception 1 | open 0 | high 1 | low 0 | close 1", text)
        self.assertIn("4h candles containing a price exception 1 | open 0 | high 1 | low 0 "
                      "| 4h closes with a second decimal 0", text)
        self.assertEqual(self.build().five[0].candle.volume, D("0.098"))

    def test_same_day_number_in_another_month_or_year(self):
        for first in (date(2026, 12, 21), date(2027, 11, 21)):
            with self.subTest(first=first):
                self.period(first=first)
                self.changes[0] = dict(price="100.01")
                self.refused()
