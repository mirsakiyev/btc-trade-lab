"""Synthetic hourly Parquet files with and without an outer Zstandard layer."""

import sys
import unittest
from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Decimal
from functools import partial
from hashlib import sha256
from importlib.util import find_spec
from itertools import repeat
from pathlib import Path
from struct import iter_unpack, pack
from tempfile import TemporaryDirectory
from unittest.mock import Mock, call, patch

from btclab import mark_import as mi, trade_import as ti
from btclab.research.records import ResearchError
from tests import test_mark_import as m, test_trade_import as t


MIB = 1 << 20
DAYS = t.DAY, t.DAY + t.ONE
END = t.START + 24 * t.HOUR


def trades(hour):
    if hour == 24:
        return [
            t.trade(1440, trade_time=END - 1, price="777.20"),
            t.trade(1440, trade_time=END - 1, trade_id=1_001_441, price="0", order_type="NA"),
            t.trade(1440, trade_time=END - 1, trade_id=1_001_442, price="999", order_type="INSURANCE_FUND"),
            t.trade(1440, trade_id=1_001_443, received_time=(END + 7) * t.NS + 1),
        ]
    return [t.trade(i) for i in range(hour * 60, hour * 60 + 60)]


def mark(row, index="90"):
    names = ("received_time", "event_time", "symbol", "mark_price", "index_price",
             "estimated_settle_price", "funding_rate", "next_funding_time")
    return dict(zip(names, (*row, index, "0", "1", -1)))


def skippable(magic, payload):
    return bytes([magic]) + b"\x2a\x4d\x18" + pack("<I", len(payload)) + payload


def raw_frame(header, *blocks):
    return b"\x28\xb5\x2f\xfd" + header + b"".join(
        (len(block) * 8 + (i == len(blocks))).to_bytes(3, "little") + block
        for i, block in enumerate(blocks, 1))


def checksum(data):
    """Zstandard uses the low 32 bits of XXH64 with seed zero."""
    p1, p2, p3 = 11400714785074694791, 14029467366897019727, 1609587929392839161
    p4, p5 = 9650029242287828579, 2870177450012600261
    mask = 2**64 - 1

    def rotate(value, bits):
        value &= mask
        return ((value << bits) | (value >> (64 - bits))) & mask

    def mix(acc, word):
        return rotate(acc + word * p2, 31) * p1 & mask

    h = p5
    end = len(data) // 32 * 32
    if end:
        lanes = [p1 + p2, p2, 0, -p1]
        for stripe in iter_unpack("<4Q", data[:end]):
            lanes = [mix(a, word) for a, word in zip(lanes, stripe)]
        h = sum(rotate(a, bits) for a, bits in zip(lanes, (1, 7, 12, 18)))
        for a in lanes:
            h = ((h ^ mix(0, a)) * p1 + p4) & mask
    h = (h + len(data)) & mask
    tail = data[end:]
    while len(tail) >= 8:
        h = (rotate(h ^ mix(0, int.from_bytes(tail[:8], "little")), 27) * p1 + p4) & mask
        tail = tail[8:]
    if len(tail) >= 4:
        h = (rotate(h ^ int.from_bytes(tail[:4], "little") * p1, 23) * p2 + p3) & mask
        tail = tail[4:]
    for byte in tail:
        h = rotate(h ^ byte * p5, 11) * p1 & mask
    h = (h ^ (h >> 33)) * p2 & mask
    h = (h ^ (h >> 29)) * p3 & mask
    return pack("<I", (h ^ (h >> 32)) & 0xffffffff)


def provider_frame(data):
    return raw_frame(b"\xa4" + pack("<I", len(data)), data[:4], data[4:]) + checksum(data)


class WithoutPyArrowTests(unittest.TestCase):
    @patch.dict(sys.modules, {"pyarrow": None})
    def test_signatures(self):
        raw = Path(self.enterContext(TemporaryDirectory())).resolve()
        folder = raw / "binance_futures" / str(t.DAY) / "12"
        folder.mkdir(parents=True)
        trade = folder / "BTCUSDT_trades.parquet"
        for data in (b"!AR1dataPAR1", b"PAR1dataPAR!"):
            trade.write_bytes(data)
            with self.subTest(data=data), self.assertRaisesRegex(ResearchError, "invalid Parquet signature"):
                list(ti.read_trades(trade))
        for path, load in ((trade, lambda: list(ti.read_trades(trade))),
                           (folder / "BTCUSDT_mark_price.parquet", lambda: mi.load_marks(raw, m.T, m.END))):
            path.write_bytes(b"\x28\xb5\x2f\xfd")
            with self.subTest(file=path.name):
                with self.assertRaises(ResearchError) as caught:
                    load()
                self.assertIn(str(path), str(caught.exception))


