"""Synthetic signal histories and UTC minute files for the offline report."""

import errno
import io
import os
import sys
import unittest
from calendar import timegm
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from decimal import Decimal as D, Inexact, Rounded, localcontext
from fractions import Fraction
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from btclab import signal_report as sr, trade_import
from btclab.candles import Candle
from btclab.hull import hull_suite
from btclab.research.records import MINUTE, ResearchError
from btclab.supertrend import supertrend


JAN = timegm((2026, 1, 1, 0, 0, 0)) * 1000
FIVE = 5 * MINUTE
FOUR = 240 * MINUTE
FREE = 2**31
MEMORY_LIMIT = "available physical memory or remaining commit capacity below 2 GiB or unknown"
OUT_OF_MEMORY = "insufficient memory for signal report"
FILE_ERROR = "cannot read candle files or folder"
WRITE_ERROR = "cannot write signal report"
REASON_ERROR = "cannot determine why the signal report failed"


def candles(closes, frame="5m", first=JAN, delays=None):
    bars = []
    span = FIVE if frame == "5m" else FOUR
    for i, price in enumerate(map(D, closes)):
        start = first + i * span
        end = start + span
        at = end + (delays or {}).get(i, 1)
        bars.append(Candle("BTCUSDT", "last", frame, start, end, at,
                           price, price, price, price, None))
    return bars


def reversals():
    return candles([100] * 10 + [80, 120, 60, 100, 30],
                   delays={10: 5000, 11: 5001, 13: 5000})


def hull_turns():
    return candles([100] * 62 + [101, 102, 90, 130, 20, 10], "4h",
                   JAN - 64 * FOUR, {62: 5000, 64: 5001, 66: 5000})


