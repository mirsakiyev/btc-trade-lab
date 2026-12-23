"""Funding and uncertainty when the first repair closes."""

from itertools import permutations

from btclab.ledger import Funding
from btclab.research import Backfill, ConflictError, GapEnd, GapStart, Settlement
from .fixtures import C, M, ReplayCase, bar, gap, opened, rows, snapshot, trade


QUIET = (100, 101, 99, 100)
BOTH = (100, 104, 96, 100)
SIDES = (
    (False, 98, 104, (100, 101, 98, 99)),
    (True, 102, 96, (100, 102, 99, 101)),
)


def batch(at, first, *prices):
    return Backfill("batch", C, at, tuple(bar(first + i*M, p, f"bar{i}") for i, p in enumerate(prices)))


def reasons(r):
    return [t.data["reason"] for t in rows(r, "UNRESOLVED")]


class PendingEvidence(ReplayCase):
    def test_trigger_supports_its_minute_for_all_delivery_times(self):
        for short, stop, _, hit in SIDES:
            for delivery in (299999, 300000, 300001):
                with self.subTest(short=short, delivery=delivery):
                    r = opened(short)
                    r.process(trade(179900, stop))
                    pending = r.pending_exit
                    gap(r, 180000, 240000)
                    credit = Settlement("credit", C, 179950, delivery, 1)
                    repair = batch(300000, 120000, hit, QUIET)
                    for record in ((credit, repair) if delivery < 300000 else (repair, credit)):
                        r.process(record)
                    r.advance(300001)
                    self.duplicate(r, credit)
                    self.check_open(r, "UNRESOLVED", short, "10000.995")
                    self.assertEqual(r.account.events[1:], (Funding("r:funding:credit", 1),))
                    self.assertEqual(reasons(r), ["PENDING_EXIT"])
                    self.assertEqual(r.pending_exit, pending)
                    self.assertEqual(rows(r, "TRIGGER"), [pending])
                    self.assertEqual((pending.time, pending.data["eligible_at"]), (179900, 180100))

    def test_event_minute_and_level_support_while_pending(self):
        for short, stop, target, _ in SIDES:
            for when in (179901, 250000, 300000, 300001):
                with self.subTest(short=short, when=when):
                    r = opened(short)
                    r.process(trade(179900, stop, M+1))
                    pending = r.pending_exit
                    other = trade(when, target, M+2, "other")
                    if when < 180000:
                        r.process(other)
                    gap(r, 3*M, 4*M)
                    if 180000 <= when < 300000:
                        r.process(other)
                    r.process(batch(5*M, M, BOTH, QUIET, QUIET))
                    r.process(Settlement("credit", C, 179950, 5*M, 1))
                    if when >= 300000:
                        r.process(other)
                    r.advance(300001)
                    # The record that closes discovery cannot support the prior instant.
                    late = when == 300001
                    self.check_open(r, "UNRESOLVED", short, "9999.995" if late else "10000.995")
                    self.assertEqual(reasons(r), ["PENDING_EXIT", "OVERLAP"] if late else ["PENDING_EXIT"])
                    self.assertEqual(rows(r, "TRIGGER"), [pending])
                    self.assertEqual(r.pending_exit, pending)

    def test_overlap_applies_before_receipt_and_only_to_unsupported_levels(self):
        for short, stop, _, hit in SIDES:
            for receipt, event, first, second, unsupported in (
                (179900, 179900, hit, hit, M),       # earlier unsupported minute
                (179900, 179900, QUIET, BOTH, 2*M),  # missing target in trigger minute
                (179900, M+1, hit, hit, 2*M),        # trigger was received late
                (120000, M+1, hit, BOTH, None),      # exactly at receipt
                (119999, M+1, hit, BOTH, None),      # after receipt
            ):
                with self.subTest(short=short, receipt=receipt, event=event, unsupported=unsupported):
                    r = opened(short)
                    r.process(trade(receipt, stop, event))
                    pending = r.pending_exit
                    gap(r, 3*M, 4*M)
                    r.process(batch(5*M, M, first, second, QUIET))
                    r.process(Settlement("late", C, 179950, 5*M, 1))
                    r.advance(5*M)
                    self.check_open(r, "UNRESOLVED", short, "9999.995" if unsupported else "10000.995")
                    issues = rows(r, "UNRESOLVED")
                    self.assertEqual(reasons(r), ["PENDING_EXIT", "OVERLAP"] if unsupported else ["PENDING_EXIT"])
                    if unsupported:
                        self.assertEqual(issues[-1].data["interval"], (unsupported, unsupported+M))
                    self.assertEqual(rows(r, "TRIGGER"), [pending])
                    self.assertEqual(r.pending_exit, pending)


