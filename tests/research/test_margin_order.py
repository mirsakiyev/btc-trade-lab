"""Mark order and funding in every PreTrade run, with or without liquidation."""

from dataclasses import replace
from decimal import Decimal as D
from itertools import permutations, product

from btclab.ledger import Fill
from btclab.research import Backfill, GapEnd, GapStart, ResearchRun
from .fixtures import C, M, ReplayCase, bar, rows, snapshot, trade
from .test_liquidation import bad_mark, before_second_gap, close_quote, prior, start
from .test_open_margin import (
    BEFORE_GAP, OPTIONS, PENDING_GAP, QUIET, SIDES, breach, check, entry, frozen, half_buffer, mark,
    mark_breach, opening, payment, posted, uncertain,
)
from .test_run_pretrade import quote_fill


PENDING = (120003, "TRIGGER", dict(reason="STOP", trade_id="trade", order_id="r:exit",
                                   event_time=120003, eligible_at=120203))
SECOND = [
    (120010, "UNRESOLVED", dict(reason=reason, source_id="second", interval=(120010, 120011),
                                 uncertain_from=120010))
    for reason in ("SECOND_GAP", "PENDING_EXIT")
]


def at_entry_price(short, m):
    values = (0, 10000, 50, 9950) if short else ("-9750.50", "249.50", 50, "199.50")
    return check(short, m.available_at, "SAFE", m, *values)


