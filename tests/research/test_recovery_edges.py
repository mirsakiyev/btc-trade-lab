"""Evidence arriving before a repair closes, and independent causes of uncertainty."""

from dataclasses import replace
from decimal import Decimal as D

from btclab.research import Backfill, ConflictError, GapEnd, GapStart, Settlement
from .fixtures import C, M, STOP, ReplayCase, bar, gap, opened, quote, repair, rows, trade


QUIET = (100, 101, 99, 100)
SIDES = (
    (False, STOP, 98, "bid", "97.90", ".009895", "9999.780105"),
    (True, (100, 102, 99, 101), 102, "ask", "102.10", ".010105", "9999.779895"),
)


def batches(hit, earlier):
    crossing = bar(2*M, hit, "crossing")
    narrow = Backfill("narrow", C, 3*M, (crossing,))
    wide = Backfill("wide", C, 3*M, (crossing, bar(M, earlier, "earlier")))
    return narrow, wide


class SameInstantBatches(ReplayCase):
    def test_unsupported_earlier_touch_vetoes_exit_in_both_orders(self):
        for short, hit, *_ in SIDES:
            narrow, wide = batches(hit, hit)
            for first, second in ((narrow, wide), (wide, narrow)):
                with self.subTest(short=short, first=first.source_id):
                    r = opened(short)
                    gap(r, 2*M, 3*M)
                    r.process(first)
                    r.process(second)
                    self.check_open(r, "RECOVERING", short)
                    r.advance(3*M)
                    self.check_open(r, "UNRESOLVED", short)
                    reason, = rows(r, "UNRESOLVED")
                    self.assertEqual((reason.data["reason"], reason.data["interval"]),
                                     ("OVERLAP", (M, 2*M)))
                    self.assertEqual(rows(r, "TRIGGER"), [])

    def test_quiet_extension_adds_evidence_once_then_only_duplicates(self):
        for short, hit, _, _, price, fees, cash in SIDES:
            narrow, wide = batches(hit, QUIET)
            for first, second in ((narrow, wide), (wide, narrow)):
                with self.subTest(short=short, first=first.source_id):
                    r = opened(short)
                    gap(r, 2*M, 3*M)
                    self.assertEqual(r.process(first), "accepted")
                    if second is narrow:
                        self.duplicate(r, narrow)
                    else:
                        self.assertEqual(r.process(wide), "accepted")
                    self.duplicate(r, wide)
                    self.duplicate(r, replace(narrow, source_id="subset"))
                    r.conclude(3*M)
                    self.check_exit(r, short, "STOP", price, fees, cash, minute=2*M, at=3*M)
                    repaired, = rows(r, "REPAIRED")
                    self.assertEqual(repaired.data["bar_ids"], ("earlier", "crossing"))

    def test_bad_extension_preserves_first_outcome_and_late_minutes_do_not_reopen_it(self):
        for short, hit, _, _, price, fees, cash in SIDES:
            with self.subTest(short=short):
                r = opened(short)
                gap(r, 2*M, 3*M)
                narrow, wide = batches(hit, hit)
                r.process(narrow)
                bad = replace(wide, bars=(replace(wide.bars[0], close=100), wide.bars[1]))
                self.refuse(r, lambda: r.process(bad), lambda: self.duplicate(r, narrow), ConflictError)
                r.advance(3*M)
                self.check_exit(r, short, "STOP", price, fees, cash, minute=2*M, at=3*M)
                self.duplicate(r, replace(wide, discovered_at=4*M))

    def test_interleaved_trade_and_funding_use_combined_evidence(self):
        for short, hit, stop, side, price, fees, _ in SIDES:
            narrow, wide = batches(QUIET, hit)
            for first, second in ((narrow, wide), (wide, narrow)):
                with self.subTest(short=short, first=first.source_id):
                    r = opened(short)
                    gap(r, 2*M, 3*M)
                    r.process(first)
                    r.process(trade(3*M, stop, M+1))
                    r.process(Settlement("due", C, 2*M, 3*M, "-.02"))
                    r.process(second)
                    r.process(quote(3*M, price, side, name="exit"))
                    r.advance(3*M+200)
                    self.assertEqual(rows(r, "REPAIRED")[0].data["bar_ids"], ("earlier", "crossing"))
                    self.assertEqual(r.account.funding, D("-.02"))
                    self.check_exit(r, short, "STOP", price, fees,
                                    "9999.759895" if short else "9999.760105",
                                    minute=None, at=3*M+200)

    def test_repair_precedes_same_instant_pre_gap_settlement(self):
        for short, hit, *_ in SIDES:
            narrow, wide = batches(hit, hit)
            for first, second in ((narrow, wide), (wide, narrow)):
                with self.subTest(short=short, first=first.source_id):
                    r = opened(short)
                    gap(r, 2*M, 3*M)
                    r.process(first)
                    r.process(Settlement("late", C, M+1, 3*M, 1))
                    r.process(second)
                    r.advance(3*M)
                    self.check_open(r, "UNRESOLVED", short)
                    self.assertEqual(rows(r, "EXCLUDED")[0].data["reason"], "UNRESOLVED")

    def test_rejected_extension_leaves_first_pending_and_ids_free(self):
        for short, hit, _, _, price, fees, cash in SIDES:
            narrow, wide = batches(hit, QUIET)
            crossing, earlier = wide.bars
            for bad, error in (
                ((replace(crossing, close=100), earlier), ConflictError),
                ((crossing, replace(earlier, final=False)), ValueError),
                ((crossing, bar(0, QUIET, "hole")), ValueError),
                ((bar(0, QUIET, "disjoint"),), ValueError),
                ((crossing, replace(earlier, high=100)), ValueError),
            ):
                with self.subTest(short=short, bad=bad):
                    r = opened(short)
                    gap(r, 2*M, 3*M)
                    r.process(narrow)
                    r.process(trade(3*M, 101, M))
                    self.refuse(r, lambda: r.process(replace(wide, bars=bad)),
                                lambda: self.assertEqual(r.process(wide), "accepted"), error)
                    self.check_open(r, "RECOVERING", short)
                    r.advance(3*M)
                    self.check_exit(r, short, "STOP", price, fees, cash, minute=2*M, at=3*M)

    def test_extensions_on_both_ends_and_second_gap(self):
        for short, hit, *_ in SIDES:
            for interrupted in (False, True):
                with self.subTest(short=short, interrupted=interrupted):
                    r = opened(short)
                    gap(r, 2*M, 3*M)
                    crossing = bar(2*M, hit, "hit")
                    r.process(Backfill("after", C, 4*M, (crossing, bar(3*M, QUIET, "right"))))
                    r.process(Backfill("before", C, 4*M, (bar(M, QUIET, "left"), crossing)))
                    if interrupted:
                        r.process(GapStart("second", C, 4*M))
                    r.advance(4*M)
                    if interrupted:
                        self.check_open(r, "UNRESOLVED", short)
                        self.assertEqual(rows(r, "UNRESOLVED")[0].data["reason"], "SECOND_GAP")
                    else:
                        self.assertEqual(rows(r, "REPAIRED")[0].data["bar_ids"], ("left", "hit", "right"))
                        self.assertEqual(len(rows(r, "FILL")), 2)