class DiscoveryOrder(ReplayCase):
    def test_quiet_repair_with_second_gap_all_orders(self):
        for short, stop, _, hit in SIDES:
            records = (GapStart("second", C, 300000), trade(300000, stop, 179910),
                       batch(300000, 120000, hit, QUIET),
                       Settlement("before", C, 179950, 300000, 1),
                       Settlement("inside", C, 180050, 300000, 2))
            for order in permutations(records):
                with self.subTest(short=short, order=[x.source_id for x in order]):
                    r = opened(short)
                    gap(r, 180000, 240000)
                    for record in order:
                        r.process(record)
                    r.advance(300000)
                    self.check_open(r, "UNRESOLVED", short, "10002.995")
                    self.assertEqual(r.account.funding, 3)
                    self.assertCountEqual(reasons(r), ["SECOND_GAP", "PENDING_EXIT"])
                    self.assertEqual({t.data["uncertain_from"] for t in rows(r, "UNRESOLVED")}, {300000})
                    self.assertEqual(rows(r, "TRIGGER"), [r.pending_exit])
                    self.assertEqual(r.pending_exit.time, 300000)
                    self.assertEqual(dict(r.pending_exit.data), dict(reason="STOP", trade_id="trade",
                                     event_time=179910, order_id="r:exit", eligible_at=300200))

    def test_second_gap_with_crossing_or_ambiguity_all_orders(self):
        for short, _, _, hit in SIDES:
            for last, expected in ((hit, ["SECOND_GAP"]), (BOTH, ["BOTH", "SECOND_GAP"])):
                records = (GapStart("second", C, 360000), trade(360000, 100, 180010),
                           batch(360000, 180000, QUIET, last),
                           Settlement("early", C, 180050, 360000, 2),
                           Settlement("late", C, 240050, 360000, 4))
                for order in permutations(records):
                    with self.subTest(short=short, last=last, order=[x.source_id for x in order]):
                        r = opened(short)
                        gap(r, 180000, 300000)
                        for record in order:
                            r.process(record)
                        r.advance(360000)
                        self.check_open(r, "UNRESOLVED", short, "10001.995")
                        self.assertEqual(r.account.events[1:], (Funding("r:funding:early", 2),))
                        self.assertCountEqual(reasons(r), expected)
                        self.assertEqual(rows(r, "UNRESOLVED")[-1].data["uncertain_from"], 240000)
                        self.assertIsNone(r.pending_exit)
                        self.assertEqual(rows(r, "TRIGGER"), [])

    def test_second_gap_waits_for_close_and_later_repair_cannot_relax_it(self):
        for short, *_ in SIDES:
            for same_instant in (False, True):
                with self.subTest(short=short, same_instant=same_instant):
                    r = opened(short)
                    gap(r, 3*M, 4*M)
                    r.process(Settlement("deferred", C, 180000, 4*M, 2))
                    r.process(GapStart("second", C, 5*M))
                    self.check_open(r, "RECOVERING", short)
                    self.assertEqual(reasons(r), [])
                    self.assertEqual(rows(r, "EXCLUDED"), [])
                    r.process(batch(5*M if same_instant else 5*M+1, 3*M, QUIET))
                    r.process(Settlement("before-second", C, 299999, 5*M+1, 1))
                    r.process(Settlement("at-second", C, 300000, 5*M+1, 4))
                    r.advance(5*M+1)
                    self.check_open(r, "UNRESOLVED", short, "10002.995" if same_instant else "9999.995")
                    self.assertEqual(reasons(r), ["SECOND_GAP"])
                    issue, = rows(r, "UNRESOLVED")
                    self.assertEqual((issue.time, issue.data["uncertain_from"]),
                                     (300000, 300000 if same_instant else 180000))
                    self.assertIsNone(r.pending_exit)

    def test_unresolved_recovery_still_validates_every_trade(self):
        for short, stop, *_ in SIDES:
            for cause in ("PENDING_EXIT", "SECOND_GAP", "ENTRY_TIE"):
                with self.subTest(short=short, cause=cause):
                    r = opened(short)
                    if cause == "PENDING_EXIT":
                        r.process(trade(179900, stop))
                    gap(r, 3*M, 4*M)
                    if cause == "SECOND_GAP":
                        r.process(GapStart("second", C, 4*M+1))
                    if cause == "ENTRY_TIE":
                        r.process(trade(4*M+1, stop, 220))
                    r.process(trade(4*M+2, "101.5", 3*M, "outside"))
                    self.check_open(r, "UNRESOLVED", short)
                    bad = batch(5*M, 3*M, QUIET)
                    good = batch(5*M, 3*M, (100, "101.5", 99, 100))
                    self.refuse(r, lambda: r.process(bad), lambda: self.assertEqual(r.process(good), "accepted"))
                    r.advance(5*M)
                    self.assertEqual(reasons(r), [cause])
                    self.check_open(r, "UNRESOLVED", short)

    def test_repeated_reports_are_no_ops_even_after_clock_moves(self):
        for short, *_ in SIDES:
            with self.subTest(short=short):
                r = opened(short)
                r.process(GapStart("lost", C, 3*M))
                self.duplicate(r, GapStart("alias", C, 3*M))
                r.process(GapEnd("back", C, 4*M))
                self.duplicate(r, GapEnd("alias-end", C, 4*M))
                r.process(batch(5*M, 3*M, QUIET))
                r.advance(5*M)
                self.duplicate(r, GapStart("old", C, 3*M))
                self.duplicate(r, GapEnd("old-end", C, 4*M))
                self.refuse(r, lambda: r.process(GapStart("back", C, 3*M)),
                            lambda: self.duplicate(r, GapEnd("back", C, 4*M)), ConflictError)
                self.check_open(r, short=short)
                r.process(GapStart("again", C, 6*M))
                self.duplicate(r, GapStart("alias-again", C, 6*M))
                r.advance(6*M)
                self.duplicate(r, GapStart("again-late", C, 6*M))
                self.assertEqual(reasons(r), ["SECOND_GAP"])
                self.check_open(r, "UNRESOLVED", short)

    def test_contradicted_batch_and_second_gap_all_orders(self):
        for short, _, _, hit in SIDES:
            repair = batch(6*M, 3*M, QUIET, hit)
            outside = trade(6*M, "98.5" if short else "101.5", 4*M)
            records = (GapStart("second", C, 6*M), outside, repair,
                       Settlement("before", C, 179950, 6*M, 1), Settlement("inside", C, 180000, 6*M, 2))
            for order in permutations(records):
                with self.subTest(short=short, order=[x.source_id for x in order]):
                    r = opened(short)
                    gap(r, 3*M, 5*M)
                    refused = order.index(outside) < order.index(repair)
                    for record in order:
                        if record is repair and refused:
                            before = snapshot(r)
                            with self.assertRaises(ValueError):
                                r.process(record)
                            self.assertEqual(snapshot(r), before)
                        else:
                            r.process(record)
                    r.advance(6*M)
                    self.check_open(r, "UNRESOLVED", short, "10000.995")
                    self.assertEqual(r.account.events[1:], (Funding("r:funding:before", 1),))
                    self.assertIsNone(r.pending_exit)
                    self.assertCountEqual(reasons(r), ["SECOND_GAP"] if refused else
                                          ["TRADE_OUTSIDE_BAR", "SECOND_GAP"])
                    self.assertEqual(rows(r, "UNRESOLVED")[-1].data["uncertain_from"], 180000)
                    if refused:
                        corrected = batch(6*M+1, 3*M, QUIET, (100, 102, 98, 100))
                        self.assertEqual(r.process(corrected), "accepted")
                        r.advance(6*M+1)
                        self.check_open(r, "UNRESOLVED", short, "10000.995")

    def test_contradiction_overrides_earlier_and_later_batch_cutoffs(self):
        for short, _, _, hit in SIDES:
            for minute, extra in ((2*M, hit), (4*M, hit), (4*M, QUIET)):
                with self.subTest(short=short, minute=minute, extra=extra):
                    r = opened(short)
                    gap(r, 3*M, 5*M)
                    r.process(Settlement("inside", C, 180000, 5*M, 2))
                    r.process(batch(6*M, 2*M, extra, QUIET, BOTH))
                    price = ("98.5" if short else "101.5") if minute == 2*M else 105
                    r.process(trade(6*M, price, minute))
                    r.process(Settlement("before", C, 179999, 6*M, 1))
                    r.advance(6*M)
                    self.check_open(r, "UNRESOLVED", short, "10000.995")
                    expected = ["TRADE_OUTSIDE_BAR", "BOTH"]
                    if extra == hit:
                        expected.append("OVERLAP")
                    self.assertCountEqual(reasons(r), expected)
                    self.assertEqual({t.data["uncertain_from"] for t in rows(r, "UNRESOLVED")}, {180000})
                    self.assertEqual(rows(r, "TRIGGER"), [])
                    self.assertEqual(r.account.events[1:], (Funding("r:funding:before", 1),))

    def test_contradiction_after_completed_repair_keeps_its_own_minute(self):
        for short, *_ in SIDES:
            with self.subTest(short=short):
                r = opened(short)
                gap(r, 3*M, 5*M)
                r.process(batch(6*M, 3*M, QUIET, QUIET))
                r.advance(6*M)
                r.process(trade(6*M+1, "101.5", 4*M))
                r.process(Settlement("first", C, 180000, 6*M+1, 2))
                r.process(Settlement("later", C, 240000, 6*M+1, 4))
                r.advance(6*M+1)
                self.check_open(r, "UNRESOLVED", short, "10001.995")
                self.assertEqual(reasons(r), ["TRADE_OUTSIDE_BAR"])
                self.assertEqual(rows(r, "UNRESOLVED")[0].data["uncertain_from"], 240000)