class SignalTests(unittest.TestCase):
    def test_first_possible_supertrend_flip_and_fractional_closes(self):
        bars = candles(["101.5"] * 10 + ["121.8"])
        # Candle 10 has midpoint 106.5 and ATR 1. Its close is below the lower band of 103.5.
        bars[9] = replace(bars[9], open=D("108.5"), high=D("111.5"))
        bars[10] = replace(bars[10], open=D("110.3"), low=D("110.3"))
        events, _ = sr._classify(bars, supertrend(bars))
        self.assertEqual(events, [
            sr._Signal(9, "short", "used", "short"),
            sr._Signal(10, "long", "used", "long", sr._Pair(9, "short", Fraction(6, 5), False)),
        ])
        text = sr._strategy(bars, "5m")
        self.assertIn("candles 11 | warm-up 9 | partly covered from 2026-01-01 00:45 UTC", text)
        self.assertIn("mean -20.0000% | median -20.0000% | above zero 0.0000%", text)

    def test_supertrend_late_long_then_short_preserves_first_short(self):
        bars = reversals()
        events, active = sr._classify(bars, supertrend(bars))
        self.assertEqual(events, [
            sr._Signal(10, "short", "used", "short"),
            sr._Signal(11, "long", "late"),
            sr._Signal(12, "short", "ignored"),
            sr._Signal(13, "long", "used", "long", sr._Pair(10, "short", Fraction(5, 4), True)),
            sr._Signal(14, "short", "used", "short", sr._Pair(13, "long", Fraction(3, 10), False)),
        ])
        self.assertEqual(active, events[-1])
        text = sr._strategy(bars, "5m")
        self.assertIn("unfinished pair short opened 2026-01", text)
        self.assertIn("long signals 2 | used 1 | late 1 | ignored 0", text)
        self.assertIn("short signals 3 | used 2 | late 0 | ignored 1", text)
        self.assertIn("Completed pairs 2 | long 1 | short 1 | containing a late signal 1", text)
        self.assertIn("mean -47.5000% | median -47.5000% | above zero 0.0000%", text)
        self.assertIn("Break-even fee per side none", text)
        self.assertIn("Next minute | openings 3", text)

    def test_supertrend_late_short_then_long_preserves_first_long(self):
        bars = candles([100] * 10 + [80, 120, 60, 100, 30], delays={12: 5001})
        events, active = sr._classify(bars, supertrend(bars))
        self.assertEqual(events, [
            sr._Signal(10, "short", "used", "short"),
            sr._Signal(11, "long", "used", "long", sr._Pair(10, "short", Fraction(3, 2), False)),
            sr._Signal(12, "short", "late"),
            sr._Signal(13, "long", "ignored"),
            sr._Signal(14, "short", "used", "short", sr._Pair(11, "long", Fraction(1, 4), True)),
        ])
        self.assertEqual(active, events[-1])
        self.assertIn("mean -62.5000% | median -62.5000%", sr._strategy(bars, "5m"))

    def test_hull_on_time_buy_immediately_after_late_first_buy_opens(self):
        bars = candles([100] * 62 + [101, 102, 90], "4h", delays={62: 5001, 63: 5000})
        events, active = sr._classify(bars, hull_suite(bars))
        self.assertEqual(events, [
            sr._Signal(62, "buy", "late"),
            sr._Signal(63, "buy", "used", "long"),
            sr._Signal(64, "sell", "used", None, sr._Pair(63, "long", Fraction(15, 17), False)),
        ])
        self.assertIsNone(active)
        text = sr._strategy(bars, "4h")
        self.assertIn("buy signals 2 | used 1 | late 1 | ignored 0", text)
        self.assertIn("mean -11.7647% | median -11.7647%", text)

    def test_hull_reopens_after_a_sell_and_counts_late_sell_while_flat(self):
        bars = hull_turns()
        bars[64] = replace(bars[64], available_at=bars[64].end + 5000)
        bars[67] = replace(bars[67], available_at=bars[67].end + 5001)
        # After buys at 101 and 130, the next minutes open at 99 and 130.
        # Using the closes of 102 and 20 would give different diagnostics.
        bars[63] = replace(bars[63], open=D(99), low=D(99))
        bars[66] = replace(bars[66], open=D(130), high=D(130))
        events, active = sr._classify(bars, hull_suite(bars))
        self.assertEqual(events, [
            sr._Signal(62, "buy", "used", "long"),
            sr._Signal(63, "buy", "ignored"),
            sr._Signal(64, "sell", "used", None, sr._Pair(62, "long", Fraction(90, 101), False)),
            sr._Signal(65, "buy", "used", "long"),
            sr._Signal(66, "sell", "used", None, sr._Pair(65, "long", Fraction(2, 13), False)),
            sr._Signal(67, "sell", "late"),
        ])
        self.assertIsNone(active)
        text = sr._strategy(bars, "4h")
        self.assertIn("sell signals 3 | used 2 | late 1 | ignored 0", text)
        self.assertIn("Completed pairs 2 | containing a late signal 0", text)
        self.assertIn("openings 2 | worse 0 (0.0000%) | equal 1 (50.0000%) | better 1 (50.0000%)", text)

    def test_hull_late_sell_and_buys_across_months_keep_candle_63(self):
        bars = hull_turns()
        events, active = sr._classify(bars, hull_suite(bars))
        self.assertEqual(events, [
            sr._Signal(62, "buy", "used", "long"),
            sr._Signal(63, "buy", "ignored"),
            sr._Signal(64, "sell", "late"),
            sr._Signal(65, "buy", "ignored"),
            sr._Signal(66, "sell", "used", None, sr._Pair(62, "long", Fraction(20, 101), True)),
            sr._Signal(67, "sell", "ignored"),
        ])
        self.assertIsNone(active)
        text = sr._strategy(bars, "4h")
        total, months = text.split("\n2025-12 |")
        dec, jan = months.split("\n2026-01 |")
        self.assertIn("unfinished pair none", total)
        self.assertIn("Completed pairs 1 | containing a late signal 1", total)
        self.assertIn("buy signals 3 | used 1 | late 0 | ignored 2", total)
        self.assertIn("sell signals 3 | used 1 | late 1 | ignored 1", total)
        self.assertIn("Next minute | openings 1 | worse 1 (100.0000%)", total)
        self.assertIn("candles 64 | warm-up 62 | partly covered from 2025-12-31 16:00 UTC", dec)
        self.assertIn("buy signals 2 | used 1 | late 0 | ignored 1", dec)
        self.assertIn("Completed pairs 0", dec)
        self.assertIn("mean N/A | median N/A | above zero N/A", dec)
        self.assertIn("Break-even fee per side N/A", dec)
        self.assertIn("candles 4 | warm-up 0", jan)
        self.assertIn("Completed pairs 1 | containing a late signal 1", jan)
        self.assertIn("mean -80.1980% | median -80.1980% | above zero 0.0000%", jan)
        self.assertIn("Next minute | openings 0 | worse 0 (N/A)", jan)
        self.assertNotIn("short", text)
        self.assertIn("unfinished pair long opened 2025-12", sr._strategy(bars[:66], "4h"))

    def test_late_first_signal_never_opens_or_marks_the_next_pair(self):
        bars = candles([100] * 10 + [80, 120, 60], delays={10: 5001, 11: 5000, 12: 5000})
        events, active = sr._classify(bars, supertrend(bars))
        self.assertEqual(events, [
            sr._Signal(10, "short", "late"),
            sr._Signal(11, "long", "used", "long"),
            sr._Signal(12, "short", "used", "short", sr._Pair(11, "long", Fraction(1, 2), False)),
        ])
        self.assertEqual(active, events[-1])
        bars = candles([100] * 62 + [101, 90, 80], "4h", delays={62: 5001, 63: 5001})
        events, active = sr._classify(bars, hull_suite(bars))
        self.assertEqual(events, [sr._Signal(62, "buy", "late"), sr._Signal(63, "sell", "late"),
                                  sr._Signal(64, "sell", "ignored")])
        self.assertIsNone(active)
        text = sr._strategy(bars, "4h")
        self.assertIn("unfinished pair none", text)
        self.assertIn("Completed pairs 0", text)
        self.assertIn("worse 0 (N/A) | equal 0 (N/A) | better 0 (N/A) | not available 0 (N/A)", text)

    def test_signal_waits_for_an_older_candle(self):
        for bars, calculate, i in ((reversals(), supertrend, 10), (hull_turns(), hull_suite, 62)):
            bars[1] = replace(bars[1], available_at=bars[i].end + 5001)
            events, active = sr._classify(bars[:i + 1], calculate(bars[:i + 1]))
            self.assertEqual([(e.index, e.kind) for e in events], [(i, "late")])
            self.assertIsNone(active)

    def test_several_late_signals_mark_one_pair_even_if_same_direction(self):
        bars = hull_turns()
        for i in (63, 65):
            bars[i] = replace(bars[i], available_at=bars[i].end + 5001)
        text = sr._strategy(bars, "4h")
        self.assertIn("buy signals 3 | used 1 | late 2 | ignored 0", text)
        self.assertIn("Completed pairs 1 | containing a late signal 1", text)
        bars[64] = replace(bars[64], available_at=bars[64].end + 5000)
        events, _ = sr._classify(bars, hull_suite(bars))
        self.assertEqual(events[2].completed, sr._Pair(62, "long", Fraction(90, 101), True))

    def test_every_prefix_keeps_all_classes_and_completed_pairs(self):
        for bars, calculate in ((reversals(), supertrend), (hull_turns(), hull_suite)):
            full, _ = sr._classify(bars, calculate(bars))
            for n in range(len(bars) + 1):
                with self.subTest(strategy=calculate.__name__, length=n):
                    prefix = bars[:n]
                    events, _ = sr._classify(prefix, calculate(prefix))
                    self.assertEqual(events, [s for s in full if s.index < n])

    def test_next_minute_for_both_directions_uses_open_not_close(self):
        for delta, short, long in ((-1, "worse", "better"), (0, "equal", "equal"), (1, "better", "worse")):
            bars = candles([100] * 10 + [80, 120, 60])
            bars[11] = replace(bars[11], open=D(80 + delta), low=D(80 + delta))
            bars[12] = replace(bars[12], open=D(120 + delta), high=D(120 + delta))
            for n, expected in ((11, ["not available"]), (12, [short, "not available"]),
                                (13, [short, long, "not available"])):
                prefix = bars[:n]
                events, _ = sr._classify(prefix, supertrend(prefix))
                self.assertEqual([sr._next_minute(prefix, s) for s in events], expected)
            if delta:
                self.assertIn("worse 1 (33.3333%) | equal 0 (0.0000%) | better 1 (33.3333%) | "
                              "not available 1 (33.3333%)", sr._strategy(bars, "5m"))

    def test_warmup_spans_months_with_a_signal_on_candle_63(self):
        bars = candles(range(100, 163), "4h", JAN - 6 * FOUR)
        text = sr._strategy(bars[:62], "4h")
        self.assertIn("Whole period | candles 62 | warm-up 62 | not covered", text)
        self.assertIn("buy signals 0", text)
        self.assertIn("sell signals 0", text)
        text = sr._strategy(bars, "4h")
        self.assertIn("2025-12 | candles 6 | warm-up 6 | not covered", text)
        self.assertIn("2026-01 | candles 57 | warm-up 56 | partly covered from 2026-01-10 08:00 UTC", text)
        self.assertIn("buy signals 1 | used 1", text)
        self.assertIn("not available 1 (100.0000%)", text)
        self.assertIn("unfinished pair long opened 2026-01", text)
        self.assertIn("mean N/A | median N/A | above zero N/A", text)

    def test_month_of_signal_open_and_pair_completion_and_pooled_statistics(self):
        # The long signal at 60 opens at 23:55. The three moves are +25%, +20%, -100%.
        bars = candles([100] * 10 + [80, 40, 60, 120, 72, 144], first=JAN - 13 * FIVE)
        text = sr._strategy(bars, "5m")
        total, months = text.split("\n2025-12 |")
        dec, jan = months.split("\n2026-01 |")
        self.assertIn("Completed pairs 3 | long 1 | short 2", total)
        self.assertIn("mean -18.3333% | median 20.0000% | above zero 66.6667%", total)
        self.assertIn("Break-even fee per side none", total)
        self.assertIn("candles 13 | warm-up 9 | partly covered from 2025-12-31 23:40 UTC", dec)
        self.assertIn("long signals 1 | used 1", dec)
        self.assertIn("Completed pairs 1 | long 0 | short 1", dec)
        self.assertIn("mean 25.0000% | median 25.0000% | above zero 100.0000%", dec)
        self.assertIn("Break-even fee per side 14.2857%", dec)
        self.assertIn("Next minute | openings 2 | worse 2 (100.0000%)", dec)
        self.assertIn("Completed pairs 2 | long 1 | short 1", jan)
        self.assertIn("mean -40.0000% | median -40.0000% | above zero 50.0000%", jan)
        self.assertIn("Break-even fee per side none", jan)

    def test_equal_entry_value_fee_pays_on_both_sides(self):
        bars = candles([100] * 10 + [80, 40, 60, 120, 72])
        with localcontext() as context:
            context.prec = 2
            context.traps[Inexact] = context.traps[Rounded] = True
            events, _ = sr._classify(bars, supertrend(bars))
            text = sr._strategy(bars, "5m")
        pairs = [s.completed for s in events if s.completed]
        moves, gross, base, scale = sr._measure(pairs)
        self.assertEqual(moves, [Fraction(1, 4), Fraction(1, 5)])
        self.assertEqual(Fraction(gross, scale), Fraction(9, 20))
        fee = Fraction(gross, base)
        self.assertEqual(fee, Fraction(9, 79))
        # Entry values of 100 imply exit values of 75 and 120.
        self.assertEqual(25 + 20 - fee * (100 + 75) - fee * (100 + 120), 0)
        self.assertIn("mean 22.5000% | median 22.5000% | above zero 100.0000%", text)
        self.assertIn("Break-even fee per side 11.3924%", text)

    def test_zero_movement_and_total_and_even_middle_two(self):
        pairs = [sr._Pair(i, "long", Fraction(x, 10), False) for i, x in enumerate((12, 10, 15, 3))]
        # The first three movements are +20%, 0%, +50% in chronological order.
        three = sr._movements(pairs[:3])
        self.assertIn("mean 23.3333% | median 20.0000% | above zero 66.6667%", three)
        # At equal entry values of 100 the fee base is 220 + 200 + 250.
        self.assertIn("Break-even fee per side 10.4478%", three)
        text = sr._movements(pairs)
        self.assertIn("mean 0.0000% | median 10.0000% | above zero 50.0000%", text)
        self.assertIn("Break-even fee per side none", text)

    def test_decide_sign_before_rounding_and_round_ties_to_even(self):
        n = 10**15
        # 1/(n-1) - 1/n is positive even though both display as zero.
        pairs = [sr._Pair(0, "long", Fraction(n, n - 1), False),
                 sr._Pair(1, "short", Fraction(n + 1, n), False)]
        text = sr._movements(pairs)
        self.assertIn("mean 0.0000% | median 0.0000% | above zero 50.0000%", text)
        self.assertIn("Break-even fee per side 0.0000%", text)
        self.assertEqual(sr._percent(-1, 2_000_000), "-0.0000%")
        self.assertEqual(sr._percent(3, 2_000_000), "0.0002%")
        self.assertEqual(sr._percent(5, 2_000_000), "0.0002%")


