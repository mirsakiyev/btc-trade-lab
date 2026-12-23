"""R7. Quote evidence for frozen exits and funding during repair."""

from decimal import Decimal as D
from pathlib import Path
from tempfile import TemporaryDirectory

from btclab.ledger import Funding, Journal
from btclab.research import Backfill, GapEnd, GapStart, Settlement
from .fixtures import C, M, ReplayCase, bar, fresh, gap, opened, quote, repair, rows, signal, trade


QUIET = (100, 101, 99, 100)
SIDES = (
    (False, 98, "bid", (100, 101, 98, 100), (100, 104, 99, 100)),
    (True, 102, "ask", (100, 102, 99, 100), (100, 101, 96, 100)),
)
PAYMENTS = ((1, "10000.995"), ("-.02", "9999.975"))


def pending(short, stop, age=250):
    r = opened(short, quote_age_ms=age)
    r.process(trade(119980, stop, 59999))
    gap(r, 119990, 120000)
    return r


def withdrawal(at, side):
    return quote(at, None, side, None, name="withdraw")


def batch(at, prices=QUIET):
    return Backfill("repair", C, at, (bar(M, prices),))


def reasons(r):
    return [t.data["reason"] for t in rows(r, "UNRESOLVED")]


class FundingCase(ReplayCase):
    def excluded(self, r, name, interval, reason="UNRESOLVED"):
        item, = [t for t in rows(r, "EXCLUDED") if t.data["source_id"] == name]
        self.assertEqual((item.data["reason"], item.data["exposure"], item.data["interval"]),
                         (reason, "UNCERTAIN", interval))
        return item

    def blocked(self, r, at, quote_id):
        self.assertEqual([(t.time, t.data.get("trade_id"), t.data.get("quote_id"))
                          for t in rows(r, "EXIT_BLOCKED")], [(at, "trade", quote_id)] if quote_id else [])


