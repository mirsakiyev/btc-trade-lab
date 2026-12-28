"""Synthetic UTC trades, including the hours that prove both edges."""

import io
import os
import stat
import sys
import unittest
import weakref
from base64 import b64encode
from contextlib import closing, contextmanager, redirect_stderr, redirect_stdout
from datetime import date, timedelta
from decimal import Decimal as D, Inexact, Rounded, localcontext
from hashlib import sha256
from importlib.util import find_spec
from itertools import permutations
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import NamedTuple
from unittest.mock import patch

from btclab.candles import Candle, aggregate
from btclab.hull import hull_suite
from btclab.hull_replay import hull_instructions
from btclab.research.records import MINUTE, MinuteBar, ResearchError
from btclab.supertrend import supertrend
from btclab.supertrend_replay import strategy_signals
from btclab import trade_import as ti


EARLY_ARROW = "pyarrow" in sys.modules
BTC = "BTCUSDT"
DAY = date(2025, 12, 31)
ONE = timedelta(days=1)
START = (DAY - date(1970, 1, 1)).days * 86_400_000
NS = 1_000_000
HOUR = 60 * MINUTE
HEADER = b"start,open,high,low,close,volume,trades,first_id,last_id,available_at\n"


def signed(data):
    return data + b"sha256," + sha256(data).hexdigest().encode() + b"\n"


def parts(data):
    rows, mark, sources = data[:-72].partition(b"source,")
    return rows, mark + sources


