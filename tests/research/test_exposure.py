"""Funding follows exposure at the effective instant, even on a frozen run."""

from dataclasses import replace
from decimal import Decimal as D
from itertools import permutations
from pathlib import Path
from tempfile import TemporaryDirectory

from btclab.ledger import Funding, Journal
from btclab.research import Backfill, ConflictError, GapEnd, GapStart, Settlement
from .fixtures import C, M, ReplayCase, bar, fresh, gap, opened, quote, repair, rows, signal, trade


QUIET = (100, 101, 99, 100)
BOTH = (100, 104, 96, 100)
SIDES = (
    (False, 98, "bid", "97.90", (100, 101, 98, 99), "10000.780105"),
    (True, 102, "ask", "102.10", (100, 102, 99, 101), "10000.779895"),
)


def payment(name, effective, at, amount):
    return Settlement(name, C, effective, at, amount)


def frozen(short):
    r = opened(short)
    r.process(payment("freeze", 220, 250, 2))
    r.advance(250)
    return r


def close(r, stop, side, price, offset=0):
    r.process(trade(offset+300, stop, name="stop"))
    r.process(quote(offset+500, price, side, name="exit"))
    r.advance(offset+500)


class Exposure(ReplayCase):
    def excluded(self, r, name, reason, exposure, interval=None):
        event, = [t.data for t in rows(r, "EXCLUDED") if t.data["source_id"] == name]
        self.assertEqual((event["reason"], event["exposure"]), (reason, exposure))
        if interval is not None:
            self.assertEqual(event["interval"], interval)

    def check_journal(self, r):
        account = r.account
        with TemporaryDirectory() as directory:
            path = Path(directory, "replay.sqlite")
            with Journal.create(path, account.opening_cash) as journal:
                for event in account.events:
                    self.assertEqual(journal.apply(event), "accepted")
            with Journal.open(path) as journal:
                self.assertEqual(journal.events, account.events)
                cp = journal.checkpoint
                self.assertEqual((cp.cash, cp.position, cp.funding, cp.fees,
                                  journal.average_entry, cp.gross_realized_pnl),
                                 (account.cash, account.position, account.funding, account.fees,
                                  account.average_entry, account.gross_realized_pnl))

    def test_contradiction_of_flat_gap_does_not_affect_later_holding(self):
        for short, stop, side, price, _, cash in SIDES:
            for closed in (False, True):
                for when, first in ((599, True), (600, True), (600, False), (601, False)):
                    with self.subTest(short=short, closed=closed, when=when, first=first):
                        r = fresh()
                        gap(r)
                        repair(r, bar(prices=QUIET))
                        r.process(signal(short, 3*M+10, 2*M))
                        r.process(quote(3*M+220, side="bid" if short else "ask"))
                        if closed:
                            close(r, stop, side, price, 3*M)
                        dispute = trade(3*M+600, "101.5", M+1)
                        credit = payment("credit", 3*M+230, 3*M+when, 1)
                        for event in ((credit, dispute) if first else (dispute, credit)):
                            r.process(event)
                        r.advance(3*M+601)
                        self.duplicate(r, credit)
                        self.assertEqual((r.status, r.account.funding), ("UNRESOLVED", 1))
                        self.assertEqual(r.cash, D(cash if closed else "10000.995"))
                        self.assertEqual(r.account.events[-1], Funding("r:funding:credit", 1))
                        reason, = rows(r, "UNRESOLVED")
                        self.assertEqual((reason.data["reason"], reason.data["uncertain_from"]),
                                         ("TRADE_OUTSIDE_BAR", M))

    def test_entry_payment_tie_is_local_open_or_closed_in_every_order(self):
        for short, stop, side, price, _, cash in SIDES:
            for closed in (False, True):
                at = 600 if closed else 300
                credit = payment("credit", 230 if closed else 221, at, 1)
                tie = payment("tie", 220, at, 2)
                for first, last in permutations((tie, credit)):
                    for delay in (0, 1):
                        with self.subTest(short=short, closed=closed, first=first.source_id, delay=delay):
                            r = opened(short)
                            if closed:
                                close(r, stop, side, price)
                            r.process(first)
                            r.process(replace(last, available_at=at+delay))
                            r.advance(at+delay)
                            self.duplicate(r, tie)
                            self.duplicate(r, credit)
                            self.assertEqual((r.status, r.account.funding), ("UNRESOLVED", 1))
                            self.assertEqual(r.cash, D(cash if closed else "10000.995"))
                            self.assertEqual(r.account.events[2 if closed else 1:], (Funding("r:funding:credit", 1),))
                            self.excluded(r, "tie", "FILL_TIME", "UNCERTAIN", (220, 221))
                            if delay and first is tie:
                                self.check_journal(r)

    def test_touch_at_entry_depends_on_whether_exit_is_already_confirmed(self):
        for short, stop, side, price, *_ in SIDES:
            for closed in (False, True):
                with self.subTest(short=short, closed=closed):
                    r = opened(short)
                    if closed:
                        close(r, stop, side, price)
                    r.process(trade(600, stop, 220))
                    r.process(payment("prior", 219, 601, 3))
                    r.process(payment("debit", 221, 601, "-.25"))
                    if closed:
                        r.process(payment("at-exit", 500, 601, 1))
                        r.process(payment("after", 501, 601, -2))
                    r.advance(601)
                    self.assertEqual(rows(r, "UNRESOLVED")[0].data["reason"], "ENTRY_TIE")
                    self.excluded(r, "prior", "NOT_HELD", "FLAT")
                    if closed:
                        self.assertEqual(r.cash, D("9999.529895" if short else "9999.530105"))
                        self.assertEqual(r.account.funding, D("-.25"))
                        self.excluded(r, "at-exit", "FILL_TIME", "UNCERTAIN", (500, 501))
                        self.excluded(r, "after", "AFTER_EXIT", "FLAT")
                    else:
                        self.check_open(r, "UNRESOLVED", short)
                        self.excluded(r, "debit", "UNRESOLVED", "UNCERTAIN", (220, None))

    def test_frozen_stop_first_usable_quote_including_implicit_eligibility(self):
        for short, stop, side, price, *_ in SIDES:
            for at, event, size, cutoff in (
                (None, None, None, None), (650, 449, 1, None), (650, 450, 1, 700),
                (650, 650, ".09", 700), (700, 700, 1, 700), (900, 900, 1, 900),
            ):
                with self.subTest(short=short, at=at, event=event, size=size):
                    r = frozen(short)
                    r.process(trade(500, stop))
                    r.process(trade(501, stop, name="repeat"))
                    if at:
                        r.process(quote(at, price, side, size, event, "q2"))
                    boundary = cutoff or 900
                    r.process(payment("early", boundary-1, 950, 1))
                    r.process(payment("later", boundary, 950, "-.25"))
                    r.advance(950)
                    self.check_open(r, "UNRESOLVED", short, "10000.995" if cutoff else "10000.745")
                    trigger, = rows(r, "TRIGGER")
                    self.assertEqual(r.pending_exit, trigger)
                    self.assertEqual((trigger.time, trigger.data["trade_id"], trigger.data["eligible_at"]),
                                     (500, "trade", 700))
                    if cutoff:
                        r.process(quote(951, price, side, name="another"))
                        r.advance(951)
                        blocked, = rows(r, "EXIT_BLOCKED")
                        self.assertEqual((blocked.time, blocked.data["trade_id"], blocked.data["quote_id"]),
                                         (cutoff, "trade", "q2"))
                        self.excluded(r, "later", "UNRESOLVED", "UNCERTAIN", (cutoff, None))
                    else:
                        self.assertEqual(rows(r, "EXIT_BLOCKED"), [])
                    self.assertEqual([t.data["reason"] for t in rows(r, "UNRESOLVED")], ["FUNDING"])

    def test_trigger_before_freeze_and_withdrawal_at_eligibility(self):
        for short, stop, side, price, *_ in SIDES:
            with self.subTest(short=short):
                r = opened(short)
                r.process(trade(300, stop))
                r.process(payment("tie", 220, 400, 2))
                r.process(quote(450, price, side, name="early"))
                r.process(quote(500, None, side, None, name="withdrawn"))
                r.process(quote(501, price, side, name="later"))
                r.process(payment("held", 500, 502, "-.25"))
                r.process(payment("unknown", 501, 502, 2))
                r.advance(502)
                self.check_open(r, "UNRESOLVED", short, "9999.745")
                blocked, = rows(r, "EXIT_BLOCKED")
                self.assertEqual((blocked.time, blocked.data["quote_id"]), (501, "later"))
                self.excluded(r, "unknown", "UNRESOLVED", "UNCERTAIN", (501, None))

    def test_gap_before_eligibility_does_not_erase_certain_holding(self):
        for short, stop, *_ in SIDES:
            for repaired in (False, True):
                with self.subTest(short=short, repaired=repaired):
                    r = opened(short)
                    r.process(trade(M-100, stop))
                    r.process(GapStart("gap", C, M))
                    r.process(payment("held", M+50, M+100, 1))
                    r.process(payment("unknown", M+100, M+100, -3))
                    r.advance(M+100)
                    self.assertEqual(len(rows(r, "DEFERRED")), 2)
                    if repaired:
                        r.process(GapEnd("end", C, 2*M))
                        repair(r, bar(prices=QUIET))
                    else:
                        r.conclude(2*M)
                    self.check_open(r, "UNRESOLVED", short, "10000.995")
                    self.assertEqual(rows(r, "UNRESOLVED")[0].data["uncertain_from"], M)
                    self.excluded(r, "unknown", "UNRESOLVED", "UNCERTAIN", (M+100, None))

    def test_frozen_recovery_same_money_before_at_and_after_discovery(self):
        for short, _, _, _, hit, _ in SIDES:
            for last, cash in ((QUIET, "10000.745"), (hit, "10000.995"),
                               (BOTH, "10000.995"), (None, "9999.995")):
                for delivery in (3*M, 4*M, 4*M+1):
                    with self.subTest(short=short, last=last, delivery=delivery):
                        r = frozen(short)
                        gap(r, M, 3*M)
                        batch = Backfill("batch", C, 4*M, (bar(M, QUIET), bar(2*M, last or QUIET, "next")))
                        if delivery > 4*M:
                            if last:
                                r.process(batch)
                            r.conclude(4*M)
                        early = payment("early", 2*M-1, delivery, 1)
                        late = payment("late", 3*M, delivery, "-.25")
                        r.process(late)
                        r.process(early)
                        if delivery < 4*M:
                            r.advance(delivery)
                            self.assertEqual([t.data["source_id"] for t in rows(r, "DEFERRED")], ["late", "early"])
                            self.check_open(r, "UNRESOLVED", short)
                        if delivery <= 4*M:
                            if last:
                                r.process(batch)
                            r.conclude(4*M)
                        r.advance(4*M+1)
                        self.duplicate(r, early)
                        self.duplicate(r, late)
                        self.check_open(r, "UNRESOLVED", short, cash)
                        self.assertEqual(rows(r, "TRIGGER"), [])
                        if last == QUIET:
                            self.assertEqual(len(rows(r, "REPAIRED")), 1)
                            self.assertEqual(rows(r, "NO_HIT")[0].data["interval"], (M, 3*M))
                        else:
                            self.excluded(r, "late", "UNRESOLVED", "UNCERTAIN", (2*M if last else M, None))
                            if not last:
                                self.excluded(r, "early", "UNRESOLVED", "UNCERTAIN", (M, None))
                        if last == hit:
                            blocked, = rows(r, "EXIT_BLOCKED")
                            self.assertEqual((blocked.time, blocked.data["bar_id"], blocked.data["interval"]),
                                             (4*M, "next", (2*M, 3*M)))
                        else:
                            self.assertEqual(rows(r, "EXIT_BLOCKED"), [])
                        if last == BOTH:
                            self.assertEqual(rows(r, "UNRESOLVED")[-1].data["reason"], "BOTH")

    def test_frozen_quiet_repair_latches_kept_touch_at_discovery(self):
        for short, stop, side, price, *_ in SIDES:
            with self.subTest(short=short):
                r = frozen(short)
                gap(r)
                r.process(trade(2*M, stop, M-1))
                r.process(quote(2*M, price, side, name="live"))
                repair(r, bar(prices=QUIET))
                r.process(payment("held", 2*M+199, 3*M, "-.25"))
                r.process(payment("possible", 2*M+200, 3*M, 1))
                r.advance(3*M)
                self.check_open(r, "UNRESOLVED", short, "9999.745")
                self.assertEqual((r.pending_exit.time, r.pending_exit.data["eligible_at"]), (2*M, 2*M+200))
                blocked, = rows(r, "EXIT_BLOCKED")
                self.assertEqual((blocked.time, blocked.data["quote_id"]), (2*M+200, "live"))
                self.excluded(r, "possible", "UNRESOLVED", "UNCERTAIN", (2*M+200, None))

    def test_frozen_zero_delay_checks_quote_before_discovery_time_payment(self):
        for short, stop, side, price, *_ in SIDES:
            with self.subTest(short=short):
                r = opened(short, processing_ms=210, order_delay_ms=0)
                r.process(payment("freeze", 220, 250, 2))
                gap(r)
                r.process(Backfill("batch", C, 2*M, (bar(prices=QUIET),)))
                r.process(payment("at", 2*M, 2*M, 3))
                r.process(payment("before", 2*M-1, 2*M, "-.25"))
                r.process(quote(2*M, price, side, name="live"))
                r.process(trade(2*M, stop))
                r.advance(2*M)
                self.check_open(r, "UNRESOLVED", short, "9999.745")
                self.assertEqual([t.time for t in rows(r, "EXIT_BLOCKED")], [2*M])
                self.excluded(r, "at", "UNRESOLVED", "UNCERTAIN", (2*M, None))

    def test_entry_payment_tie_during_recovery_preserves_proven_minutes(self):
        for short, _, _, _, hit, _ in SIDES:
            for last in (QUIET, hit):
                with self.subTest(short=short, last=last):
                    r = opened(short)
                    r.process(GapStart("gap", C, M))
                    r.process(payment("freeze", 220, M+1, 2))
                    r.process(payment("held", M+1, M+2, 1))
                    r.process(GapEnd("end", C, 3*M))
                    r.process(payment("later", 3*M, 3*M, "-.25"))
                    repair(r, bar(M, QUIET), bar(2*M, last, "last"), at=3*M)
                    self.check_open(r, "UNRESOLVED", short, "10000.995" if last == hit else "10000.745")
                    self.excluded(r, "freeze", "FILL_TIME", "UNCERTAIN", (220, 221))
                    if last == hit:
                        self.excluded(r, "later", "UNRESOLVED", "UNCERTAIN", (2*M, None))

    def test_vetoed_estimate_retains_tied_minute_and_later_doubt(self):
        for short, _, _, _, hit, _ in SIDES:
            with self.subTest(short=short):
                r = opened(short)
                gap(r, M, 3*M)
                r.process(payment("tie", 2*M+1, 3*M, 2))
                r.process(payment("before", 2*M-1, 3*M, 1))
                r.process(payment("later", 3*M, 3*M, 4))
                repair(r, bar(M, QUIET), bar(2*M, hit, "hit"), at=3*M)
                r.process(payment("late-prior", M, 4*M, "-.25"))
                r.process(payment("late-tie", 3*M-1, 4*M, -3))
                r.process(payment("late-after", 3*M+1, 4*M, -4))
                r.advance(4*M)
                self.check_open(r, "UNRESOLVED", short, "10000.745")
                self.assertEqual(r.account.events[1:], (Funding("r:funding:before", 1),
                                                        Funding("r:funding:late-prior", "-.25")))
                for name in ("tie", "late-tie"):
                    self.excluded(r, name, "FILL_TIME", "UNCERTAIN", (2*M, 3*M))
                for name in ("later", "late-after"):
                    self.excluded(r, name, "UNRESOLVED", "UNCERTAIN", (2*M, None))

    def test_contradiction_of_exposed_minute_survives_a_later_exit(self):
        for short, stop, side, price, hit, _ in SIDES:
            for how in ("open", "quote", "estimate"):
                with self.subTest(short=short, how=how):
                    r = opened(short)
                    gap(r, M, 4*M)
                    repair(r, bar(M, QUIET), bar(2*M, QUIET, "lost-minute"),
                           bar(3*M, hit if how == "estimate" else QUIET, "last"), at=4*M)
                    if how == "quote":
                        close(r, stop, side, price, 4*M)
                    r.process(trade(5*M, "101.5", 2*M+1))
                    r.process(payment("earlier", 2*M-1, 5*M+1, "-.25"))
                    r.process(payment("inside", 2*M, 5*M+1, 2))
                    r.process(payment("later", 3*M-1, 5*M+1, 3))
                    r.process(payment("after", 4*M+501, 5*M+1, -4))
                    r.advance(5*M+1)
                    self.assertEqual((r.status, r.account.funding), ("UNRESOLVED", D("-.25")))
                    self.excluded(r, "inside", "UNRESOLVED", "UNCERTAIN")
                    self.excluded(r, "later", "UNRESOLVED", "UNCERTAIN")
                    self.assertEqual(rows(r, "EXCLUDED")[0].data["interval"][0], 2*M)
                    if how == "open":
                        self.check_open(r, "UNRESOLVED", short, "9999.745")
                        self.excluded(r, "after", "UNRESOLVED", "UNCERTAIN", (2*M, None))
                    else:
                        self.assertEqual((r.position, r.cash), (0, D("9999.529895" if short else "9999.530105")))
                        self.excluded(r, "after", "AFTER_EXIT", "FLAT")

    def test_later_real_doubt_is_distinct_from_earlier_dispute(self):
        for short, stop, *_ in SIDES:
            with self.subTest(short=short):
                r = frozen(short)
                gap(r)
                repair(r, bar(prices=QUIET))
                r.process(trade(3*M, "101.5", M+1))
                r.process(trade(3*M+1, stop, name="later"))
                r.process(payment("held", M-1, 3*M+2, 1))
                r.process(payment("unknown", M, 3*M+2, -2))
                r.advance(3*M+2)
                self.check_open(r, "UNRESOLVED", short, "10000.995")
                self.assertEqual(rows(r, "UNRESOLVED")[-1].data["uncertain_from"], 220)
                self.excluded(r, "unknown", "UNRESOLVED", "UNCERTAIN", (M, None))
                self.assertIsNone(r.pending_exit)


