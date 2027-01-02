"""Synthetic store-to-report comparisons and UT Bot pair histories."""

import io
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from fractions import Fraction
from hashlib import sha256
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from btclab import gap_screening as gs, minute_store as ms, signal_report as sr
from btclab import store_screening as ss, trade_import as ti
from btclab.hull import hull_suite
from btclab.research.records import MINUTE
from btclab.supertrend import supertrend
from btclab.ut_bot import ut_bot
from tests.test_gap_screening import DAY, FREE, MEMORY, NS, ONE, classified, entry, midnight, name, trade
from tests.test_minute_store import FRAMES, PRICE_DAY, TIME_DAY, StoreHours, command


def compare(marks, events=None):
    if events is None:
        events, _ = classified(marks, ut_bot)
    return ss._comparisons(tuple(m.candle for m in marks), marks, events)


class ScreeningTests(StoreHours):
    def prices(self, start, values):
        for i, price in enumerate(values, start):
            for j in range(5*i, 5*i+5):
                self.changes[j] = dict(price=str(price))

    def five(self):
        return ss._screen(ms._parse(ms._build(*self.args))).five

    def check_equal(self):
        expected = gs._build(*self.args)
        original = gs.report(*self.args)
        digest = self.write()
        store = ms._read(self.path, digest)
        actual = ss._screen(store)
        self.assertEqual(actual, expected)
        for old, new in ((expected.five, actual.five), (expected.four, actual.four)):
            for a, b in zip(old, new, strict=True):
                if a.candle:
                    for key in ("open", "high", "low", "close", "volume"):
                        self.assertEqual(str(getattr(a.candle, key)), str(getattr(b.candle, key)))
        text = command(self, ss, [self.path, digest])
        # Only fixed statements and the inserted section may differ.
        self.assertEqual(text.split("\n\n")[-4:-2], original.split("\n\n")[-3:-1])
        self.assertEqual(text.split("\n\n")[-1], original.split("\n\n")[-1]+"\n")
        self.assertTrue(text.split("\n\n")[-2].startswith("UT Bot (5m) |"))
        return text

    def test_undamaged_report_and_marks(self):
        self.prices(10, [80, 40, 60])
        self.changes[1] = dict(kind="NA", receipt=(self.time(10)+5000)*NS+1)
        self.omit = {16, 17, 18}
        self.assertIn("confirming trade received late 0 | calculated availability late 2", self.check_equal())

    def test_both_exceptions_and_gaps_over_two_months(self):
        self.period(45, TIME_DAY)
        price = 44*1440
        self.prices(10, [80, 40, 60])
        self.changes[60]["event"] = self.time(60)-1
        self.prices(price//5 + 10, ["80.04", "40", "60.03", "90", "70.05"])
        self.changes[price+239] = dict(price="100.05")
        for i, c in enumerate((101, 102, 90, 130), 62):
            self.changes[(i+1)*240-1] = dict(price=str(c))
        self.gaps = {0: 1, 8: 1, 24*1440+2: 4, price+55: 5}
        text = self.check_equal()
        self.assertIn("approved timestamp exception used yes", text)
        self.assertIn("Approved price exception | trades 16 | hour files 3", text)
        self.assertIn("4h closes with a second decimal 1", text)
        hull = text.split("Hull Suite (4h, long only) |")[1]
        self.assertIn("unfinished pair", hull)
        self.assertIn("sell signals", hull)
        self.assertIn("2026-11 | candles", hull)

    def test_missing_five_and_unconfirmed_four_keep_quality_and_statements(self):
        self.omit = set(range(10, 15))
        self.gaps = {240: 1}
        text = self.check_equal()
        for statement in (
            "Built from a minute store", "Trade files were not read again", "Signal-only",
            "No fills, no protective stop, no account result, no funding (unknown)",
            "Not an approval of a strategy", "No parity with TradingView (A9 is INCOMPLETE)",
            "does not replace the strict screening", "Unbroken numbers do not prove completeness",
            "conservative convention", "observed receipts only", "5,000 ms", "favours shorter pairs",
            "Reproduction is no proof of accuracy", "no bound on the error",
            "Incomplete volume is marked and no strategy used it", "Absent numbers do not measure missing volume",
            "UT Bot is approximate and exploratory", "ATR, line and signals for an unknown time",
            "line is no protective stop", "ten warm-up candles", "SuperTrend (5m) | refused",
            "UT Bot (5m) | refused | at least one 5m interval without a market trade",
            "Hull Suite (4h, long only) | refused | at least one 4h close is not confirmed",
        ):
            self.assertIn(statement, text)

    def test_store_alone_no_record_trades_or_arrow(self):
        self.changes[22] = dict(price="123456.7")
        digest = self.write()
        accesses = []

        def opened(path, mode):
            accesses.append((path, mode))
            self.assertEqual(path, self.path)
            return self.opened(path, mode)

        with patch.object(Path, "open", opened), patch.object(gs, "_entries", side_effect=AssertionError), \
                patch.object(ti, "read_trades", side_effect=AssertionError), \
                patch.object(ti, "_bytes", side_effect=AssertionError), \
                patch.dict(sys.modules, {"pyarrow": None, "pyarrow.parquet": None, "pyarrow.compute": None}), \
                patch.object(sys, "argv", ["store_screening", self.path, digest]):
            text = command(self, ss, None)
        self.assertEqual(accesses, [(self.path, "rb")])
        for detail in (str(self.path), digest, "BTCUSDT", "123456.7", "650083", "parquet", str(self.start)):
            self.assertNotIn(detail, text)

    def test_prefix_of_rows_candles_signals_pairs_and_restarts(self):
        self.period(12)
        self.gaps = {52: 1, 70: 2, 16*60+2: 1, 11*1440+10: 3}
        self.prices(10, [80, 40, 60, 120, 72, 144])
        self.prices(286, [80, 40, 60, 120, 72])
        for i, price in enumerate((101, 102, 90, 130, 20, 10), 62):
            self.changes[(i+1)*240-1] = dict(price=str(price))
        self.args[-1] = str(DAY + 11*ONE)
        # A special trade first at midnight makes the final diagnostic N/A in both runs.
        self.changes[11*1440] = dict(kind="NA")
        short = ms._parse(ms._build(*self.args))
        self.args[-1] = str(DAY + 12*ONE)
        full = ms._parse(ms._build(*self.args))
        self.assertEqual(short.rows, full.rows[:11*1440])
        for frame, width in FRAMES:
            left, right = ms._candles(short, frame), ms._candles(full, frame)
            self.assertEqual(left, right[:11*1440//width])
            for calculate, comparison in ((supertrend, gs._comparisons), (ut_bot, ss._comparisons),
                                          (hull_suite, None)):
                if frame != ("4h" if calculate == hull_suite else "5m"):
                    continue
                a, b = (tuple(interval.mark for interval in series) for series in (left, right))
                old, _ = classified(a, calculate)
                new, _ = classified(b, calculate)
                self.assertTrue(any(e.completed for e in old))
                self.assertEqual(old, [e for e in new if e.index < len(a)])
                if comparison:
                    original = comparison(tuple(m.candle for m in a), a, old)
                    extended = comparison(tuple(m.candle for m in b), b, new)
                    self.assertEqual(original, {i: v for i, v in extended.items() if i < len(a)})

    def test_deadlines_unknown_before_late_and_ignored_pair_mark(self):
        self.prices(10, [80, 120, 60, 100, 30, 110])
        for i, delay in ((55, 5000), (60, 5001), (70, 5001), (80, 5000)):
            self.changes.setdefault(i, {})["receipt"] = (self.time(i)+delay)*NS
        self.gaps = {70: 1}
        marks = self.five()[:16]
        events, active = classified(marks, ut_bot)
        self.assertEqual(events, [
            sr._Signal(10, "short", "used", "short"), sr._Signal(11, "long", "late"),
            sr._Signal(12, "short", "ignored"), sr._Signal(13, "long", "unknown"),
            sr._Signal(14, "short", "ignored"),
            sr._Signal(15, "long", "used", "long", sr._Pair(10, "short", Fraction(11, 8), True)),
        ])
        self.assertEqual(active, events[-1])
        self.assertEqual(compare(marks), {15: "affected"})
        self.gaps = {55: 1}
        self.assertEqual(classified(self.five()[:11], ut_bot), ([sr._Signal(10, "short", "unknown")], None))

    def test_printed_late_and_ignored_ut_signals_in_both_directions(self):
        # The final seven candles alternate directions. Each late reversal
        # leaves the original pair open, so the next signal is ignored.
        self.prices(281, [80, 120, 60, 100, 30, 110, 50])
        for minute in (283*5, 286*5):
            self.changes[minute]["receipt"] = (self.time(minute)+5001)*NS
        section = command(self, ss, [self.path, self.write()]).split("\n\n")[-2]
        self.assertTrue(section.startswith("UT Bot (5m) |"))
        whole, month = section.split("\n2026-01 |")
        for block in (whole, month):
            self.assertIn("  long signals 3 | used 1 | late 1 | unknown 0 | ignored 1", block.splitlines())
            self.assertIn("  short signals 4 | used 2 | late 1 | unknown 0 | ignored 1", block.splitlines())
            self.assertIn("Completed pairs 2 | long 1 | short 1 | containing a late or unknown signal 2", block)

    def test_printed_ut_pair_comparisons_including_both_exclusions(self):
        self.prices(10, [80, 40, 60])
        self.prices(25, [80, 120, 60, 100])
        self.prices(281, [80, 40, 60, 120, 72, 144, 30])
        self.gaps = {15*5+2: 1, 284*5+2: 1}
        # 10-12 is initial. 12-25 and 283-285 cross damage. 25-26, 285-286
        # and 286-287 start in warm-up. The restart has no long at 26, so
        # 26-27 differs. It reproduces 27-28, 28-281 and 281-283.
        section = command(self, ss, [self.path, self.write()]).split("\n\n")[-2]
        self.assertTrue(section.startswith("UT Bot (5m) |"))
        whole, month = section.split("\n2026-01 |")
        for block in (whole, month):
            self.assertIn("Completed pairs 10 | long 5 | short 5 | containing a late or unknown signal 0", block)
            self.assertIn("  Restart comparison | completed pairs 10 | comparable 5 | reproduced 4 | not reproduced 1",
                          block.splitlines())
            self.assertIn("  Not comparable | affected candle 2 | warm-up 3", block.splitlines())
            self.assertIn("  Reproduced pairs 4 | in the stretch starting with the period 1", block.splitlines())

    def test_last_and_first_candle_signals_count_only_in_their_own_month(self):
        self.period(2)
        # After a flat 100 the last January candle crosses down to 80
        # (line 82), then the first February candle crosses up to 100 (line 96.2).
        self.prices(287, [80, 100])
        section = command(self, ss, [self.path, self.write()]).split("\n\n")[-2]
        self.assertTrue(section.startswith("UT Bot (5m) |"))
        whole, months = section.split("\n2026-01 |")
        january, february = months.split("\n2026-02 |")
        for block, longs, shorts in ((whole, 1, 1), (january, 0, 1), (february, 1, 0)):
            for direction, count in (("long", longs), ("short", shorts)):
                self.assertIn(f"  {direction} signals {count} | used {count} | late 0 | unknown 0 | ignored 0",
                              block.splitlines())

    def test_month_of_completion_next_minute_movement_fee_and_warmup(self):
        self.period(2)
        self.prices(287, [80, 40, 60])
        self.changes[1445] = dict(price="80")
        self.changes[1450] = dict(kind="NA")
        text = command(self, ss, [self.path, self.write()]).split("\n\n")[-2]
        whole, months = text.split("\n2026-01 |")
        jan, feb = months.split("\n2026-02 |")
        self.assertIn("UT Bot (5m) | unfinished pair long opened 2026-02", whole)
        self.assertIn("Continuous run | approximate and exploratory", whole)
        self.assertIn("candles 576 | warm-up 10 | partly covered from 2026-01-31 00:50 UTC", whole)
        self.assertIn("Completed pairs 0", jan)
        self.assertIn("Next minute | openings 1 | worse 1 (100.0000%)", jan)
        self.assertIn("warm-up 0", feb)
        self.assertIn("not available 1 (100.0000%)", feb)
        for block in (whole, feb):
            self.assertIn("Completed pairs 1 | long 0 | short 1 | containing a late or unknown signal 0", block)
            # Short from 80 to 60. Gross 20/80, break-even 20/140.
            self.assertIn("mean 25.0000% | median 25.0000% | above zero 100.0000%", block)
            self.assertIn("Break-even fee per side 14.2857% | modeled taker fee 0.05%", block)
            self.assertIn("Reproduced pairs 1 | in the stretch starting with the period 1", block)

    def test_pair_across_damage_endpoints_and_priority(self):
        self.prices(10, [80, 40, 60, 120, 72, 144])
        self.assertEqual(compare(self.five()[:16]), {12: "initial", 14: "initial", 15: "initial"})
        self.gaps[67] = 1
        self.assertEqual(compare(self.five()[:16]), {12: "initial", 14: "affected", 15: "warm-up"})
        self.gaps = {62: 1, 77: 1}
        self.assertEqual(compare(self.five()[:16]), {12: "affected", 14: "affected", 15: "affected"})

    def test_exactly_ten_warmup_candles_on_restart(self):
        self.gaps[47] = 1  # Restart at index 10. Indices 19 and 20 open the first two pairs.
        self.prices(19, [80, 120, 60, 100])
        marks = self.five()[:23]
        self.assertEqual(compare(marks), {20: "warm-up", 21: "not reproduced", 22: "reproduced"})
        events, _ = classified(marks, ut_bot)
        wrong = replace(events[-1], completed=replace(events[-1].completed, direction="long"))
        self.assertEqual(compare(marks, [wrong]), {22: "not reproduced"})

    def test_different_completion_then_reproduced_and_exact_price_in_restart(self):
        self.period(first=PRICE_DAY)
        self.gaps[52] = 1
        self.changes.update({51: dict(price="150"), 52: dict(price="50"), 54: dict(price="101")})
        self.prices(21, [60, 66, 95, "40.01", "90.09"])
        marks = self.five()[:26]
        # Restarted line at 21 is 64. Continuous ATR still exceeds 7 from the range of 100.
        self.assertEqual([e.index for e in classified(marks, ut_bot)[0]], [10, 21, 23, 24, 25])
        self.assertEqual([11+e.index for e in classified(marks[11:], ut_bot)[0]], [21, 22, 24, 25])
        with patch.object(ss, "ut_bot", wraps=ut_bot) as calculate:
            self.assertEqual(compare(marks), {21: "affected", 23: "not reproduced",
                                              24: "not reproduced", 25: "reproduced"})
        self.assertEqual(calculate.call_args.args[0], tuple(m.candle for m in marks[11:]))
        pair = classified(marks, ut_bot)[0][-1].completed
        self.assertEqual(pair.ratio, Fraction(9009, 4001))


class CommandTests(StoreHours):
    def setUp(self):
        super().setUp()
        self.gaps[62] = 1
        self.call = [self.path, self.write()]

    def test_fixed_reasons_from_arguments_through_formatting(self):
        for args in (self.call[:-1], self.call+["extra"]):
            command(self, ss, args, "expected STORE SHA256")
        command(self, ss, [self.path, "0"*64], "store digest mismatch")
        for module, stage in ((ms, "_snapshot"), (ms, "_parse"), (ms, "_candles"), (gs, "_quality"),
                              (gs, "supertrend"), (ss, "ut_bot"), (ss, "_comparisons"),
                              (gs, "_section"), (gs, "hull_suite"), (sr, "_movements")):
            with self.subTest(stage=stage), patch.object(module, stage, side_effect=RuntimeError("private 1.2")):
                command(self, ss, self.call, "cannot build signal report")
        with patch.object(ss, "report", side_effect=MemoryError("private")):
            command(self, ss, self.call, "insufficient memory for signal report")
        self.path.write_bytes(b"private\n")
        command(self, ss, [self.path, sha256(b"private\n").hexdigest()], "invalid minute store")
        self.path.unlink()
        command(self, ss, self.call, "cannot read minute store")

    def test_memory_at_read_continuous_runs_both_stretches_and_hull(self):
        for passed in range(8):
            self.memory.side_effect = [FREE]*passed + [None if passed%2 else FREE-1]
            with patch.object(gs, "supertrend", wraps=supertrend) as trend, \
                    patch.object(ss, "ut_bot", wraps=ut_bot) as bot, \
                    patch.object(gs, "hull_suite", wraps=hull_suite) as hull:
                command(self, ss, self.call, MEMORY)
                self.assertEqual(trend.call_count, min(3, max(0, passed-1)))
                self.assertEqual(bot.call_count, min(3, max(0, passed-4)))
                hull.assert_not_called()

    def test_output_and_broken_reason_channels(self):
        for module in (ss, ms):
            with patch.object(ms, "_refusal", side_effect=MemoryError("private")):
                command(self, module, [], "cannot determine reason for failure")
            with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err, \
                    patch.object(err, "write", side_effect=OSError("private")) as write:
                self.assertEqual(module.main([]), 1)
                self.assertEqual(out.getvalue(), "")
                write.assert_called_once()
        with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err, \
                patch.object(out, "write", return_value=0):
            self.assertEqual(ss.main(self.call), 1)
            self.assertEqual((out.getvalue(), err.getvalue()), ("", "cannot write signal report\n"))


class FileTests(unittest.TestCase):
    def files(self, encode):
        root = Path(self.enterContext(TemporaryDirectory()))
        raw, record, store = root / "raw", root / "record", root / "minutes"
        lines = []
        for h in range(-1, 25):
            path = raw / name(DAY, h)
            path.parent.mkdir(parents=True)
            encode(h, path)
            lines.append(entry(DAY, h, path.read_bytes()))
        record.write_bytes(b"".join(lines))
        args = [str(raw), str(record), str(DAY), str(DAY+ONE), str(store)]
        with patch.object(sys, "argv", ["minute_store", *args]):
            output = command(self, ms, None)
        self.assertEqual(output, sha256(store.read_bytes()).hexdigest()+"\n")
        with patch.object(ti, "read_trades", side_effect=AssertionError):
            text = command(self, ss, [store, output.strip()])
        self.assertIn("Whole period | discontinuities 1 | absent numbers 2", text)
        self.assertIn("Affected minutes 2 | affected hours 2", text)
        for section in text.split("\n\n")[-3:-1]:
            self.assertIn("short signals 1 | used 0 | late 0 | unknown 1 | ignored 0", section)
        self.assertIn("UT Bot (5m) | unfinished pair long", text)

    def rows(self, h):
        for i in range(60*h, 60*h+60):
            price = "100" if i < 55 else "80" if i < 60 else "120"
            yield trade(midnight(DAY)+i*MINUTE, 10000+i+(2 if i >= 60 else 0), price=price)

    def test_both_commands_from_files(self):
        with patch.object(ti, "_free_memory", return_value=FREE), \
                patch.object(ti, "read_trades", lambda p, data: self.rows(int(data))):
            self.files(lambda h, path: path.write_bytes(str(h).encode()))

    @unittest.skipUnless(find_spec("pyarrow"), "requires the import environment")
    def test_both_commands_from_real_parquet(self):
        import pyarrow as pa
        import pyarrow.parquet as pq

        pa.set_cpu_count(1)
        pa.set_io_thread_count(1)
        names = ("received_time", "event_time", "symbol", "trade_id", "price", "quantity",
                 "trade_time", "is_buyer_maker", "order_type")
        types = {int: pa.int64(), str: pa.string(), bool: pa.bool_()}
        schema = pa.schema([pa.field(k, types[type(v)], nullable=False)
                            for k, v in zip(names, trade(0, 1), strict=True)])

        def encode(h, path):
            rows = [dict(zip(names, r, strict=True)) for r in self.rows(h)]
            pq.write_table(pa.Table.from_pylist(rows, schema=schema), path, compression="zstd")

        self.files(encode)