class PendingAcrossGap(FundingCase):
    def test_r7_credit_debit_boundaries_retry_and_reopened_journal(self):
        for short, stop, side, *_ in SIDES:
            for amount, cash in PAYMENTS:
                for effective in (120180, 120299, 120300):
                    with self.subTest(short=short, effective=effective, amount=amount):
                        r = pending(short, stop)
                        r.process(withdrawal(120001, side))
                        r.process(batch(120002))
                        r.process(quote(120300, stop, side, name="live"))
                        payment = Settlement("pay", C, effective, 120301, amount)
                        r.process(payment)
                        r.advance(120301)
                        self.duplicate(r, payment)
                        held = effective < 120300
                        self.check_open(r, "UNRESOLVED", short, cash if held else "9999.995")
                        self.assertEqual(reasons(r), ["PENDING_EXIT"])
                        self.assertEqual(rows(r, "TRIGGER"), [r.pending_exit])
                        self.assertEqual((r.pending_exit.time, r.pending_exit.data["event_time"],
                                          r.pending_exit.data["eligible_at"]), (119980, 59999, 120180))
                        self.blocked(r, 120300, "live")
                        if held:
                            self.assertEqual(r.account.events[1:], (Funding("r:funding:pay", amount),))
                        else:
                            self.excluded(r, "pay", (120300, None))
                        if effective == 120180:
                            a = r.account
                            with TemporaryDirectory() as directory:
                                path = Path(directory, "pending.sqlite")
                                with Journal.create(path, a.opening_cash) as journal:
                                    for event in a.events:
                                        self.assertEqual(journal.apply(event), "accepted")
                                with Journal.open(path) as journal:
                                    self.assertEqual(journal.events, a.events)
                                    cp = journal.checkpoint
                                    self.assertEqual((cp.cash, cp.position, cp.fees, cp.funding),
                                                     (a.cash, a.position, a.fees, a.funding))

    def test_evidence_at_eligibility_including_lost_quote_age(self):
        for short, stop, side, *_ in SIDES:
            other = "bid" if short else "ask"
            for age, updates, cutoff, source in (
                (250, (withdrawal(120180, side),), 120300, "live"),
                (250, (withdrawal(120181, side),), 120180, None),
                (250, (withdrawal(120001, other),), 120180, None),
                (250, (quote(120001, None, side, None, 119999, "old"),), 120180, None),
                (181, (), 120180, None),
                (180, (), 120300, "live"),
                (250, (withdrawal(120001, side), quote(120150, stop, side, name="ready")), 120180, "ready"),
                (250, (quote(120180, stop, side, name="ready"),), 120180, "ready"),
                (179, (quote(120100, stop, side, event=120000, name="stale"),), 120300, "live"),
                (250, (quote(120150, stop, side, name="ready"), withdrawal(120180, side)), 120300, "live"),
            ):
                with self.subTest(short=short, age=age, updates=updates):
                    r = pending(short, stop, age)
                    for update in updates:
                        r.process(update)
                    # A later record closes eligibility before it can replace its evidence.
                    r.process(quote(120300, stop, side, ".01", name="live"))
                    r.process(batch(120310))
                    r.process(Settlement("prior", C, cutoff-1, 120311, "-.02"))
                    r.process(Settlement("at", C, cutoff, 120311, 1))
                    r.advance(120311)
                    self.check_open(r, "UNRESOLVED", short, "9999.975")
                    self.excluded(r, "at", (cutoff, None))
                    self.assertEqual(reasons(r), ["PENDING_EXIT"])
                    self.blocked(r, cutoff, source)

    def test_payment_before_during_after_or_without_repair(self):
        for short, stop, side, *_ in SIDES:
            for discovery in (120180, 120250, 120300, 120350, None):
                for delivery in (120180, 120250, 120300, 120351):
                    with self.subTest(short=short, discovery=discovery, delivery=delivery):
                        r = pending(short, stop)
                        r.process(withdrawal(120001, side))
                        records = [(delivery, Settlement("held", C, 120180, delivery, 1)),
                                   (120300, quote(120300, stop, side, name="live")),
                                   (120300, Settlement("at", C, 120300, 120300, "-.02"))]
                        if discovery:
                            records.append((discovery, batch(discovery)))
                        for _, record in sorted(records, key=lambda item: item[0]):
                            r.process(record)
                        r.conclude(120351)
                        self.check_open(r, "UNRESOLVED", short, "10000.995")
                        self.assertEqual(r.account.events[1:], (Funding("r:funding:held", 1),))
                        self.excluded(r, "at", (120300, None))
                        self.blocked(r, 120300, "live")
                        self.assertEqual(reasons(r), ["PENDING_EXIT"] if discovery else
                                         ["PENDING_EXIT", "UNREPAIRED"])

    def test_conclude_drains_payment_at_its_own_instant_without_a_quote(self):
        for short, stop, side, *_ in SIDES:
            for at in (120100, 120180, 120300):
                with self.subTest(short=short, at=at):
                    r = pending(short, stop)
                    r.process(withdrawal(120001, side))
                    r.process(Settlement("now", C, at, at, "-.02"))
                    r.conclude(at)
                    self.check_open(r, "UNRESOLVED", short, "9999.975")
                    self.assertEqual(reasons(r), ["PENDING_EXIT", "UNREPAIRED"])
                    self.assertEqual([t.time for t in rows(r, "FUNDING")], [at])
                    self.assertEqual(rows(r, "EXIT_BLOCKED"), [])
                    r.advance(at+1)
                    self.assertEqual(r.account.events[1:], (Funding("r:funding:now", "-.02"),))

    def test_first_gap_still_open_or_just_ended_at_eligibility(self):
        for short, stop, side, *_ in SIDES:
            for received, start, end, cutoff, source in (
                (119980, 119990, 180000, 120180, None),
                (119980, 119990, 120181, 120180, None),
                (119980, 119990, 120180, 180100, "live"),
                (300, M, 2*M, M, None),
            ):
                with self.subTest(short=short, end=end, received=received):
                    r = opened(short)
                    r.process(trade(received, stop))
                    gap(r, start, end)
                    r.process(withdrawal(end, side))
                    r.process(quote(180100, stop, side, name="live"))
                    r.process(Settlement("prior", C, cutoff-1, 180101, 1))
                    r.process(Settlement("at", C, cutoff, 180101, "-.02"))
                    r.conclude(180101)
                    self.check_open(r, "UNRESOLVED", short, "10000.995")
                    self.excluded(r, "at", (cutoff, None))
                    self.blocked(r, cutoff, source)

    def test_second_gap_before_and_after_eligibility(self):
        for short, stop, side, *_ in SIDES:
            for second, cutoff in ((120100, 120180), (120180, 120180), (120250, 120250)):
                for repaired in (False, True):
                    with self.subTest(short=short, second=second, repaired=repaired):
                        r = pending(short, stop)
                        r.process(withdrawal(120001, side))
                        if repaired:
                            r.process(batch(120002))
                        r.process(GapStart("second", C, second))
                        r.process(quote(120300, stop, side, name="ignored"))
                        r.process(Settlement("prior", C, cutoff-1, 120301, "-.02"))
                        r.process(Settlement("at", C, cutoff, 120301, 1))
                        r.advance(120301)
                        self.check_open(r, "UNRESOLVED", short, "9999.975")
                        self.assertIn("SECOND_GAP", reasons(r))
                        self.excluded(r, "at", (cutoff, None))
                        self.assertEqual(rows(r, "EXIT_BLOCKED"), [])

    def test_partial_ambiguous_and_earlier_trade_stay_visible(self):
        for short, stop, side, hit, *_ in SIDES:
            for prices, earlier, expected in (
                (hit, False, ["PENDING_EXIT", "PARTIAL"]),
                ((100, 104, 96, 100), True, ["PENDING_EXIT", "PARTIAL", "EARLIER_TRADE", "BOTH"]),
            ):
                with self.subTest(short=short, prices=prices):
                    r = opened(short)
                    r.process(trade(119900, stop))
                    gap(r, 119930, 120000)
                    r.process(withdrawal(120001, side))
                    if earlier:
                        r.process(trade(120002, stop, 119920, "kept"))
                    r.process(batch(120050, prices))
                    r.process(quote(120300, stop, side, name="live"))
                    r.process(Settlement("held", C, 120100, 120301, 1))
                    r.advance(120301)
                    self.check_open(r, "UNRESOLVED", short, "10000.995")
                    self.assertEqual(reasons(r), expected)
                    self.blocked(r, 120300, "live")

    def test_full_crossing_cannot_replace_latched_order(self):
        # The longer delay leaves a whole gap minute before eligibility.
        for short, stop, side, hit, *_ in SIDES:
            with self.subTest(short=short):
                r = fresh(order_delay_ms=60200, entry_lifetime_ms=61000)
                r.process(signal(short))
                r.process(quote(60220, side="bid" if short else "ask"))
                r.process(trade(119980, stop))
                gap(r, 120000, 180000)
                r.process(withdrawal(180001, side))
                repair(r, bar(120000, hit), at=180002)
                self.assertEqual(rows(r, "EXIT_BLOCKED"), [])
                r.process(quote(180300, stop, side, name="live"))
                r.process(Settlement("held", C, 180180, 180301, "-.02"))
                r.advance(180301)
                self.check_open(r, "UNRESOLVED", short, "9999.975")
                self.assertEqual(rows(r, "TRIGGER"), [r.pending_exit])
                self.blocked(r, 180300, "live")

    def test_contradiction_during_or_after_repair_with_a_pre_gap_trigger(self):
        for short, stop, side, *_ in SIDES:
            for at in (120002, 120003):
                with self.subTest(short=short, at=at):
                    r = pending(short, stop)
                    r.process(withdrawal(120001, side))
                    r.process(batch(120002))
                    r.process(trade(at, "101.5", 119995, "outside"))
                    r.process(quote(120300, stop, side, name="live"))
                    r.process(Settlement("held", C, 120299, 120301, 1))
                    r.process(Settlement("unknown", C, 120300, 120301, "-.02"))
                    r.advance(120301)
                    self.check_open(r, "UNRESOLVED", short, "10000.995")
                    self.assertEqual(reasons(r), ["PENDING_EXIT", "TRADE_OUTSIDE_BAR"])
                    self.excluded(r, "unknown", (120300, None))
                    self.blocked(r, 120300, "live")

    def test_earlier_entry_tie_and_healthy_insufficient_size_still_create_doubt(self):
        for short, stop, side, *_ in SIDES:
            for cause, cutoff in (("ENTRY_TIE", 220), ("SIZE", 500)):
                with self.subTest(short=short, cause=cause):
                    r = opened(short)
                    r.process(trade(300, stop))
                    if cause == "ENTRY_TIE":
                        r.process(trade(400, stop, 220, "tie"))
                    r.process(quote(500, stop, side, ".01", name="small"))
                    r.process(quote(501, stop, side, name="later"))
                    r.process(Settlement("unknown", C, 501, 502, 1))
                    r.advance(502)
                    self.check_open(r, "UNRESOLVED", short)
                    self.assertEqual(reasons(r), [cause])
                    self.excluded(r, "unknown", (cutoff, None))
                    self.assertEqual(rows(r, "EXIT_BLOCKED"), [])


