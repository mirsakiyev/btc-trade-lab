"""R8. Stream order at gap boundaries, deferred funding and observed crossings."""

from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path
from tempfile import TemporaryDirectory

from btclab.ledger import Funding, Journal
from btclab.research import Backfill, GapEnd, GapStart, Settlement
from .fixtures import C, M, ReplayCase, bar, fresh, gap, opened, quote, repair, rows, signal, trade


QUIET = (100, 101, 99, 100)
BOTH = (100, 104, 96, 100)
SIDES = (
    (False, 98, 104, "bid", (100, 101, 98, 99), (100, 104, 99, 103)),
    (True, 102, 96, "ask", (100, 102, 99, 101), (100, 101, 96, 97)),
)
PAYMENTS = ((1, "10000.995"), ("-.02", "9999.975"))


def batch(at, first, *prices):
    return Backfill("batch", C, at, tuple(bar(first+i*M, p, f"bar{i}") for i, p in enumerate(prices)))


def reasons(r):
    return [t.data["reason"] for t in rows(r, "UNRESOLVED")]


class BoundaryCase(ReplayCase):
    def journal(self, r):
        account = r.account
        with TemporaryDirectory() as directory:
            path = Path(directory, "boundary.sqlite")
            with Journal.create(path, account.opening_cash) as journal:
                for event in account.events:
                    self.assertEqual(journal.apply(event), "accepted")
            with Journal.open(path) as journal:
                self.assertEqual(journal.events, account.events)
                cp = journal.checkpoint
                self.assertEqual((cp.cash, cp.position, cp.fees, cp.funding, cp.gross_realized_pnl,
                                  journal.average_entry, journal.equity(101)),
                                 (account.cash, account.position, account.fees, account.funding,
                                  account.gross_realized_pnl, account.average_entry, account.equity(101)))

    def uncertain(self, r, name, cutoff):
        event, = [t for t in rows(r, "EXCLUDED") if t.data["source_id"] == name]
        self.assertEqual((event.data["reason"], event.data["exposure"], event.data["interval"]),
                         ("UNRESOLVED", "UNCERTAIN", (cutoff, None)))

    def check_payment(self, r, short, pending, effective, amount, cash, held, blocked=None):
        payment = Settlement("pay", C, effective, 120300, amount)
        r.process(payment)
        r.advance(120300)
        self.duplicate(r, payment)
        self.check_open(r, "UNRESOLVED", short, cash if held else "9999.995")
        self.assertEqual(r.pending_exit, pending)
        self.assertEqual(rows(r, "TRIGGER"), [pending])
        self.assertEqual(reasons(r), ["PENDING_EXIT"])
        self.assertEqual([(t.time, t.data["quote_id"], t.data["trade_id"]) for t in rows(r, "EXIT_BLOCKED")],
                         [(effective, blocked, "trade")] if blocked else [])
        if held:
            self.assertEqual(r.account.events[1:], (Funding("r:funding:pay", amount),))
            self.assertEqual(rows(r, "EXCLUDED"), [])
        else:
            self.assertEqual(r.account.funding, 0)
            self.uncertain(r, "pay", effective)


class GapStartOrder(BoundaryCase):
    def test_trigger_already_pending_at_gap_start(self):
        for short, stop, *_ in SIDES:
            for age, effective, held in ((250, 120190, False), (191, 120190, False),
                                         (190, 120190, True), (250, 120189, True)):
                for amount, cash in PAYMENTS:
                    with self.subTest(short=short, age=age, effective=effective, amount=amount):
                        r = opened(short, quote_age_ms=age)
                        r.process(trade(119990, stop, 59999))
                        pending = r.pending_exit
                        gap(r, 119990, 120000)
                        self.duplicate(r, GapStart("lost", C, 119990))
                        repair(r, bar(prices=QUIET), at=120002)
                        self.assertEqual((pending.time, pending.data["eligible_at"]), (119990, 120190))
                        self.check_payment(r, short, pending, effective, amount, cash, held)
                        if age == 190 and amount == 1:
                            self.journal(r)

    def test_same_trade_after_marker_waits_for_repair(self):
        for short, stop, *_ in SIDES:
            for frozen in (False, True):
                with self.subTest(short=short, frozen=frozen):
                    r = opened(short)
                    if frozen:
                        r.process(Settlement("freeze", C, 220, 250, 2))
                    r.process(GapStart("lost", C, 119990))
                    r.process(trade(119990, stop, 59999))
                    self.assertIsNone(r.pending_exit)
                    r.process(GapEnd("back", C, 120000))
                    repair(r, bar(prices=QUIET), at=120002)
                    pending = r.pending_exit
                    self.assertEqual((pending.time, pending.data["eligible_at"]), (120002, 120202))
                    r.process(Settlement("held", C, 120202, 120203, "-.02"))
                    r.advance(120203)
                    self.check_open(r, "UNRESOLVED" if frozen else "HEALTHY", short, "9999.975")
                    self.assertEqual(reasons(r), ["FUNDING"] if frozen else [])
                    self.assertEqual(rows(r, "EXIT_BLOCKED"), [])
                    self.assertEqual(rows(r, "TRIGGER"), [pending])