class AllReasons(ReplayCase):
    def test_scan_until_first_independently_decisive_minute(self):
        for short, _, _, hit in SIDES:
            for start, end, prices, expected, cutoff in (
                (2*M, 3*M, (hit, BOTH), [("OVERLAP", (M, 2*M)), ("BOTH", (2*M, 3*M))], M),
                (3*M, 4*M, (hit, hit, QUIET), [("OVERLAP", (M, 2*M)), ("OVERLAP", (2*M, 3*M))], M),
                (M+1, 3*M, (hit, BOTH), [("PARTIAL", (M, 2*M)), ("BOTH", (2*M, 3*M))], M+1),
                (M, 2*M, (BOTH, hit), [("BOTH", (M, 2*M)), ("OVERLAP", (2*M, 3*M))], M),
                (2*M, 4*M, (hit, hit, BOTH), [("OVERLAP", (M, 2*M))], M),
                (M, 3*M, (hit, BOTH), [], None),
            ):
                with self.subTest(short=short, start=start, end=end, prices=prices):
                    r = opened(short)
                    gap(r, start, end)
                    r.process(batch(4*M, M, *prices))
                    r.advance(4*M)
                    issues = rows(r, "UNRESOLVED")
                    self.assertEqual([(t.data["reason"], t.data["interval"]) for t in issues], expected)
                    if expected:
                        self.check_open(r, "UNRESOLVED", short)
                        self.assertEqual(issues[-1].data["uncertain_from"], cutoff)
                        self.assertEqual(rows(r, "TRIGGER"), [])
                    elif short:
                        self.check_exit(r, True, "STOP", "102.10", ".010105", "9999.779895", at=4*M)
                    else:
                        self.check_exit(r, False, "STOP", "97.90", ".009895", "9999.780105", at=4*M)

    def test_earlier_trade_only_once_across_multiple_ambiguous_minutes(self):
        for short, stop, *_ in SIDES:
            with self.subTest(short=short):
                r = opened(short)
                gap(r, 2*M, 4*M)
                r.process(trade(4*M, stop, 2*M-1))
                r.process(batch(4*M, 2*M, BOTH, BOTH))
                r.advance(4*M)
                self.assertEqual([(t.data["reason"], t.data["interval"]) for t in rows(r, "UNRESOLVED")],
                                 [("EARLIER_TRADE", (2*M, 3*M)), ("BOTH", (2*M, 3*M)),
                                  ("BOTH", (3*M, 4*M))])
                self.check_open(r, "UNRESOLVED", short)

    def test_unusable_estimate_does_not_hide_exit_minute_funding_uncertainty(self):
        for short, _, _, hit in SIDES:
            with self.subTest(short=short):
                # The allowance puts the estimate at zero or beyond the ledger price range.
                r = opened(short, gap_allowance=9999999999999999999 if short else 98)
                gap(r)
                r.process(Settlement("tie", C, M, 2*M, 2))
                r.process(batch(2*M, M, hit))
                r.advance(2*M)
                self.check_open(r, "UNRESOLVED", short)
                self.assertCountEqual(reasons(r), ["PRICE", "FUNDING"])