class RecoveryUncertainty(ReplayCase):
    def test_tie_is_immediate_and_prevents_funding_on_every_path(self):
        for short, hit, stop, side, price, _, cash in SIDES:
            for closed in (False, True):
                for path in ("conclude", "quiet", "stop", "second"):
                    with self.subTest(short=short, closed=closed, path=path):
                        r = opened(short)
                        if closed:
                            r.process(trade(300, stop, name="trigger"))
                            r.process(quote(500, price, side, name="exit"))
                        r.process(GapStart("lost", C, M))
                        r.process(trade(M+1, stop, 220))
                        at_receipt = r.status, [(t.time, t.data["reason"], t.data["uncertain_from"])
                                                for t in rows(r, "UNRESOLVED")]
                        r.process(Settlement("late", C, 221, M+2, 1))
                        if path in ("quiet", "stop"):
                            r.process(GapEnd("back", C, 2*M))
                            repair(r, bar(prices=QUIET if path == "quiet" else hit))
                        elif path == "second":
                            r.process(GapStart("second", C, 2*M))
                        else:
                            r.conclude(2*M)
                        self.assertEqual((r.status, r.account.funding), ("UNRESOLVED", 1 if closed else 0))
                        self.assertEqual(r.cash, D(cash) + 1 if closed else D("9999.995"))
                        self.assertEqual(at_receipt, ("UNRESOLVED", [(M+1, "ENTRY_TIE", 220)]))
                        self.assertEqual(len(r.account.events), 3 if closed else 1)
                        self.assertEqual([t.time for t in rows(r, "UNRESOLVED")
                                          if t.data["reason"] == "ENTRY_TIE"], [M+1])
                        self.assertEqual(rows(r, "UNRESOLVED")[-1].data["uncertain_from"], 220)

    def test_tie_during_pending_batch_releases_prior_deferred_funding_once(self):
        for short, hit, stop, *_ in SIDES:
            with self.subTest(short=short):
                r = opened(short)
                r.process(GapStart("lost", C, M))
                r.process(Settlement("unknown", C, M, M, 2))
                r.process(GapEnd("back", C, 2*M))
                self.assertEqual(len(rows(r, "DEFERRED")), 1)
                r.process(Backfill("repair", C, 2*M, [bar(prices=hit)]))
                r.process(Settlement("late", C, 221, 2*M, 1))
                r.process(trade(2*M, stop, 220))
                self.check_open(r, "UNRESOLVED", short)
                r.advance(2*M)
                self.check_open(r, "UNRESOLVED", short)
                self.assertCountEqual([t.data["source_id"] for t in rows(r, "EXCLUDED")],
                                      ["unknown", "late"])

    def test_pending_and_unrepaired_gap(self):
        for short, _, stop, *_ in SIDES:
            with self.subTest(short=short):
                r = opened(short)
                r.process(trade(300, stop))
                pending = r.pending_exit
                r.process(GapStart("lost", C, 500))
                r.conclude(700)
                self.assertEqual([(t.data["reason"], t.data["interval"]) for t in rows(r, "UNRESOLVED")],
                                 [("PENDING_EXIT", (500, 501)), ("UNREPAIRED", (500, 700))])
                self.check_open(r, "UNRESOLVED", short)
                self.assertEqual(r.pending_exit, pending)

    def test_pending_and_second_gap(self):
        for short, _, stop, *_ in SIDES:
            with self.subTest(short=short):
                r = opened(short)
                gap(r)
                repair(r, bar(prices=QUIET))
                r.process(trade(2*M+1, stop))
                r.process(GapStart("second", C, 2*M+201))
                reasons = rows(r, "UNRESOLVED")
                self.assertCountEqual([t.data["reason"] for t in reasons], ["SECOND_GAP", "PENDING_EXIT"])
                self.assertEqual({t.data["uncertain_from"] for t in reasons}, {2*M+201})
                r.conclude(2*M+301)
                last = rows(r, "UNRESOLVED")[-1].data
                self.assertEqual((last["reason"], last["interval"]),
                                 ("UNREPAIRED", (2*M+201, 2*M+301)))
                self.check_open(r, "UNRESOLVED", short)

    def test_kept_touch_and_ambiguous_minute(self):
        for short, _, stop, *_ in SIDES:
            with self.subTest(short=short):
                r = opened(short)
                gap(r)
                r.process(trade(2*M, stop, M-1))
                repair(r, bar(prices=(100, 105, 95, 101)))
                self.assertCountEqual([t.data["reason"] for t in rows(r, "UNRESOLVED")],
                                      ["EARLIER_TRADE", "BOTH"])
                self.check_open(r, "UNRESOLVED", short)
