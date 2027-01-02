"""Synthetic trade evidence, canonical store bytes and five UTC timeframes."""

import io
import os
import unittest
from contextlib import ExitStack, contextmanager, redirect_stderr, redirect_stdout
from datetime import date
from decimal import Decimal as D, localcontext
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from btclab import gap_screening as gs, minute_store as ms, trade_import as ti
from btclab.research.records import MINUTE, ResearchError
from tests.test_gap_screening import DAY, FREE, MEMORY, NS, ONE, Hours
from tests.test_trade_import import oversized


FRAMES = (("5m", 5), ("15m", 15), ("1h", 60), ("4h", 240), ("1d", 1440))
PRICE_DAY = date(2026, 11, 21)
TIME_DAY = date(2026, 10, 8)
IO_ERROR = "cannot read inputs or write minute store"


def command(test, module, args, reason=None):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = module.main(args)
    if reason is None:
        test.assertEqual((code, err.getvalue()), (0, ""))
    else:
        test.assertEqual((code, out.getvalue(), err.getvalue()), (1, "", reason + "\n"))
    return out.getvalue()


@contextmanager
def no_name_changes():
    with ExitStack() as stack:
        operations = [stack.enter_context(patch.object(os, name, side_effect=AssertionError(name)))
                      for name in ("unlink", "remove", "rename", "replace", "link")]
        yield
        for operation in operations:
            operation.assert_not_called()


class StoreHours(Hours):
    """Use the frozen decoded-hour fixture and a real, separate temporary store."""

    def setUp(self):
        self.opened = Path.open
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.path = self.root / "minutes"
        super().setUp()

    def record(self, path, mode):
        if path == Path("record"):
            return super().record(path, mode)
        return self.opened(path, mode)

    def build_args(self):
        return [*self.args, str(self.path)]

    def write(self):
        output = command(self, ms, self.build_args())
        self.assertEqual(output, sha256(self.path.read_bytes()).hexdigest() + "\n")
        return output.strip()

    def load(self):
        return ms._read(self.path, self.write())

    def refused(self, reason):
        command(self, ms, self.build_args(), reason)
        self.assertEqual(list(self.root.iterdir()), [])