class EndQuotes(BoundaryCase):
    def test_end_marker_positions_and_side_selection(self):
        for short, stop, _, side, *_ in SIDES:
            other = "bid" if short else "ask"
            live = quote(120000, stop, side, name="live")
            gone = quote(120000, None, side, None, name="gone")
            for receipt, eligible, age in ((119980, 120180, 180), (119990, 120190, 190),
                                           (119800, 120000, 0)):
                for updates, limit, held, blocked in (
                    ((gone,), 250, True, None),
                    ((live,), age, False, "live"),
                    ((replace(gone, event_time=119999),), 250, False, None),
                    ((replace(live, event_time=119999),), 250, False, None),
                    ((replace(gone, side=other),), 250, False, None),
                    ((live, gone), 250, True, None),
                    ((gone, live), 250, False, "live"),
                    ((live, replace(live, source_id="later")), 250, False, "later"),
                    ((gone, replace(live, side=other)), 250, True, None),
                ):
                    for index in range(len(updates)+1):
                        with self.subTest(short=short, receipt=receipt, updates=updates, index=index):
                            r = opened(short, quote_age_ms=limit)
                            r.process(trade(receipt, stop, 59999))
                            pending = r.pending_exit
                            r.process(GapStart("lost", C, 119990))
                            for record in (*updates[:index], GapEnd("back", C, 120000), *updates[index:]):
                                r.process(record)
                            repair(r, bar(prices=QUIET), at=120002)
                            amount, cash = PAYMENTS[1 if len(updates) == 2 else 0]
                            self.check_payment(r, short, pending, eligible, amount, cash, held, blocked)
                            if receipt == 119980 and updates == (gone,) and index == 1:
                                self.journal(r)

    def test_earlier_eligibility_and_candidates_from_an_earlier_instant(self):
        for short, stop, _, side, *_ in SIDES:
            for receipt, eligible, at, before in (
                (119799, 119999, 120000, True), (119799, 119999, 120000, False),
                (119980, 120180, 119999, True),
            ):
                with self.subTest(short=short, receipt=receipt, at=at, before=before):
                    r = opened(short)
                    r.process(trade(receipt, stop, 59999))
                    pending = r.pending_exit
                    r.process(GapStart("lost", C, 119990))
                    end = GapEnd("back", C, 120000)
                    gone = quote(at, None, side, None, name="gone")
                    for record in ((gone, end) if before else (end, gone)):
                        r.process(record)
                    repair(r, bar(prices=QUIET), at=120002)
                    self.check_payment(r, short, pending, eligible, 1, "10000.995", False)

    def test_refusals_preserve_end_candidate_and_queued_payment(self):
        for short, stop, _, side, *_ in SIDES:
            with self.subTest(short=short):
                r = opened(short)
                r.process(trade(119800, stop, 59999))
                r.process(GapStart("lost", C, 119990))
                r.process(Settlement("held", C, 119995, 119998, 1))
                gone = quote(120000, None, side, None, name="gone")
                r.process(gone)
                self.assertEqual(len(rows(r, "DEFERRED")), 1)
                end = GapEnd("back", C, 120000)
                good = batch(120002, M, QUIET)
                self.refuse(r, lambda: r.process(replace(end, at=119999)), lambda: self.duplicate(r, gone))
                # This fails after advancing the staged clock past the candidate.
                bad = replace(trade(120001, 100, name="late"), basis="mark")
                self.refuse(r, lambda: r.process(bad), lambda: self.duplicate(r, gone))
                self.refuse(r, lambda: r.process(good), lambda: r.process(end))
                r.process(replace(bad, basis="last"))
                r.process(good)
                r.process(Settlement("now", C, 120000, 120002, "-.02"))
                r.advance(120002)
                self.check_open(r, "UNRESOLVED", short, "10000.975")
                self.assertEqual(r.account.events[1:], (Funding("r:funding:held", 1),
                                                        Funding("r:funding:now", "-.02")))
                self.assertEqual(rows(r, "EXIT_BLOCKED"), [])

    def test_flat_repair_entry_uses_end_quote(self):
        for short, _, _, side, *_ in SIDES:
            for before in (True, False):
                with self.subTest(short=short, before=before):
                    r = fresh(signal_deadline_ms=60001)
                    r.process(GapStart("lost", C, M))
                    end = GapEnd("back", C, 2*M)
                    entry = quote(2*M, 100, "ask" if side == "bid" else "bid", name="entry")
                    for record in ((entry, end) if before else (end, entry)):
                        r.process(record)
                    repair(r, bar(prices=QUIET))
                    r.process(signal(short, 120001, 0))
                    r.advance(120211)
                    self.check_open(r, short=short)
                    fill, = rows(r, "FILL")
                    self.assertEqual((fill.time, fill.data["quote_id"], fill.data["price"]), (120211, "entry", 100))