class RepeatedReports(ReplayCase):
    def reserved(self, r, alias, changed):
        self.duplicate(r, alias)
        self.duplicate(r, alias)
        for bad in (changed, payment(alias.source_id, 221, 6*M, "-.25")):
            self.refuse(r, lambda: r.process(bad), lambda: self.duplicate(r, alias), ConflictError)

    def test_repeated_gap_report_ids_reserved_and_original_gap_repairable(self):
        for short in (False, True):
            for start in (True, False):
                with self.subTest(short=short, start=start):
                    r = opened(short)
                    gap(r)
                    alias = GapStart("alias", C, M) if start else GapEnd("alias", C, 2*M)
                    self.reserved(r, alias, replace(alias, at=3*M))
                    r.process(payment("credit", M, 2*M, 1))
                    repair(r, bar(prices=QUIET))
                    self.duplicate(r, alias)
                    self.check_open(r, "HEALTHY", short, "10000.995")
                    self.assertEqual(rows(r, "UNRESOLVED"), [])

    def test_repeated_backfill_reserves_only_report_id_pending_and_completed(self):
        for short, _, _, _, hit, _ in SIDES:
            for complete in (False, True):
                with self.subTest(short=short, complete=complete):
                    r = opened(short)
                    gap(r, 2*M, 3*M)
                    current = bar(2*M, QUIET)
                    r.process(Backfill("first", C, 3*M, (current,)))
                    if complete:
                        r.advance(3*M)
                    bars = (current, bar(M, hit, "extra")) if complete else (current,)
                    alias = Backfill("alias", C, 3*M, bars)
                    self.reserved(r, alias, replace(alias, bars=(replace(current, close=101),)))
                    self.duplicate(r, replace(alias, discovered_at=5*M, bars=tuple(reversed(bars))))
                    r.advance(3*M)
                    r.process(payment("extra", 2*M, 3*M+1, "-.25"))
                    r.advance(3*M+1)
                    self.check_open(r, "HEALTHY", short, "9999.745")
