"""Synthetic funding updates and documented settlements."""

import sys
import unittest
from dataclasses import FrozenInstanceError, replace
from decimal import Decimal as D
from errno import ENOMEM
from hashlib import sha256
from importlib.util import find_spec
from inspect import signature
from io import BytesIO
from itertools import product, repeat
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, PropertyMock, call, patch
from zipfile import ZIP_DEFLATED, ZipFile

from btclab import funding_evidence as fe, mark_import as mi, trade_import as ti
from btclab.research.records import ResearchError
from tests import test_mark_import as m, test_zstd_files as z


T, H, NS, BTC = m.T, m.H, m.NS, m.BTC
A, B, C, END = T + 10000, T + 20000, T + 30000, T + H
HASH = "a" * 64
SOURCE = "binance_futures/2025-12-31/12/BTCUSDT_mark_price.parquet"
FUNDING = ["received_time", "event_time", "symbol", "funding_rate", "next_funding_time"]
MARKS = ["received_time", "event_time", "symbol", "mark_price"]
BAD_RATES = ("", "+0.1", "1e-4", "10.0", ".1", "0.", "0." + "0" * 19, " 1", "١", "NaN")
BAD_TIMES = (A // 1000, A * 1000, A * NS, m.FIRST - 1000, 9_223_372_037_000)
EMPTY_COUNTS = dict.fromkeys(("candidate", "confirmed", "documented", "missing", "conflict"), 0)
MEMORY_FAULTS = ("physical", "commit", "unknown_physical", "unknown_commit",
                 "failed", "missing", "exception", "memory_error")


def row(event, next_time=A, rate="0.9", receipt=None, symbol=BTC):
    return (event * NS + 1 if receipt is None else receipt, event, symbol, rate, next_time)


def record(time=A, **fields):
    return fe.SettledFunding("archive", HASH, BTC, time, **fields)


def windows_memory(fault=None, after=0):
    """Return exactly 2 GiB of each resource, except at the chosen Windows call."""
    class Windows:
        @property
        def kernel32(self):
            nonlocal after
            issue = fault if after == 0 else None
            after -= 1
            if issue == "missing":
                return object()

            def measure(pointer):
                if issue == "exception":
                    raise RuntimeError("measurement failed")
                if issue == "memory_error":
                    raise MemoryError
                if issue != "unknown_physical":
                    pointer._obj[2] = 2**31 - (issue == "physical")
                if issue != "unknown_commit":
                    pointer._obj[4] = 2**31 - (issue == "commit")
                return issue != "failed"

            return SimpleNamespace(GlobalMemoryStatusEx=measure)

    return patch.object(ti.ctypes, "windll", Windows(), create=True)


class MemoryTests(unittest.TestCase):
    def test_physical_and_commit_capacity(self):
        for fault, expected in ((None, 2**31), ("physical", 2**31 - 1), ("commit", 2**31 - 1), ("failed", None)):
            with self.subTest(fault=fault), windows_memory(fault):
                self.assertEqual(ti._free_memory(), expected)
        for fault in MEMORY_FAULTS:
            with self.subTest(fault=fault), windows_memory(fault):
                with self.assertRaisesRegex(ResearchError, "physical memory.*commit"):
                    ti._check_memory("test")

    def test_memory_through_report(self):
        raw = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(patch.object(fe, "_bytes", return_value=b"hour"))
        self.enterContext(patch.object(fe, "_read_marks", return_value=[row(T)]))
        docs = [record(B, mark=100), record(C, mark=101)]
        with windows_memory():
            self.assertEqual(len(fe.evaluate(raw, [T], docs).evidence), 3)

        # Each triple counts records yielded, settlements built and reports built at that check.
        progress = [(0, 0, 0), (1, 0, 0), (2, 0, 0), (2, 0, 0), (2, 1, 0), (2, 2, 0), (2, 3, 1)]
        for fault in MEMORY_FAULTS:
            for check, expected in enumerate(progress):
                yielded = Mock(side_effect=lambda doc: doc)
                with (self.subTest(fault=fault, check=check), windows_memory(fault, after=2 + check),
                      patch.object(fe, "Evidence", wraps=fe.Evidence) as evidence,
                      patch.object(fe, "Report", wraps=fe.Report) as report):
                    with self.assertRaisesRegex(ResearchError, "memory"):
                        fe.evaluate(raw, [T], map(yielded, docs))
                    self.assertEqual((yielded.call_count, evidence.call_count, report.call_count), expected)

    def test_allocation_failure_in_hour(self):
        raw = Path(self.enterContext(TemporaryDirectory())).resolve()
        for module, load, args, update, name in ((mi, mi.load_marks, (T, END), m.row(), "Mark"),
                                                 (fe, fe.evaluate, ([T],), row(T), "Observation")):
            with (self.subTest(load=load.__name__), patch.object(module, "_bytes", side_effect=MemoryError),
                  patch.object(module, "_read_marks") as read):
                with self.assertRaises(ResearchError) as error:
                    load(raw, *args)
                self.assertIn(str(raw / SOURCE), str(error.exception))
                read.assert_not_called()
            with (self.subTest(record=name), patch.object(module, "_bytes", return_value=b"hour"),
                  patch.object(module, "_read_marks", return_value=[update]),
                  patch.object(module, name, side_effect=MemoryError) as build):
                with self.assertRaises(ResearchError) as error:
                    load(raw, *args)
                self.assertIn(str(raw / SOURCE), str(error.exception))
                build.assert_called_once()

    def test_allocation_failure_comparing_or_building_report(self):
        raw = Path(self.enterContext(TemporaryDirectory())).resolve()
        with (patch.object(mi, "_bytes", return_value=b"hour"), patch.object(mi, "_read_marks", return_value=[m.row()]),
              patch.object(mi, "MarkHistory", side_effect=MemoryError) as build):
            with self.assertRaisesRegex(ResearchError, "memory"):
                mi.load_marks(raw, T, END)
            build.assert_called_once()

        with patch.object(fe, "_bytes", return_value=b"hour"), patch.object(fe, "_read_marks", return_value=[row(T)]):
            for step in ("_finding", "Evidence", "Report"):
                with self.subTest(step=step), patch.object(fe, step, side_effect=MemoryError) as build:
                    with self.assertRaisesRegex(ResearchError, "memory"):
                        fe.evaluate(raw, [T], [record(rate="0.1")])
                    build.assert_called_once()


class StreamTests(m.Files):
    def setUp(self):
        super().setUp()
        self.files = {}

        def read(path, data, columns):
            self.assertEqual(list(columns), FUNDING)
            return iter(self.files[data])

        self.enterContext(patch.object(fe, "_read_marks", read))

    def write(self, *rows, hour=T):
        path = self.path(hour)
        path.parent.mkdir(parents=True, exist_ok=True)
        data = repr((hour, rows)).encode()
        path.write_bytes(data)
        self.files[data] = rows
        return sha256(data).hexdigest()

    def evaluate(self, hours=(T,), settled=(), known=None):
        return fe.evaluate(self.raw, hours, settled, known)

    def test_first_after_roll_and_missing_rate(self):
        for rate in ("0.100000000000000001", "-0.0003", "0.00000000", "-0.0"):
            with self.subTest(rate=rate):
                digest = self.write(row(A - 1000), row(A + 5, B, rate), row(A + 1005, B, "-1"))
                report = self.evaluate(settled=[record(B + 5, mark=90), record(rate=rate)])
                self.assertIsInstance(report, fe.Report)
                self.assertEqual((report.sources, report.duplicates), ({T: digest}, 0))
                first, last = report.evidence
                self.assertEqual(first.observation, (A, D(rate), None, A + 5, (A + 5) * NS + 1, A + 6, SOURCE, digest))
                self.assertIsInstance(last.observation, fe.Observation)
                self.assertEqual(last.observation, (B, None, None, A + 1005, (A + 1005) * NS + 1,
                                                    A + 1006, SOURCE, digest))
                self.assertEqual(first.rate, ("confirmed", D(rate), (D(rate),), D(rate)))
                for value in (first.observation.rate, first.rate.value, first.rate.observed, first.rate.documented[0]):
                    self.assertEqual(value.as_tuple(), D(rate).as_tuple())
                self.assertEqual(last.time, ("confirmed", B, (B + 5,), B))
                self.assertEqual(last.rate, ("missing", None, (), None))
                self.assertFalse(last.sufficient)

    def test_one_update_cannot_supply_two_rates(self):
        # Both named times have passed when the roll finally arrives.
        self.write(row(B - 500, A), row(B, B, "-0.2"), row(B, B, "-0.20"))
        first, second = self.evaluate().evidence
        self.assertEqual(first.rate, ("candidate", D("-0.2"), (), D("-0.2")))
        self.assertEqual(second.time.value, B)
        self.assertEqual(second.rate, ("missing", None, (), None))
        self.write(row(B - 500, A), row(B, B), row(B, C))
        with self.assertRaisesRegex(ResearchError, "conflicting update"):
            self.evaluate()

    def test_late_contradictory_repetition(self):
        self.write(row(A - 1), row(A, B))
        for hour in (END, END + 2 * H):
            for repeat in (row(A, B, "0.900000000000000001", hour * NS), row(A, C, receipt=hour * NS)):
                with self.subTest(hour=hour, repeat=repeat):
                    self.write(repeat, hour=hour)
                    with self.assertRaisesRegex(ResearchError, "conflicting update") as error:
                        self.evaluate([T, hour])
                    self.assertIn(str(self.path(hour)), str(error.exception))

    def test_named_before_missing_hours_and_no_interval_across_them(self):
        later = T + 4 * H
        due = later + 1000
        digest = self.write(row(A - 1000), row(A, B), row(A + 1000, B))
        self.write(row(later, due), row(due, due + H), hour=later)
        items = self.evaluate([T, later]).evidence
        self.assertEqual([i.time.value for i in items], [A, B, due, due + H])
        self.assertEqual(items[1].observation, (B, None, None, A + 1000, (A + 1000) * NS + 1, A + 1001, SOURCE, digest))
        self.assertEqual([i.rate.value for i in items], [D("0.9"), None, D("0.9"), None])
        self.assertTrue(all(i.interval.status == "missing" for i in items))

    def test_gap_between_files_with_no_roll_at_the_gap(self):
        later = T + 3 * H
        due = later + 1000
        self.write(row(A - 1000), row(A, due))
        self.write(row(later, due), row(due, due + H), hour=later)
        first, second, last = self.evaluate([T, later]).evidence
        self.assertEqual([i.rate.status for i in (first, second, last)], ["candidate", "candidate", "missing"])
        self.assertIsNone(second.observation.interval)

    def test_omitted_hour_with_repeated_and_delayed_updates(self):
        # Hour 12 names 13:00. A later message from 13:00:00.700 arrives in hour 14.
        later = END + H
        prior, following = END - 1000, later + H
        self.write(row(END - 1500, prior), row(END - 600, END), hour=T)
        self.write(row(END + 100, following, "0.1"), hour=END)
        late = row(END + 700, following, "0.1", later * NS)
        self.write(late, hour=later)
        docs = [record(END + 5, rate="0.1", mark=100)]
        full = self.evaluate([T, END, later], docs).evidence[1]
        self.assertEqual((full.observation.event_time, full.rate.status, full.interval.value, full.sufficient),
                         (END + 100, "confirmed", 1000, True))

        for offsets in ((), (-600,), (-100,), (-600, -400, -100, 200, 400)):
            with self.subTest(offsets=offsets):
                updates = [row(END + d, END, receipt=later * NS) for d in offsets]
                self.write(*updates, late, hour=later)
                report = self.evaluate([T, later], docs)
                self.assertEqual(report.duplicates, int(-600 in offsets))
                self.assertEqual([i.time.value for i in report.evidence], [prior, END, following])
                item = report.evidence[1]
                self.assertEqual(item.observation.event_time, END + (offsets[-1] if offsets else -600))
                self.assertEqual(item.rate, ("documented", D("0.1"), (D("0.1"),), None))
                self.assertIsNone(item.observation.rate)
                self.assertEqual(item.interval.status, "missing")
                self.assertEqual((item.sufficient, report.counts["sufficient"]), (False, 0))
                self.assertEqual(self.evaluate([T, later]).evidence[1].rate.status, "missing")
                other = self.evaluate([T, later], [record(END, rate="-0.2", mark=100)]).evidence[1]
                self.assertEqual(other.rate, ("documented", D("-0.2"), (D("-0.2"),), None))
                if updates:
                    # Start with hour 14 and only the delayed events from before it.
                    first, last = self.evaluate([later], docs).evidence
                    self.assertEqual((first.time.value, last.time.value), (END, following))
                    self.assertEqual(first.rate, item.rate)
                    self.assertFalse(first.sufficient)

    def test_coverage_start_and_recovery_to_the_millisecond(self):
        start = END + H
        self.write(row(END - 500, start))
        for hours in ([start], [T, start]):
            for offset in (-1, 0):
                with self.subTest(hours=hours, offset=offset):
                    self.write(row(start - 700, start, receipt=start * NS),
                               row(start + offset, start, receipt=start * NS + 1),
                               row(start + 500, start + 1000), row(start + 1000, start + 2000),
                               row(start + 2000, start + H), hour=start)
                    items = self.evaluate(hours).evidence
                    self.assertEqual([i.rate.status for i in items], ["candidate"] * 3 + ["missing"])
                    self.assertEqual([i.interval.value for i in items], [None, 1000, 1000, None])

    def test_proven_rate_at_coverage_start_with_or_without_an_earlier_hour(self):
        start = END + H
        prior, following = END - 1000, start + 8 * H
        self.write(row(prior - 1, prior), row(prior, start))
        received = (start + 11) * NS
        digest = self.write(row(start - 1, start, receipt=(start + 10) * NS),
                            row(start, following, "-0.0001", received),
                            row(start, following, "-0.00010", received + 1),
                            row(start + 1000, following, "0.5"), hour=start)
        source = self.path(start).relative_to(self.raw).as_posix()
        observed = D("-0.0001")
        for hours in ([start], [T, start]):
            for rate, status, value in (("-0.000100", "confirmed", observed), ("0.00011", "conflict", None)):
                with self.subTest(hours=hours, rate=rate):
                    report = self.evaluate(hours, [record(start + 5, rate=rate, mark=100)])
                    expected = [start, following] if hours == [start] else [prior, start, following]
                    self.assertEqual([i.time.value for i in report.evidence], expected)
                    self.assertEqual(report.duplicates, 1)
                    item = report.evidence[-2]
                    self.assertEqual(item.observation, (start, observed, None, start, received,
                                                        start + 11, source, digest))
                    self.assertEqual(item.rate, (status, value, (D(rate),), observed))
                    self.assertEqual(item.interval.status, "missing")
                    self.assertEqual(item.sufficient, status == "confirmed")
                    self.assertEqual(report.counts["sufficient"], int(status == "confirmed"))

    def test_late_updates_on_both_sides_of_coverage_start(self):
        start = END + H
        # A late update at the boundary can still name an older settlement.
        # If both the settlement and its last naming update predate coverage,
        # rule 5 withholds the rate even when no other event could fit.
        for due, offset, distance, expected in (
            (start - 1000, -1, 1499, "documented"),
            (start - 1000, 0, 1499, "confirmed"),
            (start, -1, 1499, "confirmed"),
            (start, -1, 1500, "documented"),
            (start + 1000, -1, 1499, "confirmed"),
            (start + 1000, -1, 1500, "documented"),
        ):
            last = start + offset
            self.write(row(END - 1, due))
            late = row(last, due, receipt=(start + 10) * NS)
            self.write(row(start - 700, due, receipt=start * NS), late, late,
                       row(last + distance, start + H, "0.1"), hour=start)
            for hours in ([start], [T, start]):
                with self.subTest(hours=hours, due=due, offset=offset, distance=distance):
                    report = self.evaluate(hours, [record(due, rate="0.1", mark=100)])
                    first, second = report.evidence
                    self.assertEqual((first.time.value, second.time.value, report.duplicates), (due, start + H, 1))
                    self.assertEqual(first.rate.status, expected)
                    self.assertEqual(first.sufficient, expected == "confirmed")
                    self.assertEqual(first.observation.event_time, last + distance if expected == "confirmed" else last)
                    self.assertIsNone(first.observation.interval)

    def test_settlement_time_cannot_replace_either_update(self):
        start = END + H
        docs = [record(start, rate="0.1", mark=100)]
        self.write(row(END - 1, start))
        self.write(row(start, start + H, "0.1"), hour=start)
        for hours in ([start], [T, start], [T]):
            with self.subTest(hours=hours):
                # Missing the naming update, a full hour between updates, or no roll.
                item = self.evaluate(hours, docs).evidence[0]
                self.assertEqual(item.time.value, start)
                self.assertEqual(item.rate, ("documented", D("0.1"), (D("0.1"),), None))
                self.assertFalse(item.sufficient)

    def test_named_just_before_hour_end(self):
        for due in (END - 1000, END, END + 1000):
            with self.subTest(due=due):
                self.write(row(END - 1, due))
                self.write(row(END + 2000, END + H), hour=END)
                first, last = self.evaluate([T, END]).evidence
                self.assertEqual(first.time, ("candidate", due, (), due))
                self.assertEqual(first.observation.available_at, END)
                self.assertIsNone(first.rate.value)
                self.assertEqual(last.time.value, END + H)

    def test_last_named_even_after_last_hour(self):
        for due in (A, END, END + 8 * H):
            with self.subTest(due=due):
                digest = self.write(row(T, due), row(T + 1000, due))
                item, = self.evaluate().evidence
                self.assertEqual(item.observation, (due, None, None, T + 1000, (T + 1000) * NS + 1,
                                                    T + 1001, SOURCE, digest))
                self.assertEqual(item.rate.status, "missing")

    def test_first_update_already_past_the_named_time(self):
        for offset in (1, 3, 999):
            first = A + offset
            for distance, expected in ((1000, D("-0.0001")), (1500, None)):
                with self.subTest(offset=offset, distance=distance):
                    self.write(row(first), row(first + distance, END, "-0.0001"))
                    earlier, later = self.evaluate().evidence
                    self.assertEqual((earlier.time.value, earlier.rate.value, later.time.value), (A, expected, END))
            self.write(row(first))
            item, = self.evaluate().evidence
            self.assertEqual((item.time.value, item.rate.value), (A, None))

    def test_gap_at_roll_and_following_interval(self):
        for gap in (1499, 1500, 2000, 2500):
            with self.subTest(gap=gap):
                before = [row(t, B) for t in range(A, B - gap, 1000)]
                after = [row(t, C) for t in range(B, C, 1000)]
                self.write(row(A - 1000), *before, row(B - gap, B), *after, row(C, END))
                items = self.evaluate().evidence
                self.assertEqual([i.time.value for i in items], [A, B, C, END])
                self.assertEqual(items[1].rate.status, "candidate" if gap == 1499 else "missing")
                self.assertEqual(items[1].observation.event_time, B if gap == 1499 else B - gap)
                length = 10000 if gap == 1499 else None
                self.assertEqual([i.interval.value for i in items], [None, length, length, None])

    def test_gap_anywhere_between_rolls(self):
        for position in range(1, 10):
            for gap in (1499, 1500):
                with self.subTest(position=position, gap=gap):
                    times = list(range(A, B, 1000))
                    times[position] += gap - 1000
                    self.write(row(A - 1000), *(row(t, B) for t in times), row(B, C))
                    first, second, last = self.evaluate().evidence
                    self.assertEqual([i.rate.status for i in (first, second, last)],
                                     ["candidate", "candidate", "missing"])
                    self.assertEqual(second.observation.interval, 10000 if gap == 1499 else None)

    def test_changing_intervals(self):
        times = [A + seconds * 1000 for seconds in (0, 8, 12, 13, 21)]
        updates = [row(t, next(due for due in times if due > t), "0.1") for t in range(A - 1000, times[3] + 1, 1000)]
        self.write(*updates)
        for length, status in ((4000, "confirmed"), (3000, "conflict")):
            doc = record(times[2], rate="0.1", interval=length, mark=99)
            items = self.evaluate(settled=[doc]).evidence
            self.assertEqual([i.time.value for i in items], times)
            self.assertEqual([i.observation.interval for i in items], [None, 8000, 4000, 1000, None])
            item = items[2]
            self.assertEqual([item.time.status, item.rate.status, item.interval.status, item.mark.status],
                             ["confirmed", "confirmed", status, "documented"])
            self.assertEqual(item.interval.value, 4000 if length == 4000 else None)
            self.assertEqual(item.sufficient, length == 4000)

        docs = [record(times[0], rate="0.1", interval=8000, mark=99), record(times[1], interval=8000),
                record(times[2], interval=3000), record(times[3], mark=99), record(times[3], mark=100)]
        report = self.evaluate(settled=docs)
        first = report.evidence[0]
        self.assertEqual(first.interval, ("documented", 8000, (8000,), None))
        self.assertTrue(first.sufficient)
        self.assertEqual(report.counts, dict(
            time=EMPTY_COUNTS | dict(confirmed=4, candidate=1),
            rate=EMPTY_COUNTS | dict(confirmed=1, candidate=3, missing=1),
            interval=dict(documented=1, confirmed=1, conflict=1, candidate=1, missing=1),
            mark=EMPTY_COUNTS | dict(documented=1, conflict=1, missing=3),
            sufficient=1,
        ))

    def test_documented_settlement_inside_observed_interval(self):
        self.write(row(A - 1000), *(row(t, C) for t in range(A, C, 1000)), row(C, END, "0.1"))
        doc = record(C, rate="0.1", mark=99, interval=20000)
        item = self.evaluate(settled=[doc]).evidence[1]
        self.assertEqual(item.interval, ("confirmed", 20000, (20000,), 20000))
        self.assertTrue(item.sufficient)
        for middle in (record(B, rate="0"), record(B + 5, mark=99)):
            for docs, values in (([middle], ()), ([doc, middle], (20000,))):
                item = self.evaluate(settled=docs).evidence[2]
                self.assertEqual(item.interval, ("conflict", None, values, 20000))
                self.assertEqual(item.observation.interval, 20000)
                self.assertFalse(item.sufficient)

    def test_documented_interval_endpoints(self):
        self.write(row(T))
        for length, status in ((20000, "conflict"), (10000, "documented"), (9999, "documented")):
            docs = [record(B + 5, mark=99), record(C + 3, interval=length)]
            last = self.evaluate(settled=docs).evidence[-1]
            self.assertEqual(last.interval, (status, None if length == 20000 else length, (length,), None))
        docs = [record(C, interval=10000), record(C, interval=9999)]
        self.assertEqual(self.evaluate(settled=docs).evidence[-1].interval, ("conflict", None, (10000, 9999), None))
        # Only the stream names B, strictly inside the documented interval ending at C.
        self.write(row(T, B))
        middle, last = self.evaluate(settled=[record(C, interval=C - A)]).evidence
        self.assertEqual(middle.time.status, "candidate")
        self.assertEqual(last.interval, ("conflict", None, (20000,), None))

    def test_no_rate_uses_first_receipt_of_last_update(self):
        event = END - 1000
        first = event * NS + 7
        digest = self.write(row(event - 1000, END), row(event, END, receipt=first))
        self.write(row(event, END, receipt=END * NS + 2), row(END + 500, END + H), hour=END)
        report = self.evaluate([T, END])
        self.assertEqual(report.duplicates, 1)
        self.assertEqual(report.evidence[0].observation, (END, None, None, event, first, event + 1, SOURCE, digest))

    def test_availability_rounds_up_only_after_a_millisecond_boundary(self):
        for extra_ns, available in ((0, A + 137), (1, A + 138), (NS - 1, A + 138)):
            receipt = (A + 137) * NS + extra_ns
            self.write(row(A - 1000), row(A, B, receipt=receipt))
            for item in self.evaluate().evidence:
                self.assertEqual((item.observation.received_time, item.observation.available_at), (receipt, available))

    def test_late_receipts_duplicates_and_counts(self):
        receipt = (END + 123) * NS + 1
        self.write(row(A - 1000), row(A - 1000))
        digest = self.write(row(A - 1000, receipt=END * NS), row(A, B, "0.0001", receipt),
                            row(A, B, "0.00010000", receipt + NS), row(A + 1000, B, "1", receipt + NS),
                            row(A + 1000, B, "1", receipt + NS), hour=END)
        doc = record(rate="0.0001", mark="100")
        other = replace(doc, source="other", sha256="b" * 64)
        report = self.evaluate([T, END], [doc, other, doc])
        first, last = report.evidence
        self.assertEqual((report.duplicates, first.settled), (4, (doc, other)))
        obs = first.observation
        self.assertEqual((obs.received_time, obs.available_at), (receipt, END + 124))
        self.assertEqual(obs.source, self.path(END).relative_to(self.raw).as_posix())
        self.assertEqual((obs.sha256, last.observation.sha256), (digest, digest))
        self.assertEqual(str(obs.rate), "0.0001")
        self.assertEqual(last.observation.received_time, receipt + NS)
        expected = dict(time=EMPTY_COUNTS | dict(confirmed=1, candidate=1),
                        rate=EMPTY_COUNTS | dict(confirmed=1, missing=1), interval=EMPTY_COUNTS | dict(missing=2),
                        mark=EMPTY_COUNTS | dict(documented=1, missing=1), sufficient=1)
        self.assertEqual(report.counts, expected)

    def test_wrong_symbol_after_first_update(self):
        for hours in ([T], [T, END]):
            with self.subTest(hours=hours):
                if len(hours) == 1:
                    self.write(row(T), row(T + 1000, symbol="ETHUSDT"))
                else:
                    self.write(row(END - 1000, END))
                    self.write(row(END, END + H, symbol="ETHUSDT"), hour=END)
                with self.assertRaisesRegex(ResearchError, "wrong symbol") as error:
                    self.evaluate(hours)
                self.assertIn(str(self.path(hours[-1])), str(error.exception))

    def test_invalid_rows(self):
        cases = [(row(T, rate=r),) for r in (*BAD_RATES, None, 0.1)]
        cases += [(row(T, t),) for t in (*BAD_TIMES, A + 1, A + 10, None, float(A))]
        cases += [(row(t, receipt=A * NS),) for t in (*BAD_TIMES, None, A)]
        cases += [(row(T, receipt=t),) for t in (A // 1000, A, A * 1000, END * NS, T * NS - 1)]
        cases += [((None, T, BTC, "0", A),), (row(T, symbol=None),), (row(T, symbol="ETHUSDT"),),
                  (row(T), row(T + 1, B)), (row(B - 1, B), row(B, A)), (row(T - 1, receipt=T * NS - 1), row(T)),
                  (row(A), row(A, B)), (row(T), row(T, rate="0.900000000000000001")),
                  (row(T + 1), row(T, receipt=A * NS)), (row(T, receipt=A * NS), row(T + 1)),
                  (row(T), row(T, receipt=A * NS), row(T, receipt=A * NS - 1))]
        for rows in cases:
            with self.subTest(rows=rows):
                self.write(*rows)
                with self.assertRaises(ResearchError) as error:
                    self.evaluate()
                self.assertIn(str(self.path()), str(error.exception))

    def test_early_and_falling_across_files(self):
        self.write(row(A - 1000, A))
        for hour in (END, END + H):
            for event, due in ((A - 1, B), (C, A - 1000), (A - 1001, A)):
                with self.subTest(event=event, due=due, hour=hour):
                    self.write(row(event, due, receipt=hour * NS), hour=hour)
                    with self.assertRaises(ResearchError) as error:
                        self.evaluate([T, hour])
                    self.assertIn(str(self.path(hour)), str(error.exception))

    def test_hour_limits(self):
        with patch.object(fe, "_bytes", side_effect=FileNotFoundError("first file")) as read:
            for hours in ([], [END, T], [T, T], [T + 1], [m.FIRST - H], [float(T)], range(T, T + 745 * H, H)):
                with self.subTest(hours=hours), self.assertRaisesRegex(ResearchError, "UTC hours"):
                    self.evaluate(hours)
            read.assert_not_called()
            with self.assertRaisesRegex(ResearchError, "first file"):
                self.evaluate(range(T, T + 744 * H, H))
            read.assert_called_once_with(self.path())
        with self.assertRaisesRegex(ResearchError, "repository"):
            fe.evaluate(Path(__file__).parent, [T])
        hours = range(T, T + 49 * H, H)
        expected = {h: self.write(row(h, h + H), hour=h) for h in hours}
        report = self.evaluate(hours)
        self.assertEqual(report.sources, expected)
        self.assertEqual([i.time.value for i in report.evidence], [h + H for h in hours])

    def test_known_sources_checked_before_decoding(self):
        first = self.write(row(T, END))
        second = self.write(row(END, END + H), hour=END)
        sources = {T: first, END: second}
        for known in (sources, {T: first}, {END: second}, {}):
            self.assertEqual(self.evaluate([T, END], known=known).sources, sources)
        self.write(row(T + 1, END))
        for recorded in (first, "", None):
            with self.subTest(recorded=recorded), patch.object(fe, "_read_marks", wraps=fe._read_marks) as read:
                with self.assertRaisesRegex(ResearchError, "conflicting source") as error:
                    self.evaluate([T], known={T: recorded})
                self.assertIn(str(self.path()), str(error.exception))
                read.assert_not_called()
        with patch.object(fe, "_read_marks", wraps=fe._read_marks) as read:
            with self.assertRaisesRegex(ResearchError, "conflicting source") as error:
                self.evaluate([T, END], known={END: first})
            self.assertIn(str(self.path(END)), str(error.exception))
            self.assertEqual([c.args[0] for c in read.call_args_list], [self.path()])

    def test_missing_and_empty_hours(self):
        self.write(row(T))
        for empty in (False, True):
            if empty:
                self.write(hour=END)
            with self.assertRaises(ResearchError) as error:
                self.evaluate([T, END])
            self.assertIn(str(self.path(END)), str(error.exception))
            if empty:
                self.assertIn("empty hour", str(error.exception))

    def test_files_once_in_order_and_memory(self):
        hours = (T, END, END + 5 * H)
        expected = {hour: self.write(row(hour, hour + H), hour=hour) for hour in hours}
        with patch.object(fe, "_bytes", wraps=ti._bytes) as read:
            self.assertEqual(self.evaluate(iter(hours)).sources, expected)
            self.assertEqual([c.args[0] for c in read.call_args_list], [self.path(h) for h in hours])
        for free in (None, 2**31 - 1):
            for i in range(6):
                self.memory.side_effect = [2**31] * i + [free]
                with patch.object(fe, "_bytes", wraps=ti._bytes) as read:
                    with self.assertRaisesRegex(ResearchError, "BTCUSDT_mark_price.parquet.*memory"):
                        self.evaluate(hours)
                    self.assertEqual(read.call_count, (i + 1) // 2)

    def test_record_validation(self):
        doc = record(rate="-0.00010000")
        self.assertEqual(str(doc.rate), "-0.00010000")
        with self.assertRaises(FrozenInstanceError):
            doc.time = B
        for field, values in (("contract", ("ETHUSDT",)), ("source", (" ",)), ("sha256", ("",)),
                              ("time", (*BAD_TIMES, float(A))), ("interval", (0, -1, 1.5, 10**19)),
                              ("rate", (None, 0.1, "NaN", "1e-19", "1." + "1" * 34)),
                              ("mark", (0, -1, "1e19", 1.0))):
            for value in values:
                with self.subTest(field=field, value=value), self.assertRaises(ResearchError):
                    replace(doc, **{field: value})

    def test_seconds_and_decimal_equality(self):
        self.write(row(A - 1000), row(A, B, "0.0001"))
        docs = [record(A + n, rate=r) for n, r in ((0, "0.0001"), (5, "0.00010000"), (999, "0.00010"))]
        items = self.evaluate(settled=[record(A + 1000, mark=91), *docs, record(A - 1, mark=92)]).evidence
        self.assertEqual([x.time.value for x in items], [A - 1000, A, A + 1000, B])
        self.assertEqual([x.time.status for x in items], ["documented", "confirmed", "documented", "candidate"])
        self.assertIsNone(items[0].observation)
        self.assertEqual(items[0].time, ("documented", A - 1000, (A - 1,), None))
        same = items[1]
        self.assertEqual([d.time for d in same.settled], [A, A + 5, A + 999])
        self.assertEqual(same.time, ("confirmed", A, (A, A + 5, A + 999), A))
        self.assertEqual(same.rate, ("confirmed", D("0.0001"), (D("0.0001"),), D("0.0001")))
        self.assertEqual(str(same.rate.value), "0.0001")
        self.write(row(T, B))
        self.assertEqual(str(self.evaluate(settled=docs[1:]).evidence[0].rate.value), "0.00010000")

    def test_exact_rate_conflicts_and_three_documented_values(self):
        one, two = "0.100000000000000001", "0.100000000000000002"
        self.write(row(A - 1000), row(A, B, one))
        docs = [record(rate=two), *(record(B, rate=r) for r in ("0.1", "0.2", "0.3"))]
        first, last = self.evaluate(settled=docs).evidence
        self.assertEqual(first.rate, ("conflict", None, (D(two),), D(one)))
        self.assertEqual(last.rate, ("conflict", None, (D("0.1"), D("0.2"), D("0.3")), None))

    def test_conflicts_and_sufficiency(self):
        full = record(rate="0.00000000", mark="99")
        other = replace(full, rate="-0.1")
        for observed, docs, status, mark, sufficient in (
            (True, [full], "confirmed", "documented", True),
            (True, [replace(full, mark=None)], "confirmed", "missing", False),
            (False, [full], "documented", "documented", False),
            (True, [record(mark="99")], "candidate", "documented", False),
            (True, [full, replace(full, mark="100")], "confirmed", "conflict", False),
            (True, [other], "conflict", "documented", False),
            (False, [full, other], "conflict", "documented", False),
            (True, [full, other], "conflict", "documented", False),
        ):
            with self.subTest(status=status, mark=mark, observed=observed):
                self.write(row(A - 1000, A if observed else B), row(A, B, "0"))
                report = self.evaluate(settled=docs)
                item = report.evidence[0]
                self.assertEqual((item.rate.status, item.mark.status, item.sufficient), (status, mark, sufficient))
                if status == "conflict":
                    self.assertIsNone(item.rate.value)
                    self.assertEqual(item.rate.observed, D("0") if observed else None)
                    self.assertEqual(item.rate.documented, tuple(r.rate for r in docs))
                if mark == "conflict":
                    self.assertEqual(item.mark, ("conflict", None, (D(99), D(100)), None))
                self.assertEqual(report.counts["rate"][status], 1)
                self.assertEqual(report.counts["sufficient"], int(sufficient))


class ReferenceTests(unittest.TestCase):
    name = "BTCUSDT-fundingRate-2026-11.csv"
    header = "calc_time,funding_interval_hours,last_funding_rate\r\n"
    line = f"{A + 5},8,-0.00010000\r\n"

    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())).resolve() / "reference.zip"

    def archive(self, line=line, header=header, name=name):
        data = BytesIO()
        with ZipFile(data, "w", ZIP_DEFLATED) as archive:
            archive.writestr(name, header + line)
        return data.getvalue()

    def verified(self, data):
        digest = sha256(data).hexdigest()
        return patch.object(fe, "_REFERENCE", sha256(digest.encode("ascii")).hexdigest())

    def refused(self, reason=""):
        with self.assertRaises(ResearchError) as error:
            fe.read_reference(self.path)
        self.assertIn(str(self.path), str(error.exception))
        self.assertIn(reason, str(error.exception))

    def test_only_path_and_fixed_fingerprint(self):
        self.assertEqual(str(signature(fe.read_reference)), "(path)")
        self.assertRegex(fe._REFERENCE, r"\A[0-9a-f]{64}\Z")
        data = self.archive()
        self.path.write_bytes(data)
        self.refused("SHA-256")
        with self.assertRaises(TypeError):
            fe.read_reference(self.path, sha256=sha256(data).hexdigest())

    def test_exact_records_from_the_single_verified_read(self):
        data = self.archive(self.line + f"{B},1,0.00000000\n{C},4,-0.0\n")
        digest = sha256(data).hexdigest()
        self.path.write_bytes(data)

        def read(path):
            snapshot = ti._bytes(path)
            path.write_bytes(self.archive(f"{A},1,0.5\n"))
            return snapshot

        with self.verified(data), patch.object(fe, "_bytes", side_effect=read) as reader:
            first, second, third = fe.read_reference(self.path)
            reader.assert_called_once_with(self.path)
        with self.verified(data):  # The replacement is a valid ZIP with a different checksum.
            self.refused("SHA-256")
        self.assertEqual((first.source, first.sha256, first.contract, first.time), (self.name, digest, BTC, A + 5))
        self.assertEqual((str(first.rate), first.interval, first.mark), ("-0.00010000", 8 * H, None))
        self.assertEqual((second.time, second.interval, second.rate.as_tuple()), (B, H, D("0.00000000").as_tuple()))
        self.assertEqual((third.time, third.interval, third.rate.as_tuple()), (C, 4 * H, D("-0.0").as_tuple()))

    def test_every_byte_checked_before_opening_zip(self):
        original = self.archive()
        with self.verified(original), patch.object(fe, "ZipFile") as opened:
            for i in range(len(original)):
                data = bytearray(original)
                data[i] ^= 1
                with self.subTest(offset=i), patch.object(fe, "_bytes", return_value=bytes(data)):
                    self.refused("SHA-256")
            opened.assert_not_called()

    def test_reference_path_and_memory(self):
        self.refused()
        self.path.write_bytes(self.archive())
        with patch.object(ti, "_ROOT", self.path.parent):
            self.refused("inside repository")
        for free in (None, 2**31 - 1):
            for check in range(2):
                with patch.object(ti, "_free_memory", side_effect=[2**31] * check + [free]):
                    self.refused("memory")

    def test_bad_header_member_and_fields(self):
        bad = [dict(header="calc_time,last_funding_rate,funding_interval_hours\n"), dict(line=""),
               dict(name="BTCUSDT-fundingRate-2026-10.csv")]
        lines = [f"{A},8", f"{A},8,0,extra", f"{A},0,0", f"{A},8.0,0", f"{A},-1,0", "bad,8,0", f"{A}.0,8,0"]
        lines.extend(f"{time},8,0" for time in BAD_TIMES)
        lines.extend(f"{A},8,{rate}" for rate in BAD_RATES)
        bad.extend(dict(line=self.line + line + "\n") for line in lines)
        for options in bad:
            data = self.archive(**options)
            self.path.write_bytes(data)
            with self.subTest(options=options), self.verified(data):
                self.refused()


@unittest.skipUnless(find_spec("pyarrow"), "requires the import environment")
class ParquetTests(unittest.TestCase):
    path = m.Files.path

    def setUp(self):
        import pyarrow as pa
        import pyarrow.parquet as pq
        pa.set_cpu_count(1)
        pa.set_io_thread_count(1)
        self.pa, self.pq = pa, pq
        self.raw = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.path().parent.mkdir(parents=True)
        self.sample = z.mark(m.row()) | dict(next_funding_time=A, funding_rate="0.1")

    def write(self, hour, before, after, wrapped=False, copies=1):
        path = self.path(hour)
        path.parent.mkdir(parents=True, exist_ok=True)
        table = self.pa.Table.from_pydict({k: [v] * copies + [after[k]] for k, v in before.items()})
        self.pq.write_table(table, path)
        if wrapped:
            path.write_bytes(self.pa.compress(path.read_bytes(), codec="zstd").to_pybytes())
        return sha256(path.read_bytes()).hexdigest()

    def test_changed_source_refused_before_decompression_or_decoding(self):
        changed = self.sample | dict(mark_price="101", funding_rate="-0.2")
        for wrapped in (False, True):
            known = {T: self.write(T, self.sample, self.sample, wrapped)}
            current = {T: self.write(T, changed, changed, wrapped)}
            self.assertNotEqual(known, current)
            for load, args in ((mi.load_marks, (T, END)), (fe.evaluate, ([T],))):
                with self.subTest(load=load.__name__, wrapped=wrapped):
                    self.assertEqual(load(self.raw, *args, known=current).sources, current)
                    with (patch.object(self.pa, "CompressedInputStream", wraps=self.pa.CompressedInputStream) as stream,
                          patch.object(self.pq, "ParquetFile", wraps=self.pq.ParquetFile) as opened,
                          patch.object(self.pq, "ParquetReader", wraps=self.pq.ParquetReader) as scan):
                        with self.assertRaisesRegex(ResearchError, "conflicting source") as error:
                            load(self.raw, *args, known=known)
                        self.assertIn(str(self.path()), str(error.exception))
                        stream.assert_not_called()
                        opened.assert_not_called()
                        scan.assert_not_called()

    def test_text_lengths_and_unread_columns(self):
        def marks():
            return mi.load_marks(self.raw, T, END)

        def funding():
            return fe.evaluate(self.raw, [T])

        for load, other, field, normal in ((funding, marks, "funding_rate", "invalid funding rate"),
                                           (marks, funding, "mark_price", "invalid mark price"),
                                           (funding, None, "symbol", "wrong symbol"),
                                           (marks, None, "symbol", "wrong symbol")):
            for value in ("x" * 64, "x" * 65, "é" * 32, "é" * 32 + "x", "é" * 33, "x" * 32000):
                size = len(value.encode())
                with self.subTest(load=load.__name__, field=field, size=size):
                    self.write(T, self.sample, self.sample | {field: value}, copies=512)
                    original = self.pq.ParquetFile.iter_batches
                    with patch.object(self.pq.ParquetFile, "iter_batches", autospec=True,
                                      side_effect=original) as batches:
                        with self.assertRaisesRegex(ResearchError, "BTCUSDT_mark_price.parquet.*" + normal):
                            load()
                    self.assertEqual(batches.call_args.kwargs["batch_size"], 1 if size > 64 else 65536)
                    if other:
                        self.assertEqual(other().duplicates, 512)

    def assert_invalid_text(self, batch_size):
        original = self.pq.ParquetFile.iter_batches
        for load, args, reason in ((mi.load_marks, (T, END), "invalid mark price"),
                                   (fe.evaluate, ([T],), "invalid funding rate")):
            with self.subTest(load=load.__name__):
                with patch.object(self.pq.ParquetFile, "iter_batches", autospec=True, side_effect=original) as batches:
                    with self.assertRaisesRegex(ResearchError, reason):
                        load(self.raw, *args)
                self.assertEqual([c.kwargs["batch_size"] for c in batches.call_args_list], [batch_size])

    def test_all_null_text_uses_ordinary_batches(self):
        schema = self.pa.Table.from_pylist([self.sample]).schema
        missing = self.sample | dict(mark_price=None, funding_rate=None)
        for valid_rows in (0, 256):
            with self.subTest(valid_rows=valid_rows):
                rows = [self.sample] * valid_rows + [missing] * 256
                self.pq.write_table(self.pa.Table.from_pylist(rows, schema=schema), self.path(), row_group_size=256)
                self.assert_invalid_text(65536)

    def test_delta_fallback_text_lengths(self):
        for encoding in ("DELTA_LENGTH_BYTE_ARRAY", "DELTA_BYTE_ARRAY"):
            for value in ("é" * 32, "é" * 32 + "x"):
                with self.subTest(encoding=encoding, size=len(value.encode())):
                    row = self.sample | dict(mark_price=value, funding_rate=value)
                    self.pq.write_table(self.pa.Table.from_pylist([row]), self.path(), use_dictionary=False,
                                        column_encoding={"mark_price": encoding, "funding_rate": encoding})
                    self.assert_invalid_text(1)

    def assert_preserves_caller(self, caller, read):
        def state():
            self.assertIs(sys.exception(), caller)
            trace = []
            tb = caller.__traceback__
            while tb is not None:
                trace.append(tb)
                tb = tb.tb_next
            return (type(caller), caller.args, caller.__cause__, caller.__context__,
                    caller.__suppress_context__, trace)

        before = state()
        result = read()
        self.assertEqual(state(), before)
        return result

    def while_handling_memory_error(self, read):
        try:
            raise MemoryError("allocation failed")
        except MemoryError as caller:
            return self.assert_preserves_caller(caller, read)

    def test_compatibility_batch_sizes_and_rows(self):
        left = z.mark(m.row(A - 1000)) | dict(next_funding_time=A, funding_rate="0.1")
        right = z.mark(m.row(A, "123.45")) | dict(next_funding_time=B, funding_rate="-0.2")
        original = self.pq.ParquetFile.iter_batches

        def read():
            with patch.object(self.pq.ParquetFile, "iter_batches", autospec=True, side_effect=original) as batches:
                marks = mi.load_marks(self.raw, T, END)
                report = fe.evaluate(self.raw, [T])
            self.assertEqual([c.kwargs["batch_size"] for c in batches.call_args_list], [size, size])
            self.assertEqual([(v.event_time, str(v.price)) for v in marks.marks],
                             [(A - 1000, "100"), (A, "123.45")])
            self.assertEqual([(v.observation.settlement, v.observation.rate) for v in report.evidence],
                             [(A, D("-0.2")), (B, None)])
            return marks, m.complete(marks.marks), report

        for reason, size in (("long", 1), (65536, 65536), (65537, 1),
                             ("DELTA_BYTE_ARRAY", 1), ("DELTA_LENGTH_BYTE_ARRAY", 1)):
            ti._check_memory(self.path())
            columns = {k: [v, right[k]] for k, v in left.items()}
            fields = ("mark_price", "funding_rate")
            options = {}
            if reason in ("DELTA_BYTE_ARRAY", "DELTA_LENGTH_BYTE_ARRAY"):
                options = dict(use_dictionary=False, column_encoding=dict.fromkeys(fields, reason))
            else:
                # Only two rows need decoding even at the real dictionary limit.
                extra = ["x" * 65] if reason == "long" else [f"0.{i:05d}" for i in range(reason - 2)]
                for name in fields:
                    entries = self.pa.array(columns[name] + extra)
                    columns[name] = self.pa.DictionaryArray.from_arrays([0, 1], entries)
                del entries, extra
            stream = BytesIO()
            self.pq.write_table(self.pa.Table.from_pydict(columns), stream, store_schema=False, **options)
            del columns
            raw = stream.getvalue()
            for wrapped in (False, True):
                with self.subTest(reason=reason, wrapped=wrapped):
                    self.path().write_bytes(self.pa.compress(raw, codec="zstd").to_pybytes() if wrapped else raw)
                    expected = read()
                    self.assertEqual(self.while_handling_memory_error(read), expected)
            del stream, raw

    def test_delta_in_nested_handlers_and_finally(self):
        def read():
            return mi.load_marks(self.raw, T, END), fe.evaluate(self.raw, [T])

        def fail():
            raise OSError(mi._DELTA_ERRORS[0]) from MemoryError("caller cause")

        def nested():
            try:
                raise RuntimeError("other failure")
            except RuntimeError as outer:
                self.assertEqual(self.assert_preserves_caller(outer, read), expected)
                try:
                    fail()
                except OSError as caller:
                    yield  # Resume this handler while a different exception is active.
                    yield self.assert_preserves_caller(caller, read)

        for encoding in ("DELTA_BYTE_ARRAY", "DELTA_LENGTH_BYTE_ARRAY"):
            stream = BytesIO()
            self.pq.write_table(self.pa.Table.from_pylist([self.sample]), stream, use_dictionary=False,
                                column_encoding={"symbol": encoding})
            raw = stream.getvalue()
            for wrapped in (False, True):
                with self.subTest(encoding=encoding, wrapped=wrapped):
                    self.path().write_bytes(self.pa.compress(raw, codec="zstd").to_pybytes() if wrapped else raw)
                    expected = read()
                    calls = nested()
                    next(calls)
                    pending = GeneratorExit("unrelated")
                    with self.assertRaises(GeneratorExit) as caught:
                        try:
                            raise pending
                        finally:
                            self.assertEqual(self.assert_preserves_caller(pending, read), expected)
                            self.assertEqual(list(calls), [expected])
                    self.assertIs(caught.exception, pending)

    def test_empty_groups_and_missing_values(self):
        table = self.pa.Table.from_pylist([self.sample, self.sample | dict(mark_price=None, funding_rate=None)])
        empty = table.slice(0, 0)
        for groups in ([], [empty], [empty, table.slice(0, 1), empty, table.slice(1), empty]):
            stream = BytesIO()
            with self.pq.ParquetWriter(stream, table.schema) as writer:
                for group in groups:
                    writer.write_table(group)
            raw = stream.getvalue()
            self.assert_published_rows(raw, [row for group in groups for row in group.to_pylist()])
            for wrapped in (False, True):
                self.path().write_bytes(self.pa.compress(raw, codec="zstd").to_pybytes() if wrapped else raw)
                for load, args, invalid in ((mi.load_marks, (T, END), "invalid mark price"),
                                            (fe.evaluate, ([T],), "invalid funding rate")):
                    with self.subTest(load=load.__name__, wrapped=wrapped, groups=len(groups)):
                        with self.assertRaisesRegex(ResearchError, invalid if len(groups) > 1 else "empty hour"):
                            load(self.raw, *args)

    def assert_bounded_refusal(self, load, *args):
        # Both the dictionary scan and ordinary decoding use the default pool.
        default = self.pa.default_memory_pool()
        pool = self.pa.proxy_memory_pool(default)
        self.pa.set_memory_pool(pool)
        try:
            with self.assertRaises(ResearchError) as error:
                load(self.raw, *args)
        finally:
            self.pa.set_memory_pool(default)
        self.assertLess(pool.max_memory(), 2 << 20)
        self.assertEqual(pool.bytes_allocated(), 0)
        self.assertIn(str(self.path()), str(error.exception))
        return str(error.exception)

    def dictionary_file(self, field, value, groups, used):
        # Only the final group stores the extra entry. Its last 'used' rows select it.
        tables = []
        for group in range(groups):
            columns = {name: [v] * 512 for name, v in self.sample.items()}
            last = group == groups - 1
            indices = [0] * (512 - used) + [1] * used if last else [0] * 512
            entries = [self.sample[field], value] if last else [self.sample[field]]
            columns[field] = self.pa.DictionaryArray.from_arrays(self.pa.array(indices), self.pa.array(entries))
            tables.append(self.pa.Table.from_pydict(columns))
        stream = BytesIO()
        self.pq.write_table(self.pa.concat_tables(tables), stream, row_group_size=512, compression=None,
                            store_schema=False, write_statistics=False)
        raw = stream.getvalue()
        self.assertEqual(raw.count(value.encode()), 1)
        return raw

    def test_used_and_unused_long_dictionary_entries(self):
        fields = ("symbol", "mark_price", "funding_rate")
        loaders = ((mi.load_marks, (T, END), "mark_price", "invalid mark price"),
                   (fe.evaluate, ([T],), "funding_rate", "invalid funding rate"))
        for field, size, groups, used in product(fields, (65, 32000), (1, 2), (0, 1, 512)):
            ti._check_memory(self.path())
            raw = self.dictionary_file(field, "x" * size, groups, used)
            if not used:
                self.assert_published_rows(raw, [self.sample] * (512 * groups))
            for wrapped in (False, True):
                data = self.pa.compress(raw, codec="zstd").to_pybytes() if wrapped else raw
                self.path().write_bytes(data)
                for load, args, column, reason in loaders:
                    with self.subTest(field=field, size=size, groups=groups, used=used,
                                      wrapped=wrapped, load=load.__name__):
                        if used and field in ("symbol", column):
                            error = self.assert_bounded_refusal(load, *args)
                            self.assertIn("wrong symbol" if field == "symbol" else reason, error)
                        else:
                            result = load(self.raw, *args)
                            self.assertEqual(result.duplicates, 512 * groups - 1)
                            self.assertEqual(result.sources, {T: sha256(data).hexdigest()})

    def test_oversized_text_only_in_second_row_group(self):
        ti._check_memory(self.path())
        long_text = "x" * 32000
        later = self.sample | dict(mark_price=long_text, funding_rate=long_text)
        table = self.pa.Table.from_pylist([self.sample] * 512 + [later] * 512)
        self.pq.write_table(table, self.path(), row_group_size=512)
        del table
        for load, args, reason in ((mi.load_marks, (T, END), "invalid mark price"),
                                   (fe.evaluate, ([T],), "invalid funding rate")):
            with self.subTest(load=load.__name__):
                self.assertIn(reason, self.assert_bounded_refusal(load, *args))

    def test_dictionary_entry_limit(self):
        self.assertEqual(mi._ENTRY_LIMIT, 65536)
        self.enterContext(patch.object(mi, "_ENTRY_LIMIT", 3))
        original = self.pq.ParquetFile.iter_batches
        for dictionary in (False, True):
            for count, size in ((3, 65536), (4, 1)):
                with self.subTest(dictionary=dictionary, distinct=count):
                    # More than one scan batch, with the last distinct value at the end.
                    rows = [z.mark(m.row(T + i * 1000, f"101.{n}")) |
                            dict(funding_rate=f"0.{n}", next_funding_time=T + (i + 1) * 1000)
                            for i, n in enumerate([0] * 256 + list(range(count)))]
                    self.pq.write_table(self.pa.Table.from_pylist(rows), self.path(), use_dictionary=dictionary)
                    self.assert_published_rows(self.path().read_bytes(), rows)
                    with patch.object(self.pq.ParquetFile, "iter_batches", autospec=True,
                                      side_effect=original) as batches:
                        marks = mi.load_marks(self.raw, T, END)
                        report = fe.evaluate(self.raw, [T])
                    self.assertEqual([c.kwargs["batch_size"] for c in batches.call_args_list], [size, size])
                    self.assertEqual([str(v.price) for v in marks.marks], [r["mark_price"] for r in rows])
                    self.assertEqual([v.observation.rate for v in report.evidence],
                                     [D(r["funding_rate"]) for r in rows[1:]] + [None])

    def test_oversized_text_at_and_after_entry_limit(self):
        self.enterContext(patch.object(mi, "_ENTRY_LIMIT", 3))
        valid = [z.mark(m.row(T + i, f"100.{i % 4}")) | dict(funding_rate=f"0.{i % 4}", next_funding_time=A)
                 for i in range(256)]
        value = "x" * 8192
        bad = z.mark(m.row(A, value)) | dict(funding_rate=value, next_funding_time=A)
        for dictionary in (False, True):
            for prefix in (4, 256):
                ti._check_memory(self.path())
                table = self.pa.Table.from_pylist(valid[:prefix] + [bad] * 512)
                self.pq.write_table(table, self.path(), use_dictionary=dictionary, row_group_size=256,
                                    data_page_size=65536, write_batch_size=8)
                del table
                for load, args, invalid in ((mi.load_marks, (T, END), "invalid mark price"),
                                            (fe.evaluate, ([T],), "invalid funding rate")):
                    with self.subTest(dictionary=dictionary, prefix=prefix, load=load.__name__):
                        self.assertIn(invalid, self.assert_bounded_refusal(load, *args))

    def test_damaged_footer_peak(self):
        # Each projection expands one 32,000-byte dictionary entry to 15.625 MiB if read in full.
        repeated = self.pa.DictionaryArray.from_arrays(self.pa.array([0] * 512), self.pa.array(["x" * 32000]))
        columns = {k: [v] * 512 for k, v in self.sample.items()}
        columns.update(mark_price=repeated, funding_rate=repeated)
        stream = BytesIO()
        self.pq.write_table(self.pa.Table.from_pydict(columns), stream, store_schema=False, compression="zstd",
                            write_statistics=True, write_page_checksum=True)
        raw = stream.getvalue()
        start = len(raw) - 8 - int.from_bytes(raw[-8:-4], "little")
        path = self.path()
        with patch.object(mi, "_bytes", lambda path: data), patch.object(fe, "_bytes", lambda path: data):
            for offset in range(start, len(raw)):
                for mask in (0x01, 0x80):
                    data = raw[:offset] + bytes([raw[offset] ^ mask]) + raw[offset + 1:]
                    for load, args in ((mi.load_marks, (T, END)), (fe.evaluate, ([T],))):
                        ti._check_memory(path)
                        with self.subTest(offset=offset, mask=mask, load=load.__name__):
                            self.assert_bounded_refusal(load, *args)

    def test_memory_from_file_read_through_decoding(self):
        self.write(T, self.sample, self.sample, wrapped=True)
        for module, load, args in ((mi, mi.load_marks, (T, END)), (fe, fe.evaluate, ([T],))):
            with windows_memory():
                self.assertEqual(load(self.raw, *args).duplicates, 1)
            # Before and after file read, Zstandard block and EOF, before and after the batch.
            for fault in MEMORY_FAULTS:
                for check, blocks in enumerate((0, 0, 0, 1, 2, 2)):
                    with (self.subTest(load=load.__name__, fault=fault, check=check),
                          windows_memory(fault, after=check), z.ZstdTests.reads(self) as decompress,
                          patch.object(module, "_bytes", wraps=ti._bytes) as read):
                        with self.assertRaisesRegex(ResearchError, "BTCUSDT_mark_price.parquet.*memory"):
                            load(self.raw, *args)
                        self.assertEqual((read.call_count, decompress.call_count), (int(check > 0), blocks))

    def test_memory_during_dictionary_scan_and_decode(self):
        self.write(T, self.sample, self.sample, copies=512)
        raw = self.path().read_bytes()
        # Reuse a tiny batch to cross the scan boundary without building a million rows.
        batch = self.pa.record_batch([self.pa.array([BTC]).dictionary_encode()], names=["symbol"])
        for count, checks in ((4095, 2), (4096, 3), (8192, 4)):
            with self.subTest(scanned=count), patch.object(self.pq, "ParquetReader") as reader:
                reader.return_value.num_row_groups = 1
                reader.return_value.iter_batches.side_effect = (repeat(batch, 2048), repeat(batch, count - 2048))
                with patch.object(ti, "_free_memory", return_value=2**31) as memory:
                    self.assertEqual(len(list(mi._read_marks(self.path(), raw))), 513)
                    self.assertEqual(memory.call_count, checks)
        for fault in MEMORY_FAULTS:
            with (self.subTest(fault=fault), windows_memory(fault),
                  patch.object(self.pq, "ParquetReader") as reader,
                  patch.object(self.pq.ParquetFile, "iter_batches") as decode):
                reader.return_value.num_row_groups = 1
                reader.return_value.iter_batches.return_value = repeat(batch, 4096)
                with self.assertRaisesRegex(ResearchError, "BTCUSDT_mark_price.parquet.*memory"):
                    list(mi._read_marks(self.path(), raw))
                decode.assert_not_called()

    def test_allocation_failure_during_scan_never_starts_decoding(self):
        import pyarrow.compute as pc

        self.write(T, self.sample, self.sample)
        original = self.pq.ParquetFile.iter_batches
        for load, args in ((mi.load_marks, (T, END)), (fe.evaluate, ([T],))):
            for step in ("open", "iter_batches", "binary_length", "close"):
                for failure in (MemoryError, self.pa.ArrowMemoryError, OSError(ENOMEM, "allocation failed"),
                                *(OSError(0, "allocation failed", None, code) for code in (8, 14, 1455))):
                    check = Mock(wraps=self.pq.ParquetReader(), num_row_groups=1)
                    target = pc if step == "binary_length" else check
                    with (self.subTest(load=load.__name__, failure=failure, step=step),
                          patch.object(self.pq, "ParquetReader", return_value=check),
                          patch.object(target, step, side_effect=failure) as fail,
                          patch.object(self.pq.ParquetFile, "iter_batches", autospec=True,
                                       side_effect=original) as decode):
                        with self.assertRaises(ResearchError) as error:
                            load(self.raw, *args)
                        self.assertIn(str(self.path()), str(error.exception))
                        fail.assert_called_once()
                        decode.assert_not_called()

    def assert_scan_refused(self, load, args, fault, handling=False):
        ti._check_memory(self.path())

        def attempt():
            with self.assertRaises(ResearchError) as error:
                load(self.raw, *args)
            self.assertIn(str(self.path()), str(error.exception))

        original = self.pq.ParquetFile.iter_batches
        with patch.object(self.pq.ParquetFile, "iter_batches", autospec=True, side_effect=original) as decode:
            if handling:
                self.while_handling_memory_error(attempt)
            else:
                attempt()
            fault.assert_called_once()
            decode.assert_not_called()

    def test_errors_outside_dictionary_iteration(self):
        import pyarrow.compute as pc

        # Even the exact message is unexpected anywhere except advancing the iterator.
        delta = "Not yet implemented: DecodeArrow of DictAccumulator for DeltaByteArrayDecoder."
        steps = ("reader", "buffer", "open", "num_row_groups", "iter_batches", "column", "dictionary",
                 "binary_length", "max", "as_py", "len", "close", "close_after_limit")
        for wrapped in (False, True):
            self.write(T, self.sample, self.sample, wrapped)
            for load, args in ((mi.load_marks, (T, END)), (fe.evaluate, ([T],))):
                for step in steps:
                    with (self.subTest(load=load.__name__, wrapped=wrapped, step=step),
                          patch.object(self.pq, "ParquetReader") as reader,
                          patch.object(pc, "binary_length") as lengths, patch.object(pc, "max") as maximum):
                        check, batch = reader.return_value, MagicMock()
                        groups = PropertyMock(return_value=1)
                        type(check).num_row_groups = groups
                        check.iter_batches.side_effect = lambda *a, **kw: iter([batch])
                        entries = MagicMock()
                        dictionary = PropertyMock(return_value=entries)
                        type(batch.column.return_value).dictionary = dictionary
                        maximum.return_value.as_py.return_value = 65 if step == "close_after_limit" else 7
                        fault = Mock(side_effect=OSError(delta))
                        target = dict(reader=reader, open=check.open, num_row_groups=groups,
                                      iter_batches=check.iter_batches, column=batch.column, dictionary=dictionary,
                                      binary_length=lengths, max=maximum, as_py=maximum.return_value.as_py,
                                      len=entries.__len__, close=check.close, close_after_limit=check.close)
                        buffer = self.pa.BufferReader

                        def make_buffer(data):
                            if step == "buffer" and reader.called:
                                fault()
                            return buffer(data)

                        if step != "buffer":
                            target[step].side_effect = fault
                        with patch.object(self.pa, "BufferReader", make_buffer):
                            self.assert_scan_refused(load, args, fault)

    def test_unexpected_failure_at_scan_memory_check(self):
        batch = self.pa.record_batch([self.pa.array([BTC]).dictionary_encode()], names=["symbol"])
        for wrapped in (False, True):
            self.write(T, self.sample, self.sample, wrapped)
            for load, args in ((mi.load_marks, (T, END)), (fe.evaluate, ([T],))):
                check = Mock(num_row_groups=1)
                check.iter_batches.side_effect = (repeat(batch, 2048), repeat(batch, 2048))
                fault = Mock(side_effect=RuntimeError("measurement unavailable"))

                def memory(path):
                    if check.iter_batches.called:
                        fault()
                    ti._check_memory(path)

                with (self.subTest(load=load.__name__, wrapped=wrapped),
                      patch.object(self.pq, "ParquetReader", return_value=check),
                      patch.object(mi, "_check_memory", memory)):
                    self.assert_scan_refused(load, args, fault)

    def test_unexpected_errors_advancing_dictionary_batches(self):
        class CodecError(Exception):
            pass

        def failures():
            yield MemoryError("decoder failure")
            yield self.pa.ArrowMemoryError("decoder failure")
            yield OSError("ZSTD decompression failed: Allocation error : not enough memory")
            yield OSError(0, "quota exceeded", None, 1454)
            yield CodecError("std::bad_alloc")
            yield self.pa.ArrowInvalid("could not allocate page")
            yield OverflowError()
            yield CodecError()
            yield OSError("unrecognized decoder failure")
            yield ResearchError("scan failed")
            delta = "Not yet implemented: DecodeArrow of DictAccumulator for DeltaByteArrayDecoder."
            yield RuntimeError(delta)
            yield OSError(delta + " (allocation failed)")
            yield OSError("corrupt page: " + delta)
            yield OSError(delta)  # Exact words, but raised outside Arrow.

        table = self.pa.Table.from_pylist([self.sample] * 768)
        stream = BytesIO()
        self.pq.write_table(table, stream, row_group_size=512)
        raw = stream.getvalue()
        for wrapped in (False, True):
            self.path().write_bytes(self.pa.compress(raw, codec="zstd").to_pybytes() if wrapped else raw)
            for load, args, second in ((mi.load_marks, (T, END), 3), (fe.evaluate, ([T],), 6)):
                for (column, offset), handling in product(((2, 0), (second, 1), (second, 2)), (False, True)):
                    for failure in failures():
                        reader = self.pq.ParquetReader()
                        check = Mock(wraps=reader, num_row_groups=2)
                        fault = Mock(side_effect=failure)

                        def batches(*a, **kw):
                            for i, batch in enumerate(reader.iter_batches(*a, **kw)):
                                # Batch 2 starts the second row group.
                                if kw["column_indices"] == [column] and i == offset:
                                    fault()
                                yield batch

                        check.iter_batches.side_effect = batches
                        with (self.subTest(load=load.__name__, wrapped=wrapped, column=column,
                                           offset=offset, failure=failure, handling=handling),
                              patch.object(self.pq, "ParquetReader", return_value=check)):
                            self.assert_scan_refused(load, args, fault, handling)

    def test_ambiguous_delta_reports(self):
        # Change one detail of a real decoder error, retaining its Arrow traceback.
        class IOErrorSubclass(OSError):
            pass

        class AllocationError(MemoryError):
            # Value equality with the caller's error must never pass the identity check.
            def __eq__(self, other):
                return isinstance(other, MemoryError)

        recognize = mi._unsupported_delta
        changes = ("suffix", "prefix", "newline", "other decoder", "extra argument", "subclass",
                   "errno", "winerror", "cause", "unsuppressed cause", "decoder context", "memory context",
                   "note", "suppressed")
        for encoding in ("DELTA_BYTE_ARRAY", "DELTA_LENGTH_BYTE_ARRAY"):
            stream = BytesIO()
            self.pq.write_table(self.pa.Table.from_pylist([self.sample]), stream, use_dictionary=False,
                                column_encoding={"symbol": encoding})
            raw = stream.getvalue()
            for wrapped in (False, True):
                self.path().write_bytes(self.pa.compress(raw, codec="zstd").to_pybytes() if wrapped else raw)
                for load, args in ((mi.load_marks, (T, END)), (fe.evaluate, ([T],))):
                    for change, handling in product(changes, (False, True)):
                        def altered(exc, caller):
                            message, = exc.args
                            if change == "subclass":
                                other = IOErrorSubclass(message).with_traceback(exc.__traceback__)
                                other.__context__ = exc.__context__
                                exc = other
                            elif change == "note":
                                exc.add_note("allocation failed")
                            elif change in ("cause", "unsuppressed cause"):
                                exc.__cause__ = MemoryError()
                                if change == "unsuppressed cause":
                                    # Setting a cause normally also sets this independent refusal flag.
                                    exc.__suppress_context__ = False
                            elif change in ("decoder context", "memory context"):
                                # An intervening failure must refuse even if its own context is the caller.
                                if change == "decoder context":
                                    failure = RuntimeError("other failure")
                                else:
                                    failure = AllocationError("allocation failed")
                                failure.__context__ = exc.__context__
                                exc.__context__ = failure
                            elif change == "suppressed":
                                exc.__suppress_context__ = True
                            elif change in ("errno", "winerror"):
                                setattr(exc, change, 1454)
                            else:
                                exc.args = {"suffix": (message + " Allocation error",),
                                            "prefix": ("damage: " + message,),
                                            "newline": (message + "\n",),
                                            "other decoder": (message.replace("ByteArray", "BinaryPacked"),),
                                            "extra argument": (message, "unknown")}[change]
                            return fault(exc, caller)

                        fault = Mock(wraps=recognize)
                        with (self.subTest(load=load.__name__, encoding=encoding, wrapped=wrapped,
                                           change=change, handling=handling),
                              patch.object(mi, "_unsupported_delta", altered)):
                            self.assert_scan_refused(load, args, fault, handling)

    def test_allocation_failure_in_outer_layer_or_batch(self):
        self.write(T, self.sample, self.sample, wrapped=True)
        for load, args in ((mi.load_marks, (T, END)), (fe.evaluate, ([T],))):
            for failure in (MemoryError, self.pa.ArrowMemoryError):
                with (self.subTest(load=load.__name__, failure=failure, step="decompress"),
                      z.ZstdTests.reads(self, failure) as read, patch.object(self.pq, "ParquetFile") as opened):
                    with self.assertRaises(ResearchError) as error:
                        load(self.raw, *args)
                    self.assertIn(str(self.path()), str(error.exception))
                    read.assert_called_once()
                    opened.assert_not_called()
                with (self.subTest(load=load.__name__, failure=failure, step="decode"),
                      patch.object(self.pq.ParquetFile, "iter_batches", side_effect=failure) as decode):
                    with self.assertRaises(ResearchError) as error:
                        load(self.raw, *args)
                    self.assertIn(str(self.path()), str(error.exception))
                    decode.assert_called_once()

    def test_separate_scans_before_ordinary_batches(self):
        self.write(T, self.sample, self.sample)
        raw = self.path().read_bytes()
        original = self.pq.ParquetFile.iter_batches
        options = dict(memory_map=False, pre_buffer=False, page_checksum_verification=True)
        for selection, value, index in ((None, "mark_price", 3), (FUNDING, "funding_rate", 6)):
            check = Mock(wraps=self.pq.ParquetReader(), num_row_groups=1)
            with (patch.object(self.pq, "ParquetReader", return_value=check),
                  patch.object(self.pq.ParquetFile, "iter_batches", autospec=True, side_effect=original) as batches,
                  patch.object(self.pq, "ParquetFile", wraps=self.pq.ParquetFile) as opened):
                self.assertEqual(len(list(mi._read_marks(self.path(), raw, selection))), 2)
            self.assertEqual([c.kwargs for c in opened.call_args_list], [options])
            self.assertIsInstance(check.open.call_args.args[0], self.pa.BufferReader)
            self.assertEqual(check.open.call_args.kwargs, dict(read_dictionary=["symbol", value], pre_buffer=False,
                                                               page_checksum_verification=True))
            self.assertEqual(check.iter_batches.call_args_list, [
                call(256, row_groups=range(1), column_indices=[2], use_threads=False),
                call(256, row_groups=range(1), column_indices=[index], use_threads=False),
            ])
            self.assertEqual([c.kwargs for c in batches.call_args_list],
                             [dict(batch_size=65536, use_threads=False, columns=selection or MARKS)])

    def assert_published_rows(self, raw, rows):
        def read():
            return list(mi._read_marks(self.path(), data, selection))

        for selection in (None, FUNDING):
            names = selection or MARKS
            expected = [tuple(row[name] for name in names) for row in rows]
            with self.pq.ParquetFile(self.pa.BufferReader(raw), memory_map=False, pre_buffer=False,
                                     page_checksum_verification=True) as source:
                published = [r for batch in source.iter_batches(batch_size=65536, use_threads=False, columns=names)
                             for r in zip(*(col.to_pylist() for col in batch.columns), strict=True)]
            self.assertEqual(published, expected)
            for wrapped in (False, True):
                with self.subTest(wrapped=wrapped, columns=names):
                    data = self.pa.compress(raw, codec="zstd").to_pybytes() if wrapped else raw
                    self.assertEqual(read(), published)
                    self.assertEqual(self.while_handling_memory_error(read), published)

    def test_all_text_encodings_multiple_groups(self):
        rows = [z.mark(m.row(T + i, f"101.{i:08d}")) | dict(next_funding_time=A, funding_rate=f"-0.{i:08d}")
                for i in range(768)]
        rows[-1].update(mark_price=rows[-2]["mark_price"], funding_rate=rows[-2]["funding_rate"])
        table = self.pa.Table.from_pylist(rows)
        for encoding in ("dictionary", "PLAIN", "DELTA_LENGTH_BYTE_ARRAY", "DELTA_BYTE_ARRAY", "fallback"):
            with self.subTest(encoding=encoding):
                options = {}
                if encoding == "fallback":
                    options = dict(dictionary_pagesize_limit=64, write_batch_size=16)
                elif encoding != "dictionary":
                    text = {k: encoding for k, v in rows[0].items() if isinstance(v, str)}
                    options = dict(use_dictionary=False, column_encoding=text)
                stream = BytesIO()
                self.pq.write_table(table, stream, row_group_size=256, compression=None, write_statistics=False,
                                    **options)
                raw = stream.getvalue()
                if encoding in ("dictionary", "fallback"):
                    # The repeated final value is stored twice only after falling back to PLAIN.
                    for field in ("mark_price", "funding_rate"):
                        self.assertEqual(raw.count(rows[-1][field].encode()), 2 if encoding == "fallback" else 1)
                self.assert_published_rows(raw, rows)

    def test_duplicate_dictionary_entry_keeps_original_indices(self):
        rows = [z.mark(m.row(T + i, f"100.{digit}")) | dict(next_funding_time=A, funding_rate=f"-0.{digit}")
                for i, digit in enumerate("123321")]
        stream = BytesIO()
        self.pq.write_table(self.pa.Table.from_pylist(rows), stream, compression=None, write_statistics=False)
        raw = stream.getvalue()
        for field in ("mark_price", "funding_rate"):
            original = rows[1][field].encode()
            self.assertEqual(raw.count(original), 1)
            raw = raw.replace(original, rows[0][field].encode())
            rows[1][field] = rows[4][field] = rows[0][field]
        self.assert_published_rows(raw, rows)

    def test_batches_and_mark_independence(self):
        left = z.mark(m.row(A - 1000)) | dict(next_funding_time=A)
        right = z.mark(m.row(A, "123.45")) | dict(next_funding_time=B, funding_rate="-0.1")
        digest = self.write(T, left, right, copies=65536)
        report = fe.evaluate(self.raw, [T], [record(rate="-0.1")])
        item, last = report.evidence
        self.assertEqual((report.duplicates, item.observation.rate, item.observation.settlement), (65535, D("-0.1"), A))
        self.assertEqual(last.time, ("candidate", B, (), B))
        self.assertEqual(item.mark, ("missing", None, (), None))
        self.assertFalse(item.sufficient)
        marks = mi.load_marks(self.raw, T, END)
        self.assertEqual((marks.duplicates, marks.sources), (65535, {T: digest}))
        self.assertEqual([(v.event_time, v.available_at, v.price) for v in marks.marks],
                         [(A - 1000, A - 999, D(100)), (A, A + 1, D("123.45"))])
        self.write(T, left, right | dict(next_funding_time=-1, funding_rate="bad"))
        self.assertEqual(m.complete(mi.load_marks(self.raw, T, END).marks), m.complete(marks.marks))
        with self.assertRaisesRegex(ResearchError, "invalid funding rate"):
            fe.evaluate(self.raw, [T])

    def test_midnight_plain_and_wrapped(self):
        midnight = T + 12 * H
        start, end = midnight - H, midnight + H
        for wrapped in (False, True):
            left = z.mark(m.row(midnight - 1000)) | dict(next_funding_time=midnight)
            right = z.mark(m.row(midnight)) | dict(next_funding_time=midnight + 10000, funding_rate="0.002")
            first = self.write(start, left, left, wrapped)
            second = self.write(midnight, right, right, wrapped)
            report = fe.evaluate(self.raw, [start, midnight])
            source = "binance_futures/2026-01-01/00/BTCUSDT_mark_price.parquet"
            update = (midnight, midnight * NS + 1, midnight + 1, source, second)
            self.assertEqual([i.observation for i in report.evidence],
                             [(midnight, D("0.002"), None, *update), (midnight + 10000, None, None, *update)])
            self.assertEqual((report.duplicates, report.sources), (2, {start: first, midnight: second}))
            marks = mi.load_marks(self.raw, start, end)
            self.assertEqual((marks.duplicates, marks.sources), (2, report.sources))
            self.assertEqual([v.event_time for v in marks.marks], [midnight - 1000, midnight])
