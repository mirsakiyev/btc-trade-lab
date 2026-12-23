"""Corrections for evidence, isolation and closing a discovery instant."""

from dataclasses import replace
from decimal import Decimal as D

from btclab.ledger import Funding
from btclab.research import (
    Backfill, ConflictError, GapEnd, GapStart, ResearchRun, Settlement, Signal,
)
from .fixtures import BASE, C, M, STOP, ReplayCase, bar, fresh, gap, opened, quote, rows, signal, trade

QUIET = (100, 101, 99, 100)
SIDES = (
    (False, STOP, 98, "bid", "97.90", ".009895", "9999.780105"),
    (True, (100, 102, 99, 101), 102, "ask", "102.10", ".010105", "9999.779895"),
)


def batch(prices=QUIET, at=2*M):
    return Backfill("batch", C, at, (bar(prices=prices),))


class Echo:
    def __ror__(self, other):
        return other


class Evidence(ReplayCase):
    def test_late_contradiction_without_touch_and_after_flat_repair(self):
        for short in (False, True):
            for flat in (False, True):
                with self.subTest(short=short, flat=flat):
                    r = fresh() if flat else opened(short)
                    gap(r)
                    r.process(batch())
                    r.advance(2*M)
                    r.process(trade(2*M+1, "98.5" if short else "101.5", M))
                    r.process(signal(short, 3*M, 2*M, "later"))
                    r.process(quote(3*M+210, side="bid" if short else "ask", name="new"))
                    r.advance(3*M+210)
                    self.assertEqual(r.status, "UNRESOLVED")
                    self.assertEqual(rows(r, "UNRESOLVED")[0].data["trade_id"], "trade")
                    if flat:
                        self.assertEqual((r.position, r.cash, r.account.events), (0, 10000, ()))
                    else:
                        self.check_open(r, "UNRESOLVED", short)

    def test_late_touch_within_bar_keeps_confirmed_exit(self):
        for short, prices, stop, _, price, fees, cash in SIDES:
            with self.subTest(short=short):
                r = opened(short)
                gap(r)
                r.process(batch(prices))
                r.advance(2*M)
                history = r.trace
                r.process(trade(2*M+1, stop, M))
                self.check_exit(r, short, "STOP", price, fees, cash)
                self.assertEqual(r.trace, history)
                saved = r.account.events
                r.process(trade(2*M+2, 103 if short else 97, 2*M-1, "outside"))
                self.assertEqual((r.status, r.account.events, r.cash), ("UNRESOLVED", saved, D(cash)))

    def test_forming_signal_reserves_only_its_identity(self):
        for short in (False, True):
            with self.subTest(short=short):
                r = fresh()
                forming = Signal("preview", C, bar(-M, name="partial", final=False), -1)
                self.refuse(r, lambda: r.process(replace(forming, bar=replace(forming.bar, basis="mark"))),
                            lambda: r.process(forming))
                self.refuse(r, lambda: r.process(quote(0, name="partial")),
                            lambda: self.duplicate(r, forming), ConflictError)
                r.process(signal(short))
                r.process(quote(side="bid" if short else "ask"))
                r.advance(220)
                self.check_open(r, short=short)

    def test_forming_bar_does_not_conflict_with_final_backfill(self):
        for short, prices, _, _, price, fees, cash in SIDES:
            with self.subTest(short=short):
                r = opened(short)
                r.process(GapStart("lost", C, M))
                r.process(Signal("preview", C, bar(name="partial", final=False), M+1))
                r.process(GapEnd("back", C, 2*M))
                r.process(batch(prices))
                r.advance(2*M)
                self.check_exit(r, short, "STOP", price, fees, cash)

    def test_trace_and_pending_views_cannot_reschedule_or_rewrite(self):
        for short, _, stop, side, price, fees, cash in SIDES:
            for view in ("trace", "pending_exit"):
                with self.subTest(short=short, view=view):
                    r = opened(short)
                    r.process(trade(300, stop))
                    trigger = r.trace[-1] if view == "trace" else r.pending_exit
                    (trigger.data | Echo())["eligible_at"] = 301
                    (trigger.data | Echo())["reason"] = "TARGET"
                    (r.trace[0].data | Echo())["interval"] = (7, 8)
                    object.__setattr__(r.protection, "stop", D(1))
                    r.process(quote(301, 101, side, name="too-soon"))
                    r.advance(301)
                    self.check_open(r, short=short)
                    self.assertEqual(r.trace[0].data["interval"], (-M, 0))
                    self.assertEqual(r.pending_exit.data["eligible_at"], 500)
                    self.assertEqual(rows(r, "TRIGGER")[0].data["reason"], "STOP")
                    r.process(quote(500, price, side, name="exit"))
                    r.advance(500)
                    self.check_exit(r, short, "STOP", price, fees, cash, minute=None, at=500)

    def test_nested_trace_values_are_isolated(self):
        r = opened()
        gap(r)
        r.process(batch())
        r.advance(2*M)
        repair = rows(r, "REPAIRED")[0]
        with self.assertRaises(TypeError):
            repair.data["bar_ids"][0] = "forged"
        leaked = repair.data | Echo()
        leaked["bar_ids"] += ("forged",)
        self.assertEqual(rows(r, "REPAIRED")[0].data["bar_ids"], ("bar",))

    def test_decision_levels(self):
        for short in (False, True):
            with self.subTest(short=short):
                decision = rows(opened(short), "DECISION")[0].data
                self.assertEqual((decision.get("stop"), decision.get("target")),
                                 (102, 96) if short else (98, 104))

    def test_quote_price_bases(self):
        for short, _, stop, side, price, _, _ in SIDES:
            with self.subTest(short=short):
                r = opened(short)
                r.process(trade(300, stop))
                r.process(quote(500, price, side, name="exit"))
                r.advance(500)
                self.assertEqual([f.data["basis"] for f in rows(r, "FILL")],
                                 ["bid", "ask"] if short else ["ask", "bid"])

    def test_exact_record_types(self):
        class Equal(type):
            def __eq__(cls, other):
                return True

        class Impostor(GapEnd, metaclass=Equal):
            pass

        r = fresh()
        r.process(GapStart("lost", C, M))
        self.refuse(r, lambda: r.process(Impostor("back", C, 2*M)),
                    lambda: r.process(GapEnd("back", C, 2*M)))
        self.assertEqual(r.clock, 2*M)

    def test_backfill_stores_the_same_sequence_it_validated(self):
        class Changing(list):
            def __iter__(self):
                result = iter(self[:])
                self[:] = [signal()]
                return result

        self.assertEqual(Backfill("b", C, 2*M, Changing([bar()])).bars, (bar(),))

    def test_explicit_positive_opening_balance(self):
        for amount in (0, "-.01"):
            with self.subTest(amount=amount):
                with self.assertRaises(ValueError):
                    ResearchRun("bad", BASE, amount)
                self.assertEqual(ResearchRun("ok", BASE, ".01").cash, D(".01"))