def described(rows):
    lines = rows.splitlines()
    first, last = lines[1].split(b","), lines[-1].split(b",")
    day = int(first[0]) // (24 * HOUR) * 24 * HOUR
    anchor = (int(first[-1]) - 1) // HOUR * HOUR
    base = min(2**63 - 1441, max(2, int(first[7]) - int(first[0]) % HOUR // MINUTE))
    extra = int(first[8]) - int(first[7])
    starts = {h: max(1, base + (h-anchor)//MINUTE + (extra if h > anchor else 0))
              for h in range(day - HOUR, int(last[-1]), HOUR)}
    source = bytearray()
    for h, n in starts.items():
        end = min(starts.get(h + HOUR, n + 60) - 1, 2**63 - 1)
        start = h - (anchor - int(first[0]) // HOUR * HOUR)
        finish = start + min(59, end - n) * MINUTE
        source.extend(f"source,{h},{sha256(str(h).encode()).hexdigest()},{n},{end},{start},{finish}\n".encode())
    return signed(rows + source)


def oversized(path, mib):
    stat = Path.stat

    def size(p, *args, **kwargs):
        info = stat(p, *args, **kwargs)
        if p != path:
            return info
        values = list(info)
        values[6] = (mib << 20) + 1
        return os.stat_result(values)

    return patch.object(Path, "stat", size)


class Trade(NamedTuple):
    received_time: int
    event_time: int
    symbol: str
    trade_id: int
    price: str
    quantity: str
    trade_time: int
    is_buyer_maker: bool
    order_type: str


def price(i):
    return (101, 118, 97, 93, 88, 102, 105, 126, 117)[i // 240 % 9] + i % 5


def trade(i, **changes):
    t = START + i * MINUTE
    row = Trade(t * NS + 1, t, BTC, 1_000_000 + i, str(price(i)), "0.002", t, True, "MARKET")
    return row._replace(**changes) if changes else row


def expected(i):
    t, p = START + i * MINUTE, D(price(i))
    bar = MinuteBar(f"BTCUSDT:1m:{t}", BTC, "last", t, p, p, p, p, "0.002", True)
    return bar, t + MINUTE + 1


class ImportTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.raw, self.out = root / "raw", root / "out"
        self.path = self.out / "BTCUSDT-1m-2025-12.csv"
        self.hours = {}
        self.replace(0, trade(0))
        self.memory = self.enterContext(patch.object(ti, "_free_memory", return_value=2**31))
        self.enterContext(patch.object(ti, "read_trades", lambda p, data: self.hour(p)))
        self.enterContext(patch.object(ti, "_bytes", self.hour_bytes))

    def hour_bytes(self, path):
        return b"".join(repr(row).encode() for row in ti.read_trades(path, None))

    def replace(self, i, *rows):
        # Replace a single slot, keeping subsequent numbers consecutive.
        self.slot, self.rows = i, rows

    def hour(self, path):
        day, h = path.parts[-3:-1]
        self.assertEqual(path, self.raw / "binance_futures" / day / h / "BTCUSDT_trades.parquet")
        first = (date.fromisoformat(day) - DAY).days * 1440 + int(h) * 60
        if first in self.hours:
            if self.hours[first] is None:
                raise FileNotFoundError(path)
            yield from self.hours[first]
            return
        for i in range(first, first + 60):
            if i == self.slot:
                yield from self.rows
            elif i > self.slot:
                last = (self.rows[-1].trade_id or 0) if self.rows else 999_999 + self.slot
                yield trade(i, trade_id=last + i - self.slot)
            else:
                yield trade(i)

    def run_days(self, first=DAY, end=DAY + ONE):
        return ti.import_days(self.raw, self.out, first, end)

    def load(self, first=DAY, end=DAY + ONE):
        return ti.load_minutes(self.out, first, end)

    def refused(self, reason="BTCUSDT_trades.parquet"):
        with self.assertRaises(ResearchError) as caught:
            self.run_days()
        self.assertIn(reason, str(caught.exception))
        self.assertFalse(self.path.exists())
        return str(caught.exception)

    def test_exact_same_time_and_special(self):
        rows = [
            ("0", "0", "NA"), ("987654321098765.70", "123456789012345.0010", "MARKET"),
            ("987654321098765.8", "0.002", "MARKET"), ("87000.10", "0.003", "MARKET"),
            ("87000.2", "0.004", "MARKET"), ("999999999999999.9", "44", "INSURANCE_FUND"),
        ]
        self.replace(0, *(trade(0, price=p, quantity=q, order_type=k, trade_id=1_000_000 + j)
                          for j, (p, q, k) in enumerate(rows)))
        with localcontext() as ctx:
            ctx.prec, ctx.Emin, ctx.Emax = 2, -2, 2
            ctx.traps[Inexact] = ctx.traps[Rounded] = True
            summary = self.run_days()
            bar, at = self.load()[0]
            self.assertEqual(ctx.prec, 2)
        self.assertEqual((summary.market_trades, summary.special_trades), (1443, 2))
        self.assertEqual((bar.open, bar.high, bar.low, bar.close, bar.volume, at),
                         (D("987654321098765.7"), D("987654321098765.8"), D("87000.1"),
                          D("87000.2"), D("123456789012345.010"), START + MINUTE + 1))
        self.assertEqual(self.path.read_bytes().splitlines()[1],
                         f"{START},987654321098765.7,987654321098765.8,87000.1,87000.2,"
                         f"123456789012345.010,4,1000000,1000005,{START + MINUTE + 1}".encode())

    def test_day(self):
        summary = self.run_days()
        self.assertEqual((summary.path, summary.minutes, summary.market_trades, summary.special_trades,
                          summary.written), (self.path, 1440, 1440, 0, True))
        self.assertEqual(self.memory.call_count, 29)  # hours, write, verify, replace
        data = self.path.read_bytes()
        self.assertEqual(data, signed(data[:-72]))
        self.assertEqual(tuple(self.load()), tuple(expected(i) for i in range(1440)))
        for frame, span, n in (("5m", 5, 288), ("4h", 240, 6)):
            candles = ti.load_candles(self.out, DAY, DAY + ONE, frame)
            self.assertEqual(len(candles), n)
            for i, candle in enumerate(candles):
                start = START + i * span * MINUTE
                end = start + span * MINUTE
                p = D(price(i * span))
                self.assertEqual(candle, Candle(BTC, "last", frame, start, end, end + 1,
                                                p, p + 4, p, p + 4, D("0.002") * span))

    def test_late_execution_and_prefix_receipt_maximum(self):
        noon = START + 720 * MINUTE
        self.replace(720, trade(720, trade_time=noon - 92, received_time=(noon + 30) * NS, price="200"),
                     trade(720, trade_id=1_000_721, order_type="NA", received_time=(noon + 10) * NS),
                     trade(720, trade_id=1_000_722, received_time=(noon + 40) * NS))
        self.run_days()
        minutes = self.load()
        bar, at = minutes[719]
        self.assertEqual((bar.open, bar.close, bar.volume, at), (price(719), 200, D("0.004"), noon + 30))
        self.assertEqual(minutes[720], expected(720))

    def test_final_proof_special_in_next_year(self):
        end = START + 1440 * MINUTE
        self.hours[-60] = [trade(-3), trade(-2, order_type="NA"),
                           trade(-2, trade_id=999_999)]
        self.hours[1440] = [
            trade(1440, trade_time=end - 1, price="777.20"),
            trade(1440, trade_id=1_001_441, order_type="INSURANCE_FUND", received_time=end * NS + 7 * NS + 1),
            trade(1440, trade_id=1_001_442, received_time=(end + 80) * NS),
            trade(1441, trade_id=1_001_443, order_type="NA"),
        ]
        summary = self.run_days()
        self.assertEqual((summary.market_trades, summary.special_trades), (1441, 0))
        bar, at = self.load()[-1]
        self.assertEqual((bar.close, bar.volume, at), (D("777.2"), D("0.004"), end + 8))

    def test_earlier_receipt_dominates_multiple_proofs(self):
        late = (START + 3 * MINUTE) * NS + 1
        self.replace(0, trade(0, received_time=late), trade(0, trade_id=1_000_001))
        self.run_days()
        self.assertEqual([at for _, at in self.load()[:3]], [START + 3 * MINUTE + 1] * 3)

    def test_numbers(self):
        for i, rows in (
            (3, [trade(3, order_type="NA", trade_id=1_000_004), trade(3, trade_id=1_000_005)]),
            (1, [trade(1, trade_id=1_000_002)]), (60, [trade(60, trade_id=1_000_061)]),
            (0, [trade(0, trade_id=1_000_001)]), (1440, [trade(1440, trade_id=1_001_441)]),
            (1441, [trade(1441, trade_id=1_001_443)]), (1, [trade(1, trade_id=1_000_000)]),
            (0, [trade(0), trade(0)]), (1, [trade(1, trade_id=999_999)]),
            (-60, [trade(-60, trade_id=0)]),
        ):
            with self.subTest(i=i, rows=rows):
                self.replace(i, *rows)
                self.assertIn(f"trade {rows[0].trade_id}: nonconsecutive trade number", self.refused())

    def test_invalid_values(self):
        for name, value in trade(0)._asdict().items():
            for bad in (None, {int: True, str: 1, bool: 0}[type(value)]):
                with self.subTest(column=name, value=bad):
                    self.replace(0, trade(0, **{name: bad}))
                    self.refused()
        for name, bad, reason in (("order_type", ("ADL", "", "market", "UNKNOWN"), "unknown trade type"),
                                  ("symbol", ("ETHUSDT",), "wrong value type or symbol"),
                                  ("price", ("0",), "zero market"), ("quantity", ("0.000",), "zero market"),
                                  ("price", ("1.01",), "invalid price"),
                                  ("quantity", ("0.0001",), "invalid price")):
            for value in bad:
                with self.subTest(column=name, value=value):
                    self.replace(0, trade(0, **{name: value}), trade(0, trade_id=1_000_001))
                    self.assertIn(reason, self.refused())
        for name, off in (("price", "0.19"), ("quantity", "1.00101")):
            for value in ("", "1.", ".1", "-1", "+1", " 1", "1 ", "1\n", "1e1", "NaN", "Inf",
                          "١", "1.２", "1_0", "1" * 16, off):
                with self.subTest(column=name, value=value):
                    self.replace(0, trade(0, order_type="NA", **{name: value}), trade(0, trade_id=1_000_001))
                    self.assertIn("invalid price or quantity", self.refused())
        for i in (-1, 1441):
            self.replace(i, trade(i, order_type="NA", quantity="0.0001"))
            self.assertIn("invalid price or quantity", self.refused())

    def test_execution_order_and_receipt_hour(self):
        # Keep a market trade in each minute even if the offending row is ignored.
        self.replace(0, trade(0, trade_time=START + 3, event_time=START + 3, received_time=(START + 4) * NS),
                     trade(0, trade_id=1_000_001, event_time=START + 5, received_time=(START + 6) * NS))
        self.assertIn("invalid trade times", self.refused())
        for i in (0, 60):
            self.replace(i, trade(i, trade_time=START + (i - 1) * MINUTE - 1),
                         trade(i, trade_id=1_000_001 + i))
            self.assertIn(f"trade {1_000_000 + i}: invalid trade times", self.refused())
        self.replace(0, trade(0, trade_time=START - 1, event_time=START - 1, received_time=START * NS - 1),
                     trade(0, trade_id=1_000_001))
        self.assertIn("invalid trade times", self.refused())

    def test_times(self):
        for changes in (dict(event_time=START - 1), dict(received_time=START * NS),
                        dict(event_time=START + 1), dict(received_time=(START + 60 * MINUTE) * NS)):
            with self.subTest(changes=changes):
                self.replace(0, trade(0, **changes))
                self.assertIn("invalid trade times", self.refused())
        for name in ("trade_time", "event_time", "received_time"):
            for value in (START // 1000, START, START * 1000, START * NS):
                if value != getattr(trade(0), name):
                    with self.subTest(column=name, value=value):
                        self.replace(0, trade(0, **{name: value}))
                        self.assertIn("invalid trade times", self.refused())
        earliest = (date(2019, 9, 1) - date(1970, 1, 1)).days * 86_400_000
        self.replace(-60, trade(-60, trade_time=earliest - 1))
        self.assertIn("invalid trade times", self.refused())
        self.replace(-60, trade(-60, trade_time=earliest))
        self.hours[60] = [trade(i, event_time=START + i * MINUTE + 1,
                                received_time=(START + i * MINUTE + 1) * NS) for i in range(60, 120)]
        self.run_days()
        self.assertEqual(self.load()[59], expected(59))

    def test_missing_empty_and_unproven(self):
        for hour in (-60, 300, 1440):
            for contents in (None, ()):
                with self.subTest(hour=hour, contents=contents):
                    self.hours = {hour: contents}
                    message = self.refused()
                    if contents == ():
                        self.assertIn("empty hour", message)
        self.hours = {1440: [trade(1440, trade_time=START + 1440 * MINUTE - 1)], 1500: None}
        self.assertIn(os.path.join("01", "BTCUSDT_trades.parquet"), self.refused())
        self.hours.clear()
        for i in (0, 123, 1439):
            for rows in ((), (trade(i, order_type="NA"),)):
                with self.subTest(i=i, rows=rows):
                    self.replace(i, *rows)
                    self.refused(f"no market trade at {START + i * MINUTE}")

    def test_noop_overlap_prepend_and_hole(self):
        self.run_days()
        os.utime(self.path, (1_600_000_000, 1_600_000_000))
        before, stamp = self.path.read_bytes(), self.path.stat().st_mtime_ns
        self.assertFalse(self.run_days().written)
        self.assertEqual((self.path.read_bytes(), self.path.stat().st_mtime_ns), (before, stamp))
        with self.assertRaises(ResearchError):
            self.run_days(DAY - 2 * ONE, DAY - ONE)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertTrue(self.run_days(DAY - ONE).written)
        self.assertTrue(parts(self.path.read_bytes())[0].endswith(parts(before)[0][len(HEADER):]))
        self.assertEqual(len(self.load(DAY - ONE)), 2880)
        self.assertFalse(self.run_days().written)

    def test_append_with_overlap(self):
        self.run_days(DAY - ONE, DAY)
        first = self.path.read_bytes()
        self.assertTrue(self.run_days(DAY - ONE).written)
        self.assertTrue(self.path.read_bytes().startswith(parts(first)[0]))
        self.assertEqual(len(self.load(DAY - ONE)), 2880)

    def test_conflicts_in_each_column(self):
        # Keep both candidate first IDs in the 00 file.
        self.hours[-60] = [trade(i) for i in range(-60, -1)]
        self.replace(0, trade(0, trade_time=START-1, trade_id=999999), trade(0),
                     trade(0, price="105", trade_id=1_000_001),
                     trade(0, price="90", trade_id=1_000_002), trade(0, price="98", trade_id=1_000_003),
                     trade(0, price="98", trade_id=1_000_004))
        self.run_days()
        body, sources = parts(self.path.read_bytes())
        original = body.splitlines()
        for index, value in enumerate((None, "102.0", "106.0", "89.0", "99.0", "0.011", 4,
                                       999999, 1_001_444, START + MINUTE + 2)):
            with self.subTest(index=index):
                rows = original.copy()
                if index == 0:  # A start is the key. Move all starts to retain an unbroken day.
                    for j in range(1, len(rows)):
                        rows[j] = str(START + (j - 1441) * MINUTE).encode() + rows[j][13:]
                else:
                    j = -1 if index == 8 else 1
                    cells = rows[j].split(b",")
                    cells[index] = str(value).encode()
                    rows[j] = b",".join(cells)
                body = b"\n".join(rows) + b"\n"
                changed = signed(body + sources) if index else described(body)
                self.path.write_bytes(changed)
                with self.assertRaisesRegex(ResearchError, "conflicting minute"):
                    self.run_days()
                self.assertEqual(self.path.read_bytes(), changed)

    def test_boundary_evidence(self):
        for border in (0, 1440):
            day = DAY + (border // 1440) * ONE
            for before in (True, False):
                with self.subTest(border=border, before=before):
                    self.out = self.raw.parent / f"out-{border}-{before}"
                    stored, new = (day - ONE, day) if before else (day, day - ONE)
                    self.replace(0, trade(0))
                    path = self.run_days(stored, stored + ONE).path
                    original = path.read_bytes()
                    i = border + (-1 if before else 1)
                    for changed in (trade(i, received_time=trade(i).received_time + NS),
                                    trade(i, order_type="NA")):
                        self.replace(i, changed)
                        with self.assertRaisesRegex(ResearchError, "conflicting minute"):
                            self.run_days(new, new + ONE)
                        self.assertEqual(path.read_bytes(), original)
                    # Even a partial minute belongs to a shared, immutable source.
                    edge = border + (-60 if before else 59)
                    self.replace(edge, trade(edge, price="300"))
                    with self.assertRaisesRegex(ResearchError, "source"):
                        self.run_days(new, new + ONE)
                    self.assertEqual(path.read_bytes(), original)
                    self.replace(0, trade(0))
                    self.assertTrue(self.run_days(new, new + ONE).written)
                    self.assertEqual(len(self.load(day - ONE, day + ONE)), 2880)

    def test_late_proof_and_partition(self):
        for b in (0, 1440):
            t = START + b * MINUTE
            proof = (t + 120 * MINUTE) * NS + 1
            day = DAY + (b // 1440) * ONE
            self.out = self.raw.parent / f"partition-{b}"
            self.hours = {b: [trade(b, trade_time=t - 2)],
                          b + 60: [trade(b + 1, trade_time=t - 1, received_time=proof - 60 * MINUTE * NS)],
                          b + 120: [trade(i, trade_id=1_000_002 + i,
                                          received_time=max(proof, trade(i).received_time))
                                    for i in range(b, b + 180)]}
            self.replace(b + 180, trade(b + 180, trade_id=1_000_182 + b))
            result = self.run_days(day - ONE, day)
            self.assertEqual(result.market_trades, 1442)
            old = result.path.read_bytes()
            bar, at = self.load(day - ONE, day)[-1]
            self.assertEqual((bar.volume, at), (D("0.006"), t + 120 * MINUTE + 1))
            self.run_days(day, day + ONE)
            self.assertEqual(len(self.load(day - ONE, day + ONE)), 2880)
            if b == 0:
                together = ti.import_days(self.raw, self.out / "both", day - ONE, day + ONE)
                self.assertTrue(together.path.read_bytes().startswith(parts(old)[0]))
                self.assertEqual(together.path.read_bytes(), result.path.read_bytes())

    def test_interrupted_month_extension_and_retry(self):
        self.run_days()
        old = self.path.read_bytes()
        temp = self.path.with_suffix(".tmp")
        other = self.out / "other.tmp"
        other.write_bytes(b"unrelated")
        real_open = Path.open
        for step in ("write", "fsync", "verify", "replace"):
            for error in (OSError, KeyboardInterrupt):
                with self.subTest(step=step, error=error):
                    temp.write_bytes(b"left over")
                    before = set(self.out.iterdir())

                    def interrupted_open(path, mode="r", *args, **kwargs):
                        f = real_open(path, mode, *args, **kwargs)
                        if path.suffix == ".tmp":
                            if step == "write" and mode in ("wb", "xb"):
                                write = f.write

                                def partial(data):
                                    write(data[:5])
                                    raise error()

                                f.write = partial
                            if step == "verify" and mode == "rb":
                                f.close()
                                raise error()
                        return f

                    if step in ("write", "verify"):
                        fault = patch.object(Path, "open", interrupted_open)
                    else:
                        fault = patch.object(os, step, side_effect=error)
                    with fault, self.assertRaises(ResearchError if error is OSError else KeyboardInterrupt):
                        self.run_days(DAY - ONE, DAY)
                    self.assertEqual(self.path.read_bytes(), old)
                    self.assertEqual(set(self.out.iterdir()), before)
                    self.assertEqual((temp.read_bytes(), other.read_bytes()), (b"left over", b"unrelated"))
                    self.assertEqual(len(self.load()), 1440)
                    self.assertTrue(self.run_days(DAY - ONE, DAY).written)
                    self.assertEqual(len(self.load(DAY - ONE)), 2880)
                    self.assertEqual(set(self.out.iterdir()), before)
                    self.assertEqual((temp.read_bytes(), other.read_bytes()), (b"left over", b"unrelated"))
                    self.path.write_bytes(old)

    def test_damaged_temporary_file_never_replaces_month(self):
        self.run_days()
        old = self.path.read_bytes()

        def change_byte(fd):
            os.lseek(fd, len(HEADER), os.SEEK_SET)
            os.write(fd, b"!")

        for damage in (lambda fd: os.ftruncate(fd, 1), lambda fd: os.ftruncate(fd, len(HEADER) + 12),
                       lambda fd: os.write(fd, b"!"), change_byte):
            with patch.object(os, "fsync", side_effect=damage):
                with self.assertRaises(ResearchError):
                    self.run_days(DAY - ONE, DAY)
            self.assertEqual(self.path.read_bytes(), old)

    def test_csv_byte_format_and_truncation(self):
        self.run_days()
        data = self.path.read_bytes()[:-72]
        self.assertTrue(data.startswith(HEADER))
        first = data.splitlines(keepends=True)[1]
        # Every byte boundary in the header and one record, plus cuts at the tail.
        for n in (*range(len(HEADER) + len(first) + 1), data.rfind(b"\n", 0, -1) + 1, len(data) - 1):
            with self.subTest(cut=n), self.assertRaises(ResearchError):
                self.path.write_bytes(data[:n])
                self.load()
        for bad in (b"\xef\xbb\xbf" + data, data + b"\n", data.replace(b"\n", b"\r\n"),
                    data.replace(b"open", b"Open"), data.replace(first, b"0" + first),
                    data.replace(first, first[:-1] + b",\n"), data.replace(first, b"\xff" + first),
                    data.replace(b"0.002", b".002", 1), data.replace(b"0.002", b"0.0020", 1),
                    data.replace(b"0.002", b"0.0021", 1), data.replace(b"0.002", b"2e-3", 1),
                    data.replace(b"0.002", b"NaN", 1), data.replace(b"0.002", b"0.000", 1),
                    data.replace(b",1,1000000,", b",2,1000000,", 1),
                    data.replace(str(START + MINUTE + 1).encode(), str(START + MINUTE).encode())):
            with self.subTest(prefix=bad[:150]), self.assertRaises(ResearchError):
                self.path.write_bytes(signed(bad))
                self.load()

    def test_checksum_and_cuts(self):
        self.replace(1, trade(1, received_time=(START + MINUTE + 7) * NS))
        self.run_days(DAY - ONE)
        data = self.path.read_bytes()
        day_end = sum(map(len, data.splitlines(keepends=True)[:1441]))
        at = data.index(str(START + MINUTE + 7).encode()) + 12
        for i in (*range(0, len(data), 7901), at, len(data) - 1):
            with self.subTest(bit=i), self.assertRaises(ResearchError):
                self.path.write_bytes(data[:i] + bytes([data[i] ^ 1]) + data[i + 1:])
                self.load()
        for bad in (data[:day_end], data[:-72], data[:-1], data + b"x", data[:-72] + data[-72:].upper()):
            self.path.write_bytes(bad)
            with self.assertRaises(ResearchError):
                self.load(DAY - ONE, DAY)
        bad = data[:at] + b"5" + data[at + 1:]  # one bit earlier, still a valid time
        self.path.write_bytes(bad)
        for action in (self.load, self.run_days):
            with self.assertRaisesRegex(ResearchError, "sha256"):
                action()
            self.assertEqual(self.path.read_bytes(), bad)

    def test_load_subranges(self):
        self.run_days(DAY - 2 * ONE)
        for offset in (-2, -1, 0):
            first = DAY + offset * ONE
            start = offset * 1440
            minutes = tuple(expected(i) for i in range(start, start + 1440))
            loaded = self.load(first, first + ONE)
            self.assertEqual(len(loaded), 1440)
            self.assertEqual(loaded, minutes)
            candles = ti.load_candles(self.out, first, first + ONE, "4h")
            self.assertEqual(len(candles), 6)
            self.assertEqual(candles, aggregate(minutes, contract=BTC, basis="last", timeframe="4h"))
        # Retain just the middle day. Both requests extend past one edge in the same month.
        lines = self.path.read_bytes().splitlines(keepends=True)
        self.path.write_bytes(described(HEADER + b"".join(lines[1441:2881])))
        for first in (DAY - 2 * ONE, DAY - ONE):
            for load, args in ((ti.load_minutes, ()), (ti.load_candles, ("4h",))):
                with self.subTest(first=first, load=load.__name__), self.assertRaises(ResearchError):
                    load(self.out, first, first + 2 * ONE, *args)

    def test_validate_unrequested_rows(self):
        jan, midnight = DAY + ONE, START + 1440 * MINUTE
        self.out.mkdir()
        path = self.out / "BTCUSDT-1m-2026-01.csv"

        def row(i, number=None, at=None):
            t = midnight + i * MINUTE
            n = 10000 + (i if number is None else number)
            return f"{t},100.0,100.0,100.0,100.0,0.002,1,{n},{n},{at or t + MINUTE + 1}\n".encode()

        def span(a, b):
            return b"".join(row(i) for i in range(a, b))

        first, second = span(0, 1440), span(1440, 2880)
        path.write_bytes(described(HEADER + first + second))
        self.assertEqual(len(self.load(jan, jan + 2 * ONE)), 2880)
        for fault, day, body in (
            ("December", jan, span(-1440, 0) + first),
            ("partial first", jan + ONE, row(1439) + second),
            ("partial last", jan, first + row(1440)),
            ("minute gap", jan + ONE, row(0, number=1) + span(2, 2880)),
            ("falling availability", jan + ONE, row(0, at=midnight + 2 * MINUTE + 2) + span(1, 2880)),
            ("zero ID", jan, b"".join(row(i, number=i - 10000) for i in range(1440))),
            ("one trade", jan, first.replace(b"100.0,100.0", b"100.0,101.0", 1)),
        ):
            path.write_bytes(described(HEADER + body))
            with self.subTest(fault=fault), self.assertRaises(ResearchError):
                self.load(day, day + ONE)

    def test_memory_before_each_loaded_month(self):
        self.run_days()
        self.run_days(DAY + ONE, DAY + 2 * ONE)
        for load, args in ((ti.load_minutes, ()), (ti.load_candles, ("4h",))):
            for index, bad in ((0, 2**31 - 1), (1, 2**31 - 1), (1, None), (0, OSError())):
                amounts = [2**31, 2**31]
                amounts[index] = bad
                self.memory.side_effect = amounts
                checking = self.subTest(load=load.__name__, index=index, bad=bad)
                with checking, patch.object(Path, "open", autospec=True, side_effect=Path.open) as read:
                    with self.assertRaisesRegex(ResearchError, "memory"):
                        load(self.out, DAY, DAY + 2 * ONE, *args)
                    self.assertEqual(read.call_count, index)

    def test_leap_day_and_cross_month_continuity(self):
        leap = date(2024, 2, 29)
        self.run_days(leap, leap + ONE)
        with self.assertRaises(ResearchError):
            self.load(leap, leap + 2 * ONE)
        march = self.run_days(leap + ONE, leap + 2 * ONE).path
        self.assertEqual(march.name, "BTCUSDT-1m-2024-03.csv")
        self.assertEqual(len(self.load(leap, leap + 2 * ONE)), 2880)
        body, sources = parts(march.read_bytes())
        lines = body.splitlines(keepends=True)
        changed = []
        for line in lines[1:]:
            cells = line.split(b",")
            for col in (7, 8):
                cells[col] = str(int(cells[col]) + 1).encode()
            changed.append(b",".join(cells))
        for rows in (lines[2:], lines[1:50] + lines[51:], changed):
            body = HEADER + b"".join(rows)
            march.write_bytes(described(body) if rows is changed else signed(body + sources))
            for load, args in ((ti.load_minutes, ()), (ti.load_candles, ("4h",))):
                reason = "discontinuity" if rows is changed else "partial|discontinuity"
                with self.subTest(loader=load.__name__, n=len(rows)), self.assertRaisesRegex(ResearchError, reason):
                    load(self.out, leap, leap + 2 * ONE, *args)

    def test_strategies_across_new_year(self):
        first, end = DAY - 5 * ONE, DAY + 7 * ONE
        self.run_days(first, DAY + ONE)
        self.run_days(DAY + ONE, end)
        built = tuple(expected(i) for i in range(-5 * 1440, 7 * 1440))
        loaded = self.load(first, end)
        self.assertEqual(tuple(loaded), built)
        for frame, indicator, strategy, directions, warmup in (
            ("5m", supertrend, strategy_signals, {"long", "short"}, 9),
            ("4h", hull_suite, hull_instructions, {"buy", "sell"}, 62),
        ):
            with self.subTest(frame=frame):
                bars = aggregate(built, contract=BTC, basis="last", timeframe=frame)
                candles = ti.load_candles(self.out, first, end, frame)
                self.assertEqual(candles, bars)
                readings = indicator(candles)
                self.assertEqual(readings, indicator(bars))
                self.assertTrue(all(r.signal is None for r in readings[:warmup]))
                self.assertEqual({r.signal for r in readings}, directions | {None})
                signals = strategy(loaded, contract=BTC)
                self.assertEqual(signals, strategy(built, contract=BTC))
                self.assertEqual({s.result.signal for s in signals}, directions)

    def test_paths_ranges_and_memory(self):
        repo = Path(__file__).resolve().parents[1]
        aliases = [repo, repo / "inside"]
        if os.name == "nt":
            aliases.extend([Path("\\\\?\\" + str(repo)), Path("\\\\?\\" + str(repo)) / "new" / "private"])
        for alias in aliases:
            with patch.object(ti, "_build", side_effect=AssertionError("read inside repository")):
                for raw, out in ((alias, self.out), (self.raw, alias)):
                    with self.assertRaisesRegex(ResearchError, "repository"):
                        ti.import_days(raw, out, DAY, DAY + ONE)
            with self.assertRaisesRegex(ResearchError, "repository"):
                ti.load_minutes(alias, DAY, DAY + ONE)
        with self.assertRaises(ResearchError):
            self.load(DAY, DAY + 2 * ONE)
        with self.assertRaisesRegex(ResearchError, "100 days"):
            self.load(DAY, DAY + 101 * ONE)
        for load, days, args in ((ti.load_minutes, 100, ()), (ti.load_candles, 101, ("4h",))):
            with self.assertRaisesRegex(ResearchError, "BTCUSDT-1m"):
                load(self.out, DAY, DAY + days * ONE, *args)
        with self.assertRaises(ResearchError):
            self.run_days(DAY, DAY + 2 * ONE)
        for end in (DAY, DAY - ONE):
            for action in (self.run_days, self.load):
                with self.assertRaises(ResearchError):
                    action(DAY, end)
        for value in (2**31 - 1, None, OSError()):
            with self.subTest(value=value):
                self.memory.side_effect = [2**31, value]
                self.refused()

    def test_month_memory_size_and_exchange(self):
        self.run_days(DAY - 2 * ONE, DAY)
        old = self.path.read_bytes()
        with oversized(self.path, 16), patch.object(Path, "open", side_effect=AssertionError("opened")):
            for action in (lambda: self.load(DAY - ONE, DAY), self.run_days):
                with self.assertRaisesRegex(ResearchError, "size"):
                    action()
        # 26 hours, two days read, three written, three verified, then replacement.
        for fail in (28, 30, 33, 35):
            self.memory.side_effect = [2**31] * (fail - 1) + [0] + [2**31] * 10
            with self.subTest(fail=fail), patch.object(os, "replace") as exchange:
                with self.assertRaisesRegex(ResearchError, "memory"):
                    self.run_days()
                exchange.assert_not_called()
                self.assertEqual(self.path.read_bytes(), old)
        self.memory.side_effect = None
        self.assertTrue(self.run_days().written)

    def test_cli(self):
        args = [str(self.raw), str(self.out), DAY.isoformat(), (DAY + ONE).isoformat()]
        stream = io.StringIO()
        with redirect_stdout(stream), redirect_stderr(stream):
            self.assertEqual(ti.main(args), 0)
            self.assertIn("1440", stream.getvalue())
            self.assertIn(str(self.path), stream.getvalue())
            before = stream.tell()
            self.replace(1, trade(1, price="99123.45", order_type="ADL"))
            self.assertEqual(ti.main(args), 1)
            self.assertGreater(stream.tell(), before)
            self.assertNotIn("99123.45", stream.getvalue())
            self.assertEqual(ti.main(args[:-1]), 1)
            self.assertEqual(ti.main(args[:-1] + ["invalid"]), 1)

    def test_lazy_import(self):
        self.assertFalse(EARLY_ARROW)

    def test_review_trade_values(self):
        self.replace(-60, trade(-60, trade_id=-10000))
        self.assertIn("trade -10000: nonconsecutive", self.refused())
        for kind in ("NA", "INSURANCE_FUND"):
            self.replace(0, trade(0, trade_time=START + 3, event_time=START + 3, received_time=(START + 4)*NS),
                         trade(0, trade_id=1_000_001, order_type=kind, received_time=(START + 7)*NS))
            self.assertIn("trade 1000001: invalid trade times", self.refused())
            for field in ("price", "quantity"):
                self.replace(0, trade(0), trade(0, trade_id=1_000_001, order_type=kind, **{field: "1e0"}))
                self.assertIn("invalid price or quantity", self.refused())

    def test_varying_proofs(self):
        first, end = DAY - 5 * ONE, DAY + 7 * ONE
        def delayed(path, data):
            for r in self.hour(path):
                ms = (r.trade_id - 1_000_000) % 997 + 2
                yield r._replace(received_time=(r.trade_time + ms) * NS)

        with patch.object(ti, "read_trades", delayed):
            self.run_days(first, DAY + ONE)
            self.run_days(DAY + ONE, end)
        built = [(expected(i)[0], START + (i + 1)*MINUTE + (i + 1) % 997 + 2) for i in range(-7200, 10080)]
        loaded = self.load(first, end)
        self.assertTrue(tuple(built) == loaded)
        for frame, indicator, strategy in (("5m", supertrend, strategy_signals),
                                           ("4h", hull_suite, hull_instructions)):
            bars = aggregate(built, contract=BTC, basis="last", timeframe=frame)
            candles = ti.load_candles(self.out, first, end, frame)
            self.assertTrue(candles == bars and indicator(candles) == indicator(bars))
            self.assertTrue(strategy(loaded, contract=BTC) == strategy(built, contract=BTC))

    def reject_day(self, day, reason):
        def snapshot():
            return {p.name: p.read_bytes() for p in self.out.glob("*.csv")}
        old = snapshot()
        with self.assertRaisesRegex(ResearchError, reason):
            self.run_days(day, day + ONE)
        self.assertEqual(old, snapshot())

    def test_midnight_signal(self):
        midnight = START + 1440 * MINUTE
        full = [trade(i, price="200" if i < 1435 else "40") for i in range(1380, 1440)]
        for first, second in ((DAY, DAY + ONE), (DAY + ONE, DAY)):
            for consistent in (True, False):
                self.out = self.raw.parent / f"proof-{first}-{consistent}"
                for day in (first, second):
                    early = day == DAY and not consistent
                    self.hours[1380] = [full[-1]] if day != DAY and not consistent else full
                    self.replace(1440, trade(1440, received_time=(midnight + (1 if early else 3200)) * NS))
                    if not consistent and day == second:
                        self.reject_day(day, "source")
                        continue
                    self.run_days(day, day + ONE)
                    if day == DAY:
                        at = midnight + (1 if early else 3200)
                        for frame in ("5m", "4h"):
                            candle = ti.load_candles(self.out, DAY, DAY + ONE, frame)[-1]
                            self.assertEqual((candle.end, candle.available_at), (midnight, at))
                        signal = strategy_signals(self.load(), contract=BTC)[-1].result
                        self.assertEqual((signal.end, signal.signal, signal.available_at), (midnight, "short", at))

    @patch.object(ti, "_bytes", lambda p: str(p).encode())
    def test_border_numbers(self):
        for first, second in ((DAY, DAY + ONE), (DAY + ONE, DAY)):
            self.out = self.raw.parent / str(first)
            for day in (first, second):
                self.hours = {1440: [trade(1440)]} if day == DAY else {1380: [trade(1439, trade_id=1_001_440)]}
                self.replace(1440, trade(1440, trade_id=1_001_441))
                if day == second:
                    self.reject_day(day, "discontinuity")
                else:
                    self.run_days(day, day + ONE)

    def test_proof_beyond_next_month(self):
        jan, mar = DAY + 31*ONE, DAY + 60*ONE
        b, t = 32 * 1440, START + 32 * 24 * HOUR
        late = {b + 60*h: [trade(b, trade_time=t - (h < 672), trade_id=1_000_000 + b + h,
                                 received_time=(t + h*HOUR)*NS + 1)] for h in range(673)}
        for first, second in ((jan, mar), (mar, jan)):
            self.out = self.raw.parent / str(first)
            self.hours = late if first == jan else {}
            self.run_days(first, first + ONE)
            self.hours = late if second == jan else {}
            self.reject_day(second, "source")

    def test_middle_month_and_gaps(self):
        november = self.run_days(DAY - 31*ONE, DAY - 30*ONE).path
        january = self.run_days(DAY + 2*ONE, DAY + 3*ONE).path
        middle = DAY - ONE
        for n in (10000, 2_000_000):
            self.replace(-1500, trade(-1500, trade_id=n))
            self.reject_day(middle, "discontinuity")
        self.replace(0, trade(0))
        old = november.read_bytes()
        rows = parts(old)[0].rsplit(b",", 2)[0]
        # Enough specials for a proof delayed until after December 30's first minute.
        late = described(rows + f",998559,{START - 1439*MINUTE + 2}\n".encode())
        november.write_bytes(late)
        overlap = [line.split(b",")[1] for line in parts(late)[1].splitlines()[-2:]]
        with patch.object(ti, "_bytes", side_effect=overlap + [bytes([i]) for i in range(24)]):
            self.reject_day(middle, "discontinuity")
        november.write_bytes(old)
        self.run_days(middle, DAY)
        self.assertFalse(self.run_days(middle, DAY).written)
        rows, sources = parts(january.read_bytes())
        january.write_bytes(described(self.renumber(rows, 990000)))
        self.reject_day(middle, ": discontinuity in minutes")

    def renumber(self, rows, first):
        changed = bytearray(HEADER)
        for n, line in enumerate(rows.splitlines(keepends=True)[1:], first):
            cells = line.split(b",")
            cells[7] = cells[8] = str(n).encode()
            changed.extend(b",".join(cells))
        return bytes(changed)

    @patch.object(ti, "_bytes", lambda p: str(p).encode())
    def test_midnight_availability_and_sources(self):
        for b in (0, 1440):
            self.out = self.raw.parent / f"fall-{b}"
            day = DAY + (b // 1440) * ONE
            path = self.run_days(day - ONE, day).path
            self.run_days(day, day + ONE)
            t = START + b*MINUTE
            data = path.read_bytes()[:-72]
            path.write_bytes(signed(data.replace(str(t + 1).encode(), str(t + MINUTE + 2).encode())))
            for load, args in ((ti.load_minutes, ()), (ti.load_candles, ("4h",))):
                with self.assertRaisesRegex(ResearchError, "discontinuity"):
                    load(self.out, day - ONE, day + ONE, *args)
            if b:
                self.hours[1380] = [trade(1439)]
                self.reject_day(day, "discontinuity")

    def test_shared_source_on_load_and_repeat(self):
        self.run_days()
        self.run_days(DAY + ONE, DAY + 2*ONE)
        data = self.path.read_bytes()[:-72]
        i = data.rfind(b"source,") + 21
        damaged = data[:i] + (b"1" if data[i:i+1] == b"0" else b"0") + data[i+1:]
        self.path.write_bytes(signed(damaged))
        for first, end in ((DAY, DAY + 2*ONE), (DAY, DAY + ONE), (DAY + ONE, DAY + 2*ONE)):
            with self.subTest(first=first, end=end), self.assertRaisesRegex(ResearchError, "source"):
                self.load(first, end)
        self.reject_day(DAY + ONE, "source")

    def test_impossible_edges(self):
        self.run_days()
        body, sources = parts(self.path.read_bytes())
        for first in (1, 2**63 - 1440):
            with self.subTest(first=first), self.assertRaises(ResearchError):
                self.path.write_bytes(described(self.renumber(body, first)))
                self.load()
        end = START + 1440*MINUTE
        for i in (0, 1439):
            line = body.splitlines()[i+1]
            for value, replacement in ((f",{price(i)}.0".encode(), b",1000000000000000.0"),
                                       (b",0.002", b",1000000000000000.000")):
                self.path.write_bytes(signed(body.replace(line, line.replace(value, replacement)) + sources))
                with self.assertRaises(ResearchError):
                    self.load()
        body = body.replace(b",1001439,1001439,", b",1001439,1001440,")
        def delay(ms):
            return body.replace(str(end + 1).encode(), str(end + ms).encode())
        self.path.write_bytes(signed(delay(HOUR) + sources))
        self.assertEqual(self.load()[-1][1], end + HOUR)
        self.path.write_bytes(signed(delay(HOUR + 1) + sources))
        with self.assertRaises(ResearchError):
            self.load()
        # Two more trades cannot span three intervening nonempty hourly files.
        self.path.write_bytes(described(delay(2*HOUR + 1)))
        with self.assertRaises(ResearchError):
            self.load()

    def test_first_possible_day(self):
        self.out.mkdir()
        first = date(2019, 9, 1)
        t = (first - date(1970, 1, 1)).days * 24 * HOUR
        rows = [f"{t+i*MINUTE},1.0,1.0,1.0,1.0,0.002,1,{i+2},{i+2},{t+(i+1)*MINUTE+1}\n".encode()
                for i in range(1440)]
        (self.out / "BTCUSDT-1m-2019-09.csv").write_bytes(described(HEADER + b"".join(rows)))
        with self.assertRaises(ResearchError):
            self.load(first, first + ONE)

    def test_source_format(self):
        self.run_days()
        rows, sources = parts(self.path.read_bytes())
        lines = sources.splitlines(keepends=True)
        self.assertEqual(len(lines), 26)
        for bad in ([b""], lines[1:], lines[:-1], lines[:2] + lines[3:], lines[:1] + lines,
                    lines[1:2] + lines[:1] + lines[2:], [sources.upper().replace(b"SOURCE", b"source")],
                    [sources.replace(b",1", b",01", 1)],
                    [sources[:21] + b"G" + sources[22:]], [sources[:21] + sources[22:]],
                    [sources[:-3] + b"G0\n"], [sources[:-2] + b"\n"], [sources.replace(b"\n", b"\r\n")]):
            with self.subTest(prefix=bad[0][:40]), self.assertRaises(ResearchError):
                self.path.write_bytes(signed(rows + b"".join(bad)))
                self.load()

    def test_source_ids(self):
        self.run_days()
        rows, sources = parts(self.path.read_bytes())
        for old, new in ((b",999940,", b",0999940,"), (b",999940,", b",0,"), (b",999940,", b",1000000,"),
                         (b",1001499,", b",9223372036854775808,"), (b",1001499,", b",01001499,"),
                         (b",1001439,", b",1001438,"), (b",999999,", b",1000000,")):
            self.assertIn(old, sources)
            self.path.write_bytes(signed(rows + sources.replace(old, new)))
            with self.subTest(bad=new), self.assertRaisesRegex(ResearchError, "invalid source"):
                self.load()
        # First ID in the preceding file, but all proofs are in their proper hours.
        bad = sources.replace(b",1000000,", b",1000001,").replace(b",999999,", b",1000000,")
        self.path.write_bytes(signed(rows + bad))
        with self.assertRaisesRegex(ResearchError, "trade 1000000: impossible"):
            self.load()
        # Equal hash, conflicting range, no change in any candle.
        self.path.write_bytes(signed(rows + sources.replace(b",999940,", b",999941,")))
        self.reject_day(DAY, "conflicting source")

    def test_consecutive_sources_between_periods(self):
        t = START + 24*HOUR
        self.hours = {1440+h*60: [trade(1440, trade_time=t - (h < 22), trade_id=1001440+h,
                                         received_time=(t+h*HOUR)*NS+1)] for h in range(23)}
        self.run_days()
        day = DAY + 2*ONE
        self.reject_day(day, "source discontinuity")
        self.replace(2820, trade(2820, trade_id=1001463))
        self.run_days(day, day + ONE)
        self.assertEqual(len(self.load()), 1440)

    def test_separate_periods(self):
        dec, jan, feb = DAY - ONE, DAY + 2*ONE, DAY + 32*ONE
        for other, start in ((jan, 1001440), (jan, 1001441), (jan, 1001559), (feb, 1000000)):
            for a, b in ((dec, other), (other, dec)):
                self.out = self.raw.parent / f"{a}-{b}-{start}"
                for day in (a, b):
                    i = (day - DAY).days*1440 - 60
                    self.replace(i, trade(i, trade_id=(1000000 if day == dec else start) - 60))
                    if day == a:
                        self.run_days(day, day + ONE)
                    else:
                        self.reject_day(day, "source discontinuity" if other == jan else ": discontinuity")

    def test_orders(self):
        for j, days in enumerate(permutations((DAY - ONE, DAY + 2*ONE, DAY + 60*ONE))):
            self.out = self.raw.parent / str(j)
            for day in days:
                self.run_days(day, day + ONE)
            self.assertEqual(len(self.load(days[1], days[1] + ONE)), 1440)
            self.assertFalse(self.run_days(days[0], days[0] + ONE).written)

    def test_proof_time_by_number(self):
        self.run_days()
        jan = DAY + ONE
        path = self.run_days(jan, jan + ONE).path
        body, sources = parts(path.read_bytes())
        rows = body.splitlines(keepends=True)
        for i in range(1, 120):
            rows[i] = rows[i].rsplit(b",", 1)[0] + f",{START + 26*HOUR + 1}\n".encode()
        path.write_bytes(signed(b"".join(rows) + sources))
        with self.assertRaisesRegex(ResearchError, "proof"):
            self.load(jan, jan + ONE)
        self.reject_day(DAY, "proof")

    def test_exact_hour_proof(self):
        t = START + 24*HOUR
        for ns in (-1, 0, 1):
            self.out = self.raw.parent / str(ns)
            proof = trade(1440, trade_id=1001441, received_time=(t + HOUR)*NS + ns)
            self.hours = {1440: [trade(1440, trade_time=t - 1)]}
            self.hours.setdefault(1440 if ns < 0 else 1500, []).append(proof)
            with self.subTest(ns=ns):
                result = self.run_days()
                self.assertEqual(self.load()[-1][1], t + HOUR + (ns > 0))
                data = result.path.read_bytes()
                self.assertEqual(len(parts(data)[1].splitlines()), 26 + (ns >= 0))
                if ns == 0:
                    bad = data[:-72].replace(str(t+HOUR).encode() + b"\n", str(t+HOUR-1).encode() + b"\n")
                    result.path.write_bytes(signed(bad))
                    with self.assertRaisesRegex(ResearchError, "proof"):
                        self.load()

    def test_distant_shared_hours(self):
        jan, mar = DAY + 31*ONE, DAY + 60*ONE
        b, m = 32*1440, 60*1440
        t, n = START + b*MINUTE, 1_000_000 + b
        self.hours = {b + h*60: [trade(b, trade_time=t-1, trade_id=n+h, received_time=(t+h*HOUR)*NS+1)]
                      for h in range(672)}
        self.hours[m] = [trade(m, trade_id=n+672, trade_time=t)] + [
            trade(m+i, trade_id=n+673+i) for i in range(60)]
        self.replace(m+60, trade(m+60, trade_id=n+733))
        self.run_days(jan, jan + ONE)
        self.hours[m][0] = self.hours[m][0]._replace(is_buyer_maker=False)
        other = ti.import_days(self.raw, self.out / "other", mar, mar + ONE).path
        (self.out / other.name).write_bytes(other.read_bytes())
        for day in (jan, mar):
            for load, args in ((ti.load_minutes, ()), (ti.load_candles, ("5m",))):
                with self.subTest(day=day, load=load), self.assertRaisesRegex(ResearchError, "source"):
                    load(self.out, day, day + ONE, *args)
        self.hours[m][0] = self.hours[m][0]._replace(is_buyer_maker=True)
        self.reject_day(jan, "source")

    def test_month_link(self):
        self.run_days()
        tmp = self.out / "BTCUSDT-1m-2026-01.tmp"
        old = self.path.read_bytes()
        self.path.rename(tmp)
        try:
            self.path.symlink_to(tmp)
        except (OSError, NotImplementedError):
            self.path.write_bytes(old)
            real = Path.lstat
            def link(p):
                info = list(real(p))
                if p == self.path:
                    info[0] = stat.S_IFLNK
                return os.stat_result(info)
            self.enterContext(patch.object(Path, "lstat", link))
        with self.subTest(action="load"), self.assertRaisesRegex(ResearchError, "regular"):
            self.load()
        self.reject_day(DAY + ONE, "regular")
        self.assertEqual(tmp.read_bytes(), old)

    def test_price_count(self):
        self.replace(0, *(trade(0, trade_id=1000000+j, price=p) for j, p in enumerate(("100","110","90","100"))))
        self.run_days()
        data = self.path.read_bytes()[:-72]
        self.load()
        for close, count in ((100, 2), (100, 3), (101, 3)):
            changed = data.replace(b"100.0,0.008,4,", f"{close}.0,0.008,{count},".encode())
            self.path.write_bytes(signed(changed))
            with self.subTest(close=close, count=count), self.assertRaises(ResearchError):
                self.load()

    def test_source_executions(self):
        a, b = START - 3*MINUTE, START - MINUTE - 1
        self.hours[-60] = [trade(-2, order_type="NA", trade_time=a),
                           trade(-1, order_type="INSURANCE_FUND", trade_time=b)]
        self.run_days()
        rows, sources = parts(self.path.read_bytes())
        first, rest = sources.split(b"\n", 1)
        prefix, x, y = first.rsplit(b",", 2)
        self.assertEqual((int(x), int(y)), (a, b))
        for u, v in ((b"0"+x, y), (x, b"0"+y), (x, b"+1"), (b"1567295999999", y),
                     (y, x), (x, str(START).encode())):
            line = b",".join((prefix, u, v))
            self.path.write_bytes(signed(rows + line + b"\n" + rest))
            with self.subTest(u=u, v=v), self.assertRaisesRegex(ResearchError, "invalid source"):
                self.load()
        for u, v in ((a+1, b), (a, b+1)):
            self.path.write_bytes(signed(rows + prefix + f",{u},{v}\n".encode() + rest))
            self.reject_day(DAY, "conflicting source")

    def test_execution_between_separate_periods(self):
        self.run_days()
        later = DAY + 2*ONE
        last = START + 1499*MINUTE
        self.replace(2820, trade(2820, trade_time=last-1))
        self.reject_day(later, "execution")
        self.replace(2820, trade(2820, trade_time=last))
        self.assertTrue(self.run_days(later, later+ONE).written)
        self.assertEqual(len(self.load(later, later+ONE)), 1440)

    def test_closed_minute_in_later_file(self):
        dec, jan = DAY - ONE, DAY + 2*ONE
        for first, second in ((dec, jan), (jan, dec)):
            self.out = self.raw.parent / str(first)
            for day in (first, second):
                if day == dec:
                    self.replace(-1500, trade(-1500, trade_id=999940))
                else:
                    self.replace(2820, trade(2820, trade_time=START-1, price="900"))
                if day == first:
                    self.run_days(day, day + ONE)
                    self.assertFalse(self.run_days(day, day + ONE).written)
                else:
                    with self.subTest(first=first):
                        self.reject_day(day, "execution")
                    other = ti.import_days(self.raw, self.out / "other", day, day + ONE).path
                    (self.out / other.name).write_bytes(other.read_bytes())
                    for load, args in ((ti.load_minutes, ()), (ti.load_candles, ("5m",))):
                        with self.subTest(load=load), self.assertRaisesRegex(ResearchError, "execution"):
                            load(self.out, first, first + ONE, *args)

    def test_late_file_boundaries(self):
        for b in (720, 0, 1440):
            t = START + b*MINUTE
            day = DAY + (b // 1440)*ONE
            orders = [(DAY,)] if b == 720 else [(day-ONE, day), (day, day-ONE)]
            for order in orders:
                self.out = self.raw.parent / f"{b}-{order[0]}"
                # Equality with the last execution of the preceding file is allowed.
                self.replace(b, trade(b, trade_time=t-MINUTE, price="777", received_time=(t+30)*NS),
                             trade(b, trade_id=1000001+b, received_time=(t+67)*NS))
                for d in order:
                    self.run_days(d, d + ONE)
                start = min(order)
                loaded = self.load(start, max(order)+ONE)
                bar, at = loaded[719 if b == 720 else 1439]
                self.assertEqual((bar.close, bar.volume, at), (777, D("0.004"), t+67))
                self.assertFalse(self.run_days(start, start+ONE).written)

    def test_duplicate_hour_digest(self):
        self.run_days()
        _, sources = parts(self.path.read_bytes())
        digest = sources.splitlines()[0].split(b",")[2]
        later = DAY + 2*ONE
        raw = self.raw / "binance_futures" / str(DAY-ONE) / "23" / "BTCUSDT_trades.parquet"
        prior = self.hour_bytes(raw)
        with patch.object(ti, "_bytes", lambda p: prior if p.parent.name == "07" else self.hour_bytes(p)):
            self.reject_day(later, "duplicate source")
        path = self.run_days(later, later+ONE).path
        for file in (self.path, path):
            old = file.read_bytes()
            rows, lines = parts(old)
            other = lines.splitlines()[5].split(b",")[2]
            file.write_bytes(signed(rows + lines.replace(other, digest)))
            with self.subTest(file=file), self.assertRaisesRegex(ResearchError, "duplicate source"):
                self.load()
            file.write_bytes(old)
        with patch.object(ti, "_bytes", lambda p: b"same"):
            self.out = self.raw.parent / "duplicate"
            self.reject_day(DAY, "duplicate source")

    def test_temp_collision(self):
        self.run_days()
        collision = self.path.with_suffix(".fixed.tmp")
        collision.write_bytes(b"keep")
        self.path.with_suffix(".tmp").write_bytes(b"old")
        before = {p: p.read_bytes() for p in self.out.iterdir()}
        with patch.object(ti, "token_hex", return_value="fixed"):
            self.reject_day(DAY-ONE, "fixed.tmp")
        self.assertEqual(set(self.out.iterdir()), set(before))
        for p in before:
            self.assertEqual(p.read_bytes(), before[p])

    def test_exclusive_creation_and_flush(self):
        names, sizes = [], []
        real_open, real_sync = Path.open, os.fsync

        def opened(p, mode="r", *args, **kwargs):
            if p.suffix == ".tmp":
                self.assertEqual(p.parent, self.out)
                if mode == "rb":
                    self.assertEqual(p, names[-1])
                    self.assertEqual(len(sizes), len(names))
                    self.assertEqual(sizes[-1], p.stat().st_size)
                else:
                    self.assertEqual(mode, "xb")
                    names.append(p)
            return real_open(p, mode, *args, **kwargs)

        def sync(fd):
            sizes.append(os.fstat(fd).st_size)
            real_sync(fd)

        with patch.object(Path, "open", opened), patch.object(os, "fsync", sync):
            for first in (DAY, DAY-ONE):
                self.run_days(first, first+ONE)
                self.assertEqual(sizes[-1], self.path.stat().st_size)
        self.assertEqual(len(set(names)), 2)

    def test_last_receipt_millisecond(self):
        day = date(2262, 4, 10)
        t = (day-date(1970, 1, 1)).days*24*HOUR
        limit = 9223372036855
        body = bytearray(HEADER)
        for i in range(1440):
            last, at = (11462, limit) if i == 1439 else (10000+i, t+(i+1)*MINUTE+1)
            body.extend(f"{t+i*MINUTE},1.0,1.0,1.0,1.0,0.001,1,{10000+i},{last},{at}\n".encode())
        # 23 later hours each receive one more special trade of the final minute.
        for h in range(-1, 48):
            hour = t + h*HOUR
            a = 10000 + h*60 if h < 24 else 11440 + h-24
            b = a+59 if h < 24 else a
            digest = sha256(str(hour).encode()).hexdigest()
            start = hour if h < 24 else t + 24*HOUR - (h < 47)
            finish = start + (b-a)*MINUTE
            body.extend(f"source,{hour},{digest},{a},{b},{start},{finish}\n".encode())
        self.out.mkdir()
        path = self.out / "BTCUSDT-1m-2262-04.csv"
        path.write_bytes(signed(body))
        self.assertEqual(self.load(day, day+ONE)[-1][1], limit)
        path.write_bytes(signed(body.replace(str(limit).encode(), str(limit+1).encode())))
        with self.assertRaisesRegex(ResearchError, "invalid minute"):
            self.load(day, day+ONE)

    def test_per_trade_volume_and_extra_source(self):
        self.replace(0, trade(0), trade(0, trade_id=1000001))
        self.run_days()
        data = self.path.read_bytes()[:-72]
        self.path.write_bytes(signed(data.replace(b",0.004,2,", b",0.001,2,")))
        with self.assertRaisesRegex(ResearchError, "invalid minute"):
            self.load()
        hour = START + 25*HOUR
        extra = f"source,{hour},{'a'*64},1001501,1001501,{hour},{hour}\n".encode()
        self.path.write_bytes(signed(data + extra))
        with self.assertRaisesRegex(ResearchError, "extra source"):
            self.load()

    def test_adl_after_range(self):
        for i in (1440, 1441, 1499):
            self.replace(i, trade(i, order_type="ADL"))
            self.assertIn(f"trade {1000000+i}: unknown trade type", self.refused())
        t = START + 24*HOUR + 1
        self.replace(1440, trade(1440, order_type="ADL", trade_time=t, event_time=t, received_time=(t+1)*NS))
        self.assertIn("trade 1001440: unknown trade type", self.refused())
        self.replace(1440, trade(1440), trade(1440, trade_id=1001441, order_type="ADL"))
        self.assertIn("trade 1001441: unknown trade type", self.refused())


@unittest.skipUnless(find_spec("pyarrow"), "requires the import environment")
class ParquetTests(unittest.TestCase):
    def setUp(self):
        import pyarrow as pa
        import pyarrow.parquet as pq
        pa.set_cpu_count(1)
        pa.set_io_thread_count(1)
        self.pa, self.pq = pa, pq
        self.path = Path(self.enterContext(TemporaryDirectory())) / "BTCUSDT_trades.parquet"
        types = {int: pa.int64(), str: pa.string(), bool: pa.bool_()}
        self.fields = [pa.field(name, types[type(value)], nullable=False)
                       for name, value in trade(0)._asdict().items()]

    def write(self, fields, rows):
        table = self.pa.Table.from_pylist(rows, schema=self.pa.schema(fields))
        self.pq.write_table(table, self.path, compression="zstd")

    def test_real_reader(self):
        count = 65_539
        sample = trade(0, event_time=START + 1, received_time=(START + 2) * NS)
        columns = {key: [v] * count for key, v in sample._asdict().items()}
        columns["trade_id"] = range(1_000_000, 1_000_000 + count)
        table = self.pa.Table.from_pydict(columns, schema=self.pa.schema(self.fields))
        self.pq.write_table(table, self.path, compression="zstd", row_group_size=10_000)
        # Parquet's compact Thrift footer: change only num_rows (zigzag 65539 -> 65536).
        data = self.path.read_bytes()
        offset = -8 - int.from_bytes(data[-8:-4], "little")
        field = b"\x16\x86\x80\x08\x19"
        self.assertEqual(data[offset:].count(field), 1)
        damaged = self.path.with_suffix(".damaged.parquet")
        damaged.write_bytes(data[:offset] + data[offset:].replace(field, b"\x16\x80\x80\x08\x19"))
        with self.pq.ParquetFile(damaged) as source:
            self.assertEqual(source.metadata.num_rows, 65536)
            groups = range(source.num_row_groups)
            self.assertEqual(sum(source.metadata.row_group(i).num_rows for i in groups), count)
        with self.assertRaisesRegex(ResearchError, "row count"):
            sum(1 for _ in ti.read_trades(damaged))

        # Observe calls to the real reader: a memory check after next() would be too late.
        original = self.pq.ParquetFile.iter_batches
        memory = self.enterContext(patch.object(ti, "_free_memory", return_value=2**31))

        def observe(source, **kwargs):
            self.assertEqual(kwargs, {"batch_size": 65536, "use_threads": False})
            batches = original(source, **kwargs)
            for index in (1, 2):
                self.assertEqual(memory.call_count, index + 2)  # file, scan, then each batch
                yield next(batches)

        self.enterContext(patch.object(self.pq.ParquetFile, "iter_batches", observe))
        ctor = self.enterContext(patch.object(self.pq, "ParquetFile", wraps=self.pq.ParquetFile))
        cpu = self.enterContext(patch.object(self.pa, "set_cpu_count", wraps=self.pa.set_cpu_count))
        io_threads = self.enterContext(patch.object(self.pa, "set_io_thread_count",
                                                    wraps=self.pa.set_io_thread_count))
        with closing(ti.read_trades(self.path)) as rows:
            for number in columns["trade_id"]:
                self.assertEqual(next(rows, None), sample._replace(trade_id=number), number)
            self.assertRaises(StopIteration, next, rows)
        reader = ctor.call_args.args[0]
        self.assertIsInstance(reader, self.pa.BufferReader)
        ctor.assert_called_once_with(reader, memory_map=False, pre_buffer=False, page_checksum_verification=True)
        cpu.assert_called_once_with(1)
        io_threads.assert_called_once_with(1)
        self.assertEqual((self.pa.cpu_count(), self.pa.io_thread_count()), (1, 1))

    def test_page_checksum_and_size(self):
        table = self.pa.Table.from_pylist([trade(0, price="123456.70")._asdict()],
                                          schema=self.pa.schema(self.fields))
        self.pq.write_table(table, self.path, compression=None, use_dictionary=False,
                            write_statistics=False, write_page_checksum=True)
        with oversized(self.path, 256), patch.object(self.pq, "ParquetFile", side_effect=AssertionError("opened")):
            with self.assertRaisesRegex(ResearchError, "size"):
                list(ti.read_trades(self.path))
        data = self.path.read_bytes()
        self.assertEqual(data.count(b"123456.70"), 1)
        self.path.write_bytes(data.replace(b"123456.70", b"123456.80"))
        with self.pq.ParquetFile(self.path, page_checksum_verification=False) as source:
            self.assertEqual(source.read(use_threads=False)["price"][0].as_py(), "123456.80")
        with self.assertRaisesRegex(ResearchError, "Parquet"):
            list(ti.read_trades(self.path))

    def test_metadata(self):
        fields, tag = self.fields, {b"market": b"spot"}
        for where in ("file", "schema", "field"):
            f = fields if where != "field" else [fields[0].with_metadata(tag)] + fields[1:]
            schema = self.pa.schema(f)
            with self.pq.ParquetWriter(self.path, schema, store_schema=where != "schema") as writer:
                if where == "file":
                    writer.add_key_value_metadata(tag)
                if where == "schema":
                    encoded = b64encode(schema.with_metadata(tag).serialize().to_pybytes())
                    writer.add_key_value_metadata({b"ARROW:schema": encoded})
                writer.write_table(self.pa.Table.from_pylist([trade(0)._asdict()], schema=schema))
            with self.subTest(where=where), self.assertRaisesRegex(ResearchError, "metadata"):
                list(ti.read_trades(self.path))

    def test_memory_in_last_file(self):
        root = self.path.parent
        raw, out = root / "raw", root / "out"
        for hour in range(-25, 25):
            day = DAY + (hour // 24) * ONE
            self.path = raw / "binance_futures" / str(day) / f"{hour % 24:02}" / "BTCUSDT_trades.parquet"
            self.path.parent.mkdir(parents=True)
            if hour != 24:
                self.write(self.fields, [trade(i)._asdict() for i in range(60 * hour, 60 * hour + 60)])
            else:
                columns = {k: [v] * 65537 for k, v in trade(1440)._asdict().items()}
                columns["trade_id"] = range(1_001_440, 1_001_440 + 65537)
                table = self.pa.Table.from_pydict(columns, schema=self.pa.schema(self.fields))
                self.pq.write_table(table, self.path, compression="zstd")
        path = ti.import_days(raw, out, DAY - ONE, DAY).path
        old = path.read_bytes()
        # Each file is checked before opening, scanning and reading the first batch.
        for amount in (0, None):
            with patch.object(ti, "_free_memory", side_effect=[2**31] * 78 + [amount] + [2**31] * 10):
                with self.assertRaisesRegex(ResearchError, "BTCUSDT_trades.parquet.*memory"):
                    ti.import_days(raw, out, DAY, DAY + ONE)
            self.assertEqual(path.read_bytes(), old)
        self.assertTrue(ti.import_days(raw, out, DAY, DAY + ONE).written)

    def test_real_schema_and_damage(self):
        f = self.fields
        for fields in (f[1:], f + [f[0].with_name("extra")], [f[0].with_name("bad")] + f[1:],
                       [f[1], f[0]] + f[2:], [f[0].with_type(self.pa.int32())] + f[1:]):
            self.write(fields, [])
            with self.subTest(fields=fields), self.assertRaises(ResearchError):
                list(ti.read_trades(self.path))
        for data in (None, b"PAR1damagedPAR1"):
            if data:
                self.path.write_bytes(data)
            else:
                self.path.unlink()
            with self.assertRaises(ResearchError):
                list(ti.read_trades(self.path))

    def test_column_chunks(self):
        table = self.pa.Table.from_pylist([trade(i)._asdict() for i in range(60)])
        self.pq.write_table(table, self.path, store_schema=False, use_dictionary=False,
                            compression=None, write_statistics=False)
        self.assertEqual(list(ti.read_trades(self.path)), [trade(i) for i in range(60)])
        data = self.path.read_bytes()
        start = -8 - int.from_bytes(data[-8:-4], "little")
        footer = data[start:-8]
        # Fixed compact Thrift edits to this fixture only. PyArrow checks what they changed.
        p, q = b"\x19\x18\x05price", b"\x19\x18\x08quantity"
        for reason, changed in (
            ("metadata", footer.replace(b"\x26\x08\x49", b"\x19\x1c\x18\x06market\x18\x04spot\0\x16\x08\x49", 1)),
            ("column path", footer.replace(p, b"@price").replace(q, p).replace(b"@price", q)),
            ("value count", footer.replace(b"\x16x\x19\x1c", b"\x16p\x19\x1c")
                                  .replace(b"\x16x\x26\x08", b"\x16p\x26\x08")),
        ):
            self.path.write_bytes(data[:start] + changed + len(changed).to_bytes(4, "little") + b"PAR1")
            with self.pq.ParquetFile(self.path) as f:
                group = f.metadata.row_group(0)
                if reason == "metadata":
                    self.assertEqual(group.column(0).metadata, {b"market": b"spot"})
                elif reason == "column path":
                    self.assertEqual([group.column(i).path_in_schema for i in (4, 5)], ["quantity", "price"])
                else:
                    counts = f.metadata.num_rows, group.num_rows, group.column(8).num_values
                    self.assertEqual(counts, (56, 56, 60))
            with self.subTest(reason=reason), self.assertRaisesRegex(ResearchError, reason):
                list(ti.read_trades(self.path))

    def test_extremes_and_nulls(self):
        table = self.pa.Table.from_pylist([trade(0)._asdict()] * 3)
        self.pq.write_table(table, self.path, use_dictionary=False, compression=None)
        original = self.path.read_bytes()
        group = self.pq.read_metadata(self.path).row_group(0)
        for j in range(9):
            col = group.column(j)
            pos = col.data_page_offset + col.total_compressed_size - 1
            self.path.write_bytes(original[:pos] + bytes([original[pos] ^ 1]) + original[pos+1:])
            with self.pq.ParquetFile(self.path) as src:
                self.assertNotEqual(src.read(use_threads=False).column(j).to_pylist(), table.column(j).to_pylist())
            with self.subTest(j=j), self.assertRaisesRegex(ResearchError, "extrem"):
                list(ti.read_trades(self.path))
        k = -8 - int.from_bytes(original[-8:-4], "little")
        self.path.write_bytes(original[:k] + original[k:].replace(b"\x16\0\x28\x08", b"\x16\x02\x28\x08", 1))
        self.assertEqual(self.pq.read_metadata(self.path).row_group(0).column(0).statistics.null_count, 1)
        with self.assertRaisesRegex(ResearchError, "null"):
            list(ti.read_trades(self.path))

    def test_ninth_and_embedded_schema(self):
        for last in (self.fields[-1].with_name("kind"), self.fields[-1].with_type(self.pa.int64())):
            wrong = self.pa.schema(self.fields[:-1] + [last])
            for embedded in (False, True):
                schema = self.pa.schema(self.fields) if embedded else wrong
                with self.pq.ParquetWriter(self.path, schema, store_schema=False) as writer:
                    if embedded:
                        writer.add_key_value_metadata({b"ARROW:schema": b64encode(wrong.serialize().to_pybytes())})
                    kind = "MARKET" if schema[8].type == self.pa.string() else 1
                    row = dict(zip(schema.names, trade(0, order_type=kind)))
                    writer.write_table(self.pa.Table.from_pylist([row], schema=schema))
                with self.subTest(last=last, embedded=embedded), self.assertRaisesRegex(ResearchError, "schema"):
                    list(ti.read_trades(self.path))

    def test_recorded_bytes(self):
        root = self.path.parent
        lines = []
        for h in range(-1, 25):
            day = DAY + (h // 24)*ONE
            self.path = root / "binance_futures" / str(day) / f"{h%24:02}" / "BTCUSDT_trades.parquet"
            self.path.parent.mkdir(parents=True)
            self.write(self.fields, [trade(i)._asdict() for i in range(h*60, h*60+60)])
            digest, first = sha256(self.path.read_bytes()).hexdigest(), 1000000 + h*60
            t = START + h*HOUR
            lines.append(f"source,{t},{digest},{first},{first+59},{t},{t+59*MINUTE}\n".encode())
        path = ti.import_days(root, root / "out", DAY, DAY + ONE).path
        old = path.read_bytes()
        self.assertTrue(parts(old)[1] == b"".join(lines))
        self.write(self.fields, [trade(i, is_buyer_maker=False)._asdict() for i in range(1440, 1500)])
        with self.assertRaisesRegex(ResearchError, "source"):
            ti.import_days(root, root / "out", DAY, DAY + ONE)
        self.assertEqual(path.read_bytes(), old)

    def test_group_extremes(self):
        for tail in ("300", "300." + "0"*5000):
            rows = [trade(i, price=("100", "200", tail)[i//20])._asdict() for i in range(60)]
            self.pq.write_table(self.pa.Table.from_pylist(rows), self.path, row_group_size=20,
                                compression=None, use_dictionary=False)
            meta = self.pq.read_metadata(self.path)
            self.assertEqual(meta.row_group(2).column(4).statistics.has_min_max, tail == "300")
            cls = self.pq.ParquetFile
            with patch.object(cls, "scan_contents", autospec=True, side_effect=cls.scan_contents) as scan:
                self.assertEqual(len(list(ti.read_trades(self.path))), 60)
                self.assertEqual(scan.call_args.kwargs, {"batch_size": 65536})
            col = meta.row_group(1).column(4)
            pos = col.data_page_offset + col.total_compressed_size - 1
            data = bytearray(self.path.read_bytes())
            data[pos] ^= 1
            self.path.write_bytes(data)
            with self.pq.ParquetFile(self.path) as f:
                self.assertEqual(f.read(use_threads=False)["price"][39].as_py(), "201")
            with self.subTest(stats=tail == "300"), self.assertRaisesRegex(ResearchError, "extrem"):
                list(ti.read_trades(self.path))

    def test_chunk_locations_and_scan(self):
        rows = [trade(i, price="100", quantity="1.0")._asdict() for i in range(60)]
        self.pq.write_table(self.pa.Table.from_pylist(rows), self.path, store_schema=False,
                            use_dictionary=False, compression=None, write_statistics=False)
        data = self.path.read_bytes()
        k = -8 - int.from_bytes(data[-8:-4], "little")
        # Fixed edits of this fixture's compact Thrift fields only.
        footer = data[k:-8]
        self.assertEqual(footer.count(b"\x16x"), 11)
        ninth = b"\x26\x889I"
        tag = b"\x19\x1c\x18\x06market\x18\x04spot\0\x16\x889I"
        for reason, old, new in (
            ("overlap", b"\x26\xd0\x22I", b"\x26\xd0\x29I"),
            ("overlapping chunks", b"\x26\xd0\x22I", b"\x26\xd2\x22I"),
            ("range", b"\x26\x08I", b"\x26\x06I"),
            ("range", b"\x16\xe8\x09" + ninth, b"\x16\xea\x09" + ninth),
            ("row count", b"\x16x", b"\x16p"),
            ("file path", b"\x19\x9c\x26\0", b"\x19\x9c\x18\x04spot\x16\0"),
            ("metadata", ninth, tag),
        ):
            changed = footer.replace(old, new)
            self.assertNotEqual(footer, changed)
            self.path.write_bytes(data[:k] + changed + len(changed).to_bytes(4, "little") + b"PAR1")
            with self.pq.ParquetFile(self.path) as f:
                group = f.metadata.row_group(0)
                if reason == "metadata":
                    self.assertEqual(group.column(8).metadata, {b"market": b"spot"})
                if reason == "file path":
                    self.assertEqual(group.column(0).file_path, "spot")
                if reason == "row count":
                    self.assertEqual((f.metadata.num_rows, f.scan_contents(batch_size=65536)), (56, 60))
                if reason == "overlap":
                    self.assertEqual(group.column(4).data_page_offset, group.column(5).data_page_offset)
            with self.subTest(reason=reason, old=old), self.assertRaisesRegex(ResearchError, reason):
                list(ti.read_trades(self.path))

    def test_dictionary_range(self):
        table = self.pa.Table.from_pylist([trade(i)._asdict() for i in range(5)])
        self.pq.write_table(table, self.path, store_schema=False, compression=None, write_statistics=False)
        data = self.path.read_bytes()
        self.path.write_bytes(data.replace(b"&t&\x08),", b"&t&\x06),"))
        self.assertEqual(self.pq.read_metadata(self.path).row_group(0).column(0).dictionary_page_offset, 3)
        with self.assertRaisesRegex(ResearchError, "range"):
            list(ti.read_trades(self.path))

    def test_signature_and_nullability(self):
        self.write(self.fields, [trade(0)._asdict()])
        data = self.path.read_bytes()
        for bad in (b"!" + data[1:], data[:-1] + b"!"):
            self.path.write_bytes(bad)
            with self.subTest(head=bad[:4]), self.assertRaisesRegex(ResearchError, "signature"):
                list(ti.read_trades(self.path))
        schema = self.pa.schema(self.fields)
        other = schema.set(8, schema[8].with_nullable(True))
        with self.pq.ParquetWriter(self.path, schema, store_schema=False) as writer:
            writer.add_key_value_metadata({b"ARROW:schema": b64encode(other.serialize().to_pybytes())})
            writer.write_table(self.pa.Table.from_pylist([trade(0)._asdict()], schema=schema))
        with self.assertRaisesRegex(ResearchError, "schema"):
            list(ti.read_trades(self.path))

    def test_one_read(self):
        root = self.path.parent
        for h in range(-1, 25):
            self.path = root / "binance_futures" / str(DAY + (h//24)*ONE) / f"{h%24:02}" / "BTCUSDT_trades.parquet"
            self.path.parent.mkdir(parents=True)
            self.write(self.fields, [trade(i)._asdict() for i in range(h*60, h*60+60)])
            if h == 0:
                target = self.path
        original = target.read_bytes()
        self.path = root / "replacement"
        self.write(self.fields, [trade(i, price="700")._asdict() for i in range(60)])
        replacement, real, reads = self.path.read_bytes(), Path.open, []

        @contextmanager
        def exchange(p, *args, **kwargs):
            with real(p, *args, **kwargs) as f:
                yield f
            if p == target:
                reads.append(1)
                with real(p, "wb") as changed:
                    changed.write(replacement)

        class Snapshot(bytearray):
            pass

        previous, read = [], ti._bytes
        def track(p):
            if previous:
                self.assertIsNone(previous[-1]())
            data = Snapshot(read(p))
            previous.append(weakref.ref(data))
            return data

        with patch.object(Path, "open", exchange), patch.object(ti, "_bytes", track):
            result = ti.import_days(root, root / "out", DAY, DAY + ONE)
        self.assertEqual(ti.load_minutes(root / "out", DAY, DAY + ONE)[0], expected(0))
        self.assertIn(sha256(original).hexdigest().encode(), parts(result.path.read_bytes())[1])
        self.assertEqual((reads, len(previous)), ([1], 26))

    def test_scan_memory(self):
        self.write(self.fields, [trade(0)._asdict()])
        for bad in (2**31-1, None):
            with patch.object(ti, "_free_memory", side_effect=[2**31, bad]) as free:
                read = ti._bytes
                def snapshot(p):
                    self.assertEqual(free.call_count, 1)
                    return read(p)
                cls = self.pq.ParquetFile
                with patch.object(ti, "_bytes", snapshot), patch.object(
                        cls, "scan_contents", autospec=True, side_effect=cls.scan_contents) as scan:
                    with self.assertRaisesRegex(ResearchError, "memory"):
                        list(ti.read_trades(self.path))
                    scan.assert_not_called()

    def test_chunk_physical_type(self):
        table = self.pa.Table.from_pylist([trade(i)._asdict() for i in range(4)])
        self.pq.write_table(table, self.path, row_group_size=2, compression=None, store_schema=False,
                            use_dictionary=False, write_statistics=False)
        data = self.path.read_bytes()
        # Change only the second group's order_type chunk from BYTE_ARRAY to INT64.
        marker = b"\x15\x0c\x19%\x06\0\x19\x18\norder_type"
        self.assertEqual(data.count(marker), 2)
        pos = data.rindex(marker) + 1
        self.path.write_bytes(data[:pos] + b"\x04" + data[pos+1:])
        with self.pq.ParquetFile(self.path) as src:
            self.assertEqual(src.schema.column(8).physical_type, "BYTE_ARRAY")
            self.assertEqual(src.metadata.row_group(1).column(8).physical_type, "INT64")
        with self.assertRaisesRegex(ResearchError, "physical type"):
            list(ti.read_trades(self.path))

    def test_source_link_to_old_temp(self):
        raw, out = self.path.parent, self.path.parent / "out"
        out.mkdir()
        tmp = out / "BTCUSDT-1m-2025-12.tmp"
        for h in range(-1, 25):
            self.path = raw / "binance_futures" / str(DAY + (h//24)*ONE) / f"{h%24:02}" / "BTCUSDT_trades.parquet"
            self.path.parent.mkdir(parents=True)
            self.write(self.fields, [trade(i)._asdict() for i in range(h*60, h*60+60)])
            if h == 0:
                link = self.path
        link.rename(tmp)
        try:
            link.symlink_to(tmp)
        except (OSError, NotImplementedError):
            read = ti._bytes
            self.enterContext(patch.object(ti, "_bytes", lambda p: read(tmp if p == link else p)))
        old = tmp.read_bytes()
        self.assertTrue(ti.import_days(raw, out, DAY, DAY+ONE).written)
        self.assertTrue(tmp.exists())
        self.assertEqual(tmp.read_bytes(), old)
        self.assertFalse(ti.import_days(raw, out, DAY, DAY+ONE).written)