class EvidenceTests(StoreHours):
    def test_states_boundary_fields_and_single_millisecond_gap(self):
        self.omit = {1, 2, 3, 4, 5}
        self.changes[6] = dict(kind="NA", qty="0", price="0")
        self.changes[7] = dict(kind="INSURANCE_FUND")
        self.gaps[6] = 3
        self.extra[8] = [(2, 0, dict(price="121.2", qty="0.003"))]
        store = self.load()
        self.assertEqual([r.state for r in store.rows[:10]],
                         ["incomplete"] + ["unverified"]*6 + ["empty", "incomplete", "observed"])
        lines = self.path.read_bytes().splitlines()
        self.assertEqual(lines[0], b"btclab-minutes,1,BTCUSDT,last,2026-01-31,2026-02-01")
        self.assertEqual(lines[1], (f"{self.start},incomplete,100.0,100.0,100.0,100.0,0.002,650061,650061,"
                                    f"650065,{self.time(6)*NS+1},{self.time(6)+1},0").encode())
        for i in range(1, 6):
            self.assertEqual(lines[i+1], (f"{self.time(i)},unverified,,,,,,,,650065,"
                                          f"{self.time(6)*NS+1},{self.time(6)+1},0").encode())
        self.assertEqual(lines[1441:1443], [
            f"gap,650061,650065,{self.start},{self.time(6)}".encode(),
            f"gap,650067,650070,{self.time(8)},{self.time(8)}".encode(),
        ])
        self.assertEqual(lines[1443:], [
            f"source,{self.time(h*60)},{sha256(str(h).encode()).hexdigest()}".encode() for h in range(-1, 25)
        ])
        r = store.rows[8]
        self.assertEqual((r.open, r.high, r.low, r.close, r.volume, r.first, r.last, r.boundary),
                         (100, D("121.2"), 100, D("121.2"), D(".005"), 650067, 650070, 650071))
        self.assertEqual((store.gaps[0], store.absent[0]), (2, 5))
        self.assertEqual(self.decodes, list(range(-1, 25)))
        self.assertEqual(self.reads, self.decodes * 2)

    def test_timestamp_alone_makes_minutes_unverified(self):
        self.period(first=TIME_DAY)
        self.omit = {58, 59}
        self.changes[60] = dict(kind="NA", event=self.time(60)-1)
        store = self.load()
        self.assertTrue(store.exception_used)
        self.assertFalse(store.gaps or store.absent)
        self.assertEqual([r.state for r in store.rows[57:62]],
                         ["observed", "empty", "unverified", "unverified", "observed"])
        self.assertEqual([r.boundary for r in store.rows[57:61]], [650119, 650119, 650119, 650120])
        for row in store.rows[58:61]:
            self.assertEqual(row[2:9], (None,)*7)
        self.assertEqual([i for i, flag in enumerate(store.affected) if flag], [59, 60])

    def test_several_discontinuities_within_one_minute(self):
        self.extra[4] = [(2, 1, dict(price="120")), (3, 2, dict(kind="NA")), (1, 59999, dict(price="90"))]
        store = self.load()
        t = self.time(4)
        self.assertEqual(self.path.read_bytes().splitlines()[1441:1444], [
            f"gap,650065,650068,{t},{t+1}".encode(),
            f"gap,650068,650072,{t+1},{t+2}".encode(),
            f"gap,650072,650074,{t+2},{t+59999}".encode(),
        ])
        self.assertEqual(list(store.after), [650068, 650072, 650074])
        self.assertEqual((dict(store.gaps), dict(store.absent)), ({0: 3}, {0: 6}))
        self.assertEqual([i for i, flag in enumerate(store.affected) if flag], [4])
        self.assertEqual(store.rows[4][1:10], ("incomplete", 100, 120, 90, 90, D(".006"), 650065, 650074, 650075))
        bar = ms._candles(store, "5m")[0]
        self.assertEqual((bar.observed_volume, bar.volume_complete, bar.mark.candle.volume), (D(".014"), False, None))
        self.assertTrue(bar.mark.confirmed and bar.mark.next_minute)

    def test_gap_at_every_boundary_and_period_clipping(self):
        self.period(2)
        self.gaps = {-1: 20, 0: 1, 5: 2, 15: 3, 60: 4, 240: 5, 1440: 6, 2880: 7, 2881: 20}
        self.changes[1439] = dict(ms=59999)
        self.changes[2880] = dict(ms=1)
        store = self.load()
        self.assertEqual(dict(store.gaps), {0: 6, 1: 1})
        self.assertEqual(dict(store.absent), {0: 21, 1: 7})
        touched = [0, 4, 5, 14, 15, 59, 60, 239, 240, 1439, 1440, 2879]
        self.assertEqual([i for i, r in enumerate(store.rows) if r.state == "incomplete"], touched)
        for frame, width in FRAMES:
            bars = ms._candles(store, frame)
            self.assertEqual(len(bars), 2880//width)
            self.assertEqual({i for i, b in enumerate(bars) if b.mark.affected}, {i//width for i in touched})
            for i, b in enumerate(bars):
                end = (i+1)*width
                self.assertEqual((b.mark.candle.start, b.mark.candle.end), (self.time(i*width), self.time(end)))
                self.assertEqual(b.mark.confirmed, end not in self.gaps)
                self.assertEqual(b.mark.next_minute, end not in self.gaps and end < 2880)
                self.assertEqual(b.observed_volume, D(".002")*width)
                self.assertEqual(b.volume_complete, not b.mark.affected)
                self.assertEqual(b.mark.candle.volume, None if b.mark.affected else D(".002")*width)

    def test_no_market_candle_empty_or_unverified_across_month(self):
        self.period(2)
        self.omit = set(range(1434, 1446))
        self.changes.update({i: dict(kind="NA") for i in range(10, 20)})
        self.gaps[15] = 3
        store = self.load()
        five = ms._candles(store, "5m")
        for i, state, proof in ((2, "unverified", 15), (3, "unverified", 20),
                                (287, "empty", 1446), (288, "empty", 1446)):
            b = five[i]
            self.assertEqual((b.state, b.available_at, b.mark.receipt_ns),
                             (state, self.time(proof)+1, self.time(proof)*NS+1))
            self.assertIsNone(b.mark.candle)
            self.assertIsNone(b.observed_volume)
            self.assertFalse(b.volume_complete or b.mark.confirmed or b.mark.next_minute)
        first, second = ms._candles(store, "1d")
        self.assertEqual(first.available_at, self.time(1446)+1)
        self.assertTrue(first.mark.confirmed)
        self.assertFalse(first.mark.next_minute)
        self.assertEqual(first.observed_volume, D("2.848"))
        self.assertEqual(second.mark.candle.volume, D("2.868"))

    def test_special_proof_and_market_proof_are_different(self):
        self.changes[239] = dict(kind="NA", ms=59999)
        self.changes[240] = dict(kind="INSURANCE_FUND", receipt=(self.time(240)+5)*NS)
        self.changes[238] = dict(price="99")
        for gap, skip, confirmed, following in (
            (238, 0, True, True), (239, 0, False, False), (240, 0, False, False),
            (241, 1, True, False), (241, 0, True, True),
        ):
            self.gaps = {gap: 1}
            self.extra[240] = [(skip, 59999, dict(price="111"))]
            store = ms._parse(ms._build(*self.args))
            for frame, width in FRAMES[:-1]:
                mark = ms._candles(store, frame)[240//width-1].mark
                self.assertEqual((mark.confirmed, mark.next_minute, mark.candle.close), (confirmed, following, 99))
                self.assertEqual(mark.receipt_ns, (self.time(240)+5)*NS)
                self.assertEqual(mark.candle.available_at, self.time(240)+5)

    def test_latest_receipt_and_delayed_end_file(self):
        self.changes[2] = dict(kind="NA", receipt=(self.time(15)+5000)*NS+1)
        self.omit.update(range(1441, 1500))
        self.changes[1440] = dict(ms=-1, price="108", receipt=self.time(1440)*NS)
        self.changes[1500] = dict(ms=-60*MINUTE, kind="NA", receipt=self.time(1500)*NS)
        store = self.load()
        self.assertEqual(self.decodes, list(range(-1, 26)))
        self.assertEqual(self.reads, self.decodes*2)
        self.assertEqual([r.available_at for r in store.rows[1:15]], [self.time(15)+5001]*14)
        self.assertEqual(store.rows[14].receipt_ns, self.time(15)*NS+1)
        self.assertEqual(ms._candles(store, "15m")[0].available_at, self.time(15)+5001)
        self.assertEqual(store.rows[-1].close, 108)
        self.assertEqual(store.rows[-1].available_at, self.time(1500))
        self.assertTrue(store.rows[-1].boundary > store.rows[-1].last)

    def test_timestamp_marks_preceding_minute_even_after_first_proof(self):
        self.period(first=TIME_DAY)
        t = self.time(60)
        self.extra[60] = [(0, 0, dict(event=t-1))]
        store = self.load()
        self.assertIn(f"\ntime,{t},{t-1},{t}\n".encode(), self.path.read_bytes())
        self.assertEqual([i for i, f in enumerate(store.affected) if f], [59, 60])
        self.assertTrue(store.exception_used)
        self.assertTrue(all(b.mark.confirmed for b in ms._candles(store, "5m")))

    def test_same_minute_second_trade_after_gap_can_confirm_close(self):
        self.extra[4] = [(1, 59999, dict(price="80"))]
        self.extra[5] = [(2, 0, dict(price="120"))]
        store = self.load()
        a, b = store.rows[4:6]
        self.assertEqual((a.first, a.last, a.boundary, b.first, b.last),
                         (650065, 650067, 650068, 650068, 650071))
        mark = ms._candles(store, "5m")[0].mark
        self.assertTrue(mark.affected and mark.confirmed and mark.next_minute)
        self.assertEqual(mark.candle.close, 80)

    def test_period_extension_across_gap_keeps_midnight_proof(self):
        self.period(2)
        self.gaps[1440] = 2
        self.changes[1440] = dict(ms=1)
        full = ms._parse(ms._build(*self.args))
        self.args[-1] = str(DAY+ONE)
        short = self.load()
        self.assertEqual(short.rows, full.rows[:1440])
        self.assertEqual(short.rows[-1].state, "incomplete")
        self.assertEqual(short.rows[-1].receipt_ns, (self.time(1440)+1)*NS+1)
        for frame, width in FRAMES:
            self.assertEqual(ms._candles(short, frame), ms._candles(full, frame)[:1440//width])

    def test_exact_prices_and_volumes_all_frames_on_one_minute(self):
        self.period(first=PRICE_DAY)
        self.changes[0] = dict(price="100.0200", qty="123456789012345.001000")
        self.extra[0] = [(0, 1, dict(price="999999999999999.91"+"0"*50)),
                         (2, 2, dict(price="99.95")), (0, 3, dict(price="100.05"))]
        self.changes.update({i: dict(kind="NA") for i in range(1, 1440)})
        with localcontext() as ctx:
            ctx.prec = 3
            store = self.load()
            row = store.rows[0]
            self.assertEqual(row.exceptions, 4)
            self.assertEqual(row.volume, D("123456789012345.007"))
            self.assertIn(f"\nprice,{self.start},4\n".encode(), self.path.read_bytes())
            for frame, _ in FRAMES:
                interval = ms._candles(store, frame)[0]
                self.assertEqual(interval.state, "incomplete")
                self.assertTrue(interval.mark.confirmed)
                self.assertFalse(interval.volume_complete)
                self.assertEqual(interval.observed_volume, D("123456789012345.007"))
                self.assertIsNone(interval.mark.candle.volume)
                for bar in (row, interval.mark.candle):
                    self.assertEqual(tuple(str(getattr(bar, key)) for key in ("open", "high", "low", "close")),
                                     ("100.02", "999999999999999.91", "99.95", "100.05"))

    def test_price_limits_and_outside_period_accounting(self):
        self.period(first=PRICE_DAY)
        self.extra[0] = [(0, 0, dict(price="100.01"))]*42
        self.changes = {60: dict(price="100.02"), 1439: dict(price="100.03")}
        store = self.load()
        self.assertEqual(list(store.price_hours.values()), [42, 1, 1])
        self.assertEqual(sum(r.exceptions for r in store.rows), 44)
        self.assertEqual(ms._candles(store, "1d")[0].mark.candle.volume, D("2.964"))
        self.path.unlink()
        self.extra[0].append((0, 0, dict(price="100.01")))
        self.refused("invalid price or quantity")
        self.extra[0] = self.extra[0][:1]
        self.changes[120] = dict(price="100.01")
        self.refused("invalid price or quantity")
        self.period(first=PRICE_DAY-ONE)
        self.changes[1499] = dict(price="100.01")
        store = self.load()
        self.assertEqual(store.price_hours, {self.time(1440): 1})
        self.assertEqual(sum(r.exceptions for r in store.rows), 0)

    def test_strict_importer_all_fields_and_scales(self):
        self.changes = {i: dict(price=str(90+i%17)) for i in range(1440)}
        self.changes[10]["receipt"] = (self.time(20)+5000)*NS+1
        self.extra[0] = [(0, 0, dict(price="123456789012345.70", qty="0.00100")),
                         (0, 0, dict(kind="NA"))]
        store = self.load()
        folder = self.root / "strict"
        ti.import_days(self.args[0], folder, *self.args[2:])
        for frame, _ in FRAMES:
            strict = ti.load_candles(folder, *self.args[2:], frame)
            intervals = ms._candles(store, frame)
            self.assertEqual(tuple(b.mark.candle for b in intervals), strict)
            for b, expected in zip(intervals, strict, strict=True):
                self.assertTrue(b.mark.confirmed and b.volume_complete)
                for field in ("open", "high", "low", "close", "volume"):
                    self.assertEqual(getattr(b.mark.candle, field).as_tuple(), getattr(expected, field).as_tuple())


class RefusalTests(StoreHours):
    def test_arity_period_and_dates(self):
        for args in (self.build_args()[:-1], self.build_args()+["unused"]):
            command(self, ms, args, "expected RAW RECORD FIRST END STORE")
        for end, reason in (("bad", "invalid UTC date"), (DAY, "invalid day range"),
                            (DAY+101*ONE, "period exceeds 100 days")):
            self.args[-1] = str(end)
            self.refused(reason)
        self.assertFalse(self.reads)

    def test_invalid_or_missing_record_and_hour_integrity(self):
        lines = self.lines
        for replacement, reason in (
            (lines[1:], "missing hour digest"), (lines+lines[-1:], "repeated hour digest"),
            (lines[:-1]+[lines[-1][:-2]], "invalid digest record"),
            ([lines[0].replace(b"binance", b"./binance")]+lines[1:], "invalid digest record"),
            ([b"0"*64 + lines[0][64:]]+lines[1:], "hour file digest mismatch"),
        ):
            self.lines = replacement
            self.refused(reason)
            self.assertFalse(self.decodes)
        self.lines = lines
        self.reads.clear()

        def change(path):
            data = self.snapshot(path)
            return data+b"x" if self.reads.count(12) == 2 else data

        with patch.object(ti, "_bytes", change):
            self.refused("hour file digest mismatch")
        self.assertEqual(self.decodes, list(range(-1, 25)))
        with patch.object(ti, "_bytes", side_effect=FileNotFoundError("private")):
            self.refused(IO_ERROR)
        self.omit = set(range(60, 120))
        self.refused("empty hour")

    def test_every_trade_field_and_last_hour_checked_to_end(self):
        def corrupt(path, data):
            for i, row in enumerate(self.decode(path, data), int(data)*60):
                if i == slot:
                    row = (*row[:column], bad, *row[column+1:])
                yield row

        number = "invalid or nonincreasing trade number"
        symbol = "wrong value type or symbol"
        price = "invalid price or quantity"
        for column, reason, values in (
            (0, symbol, [None, True]), (1, symbol, [None, True]), (2, symbol, [None, 1, "other"]),
            (3, number, [None, True, 0, -1, 2**63, 650060, 650059]),
            (4, price, [None, 1, "1.01", "", "-1", "1e1", "1"*16]),
            (5, price, [None, 1, "0.0001", "1.0001", "", "1"*16]),
            (6, symbol, [None, True]), (7, symbol, [None, 0]), (8, "unknown trade type", [None, 1, "ADL"]),
            (4, "zero market price or quantity", ["0.00"]), (5, "zero market price or quantity", ["0.000"]),
        ):
            for bad in values:
                slot = 0
                with self.subTest(column=column, bad=bad), patch.object(ti, "read_trades", corrupt):
                    self.refused(reason)
        for slot, column, bad, reason in ((-60, 3, True, number), (1499, 8, "ADL", "unknown trade type")):
            with patch.object(ti, "read_trades", corrupt):
                self.refused(reason)

    def test_times_including_exception_scope(self):
        self.period(first=TIME_DAY)
        for slot, values in (
            (-60, dict(ms=ti._EARLIEST-1-self.time(-60), receipt=self.time(-60)*NS+1)),
            (0, dict(receipt=self.start*NS)), (0, dict(event=self.start+1)),
            (0, dict(ms=-2, receipt=self.start*NS-1)), (0, dict(receipt=self.time(60)*NS)),
            (1, dict(ms=-MINUTE-1, receipt=self.time(1)*NS, kind="NA")),
            (60, dict(event=self.time(60)-2)), (120, dict(event=self.time(120)-1)),
            (60, dict(event=self.time(60)-1, receipt=self.time(60)*NS)),
        ):
            self.changes = {slot: values}
            self.refused("invalid trade times")
        self.changes = {i: dict(event=self.time(i)-1) for i in (60, 61)}
        self.refused("invalid trade times")
        self.omit = set(range(1, 60))
        self.changes = {0: dict(ms=-1, receipt=self.start*NS),
                        60: dict(ms=-60*MINUTE, event=self.start-1, receipt=self.time(60)*NS)}
        self.refused("invalid trade times")

    def test_price_exception_scope(self):
        self.period(first=PRICE_DAY)
        for i, args in ((-1, {}), (1440, {}), (0, dict(ms=-1, receipt=self.start*NS)),
                        (0, dict(kind="NA")), (0, dict(kind="INSURANCE_FUND")),
                        (0, dict(price="1.001")), (0, dict(price="1.01001")), (0, dict(qty="1.0001"))):
            self.changes = {i: {"price": "1.01"} | args}
            self.refused("invalid price or quantity")

    def test_memory_before_record_hour_recheck_write_and_readback(self):
        for n, bad in ((0, None), (1, FREE-1), (26, OSError()), (27, None), (52, FREE-1),
                       (53, None), (54, FREE-1)):
            self.reads.clear()
            self.memory.side_effect = [FREE]*n+[bad]
            with no_name_changes():
                if n == 54:
                    command(self, ms, self.build_args(), MEMORY)
                    self.assertEqual(list(self.root.iterdir()), [self.path])
                    self.assertEqual(self.path.read_bytes(), b"")
                else:
                    self.refused(MEMORY)
            self.assertEqual(len(self.reads), max(0, min(52, n-1)))

    def test_existing_target_untouched_before_any_trade_read(self):
        self.path.write_bytes(b"preserve")
        identity = self.path.stat().st_ino
        with no_name_changes():
            command(self, ms, self.build_args(), "store already exists")
        self.assertFalse(self.reads)
        self.assertFalse(self.decodes)
        self.assertEqual(self.path.read_bytes(), b"preserve")
        self.assertEqual(self.path.stat().st_ino, identity)

    def test_lookup_error_before_any_trade_read(self):
        self.path.write_bytes(b"preserve")
        for error in (PermissionError("private"), OSError("private")):
            with no_name_changes(), patch.object(os, "lstat", side_effect=error) as lookup:
                command(self, ms, self.build_args(), IO_ERROR)
            lookup.assert_called_once_with(self.path)
            self.assertFalse(self.reads)
            self.assertFalse(self.decodes)
            self.assertEqual(self.path.read_bytes(), b"preserve")

    def test_create_failure_after_pass_leaves_nothing(self):
        with no_name_changes(), patch.object(io, "FileIO", side_effect=OSError("private")) as create:
            self.refused(IO_ERROR)
        create.assert_called_once_with(self.path, "x+")
        self.assertEqual(self.decodes, list(range(-1, 25)))
        self.assertEqual(self.reads, self.decodes * 2)

    def test_write_readback_and_close_failures_leave_empty_file(self):
        data = ms._build(*self.args)
        digest = sha256(data).hexdigest() + "\n"
        real_open, sync = io.FileIO, os.fsync
        for stage in ("short write", "write", "flush", "fsync", "seek", "read", "shorter", "changed", "longer",
                      "oversized", "digest flush", "close"):
            self.path = self.root / stage
            out, err = io.StringIO(), io.StringIO()
            opened = []

            def create(path, mode):
                stream = real_open(path, mode)
                opened.append(stream)
                if stage == "short write":
                    write = stream.write
                    stream.write = lambda buf: write(buf[:10])
                elif stage == "oversized":
                    stream.read = Mock(side_effect=AssertionError("read oversized file"))
                elif stage in ("write", "flush", "seek", "read", "close"):
                    original = getattr(stream, stage)

                    def fail(*args):
                        setattr(stream, stage, original)
                        if stage == "write":
                            original(args[0][:10])
                        raise OSError("private")

                    setattr(stream, stage, fail)
                return stream

            def synced(fd):
                if stage == "fsync":
                    raise OSError("private")
                sync(fd)
                if stage == "shorter":
                    os.ftruncate(fd, 1)
                elif stage == "oversized":
                    os.ftruncate(fd, (64 << 20)+1)
                elif stage in ("changed", "longer"):
                    os.lseek(fd, 0, os.SEEK_SET if stage == "changed" else os.SEEK_END)
                    os.write(fd, b"!")

            if stage == "digest flush":
                out.flush = Mock(side_effect=OSError("private"))
            with self.subTest(stage=stage):
                with no_name_changes(), patch.object(ms, "_build", return_value=data), \
                        patch.object(io, "FileIO", create), patch.object(os, "fsync", synced), \
                        redirect_stdout(out), redirect_stderr(err):
                    self.assertEqual(ms.main(self.build_args()), 1)
                reason = IO_ERROR
                if stage == "short write":
                    reason = "incomplete store write"
                elif stage in ("shorter", "changed", "longer"):
                    reason = "store readback mismatch"
                elif stage == "oversized":
                    reason = "store size exceeds 64 MiB"
                    opened[0].read.assert_not_called()
                elif stage == "digest flush":
                    reason = "cannot write store digest"
                self.assertEqual(err.getvalue(), reason + "\n")
                self.assertEqual(out.getvalue(), digest if stage in ("digest flush", "close") else "")
                self.assertEqual(len(opened), 1)
                self.assertTrue(opened[0].closed)
                self.assertEqual(self.path.read_bytes(), b"")

    def test_private_failure_messages_and_digest_write_rollback(self):
        for module, stage in ((ti, "_dates"), (ti, "_folder"), (gs, "_entries"), (ti, "_bytes"),
                              (ti, "read_trades"), (gs, "_candle_price"), (ms, "_publish")):
            with patch.object(module, stage, side_effect=RuntimeError("private 123.45")):
                self.refused("cannot build minute store")
        with patch.object(ms, "_build", side_effect=MemoryError("private")):
            self.refused("insufficient memory for minute store")
        with patch.object(ms, "_refusal", side_effect=OSError("private")):
            command(self, ms, [], "cannot determine reason for failure")
        err = io.StringIO()
        with no_name_changes(), redirect_stdout(io.StringIO()) as out, redirect_stderr(err), \
                patch.object(out, "write", side_effect=OSError("private")):
            self.assertEqual(ms.main(self.build_args()), 1)
        self.assertEqual((out.getvalue(), err.getvalue()), ("", "cannot write store digest\n"))
        self.assertEqual(list(self.root.iterdir()), [self.path])
        self.assertEqual(self.path.read_bytes(), b"")


class PublicationTests(StoreHours):
    def test_missing_folder_before_any_trade_read(self):
        self.path = self.root / "missing" / "minutes"
        self.refused("store folder does not exist")
        self.assertFalse(self.reads)
        self.assertFalse(self.decodes)

    def test_pass_then_one_exclusive_file_through_digest_flush_and_close(self):
        real_open, sync = io.FileIO, os.fsync
        stages = []
        opened = []

        def snapshot(path):
            self.assertEqual(list(self.root.iterdir()), [])
            return self.snapshot(path)

        def create(path, mode):
            self.assertEqual((path, mode), (self.path, "x+"))
            self.assertEqual(self.decodes, list(range(-1, 25)))
            self.assertEqual(self.reads, self.decodes * 2)
            self.assertEqual(self.memory.call_count, 54)
            self.assertEqual(list(self.root.iterdir()), [])
            stream = real_open(path, mode)
            opened.append(stream)
            for name in ("write", "flush", "seek", "read", "close"):
                original = getattr(stream, name)

                def track(*args, method=original, stage=name):
                    stages.append(stage)
                    if stage == "read":
                        self.assertEqual(self.memory.call_count, 55)
                    return method(*args)

                setattr(stream, name, track)
            return stream

        def synced(fd):
            self.assertEqual(fd, opened[0].fileno())
            sync(fd)
            stages.append("fsync")

        def flushed():
            self.assertFalse(opened[0].closed)
            self.assertTrue(out.getvalue())
            stages.append("digest")

        with no_name_changes(), patch.object(ti, "_bytes", snapshot), patch.object(io, "FileIO", create), \
                patch.object(os, "fsync", synced), redirect_stdout(io.StringIO()) as out, \
                redirect_stderr(io.StringIO()) as err, patch.object(out, "flush", flushed):
            self.assertEqual(ms.main(self.build_args()), 0)
        self.assertEqual(len(opened), 1)
        self.assertTrue(opened[0].closed)
        self.assertEqual(stages[:stages.index("close")+1],
                         ["write", "flush", "fsync", "seek", "read", "read", "digest", "close"])
        self.assertEqual(err.getvalue(), "")
        self.assertEqual(out.getvalue(), sha256(self.path.read_bytes()).hexdigest() + "\n")
        self.assertEqual(list(self.root.iterdir()), [self.path])

    def test_another_file_takes_name_during_pass(self):
        identities = []

        def snapshot(path):
            data = self.snapshot(path)
            if len(self.reads) == 40:
                self.path.write_bytes(b"preserve")
                identities.append(self.path.stat().st_ino)
            return data

        with no_name_changes(), patch.object(ti, "_bytes", snapshot):
            command(self, ms, self.build_args(), "store already exists")
        self.assertEqual(self.decodes, list(range(-1, 25)))
        self.assertEqual(self.reads, self.decodes * 2)
        self.assertEqual(list(self.root.iterdir()), [self.path])
        self.assertEqual(self.path.read_bytes(), b"preserve")
        self.assertEqual(identities, [self.path.stat().st_ino])

    def test_readback_and_emptying_follow_open_file_even_if_name_now_points_elsewhere(self):
        # Model a name change without relying on OS support for moving an open file.
        real_open = io.FileIO
        data = ms._build(*self.args)
        for failure in (False, True):
            self.path = self.root / ("failed" if failure else "successful")
            owned = self.path.with_suffix(".owned")
            identities = []

            def create(path, mode):
                stream = real_open(owned, mode)
                with real_open(path, "x") as other:
                    other.write(b"preserve")
                    identities.append(os.fstat(other.fileno()).st_ino)
                return stream

            with self.subTest(failure=failure), no_name_changes(), patch.object(ms, "_build", return_value=data), \
                    patch.object(io, "FileIO", side_effect=create) as opened, \
                    patch.object(io, "open", side_effect=AssertionError) as by_path, \
                    patch("builtins.open", side_effect=AssertionError) as by_name, \
                    patch.object(os, "open", side_effect=AssertionError) as by_fd:
                if failure:
                    with patch.object(os, "fsync", side_effect=OSError("private")):
                        command(self, ms, self.build_args(), IO_ERROR)
                else:
                    self.assertEqual(command(self, ms, self.build_args()), sha256(data).hexdigest() + "\n")
                opened.assert_called_once_with(self.path, "x+")
                for reopen in (by_path, by_name, by_fd):
                    reopen.assert_not_called()
            self.assertEqual(owned.read_bytes(), b"" if failure else data)
            self.assertEqual(self.path.read_bytes(), b"preserve")
            self.assertEqual(identities, [self.path.stat().st_ino])

    def test_emptying_failure_preserves_first_reason_and_retry_refuses_leftover(self):
        real_open = io.FileIO
        opened = []

        def create(path, mode):
            stream = real_open(path, mode)
            stream.truncate = Mock(side_effect=OSError("private"))
            opened.append(stream)
            return stream

        with no_name_changes(), patch.object(io, "FileIO", create), \
                patch.object(os, "fsync", side_effect=lambda fd: os.ftruncate(fd, 1)):
            command(self, ms, self.build_args(), "store readback mismatch")
        opened[0].truncate.assert_called_once_with(0)
        self.assertTrue(opened[0].closed)
        self.assertEqual(list(self.root.iterdir()), [self.path])
        self.assertEqual(self.path.read_bytes(), b"b")
        self.reads.clear()
        with no_name_changes():
            command(self, ms, self.build_args(), "store already exists")
        self.assertFalse(self.reads)
        self.assertEqual(self.path.read_bytes(), b"b")

    def test_digest_failure_with_failed_emptying_or_already_closed_file(self):
        real_open = io.FileIO
        data = ms._build(*self.args)
        for stage in ("digest", "close"):
            self.path = self.root / stage
            out, err = io.StringIO(), io.StringIO()

            def create(path, mode):
                stream = real_open(path, mode)
                close = stream.close

                def fail_close():
                    close()
                    raise OSError("private")

                if stage == "digest":
                    stream.truncate = Mock(side_effect=OSError("private"))
                else:
                    stream.close = fail_close
                return stream

            if stage == "digest":
                out.flush = Mock(side_effect=OSError("private"))
            with self.subTest(stage=stage), no_name_changes(), patch.object(io, "FileIO", create), \
                    patch.object(ms, "_build", return_value=data), redirect_stdout(out), redirect_stderr(err):
                self.assertEqual(ms.main(self.build_args()), 1)
            self.assertEqual(err.getvalue(), ("cannot write store digest" if stage == "digest" else IO_ERROR) + "\n")
            self.assertEqual(out.getvalue(), sha256(data).hexdigest() + "\n")
            self.assertEqual(self.path.read_bytes(), data)

    def test_64_mib_build_and_read_limit(self):
        limit = 64 << 20
        with io.BytesIO() as buffer:
            buffer.seek(limit-1)
            ms._append(buffer, b"x")
            with self.assertRaisesRegex(ResearchError, "store size exceeds 64 MiB"):
                ms._append(buffer, b"x")
            with patch.object(ms, "_build", return_value=buffer.getvalue()):
                self.write()
        fixture = self.path
        self.assertEqual(fixture.stat().st_size, limit)
        self.path = self.root / "oversized"
        with fixture.open("ab") as stream:
            stream.write(b"x")
        data = fixture.read_bytes()
        self.assertEqual(len(data), limit+1)
        with patch.object(Path, "open", side_effect=AssertionError("opened oversized store")), \
                patch.object(ms, "_build", return_value=data):
            command(self, ms, self.build_args(), "store size exceeds 64 MiB")
            with self.assertRaisesRegex(ResearchError, "64 MiB"):
                ms._read(fixture, sha256(data).hexdigest())
        self.assertEqual(list(self.root.iterdir()), [fixture])


class FormatTests(StoreHours):
    def setUp(self):
        super().setUp()
        self.gaps = {5: 2, 7: 1}
        self.omit = {2, 4}
        self.digest = self.write()
        self.data = self.path.read_bytes()

    def test_identity_before_parsing_and_single_snapshot(self):
        for data, digest in ((self.data, "0"*64), (self.data[:-1], self.digest),
                             (self.data.replace(b"100.0", b"100.1", 1), self.digest),
                             (self.data+b"x", self.digest)):
            self.path.write_bytes(data)
            with patch.object(ms, "_parse", side_effect=AssertionError("parsed before verifying")):
                with self.assertRaisesRegex(ResearchError, "store digest mismatch"):
                    ms._read(self.path, digest)
        self.path.write_bytes(self.data)
        real = ms._snapshot

        def swap(path):
            data = real(path)
            path.write_bytes(b"changed")
            return data

        with patch.object(ms, "_snapshot", swap):
            self.assertEqual(len(ms._read(self.path, self.digest).rows), 1440)

    def invalid(self, data):
        self.assertNotEqual(data, self.data)
        self.path.write_bytes(data)
        with self.assertRaisesRegex(ResearchError, "invalid minute store"):
            ms._read(self.path, sha256(data).hexdigest())

    def test_older_version_refused_even_with_matching_digest(self):
        self.invalid(self.data.replace(b",1,BTCUSDT", b",0,BTCUSDT", 1))

    def test_matching_digest_wrong_format_or_states(self):
        for old, new in ((b",1,BTCUSDT", b",2,BTCUSDT"), (b"BTCUSDT", b"BTCUSD"), (b"last", b"mark"),
                         (b"2026-01-31", b"20260131"), (b"\n", b"\r\n"), (b"100.0", b"100.00"),
                         (b"100.0", b"1e2"), (b"100.0", b"0100.0"), (b"100.0", b"100"),
                         (b"0.002", b".002"), (b"0.002", b"0.0020"), (b"650061", b"0650061"),
                         (b",0\n", b",+0\n"), (b"observed", b"incomplete"), (b"incomplete", b"observed"),
                         (b"empty", b"unverified"), (b"unverified", b"empty"), (b"empty,", b"empty,0.0"),
                         (b"gap,", b"gap,0"), (b"source,", b"source,0"), (b"source", b"\xff")):
            with self.subTest(old=old, new=new):
                self.invalid(self.data.replace(old, new, 1))
        self.invalid(self.data[:-1])
        self.invalid(self.data+b"\n")

    def test_matching_digest_missing_duplicate_or_out_of_order_minutes_gaps_sources(self):
        lines = self.data.splitlines(keepends=True)
        for i in (1, 720, 1440, 1441, 1443, len(lines)-1):
            self.invalid(b"".join(lines[:i]+lines[i+1:]))
            self.invalid(b"".join(lines[:i]+lines[i-1:]))
            self.invalid(b"".join(lines[:i-1]+[lines[i], lines[i-1]]+lines[i+1:]))
        self.invalid(self.data[:-2]+b"G\n")
        self.invalid(self.data + lines[-1])

    def test_matching_digest_timestamp_and_price_evidence(self):
        for first, tag in ((TIME_DAY, b"time,"), (PRICE_DAY, b"price,")):
            self.period(first=first)
            self.changes[60] = dict(event=self.time(60)-1) if first == TIME_DAY else dict(price="0.01")
            data = ms._build(*self.args)
            lines = data.splitlines(keepends=True)
            self.assertTrue(lines[1441].startswith(tag))
            self.invalid(data.replace(lines[1441], b""))
            self.invalid(data.replace(lines[1441], lines[1441]*2))
            self.invalid(data.replace(tag, tag+b"0", 1))

    def test_oversize_or_unknown_memory_refused_unread(self):
        with oversized(self.path, 64), patch.object(Path, "open", side_effect=AssertionError("opened")):
            with self.assertRaisesRegex(ResearchError, "64 MiB"):
                ms._read(self.path, self.digest)
        for bad in (None, FREE-1, OSError()):
            self.memory.side_effect = [bad]
            with patch.object(Path, "open", side_effect=AssertionError("opened")), \
                    self.assertRaisesRegex(ResearchError, "memory"):
                ms._read(self.path, self.digest)


class LocationTests(unittest.TestCase):
    def test_private_inputs_and_store_outside_repository(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        args = [root, root / "record", DAY, DAY+ONE, root / "minutes"]
        inside = Path(__file__).resolve().parent / "synthetic-minutes"
        for i in (0, 1, 4):
            with patch.object(gs, "_entries", side_effect=AssertionError("opened")):
                command(self, ms, args[:i]+[inside]+args[i+1:], "folder inside repository")
        with self.assertRaisesRegex(ResearchError, "folder inside repository"):
            ms._read(inside, "0"*64)


@unittest.skipUnless(os.name == "nt", "Windows store location checks")
class StoreLocationTests(StoreHours):
    def setUp(self):
        folder = ti._folder
        super().setUp()
        folder(self.root)
        # Only RAW and RECORD are virtual in the decoded-hour fixture.
        self.enterContext(patch.object(ti, "_folder", lambda p: Path(p) if p in self.args[:2] else folder(p)))
        self.repo = self.root / "repository"
        self.inside = self.repo / "nested"
        self.inside.mkdir(parents=True)
        self.enterContext(patch.object(ti, "_ROOT", self.repo))
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.repo)
        self.private = self.root / "private" / "stores"
        self.private.mkdir(parents=True)
        self.path = self.private / "minutes"
        self.open_file = io.FileIO

    def junction(self, target, link):
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
        self.addCleanup(link.rmdir)
        self.assertTrue(link.samefile(target))

    def exchange(self):
        self.private.rename(self.root / "original")
        self.junction(self.inside, self.private)

    def create(self, path, mode):
        self.stream = self.open_file(path, mode)
        self.addCleanup(self.stream.close)
        self.stream.write = Mock(wraps=self.stream.write)
        self.stream.read = Mock(wraps=self.stream.read)
        truncate = self.stream.truncate
        self.size_before_cleanup = None

        def empty(size):
            # Also catch direct descriptor writes that cleanup would erase.
            self.size_before_cleanup = os.fstat(self.stream.fileno()).st_size
            return truncate(size)

        self.stream.truncate = empty
        return self.stream

    def test_exchange_during_pass_creates_nothing(self):
        def snapshot(path):
            if not self.reads:
                self.exchange()
            return self.snapshot(path)

        with patch.object(ti, "_bytes", snapshot), patch.object(io, "FileIO", wraps=self.create) as create:
            command(self, ms, self.build_args(), "folder inside repository")
        self.assertEqual(self.reads, list(range(-1, 25))*2)
        create.assert_not_called()
        self.assertEqual(list(self.inside.iterdir()), [])

    def test_exchange_at_creation_cannot_write_even_one_byte(self):
        # The repository itself also has a different spelling from the handle path.
        alias = self.root / "alias"
        self.junction(self.repo, alias)

        def exchange_and_open(path, mode):
            self.exchange()
            # Use the alias only for the handle check. Startup requires the real root.
            self.enterContext(patch.object(ti, "_ROOT", alias))
            return self.create(path, mode)

        with patch.object(io, "FileIO", exchange_and_open):
            command(self, ms, self.build_args(), "folder inside repository")
        self.stream.write.assert_not_called()
        self.assertEqual(self.size_before_cleanup, 0)
        self.assertTrue(self.stream.closed)
        self.assertEqual((self.inside / "minutes").read_bytes(), b"")

    def test_unknown_location_before_first_byte(self):
        for fault in ("unavailable", "too long", "error", "ancestor"):
            self.path = self.private / fault

            def lookup(handle, buffer, capacity, flags):
                if fault == "error":
                    raise OSError("private")
                return capacity if fault == "too long" else 0

            def create(path, mode):
                stream = self.create(path, mode)
                if fault == "ancestor":
                    stack.enter_context(patch.object(Path, "samefile", side_effect=OSError("private")))
                return stream

            with self.subTest(fault=fault), ExitStack() as stack:
                if fault != "ancestor":
                    stack.enter_context(patch.object(ms.ctypes.windll.kernel32, "GetFinalPathNameByHandleW", lookup))
                with patch.object(io, "FileIO", create):
                    command(self, ms, self.build_args(), "cannot determine store location")
                self.stream.write.assert_not_called()
                self.assertEqual(self.size_before_cleanup, 0)
                self.assertTrue(self.stream.closed)
                self.assertEqual(self.path.read_bytes(), b"")

    def test_handle_rechecked_after_comparison_before_digest(self):
        import msvcrt

        api = ms.ctypes.windll.kernel32
        real = api.GetFinalPathNameByHandleW
        for fault in ("unknown", "inside", "changed"):
            self.path = self.private / fault
            checks = []

            def lookup(handle, buffer, capacity, flags):
                self.assertEqual(handle.value, msvcrt.get_osfhandle(self.stream.fileno()))
                checks.append((self.stream.write.call_count, self.stream.read.call_count))
                if len(checks) == 1:
                    return real(handle, buffer, capacity, flags)
                if fault == "unknown":
                    return 0
                # Simulate a different final path returned by Windows after readback.
                buffer.value = str((self.inside if fault == "inside" else self.private) / "other")
                return len(buffer.value)

            reason = "folder inside repository" if fault == "inside" else "cannot determine store location"
            with self.subTest(fault=fault), patch.object(io, "FileIO", self.create), \
                    patch.object(api, "GetFinalPathNameByHandleW", lookup):
                command(self, ms, self.build_args(), reason)
                self.assertEqual(checks, [(0, 0), (1, 2)])
                self.assertGreater(self.size_before_cleanup, 0)
                self.assertTrue(self.stream.closed)
                self.assertEqual(self.path.read_bytes(), b"")

    def test_private_junction_and_windows_locks_while_open(self):
        link = self.root / "link"
        self.junction(self.private, link)
        self.path = link / "minutes"
        target = self.private / "minutes"
        other = self.root / "other"
        other.write_bytes(b"preserve")
        sync = os.fsync
        errors = []

        def synced(fd):
            sync(fd)
            for operation, args in ((target.rename, (self.root / "renamed",)), (other.replace, (target,)),
                                    (target.unlink, ()), (self.private.rename, (self.root / "moved",)),
                                    (self.private.parent.rename, (self.root / "moved-parent",))):
                with self.assertRaises(OSError) as caught:
                    operation(*args)
                errors.append(caught.exception.winerror)

        with patch.object(os, "fsync", synced):
            digest = self.write()
        self.assertEqual(len(errors), 5)
        self.assertTrue(all(code in (5, 32, 33) for code in errors))
        self.assertEqual(other.read_bytes(), b"preserve")
        self.assertEqual(len(ms._read(target, digest).rows), 1440)

    def refuse_before_paths(self):
        with patch.object(ms, "Path", wraps=Path) as path, patch.object(ti, "_folder", wraps=ti._folder) as folder, \
                patch.object(ms, "_build", wraps=ms._build) as build, patch.object(io, "FileIO", self.create):
            command(self, ms, self.build_args(), "not started in the repository root")
        path.assert_not_called()
        folder.assert_not_called()
        build.assert_not_called()
        self.assertFalse(self.reads or self.decodes)
        self.assertFalse(self.path.exists())

    def test_wrong_or_unknown_working_directory_before_paths(self):
        for start in (self.private, self.root, self.inside):
            os.chdir(start)
            self.refuse_before_paths()
            self.assertTrue(start.samefile(os.getcwd()))
        os.chdir(self.repo)
        with patch.object(os, "getcwd", side_effect=OSError("private")) as cwd:
            command(self, ms, [], "expected RAW RECORD FIRST END STORE")
            cwd.assert_not_called()
            self.refuse_before_paths()
        with patch.object(os, "chdir", side_effect=OSError("private")):
            self.refuse_before_paths()
        with patch.object(os.path, "realpath", side_effect=OSError("private")):
            self.refuse_before_paths()

    def test_link_in_repository_path_is_refused(self):
        link = self.root / "alias"
        self.junction(self.repo, link)
        for real, linked in ((self.repo, link), (self.inside, link / "nested")):
            os.chdir(real)
            with patch.object(ti, "_ROOT", linked):
                self.refuse_before_paths()

    def test_root_identity_must_survive_chdir(self):
        chdir = os.chdir

        def exchange(path):
            chdir(self.root)
            self.repo.rename(self.root / "original")
            self.repo.mkdir()
            chdir(path)

        with patch.object(os, "chdir", exchange):
            self.refuse_before_paths()

    def test_start_through_junction_redirected_during_pass(self):
        import _winapi

        link = self.root / "start"
        self.junction(self.repo, link)
        self.addCleanup(os.chdir, self.repo)
        os.chdir(link)

        def snapshot(path):
            if not self.reads:
                link.rmdir()
                _winapi.CreateJunction(str(self.private), str(link))
            return self.snapshot(path)

        with patch.object(ti, "_bytes", snapshot):
            self.write()
        self.assertTrue(link.samefile(self.private))
        self.assertEqual(Path.cwd(), self.repo)

    def assert_exchange_refused(self, held, other):
        # Vacate a real destination first. An occupied name alone could block rename.
        spare = self.root / "aside"
        other.rename(spare)
        try:
            try:
                held.rename(other)
            except OSError as error:
                self.assertIn(error.winerror, (5, 32))
            else:
                other.rename(held)
                self.fail("working directory or ancestor moved")
        finally:
            spare.rename(other)

    def test_start_junction_retargeted_to_repo_before_build_holds_actual_root(self):
        import _winapi

        launch = self.root / "launch"
        launch.mkdir()
        link = self.root / "start"
        self.junction(launch, link)
        self.addCleanup(os.chdir, self.repo)
        os.chdir(link)
        link.rmdir()
        _winapi.CreateJunction(str(self.repo), str(link))
        self.assertTrue(os.path.samefile(".", self.repo))

        def snapshot(path):
            if not self.reads:
                self.assert_exchange_refused(self.repo, self.private)
            return self.snapshot(path)

        with patch.object(ti, "_bytes", snapshot):
            self.write()
        self.assertEqual(Path.cwd(), self.repo)
        self.assertFalse(list(launch.iterdir()))

    def test_windows_holds_root_and_parent_during_pass_creation_and_write(self):
        # Nest the stand-in repository so its parent also lies inside the fixture.
        os.chdir(self.inside)
        other = self.root / "other"
        other.mkdir()
        stages = []
        sync = os.fsync

        def attempt(stage, destination):
            for held in (self.inside, self.repo):
                self.assert_exchange_refused(held, destination)
            stages.append(stage)

        def snapshot(path):
            if not self.reads:
                attempt("pass", self.private)
            return self.snapshot(path)

        def create(path, mode):
            attempt("create", self.private)
            return self.create(path, mode)

        def synced(fd):
            attempt("open", other)
            sync(fd)

        with patch.object(ti, "_ROOT", self.inside), patch.object(ti, "_bytes", snapshot), \
                patch.object(io, "FileIO", create), patch.object(os, "fsync", synced):
            digest = self.write()
        self.assertEqual(stages, ["pass", "create", "open"])
        self.assertEqual(list(self.inside.iterdir()), [])
        self.assertEqual(len(ms._read(self.private / "minutes", digest).rows), 1440)

    def test_changed_directory_just_before_creation(self):
        folder = ti._folder

        def checked(path):
            result = folder(path)
            if path == self.private and self.reads:
                os.chdir(self.root)
            return result

        with patch.object(ti, "_folder", checked), patch.object(io, "FileIO", wraps=self.create) as create:
            command(self, ms, self.build_args(), "not started in the repository root")
        self.assertEqual(self.reads, list(range(-1, 25))*2)
        create.assert_not_called()
        self.assertFalse(self.path.exists())

    def test_changed_directory_after_readback_before_digest(self):
        location = ms._store_location

        def checked(stream):
            result = location(stream)
            if stream.read.called:
                os.chdir(self.root)
            return result

        with patch.object(ms, "_store_location", checked), patch.object(io, "FileIO", self.create):
            command(self, ms, self.build_args(), "not started in the repository root")
        self.assertGreater(self.size_before_cleanup, 0)
        self.assertTrue(self.stream.closed)
        self.assertEqual(self.path.read_bytes(), b"")

    def test_read_and_report_do_not_need_the_repository_working_directory(self):
        from btclab import store_screening

        digest = self.write()
        for start in (self.inside, self.private, self.root):
            os.chdir(start)
            self.assertEqual(len(ms._read(self.path, digest).rows), 1440)
            self.assertIn("UT Bot (5m)", command(self, store_screening, [self.path, digest]))
            self.assertEqual(Path.cwd(), start)