class TriggerEvidence(FundingCase):
    def test_frozen_latched_stop_ignores_later_overlap_only(self):
        for short, stop, side, _, target in SIDES:
            for triggered, live, cash in (
                (True, None, "10000.995"), (True, 89999, "9999.995"),
                (True, 90000, "9999.995"), (True, 90001, "10000.995"),
                (False, None, "9999.995"),
            ):
                with self.subTest(short=short, triggered=triggered, live=live):
                    r = opened(short)
                    r.process(Settlement("freeze", C, 220, 250, "-.02"))
                    if triggered:
                        r.process(trade(300, stop))
                    if live:
                        r.process(quote(live, stop, side, name="live"))
                    gap(r, 2*M, 3*M)
                    repair(r, bar(M, target), bar(2*M, QUIET, "quiet"), at=3*M)
                    r.process(Settlement("credit", C, 90000, 3*M+1, 1))
                    r.advance(3*M+1)
                    self.check_open(r, "UNRESOLVED", short, cash)
                    self.assertEqual(reasons(r), ["FUNDING", "PENDING_EXIT" if triggered else "OVERLAP"])
                    self.blocked(r, live, "live" if live else None)
                    if cash == "9999.995":
                        self.excluded(r, "credit", (live or M, None))

    def test_trigger_latched_at_discovery_cannot_use_a_lost_quote(self):
        for short, stop, side, *_ in SIDES:
            with self.subTest(short=short):
                r = opened(short)
                r.process(Settlement("freeze", C, 220, 250, 1))
                gap(r)
                r.process(trade(2*M, stop))
                repair(r, bar(M, QUIET))
                r.process(quote(120300, stop, side, name="live"))
                r.process(Settlement("held", C, 120200, 120301, "-.02"))
                r.advance(120301)
                self.check_open(r, "UNRESOLVED", short, "9999.975")
                self.blocked(r, 120300, "live")

    def test_late_contradiction_after_quote_exit_preserves_confirmed_postings(self):
        for short, stop, side, *_ in SIDES:
            with self.subTest(short=short):
                r = opened(short)
                gap(r)
                r.process(Settlement("booked", C, M+1, 2*M, 1))
                r.process(trade(2*M, stop))
                repair(r, bar(M, QUIET))
                r.process(quote(120200, "102.10" if short else "97.90", side, name="exit"))
                r.advance(120200)
                self.assertEqual((r.position, r.cash), (0, D("10000.779895" if short else "10000.780105")))
                confirmed = r.account.events
                r.process(trade(120201, "101.5", M+1, "outside"))
                for name, when in (("prior", M-1), ("inside", M), ("until", 120199),
                                   ("close", 120200), ("after", 120201)):
                    r.process(Settlement(name, C, when, 120202, "-.02"))
                r.advance(120202)
                self.assertEqual((r.status, r.cash),
                                 ("UNRESOLVED", D("10000.759895" if short else "10000.760105")))
                self.assertEqual(r.account.events, confirmed + (Funding("r:funding:prior", "-.02"),))
                self.assertEqual(r.account.funding, D(".98"))
                self.excluded(r, "inside", (M, 120200))
                self.excluded(r, "until", (M, 120200))
                self.excluded(r, "close", (120200, 120201), "FILL_TIME")
                after = rows(r, "EXCLUDED")[-1].data
                self.assertEqual((after["source_id"], after["reason"], after["exposure"]),
                                 ("after", "AFTER_EXIT", "FLAT"))