class FundingCutoff(ReplayCase):
    def test_same_instant_earlier_uncertainty_in_either_order(self):
        for times in ((220, 221), (221, 220)):
            with self.subTest(times=times):
                r = opened()
                for t in times:
                    r.process(Settlement(str(t), C, t, 300, "1"))
                r.advance(300)
                self.check_open(r, "UNRESOLVED", cash="10000.995")
                self.assertEqual(r.account.events[1:], (Funding("r:funding:221", 1),))
                self.assertEqual([t.data["source_id"] for t in rows(r, "EXCLUDED")], ["220"])

    def test_pre_gap_debit_posts_during_recovery_and_after_partial_touch(self):
        for short, prices, *_ in SIDES:
            for start in (M, M+10):
                with self.subTest(short=short, start=start):
                    r = opened(short)
                    r.process(GapStart("lost", C, start))
                    r.process(Settlement("before", C, start-5, M+20, "-.02"))
                    r.advance(M+20)
                    self.check_open(r, "RECOVERING", short, "9999.975")
                    self.assertEqual(rows(r, "DEFERRED"), [])
                    self.assertEqual(r.account.events[1], Funding("r:funding:before", "-.02"))
                    r.process(GapEnd("back", C, 2*M))
                    r.process(batch(prices if start > M else QUIET))
                    r.advance(2*M)
                    self.check_open(r, "UNRESOLVED" if start > M else "HEALTHY", short, "9999.975")

    def test_partial_minute_does_not_move_cutoff_before_gap(self):
        for short, prices, *_ in SIDES:
            with self.subTest(short=short):
                r = opened(short)
                gap(r, M+10)
                r.process(batch(prices))
                r.advance(2*M)
                r.process(Settlement("before", C, M+5, 2*M+1, "-.02"))
                r.process(Settlement("inside", C, M+10, 2*M+1, "5"))
                r.advance(2*M+1)
                self.check_open(r, "UNRESOLVED", short, "9999.975")

    def test_second_gap_after_confirmed_close_does_not_defer(self):
        for short, prices, *_ in SIDES:
            with self.subTest(short=short):
                r = opened(short)
                gap(r)
                r.process(batch(prices))
                r.process(GapStart("second", C, 3*M))
                r.process(Settlement("prior", C, M-1, 3*M, "-.02"))
                r.process(Settlement("after", C, 2*M, 3*M, "7"))
                r.advance(3*M)
                self.assertEqual((r.position, r.account.funding, rows(r, "DEFERRED")), (0, D("-.02"), []))
                self.assertEqual(r.cash, D("9999.759895" if short else "9999.760105"))
                self.assertEqual(rows(r, "EXCLUDED")[-1].data["reason"], "AFTER_EXIT")

    def test_unbooked_exit_does_not_exclude_as_after_exit(self):
        for short, prices, *_ in SIDES:
            for late in (False, True):
                with self.subTest(short=short, late=late):
                    r = opened(short)
                    gap(r)
                    r.process(Settlement("tie", C, M, 2*M, "1"))
                    if not late:
                        r.process(Settlement("after", C, 2*M, 2*M, "2"))
                    r.process(batch(prices))
                    r.advance(2*M)
                    if late:
                        r.process(Settlement("after", C, 2*M, 2*M+1, "2"))
                        r.advance(2*M+1)
                    self.check_open(r, "UNRESOLVED", short)
                    excluded = rows(r, "EXCLUDED")[-1].data
                    self.assertEqual((excluded["source_id"], excluded["reason"]), ("after", "UNRESOLVED"))

    def test_additional_reasons_preserve_earliest_cutoff(self):
        r = opened()
        gap(r)
        r.process(batch())
        r.advance(2*M)
        r.process(trade(2*M+1, 98, M, "outside"))
        r.process(GapStart("second", C, 3*M))
        r.process(Settlement("prior", C, M-1, 3*M, "-.02"))
        r.process(Settlement("unknown", C, M, 3*M, "7"))
        r.advance(3*M)
        self.check_open(r, "UNRESOLVED", cash="9999.975")
        self.assertIn("SECOND_GAP", [e.data["reason"] for e in rows(r, "UNRESOLVED")])
        r.process(trade(3*M+1, 98, 220, "earlier"))
        r.process(Settlement("now-unknown", C, 221, 3*M+1, "9"))
        r.advance(3*M+1)
        self.check_open(r, "UNRESOLVED", cash="9999.975")
        self.assertIn("ENTRY_TIE", [e.data["reason"] for e in rows(r, "UNRESOLVED")])

    def test_both_fill_ties_recorded_in_either_order(self):
        for times in ((220, 500), (500, 220)):
            with self.subTest(times=times):
                r = opened()
                r.process(trade(300, 98))
                r.process(quote(500, "97.90", "bid", name="exit"))
                for t in times:
                    r.process(Settlement(str(t), C, t, 600, "1"))
                r.advance(600)
                self.assertEqual({e.data["source_id"] for e in rows(r, "UNRESOLVED")}, {"220", "500"})
                self.assertEqual((r.cash, r.position, r.account.funding), (D("9999.780105"), 0, 0))