def pending_run(short, stop):
    r = opened(short)
    r.process(trade(179900, stop))
    gap(r, 3*M, 4*M)
    r.process(Settlement("credit", C, 180050, 240001, 1))
    return r


def more_payments(r):
    r.process(Settlement("debit", C, 180051, 240003, "-.02"))
    r.process(Settlement("later", C, 180100, 240003, 3))


class SecondGap(BoundaryCase):
    def check_result(self, r, short, cutoff):
        held = cutoff == 180100
        self.check_open(r, "UNRESOLVED", short, "10000.975" if held else "9999.995")
        self.assertEqual(r.account.funding, D(".98") if held else 0)
        self.uncertain(r, "later", cutoff)
        if held:
            self.assertEqual(r.account.events[1:], (Funding("r:funding:credit", 1),
                                                    Funding("r:funding:debit", "-.02")))
        else:
            self.uncertain(r, "credit", cutoff)
            self.uncertain(r, "debit", cutoff)
        self.assertEqual(rows(r, "TRIGGER"), [r.pending_exit])
        self.assertEqual(rows(r, "EXIT_BLOCKED"), [])

    def test_waits_through_second_gap_until_first_repair_or_conclusion(self):
        for short, stop, _, _, hit, _ in SIDES:
            for outcome in ("overlap", "quiet", "conclude"):
                with self.subTest(short=short, outcome=outcome):
                    r = pending_run(short, stop)
                    second = GapStart("second", C, 240002)
                    r.process(second)
                    r.advance(240002)
                    self.duplicate(r, second)
                    self.duplicate(r, GapStart("alias", C, 240002))
                    self.assertIn("SECOND_GAP", reasons(r))
                    self.check_open(r, "UNRESOLVED", short)
                    more_payments(r)
                    r.advance(240003)
                    self.check_open(r, "UNRESOLVED", short)
                    self.assertEqual([t.data["source_id"] for t in rows(r, "DEFERRED")],
                                     ["credit", "debit", "later"])
                    self.assertEqual(rows(r, "EXCLUDED"), [])
                    if outcome == "conclude":
                        r.conclude(300000)
                        self.assertIn("UNREPAIRED", reasons(r))
                    else:
                        good = batch(300000, M, hit if outcome == "overlap" else QUIET, hit, QUIET)
                        bad = replace(good, bars=good.bars[:-1])
                        self.refuse(r, lambda: r.process(bad), lambda: self.assertEqual(r.process(good), "accepted"))
                        self.check_open(r, "UNRESOLVED", short)
                        r.advance(300000)
                        self.duplicate(r, good)
                        self.assertEqual("OVERLAP" in reasons(r), outcome == "overlap")
                    self.duplicate(r, Settlement("credit", C, 180050, 300001, 1))
                    self.check_result(r, short, M if outcome == "overlap" else 180100)
                    if outcome == "quiet":
                        self.journal(r)

    def test_second_gap_in_discovery_instant_or_after_completed_repair(self):
        for short, stop, _, _, hit, _ in SIDES:
            for earlier in (QUIET, hit):
                for timing in ("before-batch", "after-batch", "completed"):
                    with self.subTest(short=short, earlier=earlier, timing=timing):
                        r = pending_run(short, stop)
                        more_payments(r)
                        good = batch(300000, M, earlier, hit, QUIET)
                        second = GapStart("second", C, 300000)
                        if timing == "before-batch":
                            r.process(second)
                        r.process(good)
                        if timing == "after-batch":
                            r.process(second)
                        r.advance(300000)
                        if timing == "completed":
                            events = r.account.events
                            r.process(replace(second, at=300001))
                            r.advance(300001)
                            self.assertEqual(r.account.events, events)
                        self.assertIn("SECOND_GAP", reasons(r))
                        self.check_result(r, short, M if earlier == hit else 180100)

    def test_overlap_in_contradicted_batch_uses_gap_start_even_when_latched(self):
        for short, stop, _, _, hit, _ in SIDES:
            for earlier in (QUIET, hit):
                with self.subTest(short=short, earlier=earlier):
                    r = pending_run(short, stop)
                    more_payments(r)
                    r.process(batch(300000, M, earlier, hit, QUIET))
                    r.process(trade(300000, "101.5", 200000, "outside"))
                    r.advance(300000)
                    self.assertIn("TRADE_OUTSIDE_BAR", reasons(r))
                    self.assertEqual("OVERLAP" in reasons(r), earlier == hit)
                    self.check_result(r, short, 180000 if earlier == hit else 180100)

    def test_standing_levels_wait_and_keep_first_gap_uncertain(self):
        for short, *_ in SIDES:
            for finish in ("repair", "conclude"):
                with self.subTest(short=short, finish=finish):
                    r = opened(short)
                    gap(r, M, 2*M)
                    r.process(Settlement("inside", C, M, 2*M, 1))
                    r.process(GapStart("second", C, 2*M+1))
                    r.process(Settlement("later", C, M+1, 2*M+2, 2))
                    r.process(Settlement("prior", C, M-1, 2*M+2, "-.02"))
                    r.advance(2*M+2)
                    self.check_open(r, "UNRESOLVED", short, "9999.975")
                    self.assertEqual(reasons(r), ["SECOND_GAP"])
                    self.assertEqual(rows(r, "EXCLUDED"), [])
                    self.assertEqual([t.data["source_id"] for t in rows(r, "DEFERRED")], ["inside", "later"])
                    if finish == "repair":
                        repair(r, bar(prices=QUIET), at=3*M)
                    else:
                        r.conclude(3*M)
                    self.check_open(r, "UNRESOLVED", short, "9999.975")
                    self.uncertain(r, "inside", M)
                    self.uncertain(r, "later", M)

    def test_whole_minute_exception_boundaries(self):
        for short, stop, *_ in SIDES:
            for entry, receipt, start, waits in (
                (220, 119900, 119999, False),  # first whole minute ends too late
                (220, 119900, 120000, True),
                (220, 60000, 120000, False),   # minute starts at trigger receipt
                (220, 60001, 120000, True),
                (60000, 119900, 120000, True), # minute starts at entry
                (60001, 119900, 120000, False),
            ):
                with self.subTest(short=short, entry=entry, receipt=receipt, start=start):
                    r = fresh(signal_deadline_ms=60000)
                    r.process(signal(short, entry-210))
                    r.process(quote(entry, side="bid" if short else "ask"))
                    r.process(trade(receipt, stop))
                    gap(r, start, 180000)
                    r.process(Settlement("inside", C, start, 180000, 1))
                    r.process(GapStart("second", C, 180001))
                    r.advance(180001)
                    self.assertEqual(len(rows(r, "FUNDING")) + len(rows(r, "EXCLUDED")), 0 if waits else 1)
                    r.conclude(180002)
                    self.assertEqual(len(rows(r, "FUNDING")) + len(rows(r, "EXCLUDED")), 1)
                    self.check_open(r, "UNRESOLVED", short, "9999.995" if receipt <= 60001 else "10000.995")


