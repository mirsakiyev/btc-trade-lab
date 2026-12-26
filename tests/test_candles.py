"""Synthetic UTC minutes and expected complete candles."""

import unittest
import weakref
from collections import UserList
from dataclasses import FrozenInstanceError, replace
from datetime import datetime, timezone
from decimal import ROUND_UP, Decimal as D, Inexact, Rounded, localcontext
from itertools import permutations
from random import Random

from btclab.candles import Candle, aggregate
from btclab.research.records import ConflictError, MinuteBar, ResearchError


SERIES = dict(contract="BTC", basis="last")
FIVE = dict(**SERIES, timeframe="5m")
EXPECTED = Candle("BTC", "last", "5m", 0, 300_000, 300_000, D(98), D(120), D(80), D(103), D(10))


def utc(stamp):
    return int(datetime.fromisoformat(stamp).replace(tzinfo=timezone.utc).timestamp()) * 1000


def interval(start=0, count=5, base=100):
    rows = []
    for i in range(count):
        at = start + i * 60_000
        bar = MinuteBar(str(at), "BTC", "last", at,
                        base - 2 if i == 0 else base, base + (20 if i == 1 else 10),
                        base - (20 if i == 2 else 10), base + (3 if i == count - 1 else 1),
                        volume=2, final=True)
        rows.append((bar, at + 60_000))
    return rows