@unittest.skipUnless(find_spec("pyarrow"), "requires the import environment")
class ZstdTests(unittest.TestCase):
    def setUp(self):
        import pyarrow as pa
        import pyarrow.parquet as pq
        pa.set_cpu_count(1)
        pa.set_io_thread_count(1)
        self.pa, self.pq = pa, pq
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.raw, self.out = self.root / "raw", self.root / "out"
        self.first = self.path(t.START - t.HOUR, "trades")
        self.mark = self.path(m.T, "mark_price")

    def path(self, hour, kind):
        stamp = datetime.fromtimestamp(hour // 1000, timezone.utc)
        folder = self.raw / "binance_futures" / f"{stamp:%Y-%m-%d/%H}"
        folder.mkdir(parents=True, exist_ok=True)
        return folder / f"BTCUSDT_{kind}.parquet"

    def parquet(self, rows, codec=None):
        sink = self.pa.BufferOutputStream()
        table = self.pa.Table.from_pylist([r._asdict() if isinstance(r, t.Trade) else r for r in rows])
        self.pq.write_table(table, sink, compression=codec)
        return sink.getvalue().to_pybytes()

    def wrap(self, *blocks):
        sink = self.pa.BufferOutputStream()
        with self.pa.CompressedOutputStream(sink, "zstd") as stream:
            for block in blocks:
                stream.write(block)
        return sink.getvalue().to_pybytes()

    def snapshot(self):
        return {p: (p.read_bytes(), p.stat().st_mtime_ns)
                for folder, _, names in self.root.walk() for p in map(folder.joinpath, names)}

    @contextmanager
    def refused(self, path, reason):
        before = self.snapshot()
        with self.assertRaisesRegex(ResearchError, reason) as caught:
            yield
        self.assertIn(str(path), str(caught.exception))
        self.assertEqual(self.snapshot(), before)

    def day(self, wrapped=()):
        lines = []
        for h in range(-1, 25):
            hour, rows = t.START + h * t.HOUR, trades(h)
            path = self.path(hour, "trades")
            data = self.parquet(rows)
            path.write_bytes(self.wrap(data) if h in wrapped else data)
            digest = sha256(path.read_bytes()).hexdigest()
            lines.append(f"source,{hour},{digest},{rows[0].trade_id},{rows[-1].trade_id},"
                         f"{rows[0].trade_time},{rows[-1].trade_time}\n".encode())
        return b"".join(lines)

    def test_day(self):
        last = END - t.MINUTE
        bar = t.MinuteBar(f"BTCUSDT:1m:{last}", t.BTC, "last", last, t.price(1439), "777.2",
                          t.price(1439), "777.2", "0.004", True)
        minutes = tuple(t.expected(i) for i in range(1439)) + ((bar, END + 8),)
        candles = t.aggregate(minutes, contract=t.BTC, basis="last", timeframe="5m")
        body = bytearray(t.HEADER)
        for i, (b, at) in enumerate(minutes):
            n = 1_000_000 + i
            count, end = (1, n) if i < 1439 else (2, n + 3)
            body.extend(f"{b.start},{b.open:.1f},{b.high:.1f},{b.low:.1f},{b.close:.1f},{b.volume:.3f},"
                        f"{count},{n},{end},{at}\n".encode())
        for mode, wrapped in (("plain", ()), ("outer", range(-1, 25)), ("mixed", range(0, 25, 2))):
            with self.subTest(mode=mode):
                sources = self.day(wrapped)
                out = self.root / mode
                before = self.snapshot()
                result = ti.import_days(self.raw, out, *DAYS)
                self.assertEqual(result, (out / "BTCUSDT-1m-2025-12.csv", 1440, 1441, 2, True))
                self.assertEqual(result.path.read_bytes(), t.signed(bytes(body) + sources))
                self.assertEqual(ti.load_minutes(out, *DAYS), minutes)
                self.assertEqual(ti.load_candles(out, *DAYS, "5m"), candles)
                after = self.snapshot()
                del after[result.path]
                self.assertEqual(after, before)

    def test_marks(self):
        rows = [m.row(m.T, "101.23000000", m.NS + 1), m.row(m.END - 2000, "91.00000001"),
                m.row(m.END + 1000, "93.0", 7 * m.NS)]
        expected = [m.Mark(f"BTCUSDT:mark:{e}", s, e, (r + m.NS - 1) // m.NS, Decimal(p))
                    for r, e, s, p in rows]
        files = {m.T: self.parquet([mark(rows[0]), mark(m.row(m.T, "101.23", 5 * m.NS)), mark(rows[1])]),
                 m.END: self.parquet([mark(rows[2]), mark(rows[2])])}
        gaps = ((m.T, m.END - 2000, 3597), (m.END - 2000, m.END + 1000, 2),
                (m.END + 1000, m.END + m.H, 3598))
        for wrapped in ((), (m.T, m.END), (m.END,)):
            with self.subTest(wrapped=wrapped):
                sources = {}
                for hour, data in files.items():
                    path = self.path(hour, "mark_price")
                    path.write_bytes(self.wrap(data) if hour in wrapped else data)
                    sources[hour] = sha256(path.read_bytes()).hexdigest()
                before = self.snapshot()
                result = mi.load_marks(self.raw, m.T, m.END + m.H)
                self.assertEqual(m.complete(result.marks), m.complete(expected))
                self.assertEqual((result.duplicates, result.gaps, result.sources), (2, gaps, sources))
                self.assertEqual(self.snapshot(), before)

        self.mark.write_bytes(self.wrap(files[m.T]))
        path = self.path(m.END, "mark_price")
        repeat_row = m.row(m.END - 2000, "91.00000001", 2000 * m.NS)
        path.write_bytes(self.wrap(self.parquet([mark(repeat_row), mark(rows[2])])))
        result = mi.load_marks(self.raw, m.T, m.END + m.H)
        self.assertEqual((m.complete(result.marks), result.duplicates, result.gaps), (m.complete(expected), 2, gaps))
        path.write_bytes(self.wrap(self.parquet([mark(m.row(m.END - 2001, lag_ns=2001 * m.NS))])))
        with self.refused(path, "falling mark times"):
            mi.load_marks(self.raw, m.T, m.END + m.H)

    def test_detection(self):
        for hour in (m.FIRST, m.T + 360 * 24 * m.H):
            trade = t.trade((hour - t.START) // t.MINUTE, trade_id=1)
            for codec in ("zstd", "snappy", None):
                for kind, row in (("trades", trade), ("mark_price", mark(m.row(hour)))):
                    path = self.path(hour, kind)
                    data = self.parquet([row], codec)

                    def check():
                        if kind == "trades":
                            self.assertEqual(list(ti.read_trades(path)), [trade])
                        else:
                            result = mi.load_marks(self.raw, hour, hour + m.H)
                            self.assertEqual([r.event_time for r in result.marks], [hour])

                    with self.subTest(hour=hour, codec=codec, kind=kind):
                        path.write_bytes(data)
                        with patch.object(self.pa, "CompressedInputStream", side_effect=AssertionError) as stream:
                            check()
                            stream.assert_not_called()
                        path.write_bytes(self.wrap(data))
                        check()
                        path.write_bytes(self.wrap(data[:10]) + self.wrap(data[10:]))
                        check()

    def test_identity_and_name(self):
        data = self.parquet([t.trade(0)])
        for name in ("x.zst", "x"):
            for ordinary in (data, b"\x28\xb5\x2f", b"\x28\xb5\x2f\xfe"):
                self.assertIs(ti._parquet(name, ordinary), ordinary)
            self.assertEqual(ti._parquet(name, self.wrap(data)), data)

    def samples(self):
        trade, update = t.trade(-1), m.row()
        return ((self.first, ti.read_trades, self.parquet([trade]), trade),
                (self.mark, mi._read_marks, self.parquet([mark(update)]), update))

    def test_ordinary_mark_signature(self):
        data = self.parquet([mark(m.row())])
        self.mark.write_bytes(b"!" + data[1:])
        with patch.object(self.pq, "ParquetFile", wraps=self.pq.ParquetFile) as opened:
            with self.refused(self.mark, "invalid Parquet signature"):
                mi.load_marks(self.raw, m.T, m.END)
            opened.assert_not_called()

    def test_skippable_frames(self):
        for path, read, data, expected in self.samples():
            wrapped = self.wrap(data)
            for magic in range(0x50, 0x60):
                for payload in (b"", b"skip me"):
                    for count in (1, 2):
                        with self.subTest(file=path.name, magic=magic, payload=payload, count=count):
                            prefix = skippable(magic, payload) * count
                            self.assertEqual(list(read(path, prefix + wrapped)), [expected])

    def test_skipped_mark_price(self):
        table = self.pa.Table.from_pylist([mark(m.row(price="123.45000000"))])
        sink = self.pa.BufferOutputStream()
        with self.pq.ParquetWriter(sink, table.schema, compression=None) as writer:
            sink.write(bytes(4))  # Align the pages with the eight-byte skippable frame header.
            writer.write_table(table)
        data = sink.getvalue().to_pybytes()
        skipped = skippable(0x50, data[8:].replace(b"123.45000000", b"987.65000000"))
        outer = skipped + raw_frame(b"\xa0" + pack("<I", len(data)), data)
        # Reading the final footer directly would select the pages in the skipped frame.
        with self.pq.ParquetFile(self.pa.BufferReader(outer)) as source:
            self.assertEqual(source.read(["mark_price"], use_threads=False)[0].to_pylist(), ["987.65000000"])
        for bit in (None, *range(32)):
            with self.subTest(bit=bit):
                sample = bytearray(outer)
                if bit is not None:
                    sample[bit // 8] ^= 1 << (bit % 8)
                self.mark.write_bytes(sample)
                if bit is None or bit < 4:  # Only the low four bits of 0x50 can vary.
                    result = mi.load_marks(self.raw, m.T, m.END)
                    self.assertEqual([str(r.price) for r in result.marks], ["123.45000000"])
                    self.assertEqual(result.sources, {m.T: sha256(sample).hexdigest()})
                else:
                    with self.refused(self.mark, "invalid Parquet signature"):
                        mi.load_marks(self.raw, m.T, m.END)

    def test_provider_frame_and_window(self):
        self.assertEqual(raw_frame(b"\x24\x00", b"") + checksum(b""),
                         bytes.fromhex("28 B5 2F FD 24 00 01 00 00 99 E9 D8 51"))
        for path, read, data, expected in self.samples():
            for frame in (provider_frame(data), raw_frame(b"\x00\x88", data)):
                with self.subTest(file=path.name, header=frame[4:6]):
                    self.assertEqual(list(read(path, frame)), [expected])

    def attempts(self):
        self.day()
        accepted = partial(ti.import_days, self.raw, self.out, *DAYS)
        month = accepted().path
        self.assertEqual(list(self.out.iterdir()), [month])
        return ((self.first, accepted), (self.first, partial(ti.import_days, self.raw, self.root / "new", *DAYS)),
                (self.mark, partial(mi.load_marks, self.raw, m.T, m.END)))

    def test_refusals(self):
        trade = self.parquet(trades(-1))
        update = self.parquet([mark(m.row())])
        for path, load in self.attempts():
            if path == self.first:
                data, other = trade, update
                invalid = [("missing ID", trades(-1)[:1] + trades(-1)[2:], "nonconsecutive"),
                           ("symbol", [t.trade(-1, symbol="ETHUSDT")], "symbol")]
            else:
                data, other = update, trade
                invalid = [("times", [mark(m.row(m.T + 1)), mark(m.row(lag_ns=2 * m.NS))], "falling"),
                           ("symbol", [mark(m.row()) | {"symbol": "ETHUSDT"}], "symbol")]
            z = self.wrap(data)
            # Pad before the footer so a whole valid Parquet file is returned before the next read fails.
            footer = -8 - int.from_bytes(data[-8:-4], "little")
            full = data[:footer] + bytes(MIB - len(data)) + data[footer:]
            cases = [(f"cut {i}", z[:i], "OSError") for i in (4, 5, len(z) // 2, -1)]
            skip = skippable(0x5f, b"skip")
            cases += [("only skippable", skip * 2, "signature"), ("cut skippable", skip[:-1], "OSError")]
            frame = provider_frame(data)
            for name, i in (("content", frame.index(b"BTCUSDT")), ("checksum", -1), ("declared size", 5)):
                damaged = bytearray(frame)
                damaged[i] ^= 1
                cases.append((name, damaged, "OSError"))
            cases += [("short checksum", frame[:-1], "OSError"), ("window", raw_frame(b"\x00\x89", data), "OSError")]
            cases += [("damage", z[:4] + b"\xff" + z[5:], "OSError"), ("tail", z + b"x", "OSError"),
                      ("cut next frame", self.wrap(full) + z[:-1], "OSError"), ("schema", self.wrap(other), "schema"),
                      ("invalid", self.wrap(b"PAR1badPAR1"), "cannot read Parquet")]
            cases += [(name, self.wrap(content), "signature") for name, content in (
                ("text", b"text"), ("empty", b""), ("short", data[:-8]), ("start", b"!" + data[1:]),
                ("end", data[:-1] + b"!"), ("double", z))]
            cases += [(name, self.wrap(self.parquet(rows)), reason) for name, rows, reason in invalid]
            for name, bad, reason in cases:
                with self.subTest(file=path.name, case=name):
                    path.write_bytes(bad)
                    with self.refused(path, reason):
                        load()

    def test_hash(self):
        self.day()
        for path in (self.first, self.mark):
            plain = path.read_bytes() if path == self.first else self.parquet([mark(m.row())])
            outer = self.wrap(plain)
            for original, changed in ((plain, outer), (outer, plain)):
                with self.subTest(file=path.name, wrapped=original is outer):
                    path.write_bytes(original)
                    if path == self.first:
                        out = self.root / ("outer" if original is outer else "plain")
                        load = partial(ti.import_days, self.raw, out, *DAYS)
                        conflict = load().path
                    else:
                        known = {m.T: sha256(path.read_bytes()).hexdigest()}
                        load = partial(mi.load_marks, self.raw, m.T, m.END, known)
                        self.assertEqual(load().sources, known)
                        conflict = path
                    path.write_bytes(changed)
                    with self.refused(conflict, "conflicting source"):
                        load()

    def test_file_limit(self):
        with patch.object(Path, "stat", return_value=Mock(st_size=256 * MIB)), patch.object(ti, "_folder"):
            self.assertEqual(ti._size(self.first, 256), 256 * MIB)
        for path, load in self.attempts():
            path.write_bytes(self.wrap(b"data"))
            with self.refused(path, "file size"), t.oversized(path, 256), patch.object(Path, "open") as opened:
                load()
            opened.assert_not_called()

    def test_three_steps(self):
        self.day()
        self.mark.write_bytes(self.parquet([mark(m.row())]))
        for path in (self.first, self.mark):
            data = path.read_bytes()
            footer = -8 - int.from_bytes(data[-8:-4], "little")
            path.write_bytes(self.wrap(data[:footer], bytes(2 * MIB), data[footer:]))
        self.assertEqual(ti.import_days(self.raw, self.out, *DAYS).minutes, 1440)
        self.assertEqual(mi.load_marks(self.raw, m.T, m.END).marks[0].price, Decimal("100"))

    @contextmanager
    def reads(self, error=None):
        constructor, observed = self.pa.CompressedInputStream, Mock()

        @contextmanager
        def watch(source, codec):
            with constructor(source, codec) as stream:
                observed.read.side_effect = error or stream.read
                yield observed

        with patch.object(self.pa, "CompressedInputStream", watch):
            yield observed.read

    def test_content_limit(self):
        zeros = bytes(MIB)

        # Run the real stream. All slices at either end of the zero buffer are identical.
        class ZeroBuffer:
            size = 0

            def extend(self, block):
                if block != zeros[:len(block)]:
                    raise AssertionError("unexpected output")
                self.size += len(block)

            def __len__(self):
                return self.size

            def __getitem__(self, key):
                return zeros[key]

        for path, load in self.attempts():
            for extra, reason in ((b"\0", "size"), (b"", "signature")):
                with self.subTest(file=path.name, extra=extra):
                    path.write_bytes(self.wrap(*repeat(zeros, 256), extra))
                    buffer = ZeroBuffer()
                    with self.reads() as read, patch.object(ti, "bytearray", return_value=buffer, create=True):
                        with self.refused(path, reason):
                            load()
                    self.assertEqual(len(buffer), 256 * MIB)
                    self.assertEqual(read.call_args_list, [call(MIB)] * 257)

    def test_memory(self):
        padding = "0" * MIB
        for path, load in self.attempts():
            trade = path == self.first
            row = t.trade(-1, price="1." + padding) if trade else mark(m.row(), padding)
            path.write_bytes(self.wrap(self.parquet([row])))
            # File checks, two blocks and EOF, then scan/batch or two batch checks.
            prefix = 1 if trade else 2
            for i in range(prefix + 5):
                for bad in (2**31 - 1, None):
                    with self.subTest(file=path.name, check=i, free=bad), self.reads() as read:
                        with patch.object(ti, "_free_memory", side_effect=[2**31] * i + [bad]):
                            with self.refused(path, "memory"):
                                load()
                        self.assertEqual(read.call_args_list, [call(MIB)] * min(3, max(0, i - prefix)))
            with self.reads(MemoryError), self.refused(path, "MemoryError"):
                load()