class CrossingObservation(BoundaryCase):
    def test_first_supported_crossing_is_information_only(self):
        for short, stop, target, _, hit, take in SIDES:
            for prices, reason, level in ((hit, "STOP", stop), (take, "TARGET", target)):
                for amount, cash in PAYMENTS:
                    with self.subTest(short=short, reason=reason, amount=amount):
                        r = opened(short)
                        r.process(trade(59999, stop, name="original"))
                        pending = r.pending_exit
                        gap(r)
                        r.process(Settlement("held", C, 60001, 2*M, amount))
                        r.process(Settlement("later", C, 60199, 2*M, 2))
                        good = batch(2*M, M, prices)
                        r.process(good)
                        self.duplicate(r, good)
                        self.assertEqual(rows(r, "CROSSING_OBSERVED"), [])
                        r.advance(2*M)
                        self.duplicate(r, good)
                        self.duplicate(r, replace(good, source_id="again", discovered_at=3*M))
                        self.check_open(r, "UNRESOLVED", short, cash)
                        self.assertEqual(r.account.events[1:], (Funding("r:funding:held", amount),))
                        self.uncertain(r, "later", 60199)
                        self.assertEqual(r.pending_exit, pending)
                        self.assertEqual(rows(r, "TRIGGER"), [pending])
                        self.assertEqual(rows(r, "EXIT_BLOCKED"), [])
                        self.assertEqual(reasons(r), ["PENDING_EXIT"])
                        self.assertEqual(len(rows(r, "CROSSING_OBSERVED")), 1)
                        crossing = rows(r, "CROSSING_OBSERVED")[0]
                        self.assertEqual(crossing.time, 2*M)
                        self.assertEqual(dict(crossing.data), dict(reason=reason, level=D(level), bar_id="bar0",
                                         interval=(M, 2*M), trade_id="original", order_id="r:exit"))

    def test_first_decisive_minute_after_ambiguity_and_second_gap(self):
        for short, stop, target, _, hit, _ in SIDES:
            with self.subTest(short=short):
                r = opened(short)
                r.process(trade(59999, stop))
                gap(r, M, 4*M)
                r.process(GapStart("second", C, 4*M+1))
                through_target = (95 if short else 105, 106, 94, 100)
                r.process(batch(5*M, M, BOTH, through_target, hit))
                r.advance(5*M)
                self.assertIn("SECOND_GAP", reasons(r))
                self.assertIn("BOTH", reasons(r))
                self.assertEqual(len(rows(r, "CROSSING_OBSERVED")), 1)
                observed = rows(r, "CROSSING_OBSERVED")[0]
                self.assertEqual((observed.time, observed.data["bar_id"], observed.data["interval"],
                                  observed.data["reason"], observed.data["level"]),
                                 (5*M, "bar1", (2*M, 3*M), "TARGET", D(target)))
                self.assertEqual(rows(r, "TRIGGER"), [r.pending_exit])
                self.assertEqual(rows(r, "EXIT_BLOCKED"), [])
                self.check_open(r, "UNRESOLVED", short)

    def test_no_observation_for_unsupported_minutes_or_standing_levels(self):
        for short, stop, _, _, hit, _ in SIDES:
            for case in ("contradicted", "partial", "ambiguous", "outside", "standing"):
                with self.subTest(short=short, case=case):
                    r = opened(short)
                    if case == "standing":
                        r.process(Settlement("tie", C, 220, 250, 1))
                    else:
                        r.process(trade(59999, stop))
                    gap(r, M+1 if case == "partial" else M, 2*M)
                    prices = {"ambiguous": BOTH, "outside": QUIET}.get(case, hit)
                    r.process(batch(3*M, M, prices, hit))
                    if case == "contradicted":
                        r.process(trade(3*M, 110, M+2, "outside"))
                    r.advance(3*M)
                    self.check_open(r, "UNRESOLVED", short)
                    self.assertEqual(rows(r, "CROSSING_OBSERVED"), [])
                    self.assertEqual([t.data["bar_id"] for t in rows(r, "EXIT_BLOCKED")],
                                     ["bar0"] if case == "standing" else [])