class CandleTests(unittest.TestCase):
    def refused(self, rows, error=ResearchError, **options):
        with self.assertRaises(error) as caught:
            aggregate(rows, **(FIVE | options))
        self.assertIs(type(caught.exception), error)

    def refused_both_ways(self, rows, error=ResearchError):
        for order in (rows, rows[::-1]):
            self.refused(order, error)

    def test_adjacent_intervals_across_utc_midnight_and_gaps(self):
        midnight = utc("2024-03-01 00:00")
        for frame, count in (("5m", 5), ("15m", 15), ("30m", 30), ("1h", 60),
                             ("4h", 240), ("1d", 1440)):
            with self.subTest(frame=frame):
                before, after = midnight - count * 60_000, midnight + count * 60_000
                rows = interval(before, count) + interval(midnight, count, 200)
                left = Candle("BTC", "last", frame, before, midnight, midnight,
                              D(98), D(120), D(80), D(103), D(2 * count))
                right = Candle("BTC", "last", frame, midnight, after, after,
                               D(198), D(220), D(180), D(203), D(2 * count))
                shuffled = rows.copy()
                Random(119).shuffle(shuffled)
                for order in (rows, rows[::-1], shuffled):
                    original = order.copy()
                    self.assertEqual(aggregate(order, **SERIES, timeframe=frame), (left, right))
                    self.assertEqual(order, original)
                delayed = rows[1:] + [(rows[0][0], after + 1)]
                self.assertEqual(aggregate(delayed, **SERIES, timeframe=frame),
                                 (replace(left, available_at=after + 1), right))
                for gap in (0, count // 2, count - 1, count, count + count // 2, 2 * count - 1):
                    with self.subTest(gap=gap):
                        incomplete = rows[:gap] + rows[gap + 1:]
                        self.assertEqual(aggregate(incomplete, **SERIES, timeframe=frame),
                                         (right if gap < count else left,))

    def test_series_frozen_result_and_independent_calls(self):
        args = dict(contract="other", basis="mark", timeframe="5m")
        rows = [(replace(b, contract="other", basis="mark"), t) for b, t in interval()]
        result = aggregate(rows, **args)
        self.assertEqual(result, (replace(EXPECTED, **args),))
        with self.assertRaises(FrozenInstanceError):
            result[0].available_at = 0
        self.assertEqual(aggregate([], **args), ())
        self.assertEqual(aggregate(tuple(interval()), **FIVE), (EXPECTED,))

    def test_exact_prices_and_volume_in_hostile_context(self):
        opening = D("98.12345678901234567890123456789012")
        high = D("120.0000000000000000000000000000001")
        low = D("79.99999999999999999999999999999999")
        close = D("103.9876543210987654321098765432109")
        volumes = ("9876543210987654321.123456789012345", "1e-18", 0, 0, 0)
        total = D("9876543210987654321.123456789012345001")
        for first, last, amounts, volume in (
            (dict(low=low), dict(high=high), volumes, total),
            (dict(high=high), dict(low=low), volumes, total),
            (dict(low=low), dict(high=high), (0,) * 5, D(0)),
        ):
            with self.subTest(first=first, volume=volume):
                rows = [(replace(b, volume=v), t) for (b, t), v in zip(interval(), amounts)]
                rows[0] = (replace(rows[0][0], open=opening, **first), 60_000)
                rows[4] = (replace(rows[4][0], close=close, **last), 300_000)
                expected = (replace(EXPECTED, open=opening, high=high, low=low,
                                    close=close, volume=volume),)
                self.assertEqual(aggregate(rows, **FIVE), expected)
                with localcontext() as context:
                    context.prec, context.Emin, context.Emax = 2, -2, 2
                    context.rounding = ROUND_UP
                    context.traps[Inexact] = context.traps[Rounded] = True
                    result = aggregate(rows, **FIVE)
                    self.assertEqual(result, expected)
                    self.assertIs(type(result[0].volume), D)
                    self.assertEqual(context.prec, 2)

    def test_missing_volume_at_each_position(self):
        expected = (replace(EXPECTED, volume=None),)
        missing = [(replace(bar, volume=None), at) for bar, at in interval()]
        self.assertEqual(aggregate(missing, **FIVE), expected)
        for index in range(5):
            with self.subTest(index=index):
                rows = interval()
                rows[index] = missing[index]
                self.assertEqual(aggregate(rows, **FIVE), expected)

    def test_forming_bars_do_not_complete_or_compete(self):
        rows = interval()
        forming = replace(rows[2][0], source_id="forming", final=False, low=1, high=999, volume=None)
        updates = [(forming, 120_001), (forming, 600_000)]
        self.assertEqual(aggregate(updates, **FIVE), ())
        self.assertEqual(aggregate(rows[:2] + updates + rows[3:], **FIVE), ())
        for order in (updates + rows, rows + updates):
            self.assertEqual(aggregate(order, **FIVE), (EXPECTED,))

    def test_duplicate_does_not_supply_a_missing_four_hour_minute(self):
        rows = interval(count=240)
        duplicate = (replace(rows[0][0], source_id="copy"), 20_000_000)
        expected = replace(EXPECTED, timeframe="4h", end=14_400_000,
                           available_at=14_400_000, volume=D(480))
        for order in (rows[:-1] + [duplicate], [duplicate] + rows[:-1]):
            self.assertEqual(aggregate(order, **SERIES, timeframe="4h"), ())
            self.assertEqual(aggregate(order + rows[-1:], **SERIES, timeframe="4h"), (expected,))

    def test_last_required_arrival_and_redelivery_at_1216(self):
        start, end = utc("2024-03-01 12:10"), utc("2024-03-01 12:15")
        late, again = utc("2024-03-01 12:15:08"), utc("2024-03-01 12:16")
        expected = replace(EXPECTED, start=start, end=end, available_at=late)
        for index in (0, 2, 4):
            rows = interval(start)
            bar, _ = rows[index]
            rows[index] = (bar, late)
            self.assertEqual(aggregate(rows, **FIVE), (expected,))
            for source in (bar.source_id, "other"):
                with self.subTest(index=index, source=source):
                    duplicate = (replace(bar, source_id=source), again)
                    for order in (rows + [duplicate], [duplicate] + rows):
                        self.assertEqual(aggregate(order, **FIVE), (expected,))

    def test_early_final_is_refused_even_with_a_valid_delivery(self):
        rows = interval()
        self.assertEqual(aggregate(rows, **FIVE), (EXPECTED,))
        bar, end = rows[2]
        for source in (bar.source_id, "other"):
            early = (replace(bar, source_id=source), end - 1)
            self.refused([early])
            self.refused_both_ways(rows + [early])

    def test_later_of_two_late_minutes_decides_availability(self):
        expected = (replace(EXPECTED, available_at=308_000),)
        for earlier, later in permutations(range(5), 2):
            with self.subTest(earlier=earlier, later=later):
                rows = interval()
                rows[earlier] = (rows[earlier][0], 305_000)
                rows[later] = (rows[later][0], 308_000)
                for order in (rows, rows[::-1]):
                    self.assertEqual(aggregate(order, **FIVE), expected)

    def test_source_id_reserves_content_even_for_forming_and_duplicate_bars(self):
        bar, _ = interval()[0]
        forming = replace(bar, final=False)
        for first, second in ((bar, replace(bar, start=60_000)), (bar, replace(bar, open=99)),
                              (forming, bar), (forming, replace(forming, high=111))):
            with self.subTest(first=first, second=second):
                self.refused_both_ways([(first, 120_000), (second, 120_000)], ConflictError)
        alias = replace(bar, source_id="alias")
        self.refused_both_ways(interval() + [(alias, 60_000), (replace(alias, final=False), 1)],
                               ConflictError)

    def test_competing_final_values_even_in_incomplete_intervals(self):
        rows = interval()
        bar, end = rows[0]
        for field, value in (("open", 99), ("high", 111), ("low", 89), ("close", 102),
                             ("volume", 1), ("volume", None), ("volume", 0)):
            with self.subTest(field=field, value=value):
                first = replace(bar, volume=None) if value == 0 else bar
                second = replace(first, source_id="other", **{field: value})
                pair = [(first, end), (second, end)]
                self.refused_both_ways(pair, ConflictError)
                self.refused_both_ways(pair + rows[1:], ConflictError)

    def test_wrong_series_also_for_forming_bars(self):
        rows = interval()
        for change in (dict(contract="other"), dict(basis="mark")):
            for source, final in (("other", True), ("other", False), (rows[0][0].source_id, True)):
                bad = replace(rows[0][0], source_id=source, final=final, **change)
                self.refused_both_ways(rows + [(bad, 60_000)])

    def test_invalid_series_or_timeframe_even_with_no_minutes(self):
        class Text(str):
            pass

        for field in FIVE:
            for bad in ("", " \t", None, [], True, 5, 5.0, Text(FIVE[field])):
                with self.subTest(field=field, bad=bad):
                    self.refused((), **{field: bad})
        for bad in ("1m", "60m", "5M", "5m ", "1w"):
            self.refused((), timeframe=bad)

    def test_containers_that_change_a_delivery_after_validation(self):
        class ChangingPair(tuple):
            reads = 0

            def __iter__(self):
                self.reads += 1
                return iter((self[0], self[1] if self.reads == 1 else 240_000))

        class RewritingSequence(UserList):
            def __iter__(self):
                yield from self.data
                object.__setattr__(self.data[0][0], "high", D(999))

        for step in (1, -1):
            rows = interval()
            rows[-1] = (rows[-1][0], 308_000)
            with self.subTest(step=step, change="time"):
                self.refused((rows[:-1] + [ChangingPair(rows[-1])])[::step])
            with self.subTest(step=step, change="high"):
                self.refused(RewritingSequence(rows[::step]))

    def test_malformed_sequences_pairs_bars_and_times(self):
        class BrokenSequence(list):
            def __iter__(self):
                raise ValueError("broken sequence")

        class ShortPair(tuple):
            def __iter__(self):
                return iter(self[:1])

        class ListSubclass(list):
            pass

        class TupleSubclass(tuple):
            pass

        class Bar(MinuteBar):
            pass

        class Time(int):
            pass

        rows = interval()
        bar, end = rows[0]
        for bad in (None, 0, False, "", b"", bytearray(), {}, set(), iter(rows),
                    (row for row in rows), memoryview(b"1234").cast("B", (2, 2)),
                    BrokenSequence(), UserList(rows), ListSubclass(rows), TupleSubclass(rows)):
            with self.subTest(sequence=type(bad)):
                self.refused(bad)
        self.refused_both_ways(rows + [(object.__new__(MinuteBar), end)])
        for bad in (None, 1, bar, (), (bar,), (bar, end, 0), [bar, end], "ab", {},
                    ShortPair((bar, end)), TupleSubclass((bar, end)),
                    (None, end), (object(), end), (Bar(**vars(bar)), end), (end, bar)):
            with self.subTest(pair=bad):
                self.refused_both_ways(rows + [bad])
        for bad in (True, False, float(end), Time(end), D(end), "60000", None, []):
            for final in (True, False):
                with self.subTest(time=bad, final=final):
                    invalid = (replace(bar, source_id="bad", final=final), bad)
                    self.refused_both_ways(rows + [invalid])

    def test_malformed_minute_cannot_complete_an_interval(self):
        rows = interval()
        for field, value in (("start", 1), ("start", False), ("start", 0.0),
                             ("source_id", []), ("final", 1), ("high", None),
                             ("close", D("NaN")), ("open", D(111)), ("low", D(0)), ("volume", "2"),
                             ("volume", D(-10)), ("volume", D("1e19")), ("volume", D("1e-19")),
                             ("volume", D("1." + "1" * 34)), ("volume", D("1e1000000"))):
            with self.subTest(field=field, value=value):
                malformed = replace(rows[0][0])
                object.__setattr__(malformed, field, value)
                self.refused_both_ways([(malformed, 60_001)] + rows[1:])

    def test_volume_cannot_turn_another_bar_final(self):
        class ChangingVolume(int):
            @property
            def __class__(self):
                object.__setattr__(self.target, "final", True)
                return int

        for late_copy, at in ((True, 300_000), (False, 300_000), (False, 299_999)):
            for step in (1, -1):
                with self.subTest(late_copy=late_copy, at=at, step=step):
                    rows = interval()
                    last, _ = rows.pop()
                    forming = replace(last, source_id="forming", final=False)
                    original = replace(forming)
                    volume = ChangingVolume(2)
                    volume.target = forming
                    object.__setattr__(rows[0][0], "volume", volume)
                    rows.append((forming, at))
                    if late_copy:
                        rows.append((last, 308_000))
                    self.refused(rows[::step])
                    self.assertEqual(forming, original)

    def test_instance_metadata_cannot_hide_volume_or_final(self):
        fields = MinuteBar.__dataclass_fields__
        no_volume = {k: v for k, v in fields.items() if k != "volume"}
        no_final = {k: v for k, v in fields.items() if k != "final"}
        for hidden, metadata in (("volume", no_volume), ("final", no_final), ("all", {})):
            with self.subTest(hidden=hidden):
                rows = interval()
                object.__setattr__(rows[0][0], "__dataclass_fields__", metadata)
                self.assertEqual(aggregate(rows, **FIVE), (EXPECTED,))

        rows = interval()
        bar, end = rows[0]
        other = replace(bar, source_id="other", volume=3)
        for item in (bar, other):
            object.__setattr__(item, "__dataclass_fields__", no_volume)
        with self.subTest(hidden="competing volume"):
            self.refused_both_ways(rows + [(other, end)], ConflictError)
        with self.subTest(hidden="negative volume"):
            object.__setattr__(bar, "volume", D(-1))
            self.refused_both_ways(rows)
        with self.subTest(hidden="early final"):
            rows = interval()
            last, end = rows.pop()
            object.__setattr__(last, "__dataclass_fields__", no_final)
            self.refused_both_ways(rows + [(last, end - 1)])

    def test_invalid_field_types_do_not_invoke_class_properties(self):
        class Broken:
            @property
            def __class__(self):
                raise RuntimeError("unexpected class access")

        dead = weakref.proxy(Broken())
        for field in ("volume", "high"):
            for value in (dead, Broken()):
                with self.subTest(field=field, kind=type(value)):
                    rows = interval()
                    object.__setattr__(rows[0][0], field, value)
                    self.refused_both_ways(rows)