class MarginOrder(ReplayCase):
    def play(self, records):
        off = ResearchRun("r", OPTIONS, 10000)
        on = ResearchRun("r", replace(OPTIONS, liquidation=True), 10000)
        for record in records:
            for run in (off, on):
                self.assertEqual(run.process(record), "accepted")
                self.duplicate(run, record)
            self.assertEqual(snapshot(off), snapshot(on))
        for run in (off, on):
            run.advance(records[-1].available_at)
        return off, on

    def verify(self, short, records, checks, cash, issues, *payments, pending=None, excluded=()):
        off, on = self.play(records)
        self.assertEqual(rows(off, "MARGIN"), checks)
        self.assertEqual(rows(off, "UNRESOLVED"), issues)
        self.assertEqual(rows(off, "EXCLUDED"), list(excluded))
        self.assertEqual(off.account.events, (entry(short, qty=".10"), *payments))
        self.assertEqual((off.cash, off.position, off.pending_exit, off.status),
                         (D(cash), D("-.10" if short else ".10"), pending, "UNRESOLVED"))
        self.assertEqual(rows(off, "FILL"), [quote_fill(short, 100000, ".10")])
        self.assertFalse(any(t.data.get("reason") == "LIQUIDATION" for t in off.trace))
        self.assertEqual(snapshot(off), snapshot(on))

    def test_tied_marks_at_the_next_debit(self):
        for short, _, _, price, _, cash in SIDES:
            checks, events = prior(short)
            near, good = mark(280, price, "near"), mark(280, 100000, "good")
            credit = payment(310, 1, "late", 291)
            for order in permutations((near, good)):
                with self.subTest(short=short, last=order[-1].source_id):
                    safe = half_buffer(short, near) if order[-1] is near else at_entry_price(short, good)
                    self.verify(short, [*start(short), *order, payment(290, "-.50"), bad_mark(short), credit],
                                [*checks, safe, breach(short, 290, near)], cash, [frozen(290, "near")],
                                *events, posted("-.50"), excluded=[uncertain(credit, 290)])

    def test_older_mark_with_newer_mark_and_debit(self):
        for short, cash, confirmed, values in (
            (True, 10000, 0, (-1, -1, 100, -101)),
            (False, "249.50", "-9750.50", ("-9751.50", "-51.50", "48.50", -100)),
        ):
            checks, events = prior(short)
            bad, debit = replace(bad_mark(short), event_time=299), payment(300, -1)
            later = replace(bad_mark(short, 301), source_id="later")
            last = check(short, 300, "BREACH", bad, *values, confirmed=confirmed)
            for order in permutations((bad, mark(300, 100000, "good"), debit)):
                with self.subTest(short=short, order=[r.source_id for r in order]):
                    self.verify(short, [*start(short), *order, later], [*checks, last], cash,
                                [frozen(300)], *events, excluded=[uncertain(debit, 300)])

    def test_first_gap_start_before_quiet_repair(self):
        for short, *_ in SIDES:
            checks, events = prior(short)
            bad = replace(bad_mark(short, M), event_time=59999)
            repair = Backfill("batch", C, 120002, (bar(prices=QUIET),))
            later = replace(bad_mark(short, 120003), source_id="later")
            for order in permutations((GapStart("lost", C, M), bad)):
                with self.subTest(short=short, first=order[0].source_id):
                    self.verify(short, [*start(short), *order, GapEnd("back", C, 2*M), repair, later],
                                [*checks, mark_breach(short, bad)], 10000 if short else "249.50",
                                [frozen(M)], *events)

    def test_entry_discards_the_refused_mark(self):
        for short, cash, safe, last in (
            (True, 9999, (-1, 9999, 50, 9949), (-1, -1, 100, -101)),
            (False, "248.50", ("-9751.50", "248.50", 50, "198.50"), ("-9751.50", "-51.50", "48.50", -100)),
        ):
            current, bad = mark(240, 100000, "current"), bad_mark(short)
            for at, order in product((217, 220), permutations((current, payment(240, -1)))):
                with self.subTest(short=short, at=at, first=order[0].source_id):
                    accepted = mark(at, 100000, "accepted")
                    records = [*opening(short), replace(bad_mark(short, at), source_id="refused"), accepted]
                    checks, events = [], ()
                    if at == 220:
                        checks.append(check(short, 220, "SAFE", accepted, 0, 10000, 50, 9950))
                    if not short:
                        records.append(payment(230, "-9750.50", "initial"))
                        checks.append(check(False, 230, "SAFE", accepted, "-9750.50", "249.50", 50, "199.50"))
                        events = (posted("-9750.50", "initial"),)
                    checks.extend([check(short, 240, "SAFE", current, *safe),
                                   check(short, 300, "BREACH", bad, *last)])
                    self.verify(short, [*records, *order, bad], checks, cash, [frozen(300)], *events, posted(-1))

    def test_entry_keeps_both_permitted_marks(self):
        for short, price, amount, cash, values in (
            (True, 101000, -9900, 100, (0, "50.50", "-50.50")),
            (False, 98500, "-9800.75", "199.25", ("49.25", "49.25", 0)),
        ):
            near = mark(217, price, "near")
            for order in permutations((near, mark(217, 100000, "good"))):
                with self.subTest(short=short, first=order[0].source_id):
                    self.verify(short, [*opening(short), *order, payment(230, amount)],
                                [check(short, 230, "BREACH", near, amount, *values)], cash,
                                [frozen(230, "near")], posted(amount))

    def test_marks_inside_second_gap(self):
        for short, stop, *_ in SIDES:
            prefix = before_second_gap(short, stop)
            checks, events = prior(short)
            checks.append(at_entry_price(short, prefix[-1]))
            good = mark(120020, 100000, "good")
            bad = replace(bad_mark(short, 120020), event_time=120019)
            total, cash = (-1, 9999) if short else ("-9751.50", "248.50")
            for order in ((good, bad), (bad, good), (bad,)):
                with self.subTest(short=short, order=[r.source_id for r in order]):
                    records = [*prefix, GapStart("second", C, 120010), *order, payment(120021, -1)]
                    self.verify(short, records, [*checks, check(short, 120021, "NO_MARK", None, total)],
                                cash, SECOND, *events, posted(-1), pending=PENDING)

    def test_second_gap_start_and_late_payments(self):
        early, tied = payment(120011, -1, "early", 120009), payment(120011, -2, "tied", 120010)
        for short, stop, *_ in SIDES:
            prefix = before_second_gap(short, stop)
            checks, events = prior(short)
            checks.append(at_entry_price(short, prefix[-1]))
            for event in (120005, 120003):
                bad = replace(bad_mark(short, 120010), event_time=event)
                for order, payments in product(permutations((GapStart("second", C, 120010), bad)),
                                               permutations((early, tied))):
                    with self.subTest(short=short, event=event, first=order[0].source_id,
                                      payment=payments[0].source_id):
                        records = [*prefix, *order, *payments]
                        if event == 120005:
                            self.verify(short, records, [*checks, mark_breach(short, bad)],
                                        9999 if short else "248.50", [*SECOND, frozen(120010)],
                                        *events, posted(-1, "early"), pending=PENDING,
                                        excluded=[uncertain(tied, 120010)])
                        else:
                            total, cash = (-3, 9997) if short else ("-9753.50", "246.50")
                            booked = (posted(-1, "early"), posted(-2, "tied"))
                            if payments[0] is tied:
                                booked = booked[::-1]
                            self.verify(short, records, [*checks, check(short, 120011, "NO_MARK", None, total)],
                                        cash, SECOND, *events, *booked, pending=PENDING)

    def test_second_gap_start_at_first_gap_end(self):
        issues = [
            PENDING_GAP,
            (120000, "UNRESOLVED", dict(reason="SECOND_GAP", source_id="second",
                                         interval=(119990, 120000), uncertain_from=119990)),
            (120000, "UNRESOLVED", dict(reason="PENDING_EXIT", source_id="second",
                                         interval=(120000, 120001), uncertain_from=119990)),
        ]
        for short, stop, _, price, *_ in SIDES:
            checks, events = prior(short)
            m = mark(120000, price)
            first, last, cash = ("-.60", "-1.60", "9998.40") if short else ("-9751.10", "-9752.10", "247.90")
            checks.extend([half_buffer(short, m), check(short, 120001, "NO_MARK", None, first),
                           check(short, 120010, "NO_MARK", None, last)])
            for order in permutations((GapEnd("back", C, 120000), GapStart("second", C, 120000), m)):
                with self.subTest(short=short, order=[r.source_id for r in order]):
                    records = [*start(short), trade(119980, stop), GapStart("lost", C, 119990), *order,
                               payment(120001, "-.60"), payment(120010, -1, "next")]
                    self.verify(short, records, checks, cash, issues, *events, posted("-.60"),
                                posted(-1, "next"), pending=BEFORE_GAP)

    def test_usable_quote_changes_only_the_outcome_after_breach(self):
        for short, side, price, cash, flat_cash in (
            (True, "buy", 199500, 10000, 50), (False, "sell", 98500, "249.50", "99.50"),
        ):
            with self.subTest(short=short):
                checks, events = prior(short)
                bad = bad_mark(short)
                off, on = self.play([*start(short), close_quote(short), bad])
                last = mark_breach(short, bad)
                self.assertEqual(rows(off, "MARGIN"), [*checks, last])
                end = off.trace.index(last) + 1
                self.assertEqual(on.trace[:end], off.trace[:end])
                self.assertEqual(off.trace[end:], (frozen(300),))
                self.assertEqual(off.account.events, (entry(short, qty=".10"), *events))
                self.assertEqual((off.status, off.cash, off.position),
                                 ("UNRESOLVED", D(cash), D("-.10" if short else ".10")))
                self.assertEqual(on.trace[end].data["reason"], "LIQUIDATION")
                self.assertEqual(on.account.events, (entry(short, qty=".10"), *events,
                                                     Fill("r:liquidation", side, ".10", price, 0, "taker", "reduce")))
                self.assertEqual((on.status, on.cash, on.position), ("HEALTHY", D(flat_cash), 0))