class RepairPayments(FundingCase):
    def test_entry_payment_judged_before_repair_on_receipt_or_discovery(self):
        for short, _, _, hit, _ in SIDES:
            for at, batch_first in ((60001, False), (120000, False), (120000, True)):
                for amount, cash in PAYMENTS:
                    with self.subTest(short=short, at=at, batch_first=batch_first, amount=amount):
                        r = opened(short)
                        r.process(GapStart("lost", C, M))
                        tie = Settlement("tie", C, 220, at, amount)
                        if at == 60001:
                            r.process(tie)
                            r.advance(at)
                            self.check_open(r, "UNRESOLVED", short)
                            self.assertEqual(reasons(r), ["FUNDING"])
                            self.assertEqual(rows(r, "DEFERRED"), [])
                        r.process(GapEnd("back", C, 2*M))
                        if at == 2*M and not batch_first:
                            r.process(tie)
                        r.process(batch(2*M, hit))
                        if batch_first:
                            r.process(tie)
                        r.advance(2*M)
                        self.duplicate(r, tie)
                        excluded = self.excluded(r, "tie", (220, 221), "FILL_TIME")
                        self.assertEqual((excluded.time, excluded.data["amount"]), (at, D(amount)))
                        self.assertEqual([(t.time, t.data["reason"]) for t in rows(r, "UNRESOLVED")],
                                         [(at, "FUNDING")])
                        self.assertEqual(rows(r, "DEFERRED"), [])
                        self.assertEqual(rows(r, "TRIGGER"), [])
                        blocked, = rows(r, "EXIT_BLOCKED")
                        self.assertEqual((blocked.time, blocked.data["bar_id"], blocked.data["interval"]),
                                         (2*M, "bar", (M, 2*M)))
                        r.process(Settlement("held", C, 221, 2*M+1, amount))
                        r.process(Settlement("later", C, 2*M, 2*M+1, 1))
                        r.advance(2*M+1)
                        self.check_open(r, "UNRESOLVED", short, cash)
                        self.excluded(r, "later", (M, None))

    def test_zero_entry_payment_does_not_veto_and_late_tie_cannot_reverse_exit(self):
        for short, _, _, hit, _ in SIDES:
            with self.subTest(short=short):
                r = opened(short)
                gap(r)
                r.process(Settlement("zero", C, 220, 2*M, 0))
                repair(r, bar(M, hit))
                self.assertEqual(rows(r, "DEFERRED"), [])
                self.excluded(r, "zero", (220, 221), "FILL_TIME")
                self.assertEqual((r.status, r.position), ("HEALTHY", 0))
                confirmed = r.account.events
                r.process(Settlement("late", C, 220, 2*M+1, 1))
                r.advance(2*M+1)
                self.assertEqual(reasons(r), ["FUNDING"])
                self.assertEqual(r.account.events, confirmed)
                self.assertEqual(r.cash, D("9999.779895" if short else "9999.780105"))

    def test_price_veto_retains_minute_for_discovery_and_late_payments(self):
        for short, _, _, hit, _ in SIDES:
            for at in (2*M, 2*M+1):
                for amount, cash in PAYMENTS:
                    with self.subTest(short=short, at=at, amount=amount):
                        r = opened(short, gap_allowance=9999999999999999999 if short else 98)
                        gap(r)
                        r.process(batch(2*M, hit))
                        tie = Settlement("tie", C, M, at, amount)
                        r.process(tie)
                        r.advance(at)
                        self.duplicate(r, tie)
                        self.check_open(r, "UNRESOLVED", short)
                        self.assertEqual(reasons(r), ["PRICE", "FUNDING"])
                        self.excluded(r, "tie", (M, 2*M), "FILL_TIME")
                        r.process(Settlement("prior", C, M-1, 2*M+2, amount))
                        r.process(Settlement("after", C, 2*M, 2*M+2, 1))
                        r.advance(2*M+2)
                        self.check_open(r, "UNRESOLVED", short, cash)
                        self.excluded(r, "after", (M, None))