def month_file(offset, missing=None, days=1):
    # One trade per minute. The two boundary hours are shared by both files.
    data = bytearray(b"start,open,high,low,close,volume,trades,first_id,last_id,available_at\n")
    stop = offset + days * 1440
    for i in range(offset, stop):
        if i == missing:
            continue
        t, number = JAN + i * MINUTE, 100_000 + i
        if i < 0:
            price = 123450 if i < -5 else 98760
        else:
            price = 49380 if i < 5 else 74070
        at = t + MINUTE + (5000 if i == -1 else 1)
        data.extend((f"{t}," + f"{price}.0," * 4 + f"0.001,1,{number},{number},{at}\n").encode())
    for i in range(offset - 60, stop + 1, 60):
        t, number = JAN + i * MINUTE, 100_000 + i
        digest = sha256(str(t).encode()).hexdigest()
        data.extend(f"source,{t},{digest},{number},{number + 59},{t},{t + 59 * MINUTE}\n".encode())
    return bytes(data) + f"sha256,{sha256(data).hexdigest()}\n".encode()


def buffered_output(destination, line_buffering=False, *, nested=False):
    class Raw(io.RawIOBase):
        def writable(self):
            return True

        def write(self, data):
            return destination(data)

    buffer = io.BufferedWriter(Raw())
    if nested:
        buffer = io.BufferedWriter(buffer)
    return io.TextIOWrapper(buffer, encoding="utf-8", line_buffering=line_buffering)


