"""Synthetic mark files, grouped by UTC receipt hour."""

import sys
import unittest
from dataclasses import asdict, replace
from datetime import datetime, timezone
from decimal import Decimal as D, Inexact, Rounded, localcontext
from hashlib import sha256
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from btclab import mark_import as mi
from btclab import trade_import as ti
from btclab.research import Mark, PreTrade, ResearchError, ResearchRun
from tests.research.fixtures import BASE, M, quote, rows, signal


EARLY_ARROW = "pyarrow" in sys.modules
BTC = "BTCUSDT"
T = 1_767_182_400_000  # 2025-12-31 12:00 UTC
FIRST = 1_567_296_000_000
NS, H = 1_000_000, 3_600_000
END = T + H


def row(event=T, price="100", lag_ns=1):
    return event * NS + lag_ns, event, BTC, price


def complete(marks):
    # Mark equality omits availability, and Decimal equality omits scale.
    return [asdict(m) | {"price": str(m.price)} for m in marks]


class Files(unittest.TestCase):
    def setUp(self):
        self.raw = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.memory = self.enterContext(patch.object(ti, "_free_memory", return_value=2**31))

    def path(self, hour=T):
        slot = datetime.fromtimestamp(hour // 1000, timezone.utc)
        return self.raw / "binance_futures" / f"{slot:%Y-%m-%d/%H}" / "BTCUSDT_mark_price.parquet"

    def load(self, start=T, hours=1, known=None):
        return mi.load_marks(self.raw, start, start + hours * H, known)


class ImportTests(Files):
    def setUp(self):
        super().setUp()
        self.files = {}
        self.enterContext(patch.object(mi, "_read_marks", lambda path, data: iter(self.files[data])))

    def write(self, *updates, hour=T):
        path = self.path(hour)
        path.parent.mkdir(parents=True, exist_ok=True)
        data = str(len(self.files)).encode()
        self.files[data] = updates
        path.write_bytes(data)
        return sha256(data).hexdigest()

    def refused(self, *updates, hour=T):
        self.write(*updates, hour=hour)
        with self.assertRaises(ResearchError) as caught:
            self.load(hours=2 if hour == END else 1)
        message = str(caught.exception)
        self.assertIn(str(self.path(hour)), message)
        self.assertIn(str(updates[-1][1]), message)
        return message

    def test_conversion_and_repeatability(self):
        digest = self.write(row(T, "987654321098765.12345678", 137 * NS),
                            row(T + 1000, "87000.10000000"), row(T + 1000, "87000.1"),
                            row(T + 2000, "0.00000001"))
        expected = (
            Mark("BTCUSDT:mark:1767182400000", BTC, 1767182400000, 1767182400137, D("987654321098765.12345678")),
            Mark("BTCUSDT:mark:1767182401000", BTC, 1767182401000, 1767182401001, D("87000.10000000")),
            Mark("BTCUSDT:mark:1767182402000", BTC, 1767182402000, 1767182402001, D("0.00000001")),
        )
        with localcontext() as ctx:
            ctx.prec, ctx.Emin, ctx.Emax = 2, -2, 2
            ctx.traps[Inexact] = ctx.traps[Rounded] = True
            result = self.load()
            self.assertEqual(ctx.prec, 2)
        self.assertIsInstance(result, mi.MarkHistory)
        self.assertEqual(result, (expected, 1, ((T + 2000, END, 3597),), {T: digest}))
        self.assertIsInstance(result.gaps[0], mi.Gap)
        self.assertEqual(complete(result.marks), complete(expected))
        again = self.load()
        self.assertEqual(again, result)
        self.assertEqual(complete(again.marks), complete(result.marks))

    def test_prices(self):
        for value in ("0", "0.00000000", "+1", "-1", "1e2", " 1", "1 ", "1\n", "NaN", "", "1.",
                      ".1", "1.000000000", "1" * 16, "١", "1.２", "1_0", None, 100):
            with self.subTest(value=value):
                self.refused(row(price=value))

    def test_receipt_rounding_and_hour_edges(self):
        for lag, ms in ((1, 1), (NS, 1), (2 * NS - 1, 2), (137 * NS, 137)):
            self.write(row(lag_ns=lag))
            mark, = self.load().marks
            self.assertEqual((mark.event_time, mark.available_at), (T, T + ms))
        self.write(row(T - 1000, lag_ns=1000 * NS), row(END - 1, lag_ns=NS - 1))
        self.assertEqual([m.available_at for m in self.load().marks], [T, END])
        self.refused(row(T - 1, lag_ns=NS - 1))
        self.refused(row(END - 1, lag_ns=NS))

    def test_wrong_times(self):
        for receipt, event in (
            (T * NS, T), (T * NS + 1, T + 1), (T * NS, FIRST - 1),
            (T * NS, T // 1000), (T * NS, T * 1000), (T * NS, T * NS),
            (T // 1000, T), (T, T), (T * 1000, T), (T * NS + 1, float(T)), (float(T * NS), T - 1),
        ):
            with self.subTest(receipt=receipt, event=event):
                self.refused((receipt, event, BTC, "100"))

    def test_order_including_repeats_and_next_hour(self):
        self.write(row(lag_ns=2 * NS), row(T + 1, lag_ns=NS))
        self.assertEqual([m.event_time for m in self.load().marks], [T, T + 1])
        self.refused(row(T + 1), row(lag_ns=2 * NS))
        self.refused(row(lag_ns=2 * NS + 2), row(T + 1, lag_ns=NS + 1))
        self.refused(row(), row(lag_ns=4 * NS), row(lag_ns=3 * NS))
        self.write(row(END - 2, lag_ns=NS))
        self.refused(row(END - 3, lag_ns=4 * NS), hour=END)
        # A falling receipt across files also necessarily violates the hour.
        self.refused(row(END - 2, lag_ns=NS - 1), hour=END)

    def test_repeated_updates(self):
        for n in (1, 4):
            self.write(*([row()] * (n + 1)))
            result = self.load()
            self.assertEqual((len(result.marks), result.duplicates), (1, n))
        self.write(row(price="87000.1"), row(T, "87000.10000000", 99 * NS))
        result = self.load()
        mark, = result.marks
        self.assertEqual((str(mark.price), mark.available_at, result.duplicates), ("87000.1", T + 1, 1))
        self.write(row(END - 1000))
        self.write(row(END - 1000, lag_ns=1000 * NS), hour=END)
        result = self.load(hours=2)
        mark, = result.marks
        self.assertEqual((mark.available_at, result.duplicates), (END - 999, 1))

    def test_bad_repeated_row(self):
        self.refused(row(), (T * NS + 1, T, "ETHUSDT", "100"))
        self.refused(row(), row(price="100.000000000"))
        self.refused(row(), row(lag_ns=H * NS))
        first = row(price="87654.12345678")
        self.assertNotIn("87654.1234567", self.refused(first, row(price="87654.12345679")))
        self.write(first)
        self.assertNotIn("87654.1234567", self.refused(row(T, "87654.12345679", H * NS), hour=END))

    def test_files_across_calendar_boundaries(self):
        for day in ("2025-12-29", "2024-02-29", "2025-12-31"):
            start = int(datetime.fromisoformat(day + "T23:00:00+00:00").timestamp()) * 1000
            border = start + H
            a = self.write(row(border - 2000), hour=start)
            b = self.write(row(border - 1000, lag_ns=1000 * NS), row(border), hour=border)
            left, right, both = self.load(start), self.load(border), self.load(start, 2)
            self.assertEqual(complete(left.marks + right.marks), complete(both.marks))
            self.assertEqual(both.sources, {start: a, border: b})
            self.assertEqual(right.marks[0].available_at, border)
            self.assertEqual(left.gaps[-1], (border - 2000, border, 1))
            self.assertEqual(both.gaps, ((start, border - 2000, 3598), (border, border + H, 3599)))

    def test_missing_empty_exchanged(self):
        self.write(row())
        for empty in (False, True):
            if empty:
                self.write(hour=END)
            with self.assertRaises(ResearchError) as caught:
                self.load(hours=2)
            self.assertIn(str(self.path(END)), str(caught.exception))
        self.write(row(), hour=END)
        self.write(row(END))
        for start in (T, END):
            with self.assertRaises(ResearchError):
                self.load(start)

    def test_known_and_one_read_per_hour(self):
        known = {t: self.write(row(t), hour=t) for t in (T, END)}
        with patch.object(mi, "_bytes", wraps=ti._bytes) as read:
            result = self.load(hours=2, known=known | {END + H: "ignored"})
        self.assertEqual(result.sources, known)
        self.assertEqual([c.args[0] for c in read.call_args_list], [self.path(), self.path(END)])
        for t in known:
            with self.assertRaises(ResearchError) as caught:
                self.load(hours=2, known=known | {t: "0" * 64})
            self.assertIn(str(self.path(t)), str(caught.exception))

    def test_coverage_with_jitter_and_six_gaps(self):
        hour = [row(T + i * 1000 + i % 20) for i in range(3600)]
        self.write(*hour)
        self.assertEqual(self.load().gaps, ())
        del hour[20]
        self.write(*hour)
        self.assertEqual(self.load().gaps, ((T + 19019, T + 21001, 1),))
        holes = ((10, 1), (80, 2), (150, 3), (176, 1), (3000, 5), (3500, 2))
        absent = {j for i, n in holes for j in range(i, i + n)}
        self.write(*(row(T + i * 1000) for i in range(3600) if i not in absent))
        result = self.load()
        self.assertEqual(len(result.marks), 3586)
        self.assertEqual(result.gaps, tuple((T + (i-1)*1000, T + (i+n)*1000, n) for i, n in holes))
        self.assertEqual(sum(g.missing for g in result.gaps), 14)

    def test_gap_limits_and_borders(self):
        for d, missing in ((1499, 0), (1500, 1), (2499, 1), (2500, 2)):
            self.write(row(), row(T + d))
            between = ((T, T + d, missing),) if missing else ()
            self.assertEqual(self.load().gaps[:-1], between)
        self.write(row(T + 3000), row(END - 3000))
        self.assertEqual(self.load().gaps, ((T, T + 3000, 3), (T + 3000, END - 3000, 3593),
                                            (END - 3000, END, 2)))
        self.write(row(T - 9000, lag_ns=9000 * NS), row(T + 3000), row(END - 1000))
        result = self.load()
        self.assertEqual(result.marks[0].event_time, T - 9000)
        self.assertEqual(result.gaps, ((T, T + 3000, 3), (T + 3000, END - 1000, 3595)))

    def test_gap_between_files(self):
        self.write(row(END - 2000))
        self.write(row(END + 1000), hour=END)
        self.assertEqual(self.load(hours=2).gaps, ((T, END - 2000, 3598), (END - 2000, END + 1000, 2),
                                                   (END + 1000, END + H, 3598)))

    def test_arguments_and_private_folder(self):
        last = (2**63 - 1) // (NS * H) * H
        with patch.object(mi, "_bytes") as read:
            for start, end in ((True, END), (T, False), (float(T), END), (T, float(END)), (T, T),
                               (END, T), (T + 1, END), (T, END - 1), (FIRST - H, FIRST),
                               (T, T + 169 * H), (last, last + H)):
                with self.subTest(start=start, end=end), self.assertRaises(ResearchError):
                    mi.load_marks(self.raw, start, end)
            with self.assertRaisesRegex(ResearchError, "repository"):
                mi.load_marks(Path(__file__).parent, T, END)
            read.assert_not_called()
        for t in (FIRST, last - H):
            self.write(row(t), hour=t)
            self.assertEqual(self.load(t).marks[0].event_time, t)
        with patch.object(mi, "_bytes", return_value=b"hour"), patch.object(
                mi, "_read_marks", side_effect=[(row(T + i * H),) for i in range(168)]):
            self.assertEqual(len(self.load(hours=168).marks), 168)

    def test_memory_before_and_after_each_read(self):
        self.write(row())
        self.write(row(END), hour=END)
        for index in range(4):
            for bad in (2**31 - 1, None):
                self.memory.side_effect = [2**31] * index + [bad]
                with patch.object(mi, "_bytes", wraps=ti._bytes) as read:
                    with self.assertRaisesRegex(ResearchError, "BTCUSDT_mark_price.parquet.*memory"):
                        self.load(hours=2)
                    self.assertEqual(read.call_count, (index + 1) // 2)

    def test_lazy_import(self):
        self.assertFalse(EARLY_ARROW)

    def replay(self, marks, decision=T + 10):
        config = replace(BASE, contract=BTC, pretrade=PreTrade("day", 1, ".005"))
        run = ResearchRun("short", config, 10000)
        s = signal(short=True, at=decision, start=decision - 10 - M)
        s = replace(s, contract=BTC, bar=replace(s.bar, contract=BTC))
        bid = replace(quote(at=decision + 210, side="bid"), contract=BTC)
        for record in sorted((*marks, s, bid), key=lambda r: r.available_at):
            run.process(record)
        run.advance(run.clock)
        return run

    def test_short_between_minutes(self):
        for jump in (False, True):
            middle = [row(T + 90000, "210")] if jump else []
            self.write(row(), row(T + M), *middle, row(T + 2 * M))
            run = self.replay(self.load().marks)
            self.assertLess(run.position, 0)
            expected = [(T + M, "SAFE"), (T + 90000, "BREACH") if jump else (T + 2 * M, "SAFE")]
            self.assertEqual([(r.data["mark_time"], r.data["result"]) for r in rows(run, "MARGIN")], expected)

    def test_margin_age_limit(self):
        for age, verdict in ((250, "BREACH"), (251, "STALE_MARK")):
            self.write(row(), row(T + M, "210", age * NS))
            margin, = rows(self.replay(self.load().marks), "MARGIN")
            self.assertEqual((margin.time, margin.data["result"]), (T + M + age, verdict))

    def test_entry_during_gap_and_before_receipt(self):
        for first, verdict in ((row(), "STALE_MARK"), (row(T + M, lag_ns=11 * NS), "NO_MARK")):
            self.write(first, row(T + M + 2000))
            result = self.load()
            run = self.replay(result.marks, T + M + 10)
            check, = rows(run, "PRETRADE")
            self.assertEqual(check.data["result"], verdict)
            self.assertEqual(run.position, 0)
            if verdict == "STALE_MARK":
                self.assertEqual(result.gaps[0], (T, T + M + 2000, 61))

    def test_duplicate_from_two_loads(self):
        self.write(row(), row(END - 1000))
        self.write(row(END - 1000, lag_ns=1000 * NS), hour=END)
        run = self.replay(self.load().marks)
        self.assertEqual(run.process(self.load(END).marks[0]), "duplicate")


@unittest.skipUnless(find_spec("pyarrow"), "requires the import environment")
class ParquetTests(Files):
    def setUp(self):
        super().setUp()
        import pyarrow as pa
        import pyarrow.parquet as pq
        pa.set_cpu_count(1)
        pa.set_io_thread_count(1)
        self.pa, self.pq = pa, pq
        self.path().parent.mkdir(parents=True)
        i, s = pa.int64(), pa.string()
        self.fields = [pa.field("received_time", i, False), pa.field("event_time", i, False),
                       pa.field("symbol", s, False), pa.field("mark_price", s), pa.field("index_price", s),
                       pa.field("estimated_settle_price", s), pa.field("funding_rate", s),
                       pa.field("next_funding_time", i)]
        self.sample = dict(zip((f.name for f in self.fields), (*row(price="101.23000000"), "888", "0", "1", -1)))

    def write(self, fields, sample, **options):
        table = self.pa.Table.from_pylist([sample], schema=self.pa.schema(fields))
        self.pq.write_table(table, self.path(), **options)

    def test_real_batches(self):
        count = 65537
        columns = {k: [v] * count for k, v in self.sample.items()}
        columns["event_time"][-1] += 1000
        columns["received_time"][-1] += 1000 * NS
        table = self.pa.Table.from_pydict(columns, schema=self.pa.schema(self.fields))
        self.pq.write_table(table, self.path(), compression="zstd", row_group_size=10000)
        original = self.pq.ParquetFile.iter_batches
        observed = []

        def observe(source, **options):
            batches = original(source, **options)
            for _ in range(2):
                observed.append((self.memory.call_count, options))
                yield next(batches)

        self.enterContext(patch.object(self.pq.ParquetFile, "iter_batches", observe))
        ctor = self.enterContext(patch.object(self.pq, "ParquetFile", wraps=self.pq.ParquetFile))
        cpu = self.enterContext(patch.object(self.pa, "set_cpu_count", wraps=self.pa.set_cpu_count))
        io = self.enterContext(patch.object(self.pa, "set_io_thread_count", wraps=self.pa.set_io_thread_count))
        result = self.load()
        self.assertEqual([m.event_time for m in result.marks], [T, T + 1000])
        self.assertEqual([str(m.price) for m in result.marks], ["101.23000000"] * 2)
        self.assertEqual(result.duplicates, 65535)
        self.assertEqual(result.sources, {T: sha256(self.path().read_bytes()).hexdigest()})
        options = dict(batch_size=65536, use_threads=False,
                       columns=["received_time", "event_time", "symbol", "mark_price"])
        self.assertEqual(observed, [(3, options), (4, options)])
        reader, = ctor.call_args.args
        self.assertIsInstance(reader, self.pa.BufferReader)
        ctor.assert_called_once_with(reader, memory_map=False, pre_buffer=False, page_checksum_verification=True)
        cpu.assert_called_once_with(1)
        io.assert_called_once_with(1)

    def test_unused_columns(self):
        expected = Mark("BTCUSDT:mark:1767182400000", BTC, T, T + 1, D("101.23000000"))
        digests = set()
        for values in (("999", "99", "0.1", T), ("-1", "NaN", "absurd", -(2**63)), (None,) * 4):
            extra = dict(zip((f.name for f in self.fields[4:]), values))
            self.write(self.fields, self.sample | extra)
            loaded = self.load()
            self.assertEqual(complete(loaded.marks), complete([expected]))
            self.assertEqual((loaded.gaps, loaded.duplicates), (((T, END, 3599),), 0))
            digests.add(loaded.sources[T])
        self.assertEqual(len(digests), 3)

    def test_schema_and_trade_file(self):
        f, pa = self.fields, self.pa
        trade = f[:3] + [pa.field("trade_id", pa.int64()), pa.field("price", pa.string()),
                        pa.field("quantity", pa.string()), pa.field("trade_time", pa.int64()),
                        pa.field("is_buyer_maker", pa.bool_()), pa.field("order_type", pa.string())]
        sample = self.sample | dict(trade_id=1, price="100", quantity="1", trade_time=T,
                                    is_buyer_maker=False, order_type="MARKET")
        for fields in (f[:-1], f + [f[3].with_name("extra")], f[:-1] + [f[-1].with_name("other")],
                       [f[1], f[0]] + f[2:], [f[0].with_type(pa.uint64())] + f[1:],
                       f[:3] + [f[3].with_type(pa.large_string())] + f[4:],
                       f[:-1] + [f[-1].with_type(pa.int32())], trade):
            with self.subTest(fields=fields):
                self.write(fields, sample)
                with self.assertRaisesRegex(ResearchError, "BTCUSDT_mark_price.parquet.*schema"):
                    self.load()

    def test_required_values(self):
        self.write([f.with_nullable(True) for f in self.fields], self.sample)
        self.assertEqual(len(self.load().marks), 1)
        for i in range(4):
            fields = self.fields.copy()
            fields[i] = fields[i].with_nullable(True)
            with self.subTest(column=fields[i].name):
                self.write(fields, self.sample | {fields[i].name: None})
                with self.assertRaises(ResearchError) as caught:
                    self.load()
                self.assertIn(str(self.path()), str(caught.exception))
                self.assertIn(str(None if i == 1 else T), str(caught.exception))

    def test_empty_damaged_and_cut(self):
        self.pq.write_table(self.pa.Table.from_pylist([], schema=self.pa.schema(self.fields)), self.path())
        with self.assertRaisesRegex(ResearchError, "empty"):
            self.load()
        self.write(self.fields, self.sample, compression=None, use_dictionary=False,
                   write_statistics=False, write_page_checksum=True)
        data = self.path().read_bytes()
        self.assertEqual(data.count(b"101.23000000"), 1)
        for bad in (data.replace(b"101.23000000", b"101.24000000"), data[:-1], b"PAR1damagedPAR1"):
            self.path().write_bytes(bad)
            with self.assertRaisesRegex(ResearchError, "BTCUSDT_mark_price.parquet.*Parquet"):
                self.load()