class DiscoveryInstant(ReplayCase):
    def test_kept_entry_tie_after_confirmed_close_survives_flat_repair(self):
        for short, _, stop, side, price, fees, cash in SIDES:
            with self.subTest(short=short):
                r = opened(short)
                r.process(trade(300, stop))
                r.process(quote(500, price, side, name="exit"))
                gap(r)
                r.process(trade(2*M, stop, 220, "entry-tie"))
                r.process(batch())
                r.advance(2*M)
                self.assertEqual((r.status, r.cash, r.position, r.account.fees),
                                 ("UNRESOLVED", D(cash), 0, D(fees)))
                self.assertEqual(rows(r, "UNRESOLVED")[0].data["reason"], "ENTRY_TIE")

    def test_later_contradiction_does_not_release_funding_after_earlier_possible_exit(self):
        for short, prices, *_ in SIDES:
            with self.subTest(short=short):
                r = opened(short)
                gap(r, M, 3*M)
                r.process(Backfill("batch", C, 3*M, [bar(prices=prices), bar(2*M, QUIET, "later")]))
                r.process(trade(3*M, "101.5", 2*M))
                r.process(Settlement("uncertain", C, M+1, 3*M, "2"))
                r.advance(3*M)
                self.check_open(r, "UNRESOLVED", short)

    def test_no_hit_with_zero_delay_posts_deferred_funding_before_live_exit(self):
        for short, _, stop, side, price, *_ in SIDES:
            with self.subTest(short=short):
                r = opened(short, processing_ms=210, order_delay_ms=0)
                gap(r)
                r.process(batch())
                r.process(Settlement("eligible", C, M, 2*M, "-.02"))
                r.process(Settlement("tie", C, 2*M, 2*M, "9"))
                r.process(trade(2*M, stop))
                r.process(quote(2*M, price, side, name="exit"))
                r.advance(2*M)
                self.assertEqual([e.event_id for e in r.account.events],
                                 ["r:entry", "r:funding:eligible", "r:exit"])
                self.assertEqual((r.status, r.position, r.cash),
                                 ("UNRESOLVED", 0, D("9999.759895" if short else "9999.760105")))

    def test_overlap_cannot_introduce_a_bar_contradicting_a_kept_trade(self):
        r = opened()
        gap(r)
        r.process(trade(2*M, 101, 2*M))
        r.process(batch())
        r.advance(2*M)
        bad = Backfill("overlap", C, 3*M, [bar(prices=QUIET), bar(2*M, (100, 100, 99, 100), "new")])
        good = replace(bad, bars=(bar(prices=QUIET), bar(2*M, QUIET, "new")))
        self.refuse(r, lambda: r.process(bad), lambda: self.duplicate(r, good))

    def test_batch_accepted_now_decided_on_next_instant(self):
        for short, prices, _, _, price, fees, cash in SIDES:
            with self.subTest(short=short):
                r = opened(short)
                gap(r)
                good = batch(prices)
                self.refuse(r, lambda: r.process(replace(good, bars=())), lambda: r.process(good))
                self.duplicate(r, good)
                self.duplicate(r, replace(good, source_id="repeat", discovered_at=3*M))
                self.refuse(r, lambda: r.process(batch()), lambda: self.duplicate(r, good), ConflictError)
                self.check_open(r, "RECOVERING", short)
                self.assertFalse(rows(r, "REPAIRED"))
                r.process(trade(2*M+1, 100))
                self.check_exit(r, short, "STOP", price, fees, cash)

    def test_settlement_after_or_before_batch_can_veto_exit(self):
        for short, prices, *_ in SIDES:
            for first in (True, False):
                with self.subTest(short=short, batch_first=first):
                    r = opened(short)
                    gap(r, M, 3*M)
                    repair = Backfill("repair", C, 3*M, [bar(prices=QUIET), bar(2*M, prices, "hit")])
                    tie = Settlement("tie", C, 2*M, 3*M, "1")
                    for event in ((repair, tie) if first else (tie, repair)):
                        r.process(event)
                    r.process(Settlement("before", C, 2*M-1, 3*M, "-.02"))
                    r.advance(3*M)
                    self.check_open(r, "UNRESOLVED", short, "9999.975")
                    self.assertEqual(r.account.events[1:], (Funding("r:funding:before", "-.02"),))
                    self.assertEqual(rows(r, "UNRESOLVED")[0].data["interval"], (2*M, 3*M))

    def test_same_instant_eligible_funding_is_sorted_before_exit(self):
        for first in (True, False):
            with self.subTest(batch_first=first):
                r = opened()
                gap(r, M, 3*M)
                repair = Backfill("repair", C, 3*M, [bar(), bar(2*M, STOP, "hit")])
                funds = [Settlement("z", C, M, 3*M, "-.03"), Settlement("a", C, M, 3*M, ".01")]
                for event in ([repair] + funds if first else funds + [repair]):
                    r.process(event)
                r.conclude(3*M)
                self.assertEqual(r.account.events[1:3], (Funding("r:funding:a", ".01"),
                                                         Funding("r:funding:z", "-.03")))
                self.check_exit(r, False, "STOP", "97.90", ".009895", "9999.760105", minute=2*M, at=3*M)

    def test_pre_gap_touch_and_hit_are_ambiguous_either_order(self):
        for short, prices, stop, *_ in SIDES:
            for first in (True, False):
                with self.subTest(short=short, batch_first=first):
                    r = opened(short)
                    gap(r)
                    repair, touch = batch(prices), trade(2*M, stop, M-1)
                    for event in ((repair, touch) if first else (touch, repair)):
                        r.process(event)
                    r.advance(2*M)
                    self.check_open(r, "UNRESOLVED", short)
                    self.assertEqual(rows(r, "UNRESOLVED")[0].data["reason"], "EARLIER_TRADE")

    def test_trade_outside_batch_after_acceptance_contradicts_even_when_flat(self):
        for flat in (False, True):
            with self.subTest(flat=flat):
                r = fresh() if flat else opened()
                gap(r)
                self.assertEqual(r.process(batch(STOP)), "accepted")
                r.process(trade(2*M, "101.5", M))
                self.duplicate(r, batch(STOP))
                r.advance(2*M)
                self.assertEqual(r.status, "UNRESOLVED")
                if flat:
                    self.assertEqual((r.account.events, r.cash), ((), 10000))
                else:
                    self.check_open(r, "UNRESOLVED")

    def test_kept_trade_on_no_hit_and_quote_at_discovery(self):
        for short, _, stop, side, price, fees, cash in SIDES:
            for first in (True, False):
                with self.subTest(short=short, batch_first=first):
                    r = opened(short)
                    gap(r)
                    repair, touch = batch(), trade(2*M, stop, 2*M)
                    for event in ((repair, touch) if first else (touch, repair)):
                        r.process(event)
                    r.process(quote(2*M, price, side, name="exit"))
                    self.assertIsNone(r.pending_exit)
                    r.advance(2*M)
                    self.assertEqual(r.pending_exit.data["eligible_at"], 2*M+200)
                    r.advance(2*M+200)
                    self.check_exit(r, short, "STOP", price, fees, cash, minute=None, at=2*M+200)

    def test_touching_trade_and_signal_during_flat_repair(self):
        for short, _, stop, *_ in SIDES:
            for first in (True, False):
                with self.subTest(short=short, batch_first=first):
                    r = fresh(processing_ms=0, order_delay_ms=0)
                    gap(r)
                    repair, touch = batch(at=3*M), trade(3*M, stop)
                    for event in ((repair, touch) if first else (touch, repair)):
                        r.process(event)
                    r.process(signal(short, 3*M, 2*M))
                    r.process(quote(3*M, side="bid" if short else "ask"))
                    r.advance(3*M)
                    self.assertEqual((r.status, r.account.events, r.cash), ("HEALTHY", (), 10000))
                    self.assertEqual(rows(r, "MISSED")[0].data["reason"], "RECOVERING")
                    r.process(signal(short, 3*M+1, 2*M, "later"))
                    r.advance(3*M+1)
                    self.check_open(r, short=short)

    def test_second_gap_at_discovery_cancels_outcome(self):
        for flat in (False, True):
            with self.subTest(flat=flat):
                r = fresh() if flat else opened()
                gap(r)
                r.process(batch(STOP))
                r.process(GapStart("second", C, 2*M))
                r.advance(2*M)
                self.duplicate(r, batch(STOP))
                if flat:
                    r.process(signal(at=3*M, start=2*M))
                    r.process(quote(3*M+210))
                    r.advance(3*M+210)
                    self.assertEqual((r.status, r.account.events), ("RECOVERING", ()))
                else:
                    self.check_open(r, "UNRESOLVED")
                    self.assertEqual(rows(r, "UNRESOLVED")[0].data["reason"], "SECOND_GAP")