class CommandTests(unittest.TestCase):
    def setUp(self):
        self.memory = self.enterContext(patch.object(trade_import, "_free_memory", return_value=FREE))
        self.args = ["synthetic", "2025-12-31", "2026-01-02"]

    def files(self, missing=None, january_days=1):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.args[0] = str(root)
        files = {root / "BTCUSDT-1m-2025-12.csv": month_file(-1440),
                 root / "BTCUSDT-1m-2026-01.csv": month_file(0, missing, january_days)}
        for path, data in files.items():
            path.write_bytes(data)
        return files

    def command(self, args=None, reason=None):
        out, error = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(error):
            code = sr.main(self.args if args is None else args)
        if reason:
            self.assertEqual((code, out.getvalue(), error.getvalue()), (1, "", reason + "\n"))
        else:
            self.assertEqual((code, error.getvalue()), (0, ""))
        return out.getvalue()

    def test_two_month_files_one_run_per_strategy_and_fixed_statements(self):
        files = self.files()
        with patch.object(sr, "supertrend", wraps=supertrend) as trend, \
                patch.object(sr, "hull_suite", wraps=hull_suite) as hull, \
                patch.object(trade_import, "load_candles", wraps=trade_import.load_candles) as load:
            text = self.command()
        self.assertEqual({p: p.read_bytes() for p in Path(self.args[0]).iterdir()}, files)
        self.assertEqual(load.call_count, 2)
        for function, count in ((trend, 576), (hull, 12)):
            function.assert_called_once()
            self.assertEqual(len(function.call_args.args[0]), count)
        for statement in (
            "Signal-only screening | UTC [2025-12-31, 2026-01-02)",
            "No fills, no protective stop, no account result, no funding (unknown)",
            "Not an approval of a strategy", "No parity with TradingView (A9 is INCOMPLETE)",
            "equal entry value per pair", "same rate on entry and exit values",
            "a diagnostic, not an executable price", "modeled taker fee 0.05% per side (assumption)",
        ):
            self.assertIn(statement, text)
        for detail in (self.args[0], "BTCUSDT", "98760", "74070", "23:55", str(JAN)):
            self.assertNotIn(detail, text)
        trend, hull = text.split("Hull Suite (4h, long only)")
        self.assertIn("SuperTrend (5m) | unfinished pair long opened 2026-01", trend)
        self.assertIn("Whole period | candles 576 | warm-up 9", trend)
        self.assertIn("2025-12 | candles 288 | warm-up 9 | partly covered from 2025-12-31 00:45 UTC", trend)
        dec, jan = trend.split("\n2026-01 |")
        self.assertIn("Completed pairs 0", dec)
        self.assertIn("Next minute | openings 1 | worse 1 (100.0000%)", dec)
        self.assertIn("candles 288 | warm-up 0", jan)
        self.assertIn("Completed pairs 1 | long 0 | short 1", jan)
        self.assertIn("mean 25.0000% | median 25.0000% | above zero 100.0000%", jan)
        self.assertIn("Break-even fee per side 14.2857%", jan)
        self.assertIn("Whole period | candles 12 | warm-up 12 | not covered", hull)
        self.assertEqual(hull.count("candles 6 | warm-up 6 | not covered"), 2)

    def test_missing_one_minute_refuses_the_report(self):
        self.files(missing=123)
        self.command(reason="discontinuity in minutes, numbers or availability")

    def test_bad_minute_fields_never_become_reasons(self):
        files = self.files()
        path = Path(self.args[0]) / "BTCUSDT-1m-2026-01.csv"
        lines = files[path].splitlines(keepends=True)
        for column, value in (
            (0, b"bad-start"), (1, b"123.4.5"), (4, b"bad-close"), (5, b"bad-volume"),
            (6, b"1.5"), (7, b"100000.0"), (8, b"100000.0"), (9, b"7.5"),
        ):
            with self.subTest(column=column):
                cells = lines[1].rstrip(b"\n").split(b",")
                cells[column] = value
                body = lines[0] + b",".join(cells) + b"\n" + b"".join(lines[2:-1])
                path.write_bytes(body + f"sha256,{sha256(body).hexdigest()}\n".encode())
                self.command(reason="invalid candle data")

    def test_folder_exists_fails_after_the_folder_check(self):
        self.files()
        root = Path(self.args[0]).resolve()
        exists = Path.exists
        checks = 0

        def fail_second(path):
            nonlocal checks
            if path == root:
                checks += 1
                if checks == 2:
                    raise OSError(5, "synthetic", str(root))
            return exists(path)

        with patch.object(Path, "exists", fail_second):
            self.command(reason=FILE_ERROR)
        self.assertEqual(checks, 2)

    def test_resolution_errors_on_folder_and_nested_month_path(self):
        files = self.files()
        root = Path(self.args[0]).resolve()
        resolve = Path.resolve
        for target in (root, root / next(iter(files)).name):
            for kind in (OSError, RuntimeError, ValueError, TypeError):
                def fail(path, *args, **kwargs):
                    if path == target:
                        raise kind(f"cannot resolve: {path}")
                    return resolve(path, *args, **kwargs)

                with self.subTest(folder=target == root, error=kind), patch.object(Path, "resolve", fail):
                    self.command(reason=FILE_ERROR if kind is OSError else "invalid candle folder")

    def test_unreadable_month_does_not_print_its_path(self):
        self.files()
        with patch.object(Path, "open", side_effect=OSError(5, "synthetic", self.args[0])):
            self.command(reason=FILE_ERROR)

    def test_file_read_failure_during_second_strategy_discards_first(self):
        self.files()
        opened = Path.open
        for kind, reason in ((OSError, FILE_ERROR), (MemoryError, OUT_OF_MEMORY)):
            class BrokenReader(io.BytesIO):
                def readline(self, size):
                    raise kind("read failed: private value")

            reads = 0

            def fail_third(path, mode):
                nonlocal reads
                reads += 1
                return BrokenReader() if reads == 3 else opened(path, mode)

            with self.subTest(error=kind), patch.object(Path, "open", fail_third):
                self.command(reason=reason)
                self.assertEqual(reads, 3)

    def test_memory_errors_before_and_during_calculation_and_formatting(self):
        def load(folder, first, end, timeframe):
            return reversals() if timeframe == "5m" else hull_turns()

        with patch.object(trade_import, "load_candles", load):
            for module, name in ((trade_import, "_dates"), (sr, "supertrend"), (sr, "hull_suite"),
                                 (sr, "_classify"), (sr, "_section"), (sr, "report")):
                with self.subTest(stage=name), patch.object(module, name, side_effect=MemoryError("private")):
                    self.command(reason=OUT_OF_MEMORY)

    def test_unknown_messages_are_never_echoed(self):
        for error, reason in (
            (ResearchError("unexpected field: 100000.0\nprivate"), "invalid candle data"),
            (RuntimeError("unexpected error: private"), "cannot build signal report"),
            (ArithmeticError("unexpected value: 7.5"), "cannot build signal report"),
        ):
            with self.subTest(error=type(error)), patch.object(sr, "report", side_effect=error):
                self.command(reason=reason)

    def test_output_failure_before_any_text_is_written(self):
        for write, flush in ((OSError("private destination"), None), (0, None),
                             (len("complete\n"), OSError("private destination"))):
            out, err = io.StringIO(), io.StringIO()
            with self.subTest(write=write), patch.object(sr, "report", return_value="complete"), \
                    redirect_stdout(out), redirect_stderr(err), patch.object(out, "write", side_effect=[write]), \
                    patch.object(out, "flush", side_effect=flush):
                code = sr.main(self.args)
            self.assertEqual((code, out.getvalue(), err.getvalue()), (1, "", WRITE_ERROR + "\n"))

    def test_buffered_failure_never_retries_on_flush_or_close(self):
        for line in (False, True):
            for permanent in (False, True):
                attempts = []
                received = bytearray()

                def write(data):
                    attempts.append(len(data))
                    if permanent or len(attempts) == 1:
                        raise OSError(errno.ENOSPC, "private destination")
                    received.extend(data)
                    return len(data)

                err = io.StringIO()
                with self.subTest(line=line, permanent=permanent), redirect_stderr(err):
                    with buffered_output(write, line) as out, redirect_stdout(out), \
                            patch.object(sr, "report", return_value="complete"):
                        code = sr.main(self.args)
                        self.assertEqual((code, err.getvalue()), (1, WRITE_ERROR + "\n"))
                        self.assertEqual(len(attempts), 1)
                        out.flush()
                    self.assertEqual((len(attempts), received, err.getvalue()), (1, b"", WRITE_ERROR + "\n"))

    def test_buffered_success_drains_prior_text_and_finishes_short_writes(self):
        received = bytearray()

        def write(data):
            chunk = data[:3]
            received.extend(chunk)
            return len(chunk)

        err = io.StringIO()
        with buffered_output(write, nested=True) as out, redirect_stdout(out), redirect_stderr(err), \
                patch.object(sr, "report", return_value="first\nsecond"):
            out.write("prior ")
            code = sr.main(self.args)
            expected = os.linesep.join(("prior first", "second", "")).encode()
            self.assertEqual((code, received, err.getvalue()), (0, expected, ""))
        self.assertEqual(received, expected)

    def test_no_delayed_tail_after_destination_accepts_a_prefix(self):
        for stalled in (None, 0, OSError(errno.ENOSPC, "private destination")):
            received = bytearray()
            attempts = []

            def write(data):
                attempts.append(len(data))
                if len(attempts) == 2:
                    if isinstance(stalled, OSError):
                        raise stalled
                    return stalled
                chunk = data[:3]
                received.extend(chunk)
                return len(chunk)

            err = io.StringIO()
            with self.subTest(stalled=stalled), buffered_output(write) as out, redirect_stdout(out), \
                    redirect_stderr(err), patch.object(sr, "report", return_value="complete"):
                code = sr.main(self.args)
                self.assertEqual((code, err.getvalue()), (1, WRITE_ERROR + "\n"))
                out.flush()
            self.assertEqual((received, len(attempts)), (b"com", 2))

    def test_failure_choosing_reason_has_no_private_context(self):
        for kind in (MemoryError, RecursionError, RuntimeError, OSError):
            private = ResearchError("private month file and value")
            private.__cause__ = ValueError("private field")
            failure = kind("private diagnostic")
            contexts = []

            def choose(exc):
                contexts.append(sys.exception())
                raise failure

            with self.subTest(kind=kind), patch.object(sr, "report", side_effect=private), \
                    patch.object(sr, "_refusal", choose):
                self.command(reason=OUT_OF_MEMORY if kind is MemoryError else REASON_ERROR)
                self.assertEqual(contexts, [None])
                self.assertIsNone(failure.__context__)

    def test_broken_stderr_cannot_chain_or_retry_private_errors(self):
        for selection_fails in (False, True):
            private = ResearchError("private file: private value")
            failure = OSError(errno.ENOSPC, "private destination")
            writes = []

            def write(data):
                writes.append((bytes(data), sys.exception()))
                raise failure

            choice = RecursionError("private diagnostic") if selection_fails else None
            expected = REASON_ERROR if selection_fails else "invalid candle data"
            out = io.StringIO()
            with self.subTest(selection_fails=selection_fails), redirect_stdout(out), \
                    patch.object(sr, "report", side_effect=private), \
                    patch.object(sr, "_refusal", wraps=sr._refusal, side_effect=choice):
                with buffered_output(write, line_buffering=True) as err, redirect_stderr(err):
                    code = sr.main(self.args)
                    err.flush()
                self.assertEqual((code, out.getvalue()), (1, ""))
                self.assertEqual(writes, [((expected + os.linesep).encode(), None)])
                self.assertIsNone(failure.__context__)
                self.assertIsNone(failure.__cause__)

    def test_dates_argument_count_and_repository(self):
        with patch.object(trade_import, "load_candles", side_effect=AssertionError("unexpected read")):
            self.command(self.args[:-1], "expected FOLDER FIRST END")
            self.command(self.args + ["extra"], "expected FOLDER FIRST END")
            self.command(self.args[:2] + ["invalid"], "invalid UTC date")
            self.command(self.args[:2] + ["2025-12-31"], "invalid day range")
            self.command(self.args[:2] + ["2027-01-02"], "period exceeds 366 days")
        self.command([str(Path(__file__).resolve().parent), *self.args[1:]], "folder inside repository")
        self.files()
        self.command(self.args[:2] + ["2027-01-01"], "missing minutes")

    def test_memory_while_loading(self):
        self.files(january_days=2)
        # After the outer check, the importer checks December, January and its second day.
        for passed, bad, opened, aggregated in (
            (1, FREE - 1, 0, 0), (2, None, 1, 1), (3, OSError(), 2, 1),
        ):
            self.memory.side_effect = [FREE] * passed + [bad] + [FREE] * 10
            with self.subTest(passed=passed), \
                    patch.object(Path, "open", autospec=True, side_effect=Path.open) as read, \
                    patch.object(trade_import, "aggregate", wraps=trade_import.aggregate) as aggregate:
                self.command(reason=MEMORY_LIMIT)
                self.assertEqual((read.call_count, aggregate.call_count), (opened, aggregated))

    def test_memory_before_each_calculation_and_no_partial_report(self):
        for frame, name in (("5m", "supertrend"), ("4h", "hull_suite")):
            for bad in (FREE - 1, None, OSError()):
                self.memory.return_value = FREE
                self.memory.side_effect = None

                def load(folder, first, end, timeframe):
                    if timeframe == frame:
                        self.memory.side_effect = [bad]
                    return candles([100] * 12, timeframe)

                with self.subTest(frame=frame, bad=bad), patch.object(trade_import, "load_candles", load), \
                        patch.object(sr, name, side_effect=AssertionError("calculated with low memory")):
                    self.command(reason=MEMORY_LIMIT)
