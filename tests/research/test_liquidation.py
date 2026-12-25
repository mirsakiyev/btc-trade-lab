"""Immediate quoted liquidation and the funding window it establishes."""

from dataclasses import replace
from decimal import Decimal as D
from itertools import permutations
from unittest.mock import patch

from btclab.ledger import Account, Fill
from btclab.research import Backfill, GapEnd, GapStart, Levels, Mark, ResearchError, ResearchRun
from .fixtures import C, M, ReplayCase, bar, quote, rows, signal, snapshot, trade
from .test_open_margin import (
    BEFORE_GAP, MARK, OPTIONS, QUIET, SIDES, breach, check, entry, frozen, half_buffer, mark, mark_breach,
    opening, payment, posted, uncertain,
)
from .test_run_pretrade import quote_fill


def start(short):
    return opening(short) + ([] if short else [payment(230, "-9750.50", "initial")])


def close_quote(short, at=299, **changes):
    q = quote(at, 199500 if short else 98500, "ask" if short else "bid", name="close")
    return replace(q, **changes)


def bad_mark(short, at=300):
    return mark(at, 200000 if short else 97000)


def before_second_gap(short, stop):
    return [*start(short), GapStart("lost", C, M), GapEnd("back", C, 2*M),
            Backfill("batch", C, 120002, (bar(prices=QUIET),)), trade(120003, stop),
            mark(120004, 100000, "opening")]


def prior(short, amount=None):
    if short and amount is None:
        return [], ()
    if amount is None:
        amount, values = "-9750.50", ("249.50", 50, "199.50")
    else:
        values = ("9999.50", 50, "9949.50") if short else (249, 50, 199)
    return [check(short, 230, "SAFE", MARK, amount, *values)], (posted(amount, "initial"),)


class Liquidation(ReplayCase):
    def play(self, records, at=300, *, enabled=True, **changes):
        r = ResearchRun("r", replace(OPTIONS, liquidation=enabled, **changes), 10000)
        for record in records:
            self.assertEqual(r.process(record), "accepted")
        r.advance(at)
        return r

    def unchanged(self, short, records, at=300, *, frozen=True, later=(), **changes):
        r = self.play(records, at, **changes)
        off = self.play(records, at, enabled=False, **changes)
        self.assertEqual(snapshot(r), snapshot(off))
        self.assertEqual(repr(snapshot(r)), repr(snapshot(off)))
        if frozen:
            self.assertEqual(rows(r, "MARGIN")[-1].data["result"], "BREACH")
            self.assertEqual((r.status, len(rows(r, "FILL"))), ("UNRESOLVED", 1))
            for run in (r, off):
                for item in later:
                    run.process(item)
                run.process(close_quote(short, at+1, source_id="later", price=100000))
                run.advance(at+201)
            self.assertEqual(snapshot(r), snapshot(off))
            self.assertEqual(repr(snapshot(r)), repr(snapshot(off)))
            self.assertTrue(r.position)
        return r

    def filled(self, r, short, checks, price, gross, cash, funding, *, before=(), after=(),
               qty=".10", rate=0, fee=0, fees=0, fill_cash=None, issues=(), quote_id="close"):
        at, _, last = checks[-1]
        side = "buy" if short else "sell"
        event = Fill("r:liquidation", side, qty, price, rate, "taker", "reduce")
        fill = (at, "FILL", dict(
            signal_id="signal", order_id="r:liquidation", event_id="r:liquidation",
            evidence="QUOTE_BASED", model="quote", side=side, quantity=D(qty),
            reference=D(price), adjustment=0, price=D(price), rounding=0, fee_rate=D(rate),
            fee=D(fee), cash=D(cash if fill_cash is None else fill_cash), posted_at=at,
            basis="ask" if short else "bid", quote_id=quote_id, reason="LIQUIDATION",
            mark_id=last["mark_id"]))
        a = r.account
        self.assertEqual(a.events, (entry(short, qty=qty, rate=rate), *before, event, *after))
        self.assertEqual(rows(r, "MARGIN"), checks)
        self.assertEqual(rows(r, "FILL")[1:], [fill])
        self.assertEqual(r.trace[r.trace.index(checks[-1])+1], fill)
        self.assertEqual(rows(r, "TRIGGER"), [])
        self.assertEqual(rows(r, "UNRESOLVED"), list(issues))
        self.assertEqual((r.cash, a.fees, a.gross_realized_pnl, a.funding),
                         (D(cash), D(fees), D(gross), D(funding)))
        self.assertEqual((r.position, r.protection, r.pending_exit, r.status),
                         (0, None, None, "UNRESOLVED" if issues else "HEALTHY"))

    def standard(self, r, short, *, last=None, cash=None, funding=None, **changes):
        checks, events = prior(short)
        checks.append(last or mark_breach(short, bad_mark(short)))
        price, gross, balance, total = (199500, -9950, 50, 0) if short else (98500, -150, "99.50", "-9750.50")
        self.filled(r, short, checks, price, gross, balance if cash is None else cash,
                    total if funding is None else funding, fill_cash=balance, before=events, **changes)

    def test_option_requires_bool_and_pretrade(self):
        self.assertIs(OPTIONS.liquidation, False)
        with self.assertRaises(ResearchError):
            replace(OPTIONS, pretrade=None, liquidation=True)
        for value in (None, 0, 1, "True", D(0)):
            with self.subTest(value=value), self.assertRaises(ResearchError):
                replace(OPTIONS, liquidation=value)

    def test_base_case_and_quote_limits(self):
        for short, *_ in SIDES:
            m, q = bad_mark(short), close_quote(short)
            records = start(short)
            off = self.play([*records, q, m], enabled=False)
            self.assertEqual((off.status, off.cash, off.position),
                             ("UNRESOLVED", D(10000 if short else "249.50"), D("-.10" if short else ".10")))
            for when, size, ok in ((299, 1, True), (50, 1, True), (49, 1, False),
                                   (299, ".10", True), (299, ".0999", False)):
                with self.subTest(short=short, when=when, size=size):
                    stream = records.copy()
                    stream.insert(2 if when < 215 else len(stream), close_quote(short, when, size=size))
                    stream.append(m)
                    if ok:
                        self.standard(self.play(stream), short)
                    else:
                        self.unchanged(short, stream)
            new = close_quote(short, 300, source_id="replacement")
            for quotes in ([], [new], [q, new], [q, replace(new, price=None, size=None)],
                           [replace(new, event_time=299)], [replace(q, event_time=49)]):
                with self.subTest(short=short, quotes=quotes):
                    self.unchanged(short, [*records, *quotes, m])

    def test_simultaneous_closing_quotes_must_agree(self):
        for short, price, different in ((True, 199500, 199510), (False, 98500, 98490)):
            q = close_quote(short)
            for other_price, size, fills in ((None, None, False), (price, ".0999", False),
                                             (different, 1, False), (price, ".10", True), (price, ".20", True)):
                other = replace(q, source_id="other", price=other_price, size=size)
                for first, last in ((q, other), (other, q)):
                    with self.subTest(short=short, price=other_price, size=size, first=first.source_id):
                        records = [*start(short), first, last, bad_mark(short)]
                        if fills:
                            self.standard(self.play(records), short, quote_id=last.source_id)
                        else:
                            self.unchanged(short, records)

    def test_closing_quote_replaced_by_event_or_receipt_time(self):
        for short, *_ in SIDES:
            q = close_quote(short)
            early = close_quote(short, 298)
            delayed = replace(early, available_at=299)
            for price, size in ((None, None), (q.price, ".0999")):
                bad = replace(delayed, source_id="other", price=price, size=size)
                for pair in ((bad, q), (q, bad), (replace(bad, available_at=298), delayed)):
                    with self.subTest(short=short, pair=pair):
                        self.standard(self.play([*start(short), *pair, bad_mark(short)]), short)
                with self.subTest(short=short, later=bad):
                    self.unchanged(short, [*start(short), early, bad, bad_mark(short)])

    def test_fee_and_redelivery_through_late_payments_and_conclusion(self):
        for short, amount, price, mark_price, first, last, gross, fee, fees, cash, total, final in (
            (True, "-.25", 199200, 199000, ("4999.75", 25, "4974.75"), ("49.75", "49.75", 0),
             -4960, "4.98", "7.48", "5032.27", "-1.25", "5031.27"),
            (False, "-4875.50", 98500, 98000, ("124.50", 25, "99.50"), ("24.50", "24.50", 0),
             -75, "2.4625", "4.9625", "5044.5375", "-4876.50", "5043.5375"),
        ):
            with self.subTest(short=short):
                stop, target = (102000, 96000) if short else (98000, 104000)
                cfg = replace(OPTIONS, quantity=".05", taker_fee_rate=".0005", liquidation=True,
                              short=Levels(102000, 96000), long=Levels(98000, 104000))
                r = ResearchRun("r", cfg, 10000)
                m = mark(300, mark_price)
                checks = [check(short, 230, "SAFE", MARK, amount, *first, qty=".05"),
                          check(short, 300, "BREACH", m, amount, *last, qty=".05")]
                terms = dict(qty=".05", rate=".0005", fee=fee, fees=fees, before=(posted(amount),))
                records = [*opening(short), payment(230, amount), close_quote(short, price=price), m]
                for record in records:
                    self.assertEqual(r.process(record), "accepted")
                    self.duplicate(r, record)
                r.advance(300)
                self.filled(r, short, checks, price, gross, cash, amount, **terms)
                for record in [trade(301, stop, event=299), trade(302, stop, name="stop"),
                               trade(303, target, name="target"), mark(304, mark_price, "late"),
                               signal(short, at=305, name="second", price=100000),
                               payment(310, -1, "held", 299), payment(311, 1, "flat", 301),
                               close_quote(short, 510, source_id="more")]:
                    self.assertEqual(r.process(record), "accepted")
                    self.duplicate(r, record)
                r.advance(550)
                r.conclude(600)
                self.filled(r, short, checks, price, gross, final, total, fill_cash=cash,
                            after=(posted(-1, "held"),), **terms)
                self.assertEqual(rows(r, "EXCLUDED"), [(311, "EXCLUDED", dict(
                    source_id="flat", effective_at=301, amount=1, reason="AFTER_EXIT", exposure="FLAT"))])

    def test_zero_one_cent_and_last_digit_of_mark(self):
        for short, _, _, price, amount, _ in SIDES:
            if short:
                worse, better = "199000.0000000000000000000000000001", "198999.9999999999999999999999999999"
                tiny = ("99.49999999999999999999999999999",
                        "99.50000000000000000000000000000005", "-1.005E-29")
                cent, small, close, gross, cash = "-.49", "1.005E-29", 199500, -9950, "49.50"
            else:
                worse, better = "97999.99999999999999999999999999999", "98000.00000000000000000000000000001"
                tiny = ("48.999999999999999999999999999999",
                        "48.999999999999999999999999999999995", "-9.95E-31")
                cent, small, close, gross, cash = "-9750.99", "9.95E-31", 98500, -150, 99
            for p, debit, buffer in ((price, cent, ".01"), (better, amount, small)):
                with self.subTest(short=short, price=p, debit=debit):
                    r = self.unchanged(short, [*opening(short), payment(230, debit), close_quote(short),
                                               mark(300, p)], frozen=False)
                    last = rows(r, "MARGIN")[-1].data
                    self.assertEqual((last["result"], last["buffer"], r.status),
                                     ("SAFE", D(buffer), "HEALTHY"))
            for p in (price, worse):
                with self.subTest(short=short, price=p):
                    m = mark(300, p)
                    r = self.play([*opening(short), payment(230, amount, "initial"), close_quote(short), m])
                    checks, events = prior(short, amount)
                    checks.append(breach(short, 300, m) if p == price else
                                  check(short, 300, "BREACH", m, amount, *tiny))
                    self.filled(r, short, checks, close, gross, cash, amount, before=events)

    def test_mark_age_and_replacements(self):
        for short, *_ in SIDES:
            prefix = [*start(short), close_quote(short)]
            bad, good = bad_mark(short), mark(300, 100000, "good")
            near = mark(300, 199010 if short else 97990, "near")
            old, older_good = replace(bad, event_time=299), replace(good, event_time=299)
            delayed = Mark("m", C, 50, 300, bad.price)
            r = self.unchanged(short, [*prefix, replace(delayed, event_time=49)], frozen=False)
            self.assertEqual(rows(r, "MARGIN")[-1].data["result"], "STALE_MARK")
            for records in ([bad, good], [good, bad], [old, good]):
                with self.subTest(short=short, records=records):
                    self.unchanged(short, prefix + records)
            for records, worst in (([delayed], delayed), ([older_good, bad], bad), ([bad, near], bad),
                                   ([old, near], old), ([bad, older_good], bad)):
                with self.subTest(short=short, records=records):
                    self.standard(self.play(prefix + records), short, last=mark_breach(short, worst))

    def check_frozen(self, r, short, checks, cash, *payments, excluded=()):
        earlier, events = prior(short)
        at, _, last = checks[-1]
        self.assertEqual(r.account.events, (entry(short, qty=".10"), *events, *payments))
        self.assertEqual((r.cash, r.status, r.position),
                         (D(cash), "UNRESOLVED", D("-.10" if short else ".10")))
        self.assertEqual(rows(r, "MARGIN"), earlier + checks)
        self.assertEqual(rows(r, "UNRESOLVED"), [frozen(at, last["mark_id"])])
        self.assertEqual(rows(r, "EXCLUDED"), list(excluded))
        self.assertEqual(len(rows(r, "FILL")), 1)

    def check_without_liquidation(self, records, at, breach_at, cash):
        r = self.play(records, at, enabled=False)
        breaches = [t.time for t in rows(r, "MARGIN") if t.data["result"] == "BREACH"]
        self.assertEqual((r.cash, breaches, r.status), (D(cash), [breach_at], "UNRESOLVED"))

    def test_entry_excludes_tied_marks_at_or_beyond_the_stop(self):
        for short, refused, debit, safe, breach_values, price, gross, cash in (
            (True, 200000, -1, (9999, 50, 9949), (-1, 100, -101), 199500, -9950, 49),
            (False, 97000, -9700, (300, 50, 250), (0, "48.50", "-48.50"), 98500, -150, 150),
            # At the stop these debits would bring the buffer to exactly zero.
            (True, 102000, -9749, (251, 50, 201), (-9749, 100, -9849), 102000, -200, 51),
            (False, 98000, -9751, (249, 50, 199), (-51, "48.50", "-99.50"), 98500, -150, 99),
        ):
            for at in (217, 220):
                with self.subTest(short=short, refused=refused, at=at):
                    accepted = mark(at, 100000, "accepted")
                    current, f = mark(230, 100000, "current"), payment(230, debit)
                    last = bad_mark(short)
                    r = self.play([*opening(short), mark(at, refused, "refused"), accepted,
                                   current, f, close_quote(short, price=price), last])
                    checks = []
                    if at == 220:
                        checks.append(check(short, 220, "SAFE", accepted, 0, 10000, 50, 9950))
                    checks.extend([check(short, 230, "SAFE", current, debit, *safe),
                                   check(short, 300, "BREACH", last, debit, *breach_values)])
                    self.filled(r, short, checks, price, gross, cash, debit, before=(posted(debit),))
                    self.assertEqual(rows(r, "FILL")[0], quote_fill(short, 100000, ".10"))
                    self.assertEqual(rows(r, "FUNDING"), [(230, "FUNDING", dict(
                        event_id="r:funding:f", source_id="f", effective_at=230, amount=debit, cash=safe[0]))])
                    self.assertEqual(rows(r, "EXCLUDED"), [])
                    self.duplicate(r, f)
                    self.duplicate(r, last)

    def test_entry_preserves_both_permitted_tied_marks(self):
        for short, price, debit, values, cash in (
            (True, 101000, -9900, (0, "50.50", "-50.50"), 100),
            (False, 98500, "-9800.75", ("49.25", "49.25", 0), "199.25"),
        ):
            near, good = mark(217, price, "near"), mark(217, 100000, "good")
            for order in ((near, good), (good, near)):
                with self.subTest(short=short, first=order[0].source_id):
                    r = self.play([*opening(short), *order, payment(230, debit),
                                   close_quote(short, price=price), bad_mark(short)])
                    self.assertEqual(r.account.events, (entry(short, qty=".10"), posted(debit)))
                    self.assertEqual(rows(r, "MARGIN"), [check(short, 230, "BREACH", near, debit, *values)])
                    self.assertEqual(rows(r, "UNRESOLVED"), [frozen(230, "near")])
                    self.assertEqual(rows(r, "EXCLUDED"), [])
                    self.assertEqual(rows(r, "FILL"), [quote_fill(short, 100000, ".10")])
                    self.assertEqual((r.cash, r.position, r.status),
                                     (D(cash), D("-.10" if short else ".10"), "UNRESOLVED"))

    def test_tied_marks_still_count_at_the_next_debit(self):
        for short, _, _, price, _, cash in SIDES:
            q = close_quote(short, 270, price=199100 if short else 98500)
            near, good = mark(280, price, "near"), mark(280, 100000, "good")
            credit = payment(310, 1, "late", 291)
            values = (0, 10000, 50, 9950) if short else ("-9750.50", "249.50", 50, "199.50")
            states = []
            for order in ((near, good), (good, near)):
                with self.subTest(short=short, first=order[0].source_id):
                    records = [*start(short), q, *order, payment(290, "-.50"), bad_mark(short), credit]
                    if order[-1] is good:
                        self.check_without_liquidation(records, 310, 300, "10000.50" if short else 250)
                        safe = check(short, 280, "SAFE", good, *values)
                    else:
                        self.check_without_liquidation(records, 310, 290, cash)
                        safe = half_buffer(short, near)
                    r = self.play(records, 310)
                    self.check_frozen(r, short, [safe, breach(short, 290, near)], cash, posted("-.50"),
                                      excluded=[uncertain(credit, 290)])
                    # SAFE names the last arrival. The entire rest of the snapshot must agree.
                    state = snapshot(r)
                    states.append((*state[:8], tuple(t for t in r.trace if t != safe), *state[9:]))
                    self.assertEqual(states[-1], states[0])

    def test_older_mark_and_debit_received_with_a_newer_mark(self):
        for short, cash, debited, total, values in (
            (True, 10000, 9999, 0, (-1, -1, 100, -101)),
            (False, "249.50", "248.50", "-9750.50", ("-9751.50", "-51.50", "48.50", -100)),
        ):
            bad = replace(bad_mark(short), event_time=299)
            good, debit = mark(300, 100000, "good"), payment(300, -1)
            later = replace(bad_mark(short, 301), source_id="new")
            last = check(short, 300, "BREACH", bad, *values, confirmed=total)
            states = []
            for order in permutations((bad, good, debit)):
                with self.subTest(short=short, order=[x.source_id for x in order]):
                    records = [*start(short), close_quote(short), *order, later]
                    first = order.index(bad) < order.index(good)
                    self.check_without_liquidation(records, 301, 300 if first else 301,
                                                   cash if first else debited)
                    r = self.play(records, 301)
                    self.check_frozen(r, short, [last], cash, excluded=[uncertain(debit, 300)])
                    states.append(snapshot(r))
                    self.assertEqual(states[-1], states[0])

    def test_mark_received_at_gap_start_freezes_before_quiet_repair(self):
        for short, *_ in SIDES:
            bad = replace(bad_mark(short, M), event_time=59999)
            gap = GapStart("lost", C, M)
            repair = Backfill("batch", C, 120001, (bar(prices=QUIET),))
            later = replace(bad_mark(short, 120003), source_id="later")
            cash = 10000 if short else "249.50"
            states = []
            for order in ((bad, gap), (gap, bad)):
                with self.subTest(short=short, first=order[0].source_id):
                    records = [*start(short), *order, GapEnd("back", C, 2*M), repair,
                               close_quote(short, 120002), later]
                    self.check_without_liquidation(records, 120003, M if order[0] is bad else 120003, cash)
                    r = self.play(records, 120003)
                    self.check_frozen(r, short, [mark_breach(short, bad)], cash)
                    states.append(snapshot(r))
                    self.assertEqual(states[-1], states[0])

    def check_second_gap(self, r, short, last, cash, *, excluded=()):
        checks, events = prior(short)
        values = (0, 10000, 50, 9950) if short else ("-9750.50", "249.50", 50, "199.50")
        checks.append(check(short, 120004, "SAFE", mark(120004, 100000, "opening"), *values))
        pending = (120003, "TRIGGER", dict(reason="STOP", trade_id="trade", order_id="r:exit",
                                            event_time=120003, eligible_at=120203))
        if not excluded:
            events += (posted(-1),)
        self.assertEqual(r.account.events, (entry(short, qty=".10"), *events))
        self.assertEqual((r.cash, r.position, r.status, r.pending_exit),
                         (D(cash), D("-.10" if short else ".10"), "UNRESOLVED", pending))
        self.assertEqual(rows(r, "FILL"), [quote_fill(short, 100000, ".10")])
        self.assertEqual(rows(r, "MARGIN"), checks + [last])
        self.assertEqual(rows(r, "EXCLUDED"), list(excluded))

    def test_marks_inside_second_gap_do_not_block_payment(self):
        for short, stop, *_ in SIDES:
            prefix = [*before_second_gap(short, stop), GapStart("second", C, 120010)]
            good = mark(120020, 100000, "good")
            bad = replace(bad_mark(short, 120020), event_time=120019)
            f = payment(120021, -1)
            cash, total, unpaid = (9999, -1, 10000) if short else ("248.50", "-9751.50", "249.50")
            for order in ((good, bad), (bad, good), (bad,)):
                with self.subTest(short=short, order=[m.source_id for m in order]):
                    records = [*prefix, *order, f]
                    off = self.play(records, 120021, enabled=False)
                    self.assertEqual(off.cash, D(cash if order[0] is good else unpaid))
                    r = self.play(records, 120021)
                    self.check_second_gap(r, short, check(short, 120021, "NO_MARK", None, total), cash)
                    for item in (*order, f):
                        self.duplicate(r, item)
                    before = snapshot(r)
                    r.process(replace(bad_mark(short, 120022), source_id="later"))
                    r.process(close_quote(short, 120203, price=stop))
                    r.advance(120203)
                    self.assertEqual(snapshot(r), (*before[:6], 120203, *before[7:]))

    def test_mark_at_second_gap_start_respects_the_opening_mark(self):
        for short, stop, *_ in SIDES:
            prefix = before_second_gap(short, stop)
            gap, f = GapStart("second", C, 120010), payment(120011, -1)
            for event in (120003, 120005):
                bad = replace(bad_mark(short, 120010), event_time=event)
                for order in ((gap, bad), (bad, gap)):
                    with self.subTest(short=short, event=event, first=order[0].source_id):
                        r = self.play([*prefix, *order, f], 120011)
                        if event == 120003:
                            total = -1 if short else "-9751.50"
                            self.check_second_gap(r, short, check(short, 120011, "NO_MARK", None, total),
                                                  9999 if short else "248.50")
                        else:
                            cash = 10000 if short else "249.50"
                            self.check_second_gap(r, short, mark_breach(short, bad), cash,
                                                  excluded=[uncertain(f, 120010)])

    def test_mark_at_first_gap_end_and_second_gap_start_counts_only_once(self):
        prefix = [*opening(True), trade(119980, 102000), GapStart("lost", C, 119990)]
        m = mark(120000, 199000)
        for order in permutations((GapEnd("back", C, 120000), GapStart("second", C, 120000), m)):
            with self.subTest(order=[item.source_id for item in order]):
                r = self.play([*prefix, *order, payment(120001, "-.60"), payment(120010, -1, "next")], 120010)
                self.assertEqual(rows(r, "MARGIN"), [
                    check(True, 120000, "SAFE", m, 0, 100, "99.50", ".50"),
                    check(True, 120001, "NO_MARK", None, "-.60"),
                    check(True, 120010, "NO_MARK", None, "-1.60")])
                self.assertEqual(r.account.events,
                                 (entry(True, qty=".10"), posted("-.60"), posted(-1, "next")))
                self.assertEqual(rows(r, "EXCLUDED"), [])
                self.assertEqual((r.cash, r.position, r.status, r.pending_exit),
                                 (D("9998.40"), D("-.10"), "UNRESOLVED", BEFORE_GAP))

    def test_replaced_marks_and_marks_older_than_the_opening_mark(self):
        for short, _, _, price, total, _ in SIDES:
            with self.subTest(short=short):
                good, near = mark(280, 100000, "good"), mark(280, price, "near")
                r = self.play([*start(short), good, near], 281)
                checks, events = prior(short)
                checks.append(half_buffer(short, near))
                self.assertEqual(rows(r, "MARGIN"), checks)
                new = mark(285, 100000, "new")
                old = replace(bad_mark(short, 285), event_time=279, source_id="old")
                for record in (new, old, payment(290, "-.50"), close_quote(short), bad_mark(short)):
                    r.process(record)
                r.advance(300)
                first = (0, 10000, 50, 9950) if short else ("-9750.50", "249.50", 50, "199.50")
                debit = ("9999.50", 50, "9949.50") if short else (249, 50, 199)
                last = ("-.50", 100, "-100.50") if short else (-51, "48.50", "-99.50")
                checks.extend([check(short, 285, "SAFE", new, *first),
                               check(short, 290, "SAFE", new, total, *debit),
                               check(short, 300, "BREACH", bad_mark(short), total, *last)])
                close, gross, cash = (199500, -9950, "49.50") if short else (98500, -150, 99)
                self.filled(r, short, checks, close, gross, cash, total, before=(*events, posted("-.50")))

    def test_every_newest_mark_must_breach_even_with_all_credits(self):
        for short, _, _, price, *_ in SIDES:
            prefix = [*start(short), close_quote(short)]
            bad = bad_mark(short)
            near = mark(300, 199010 if short else 97990, "near")
            for effective in (299, 300):
                for m, amount in ((mark(300, price), "-.50"), (near, 1)):
                    with self.subTest(short=short, mark=m, effective=effective):
                        self.unchanged(short, [*prefix, m, payment(300, amount, effective=effective)])
            for records in ([bad, near, payment(300, ".3"), payment(300, ".3", "extra", 299),
                             payment(300, -1, "debit")],
                            [bad, payment(300, "6E18"), payment(300, "5E18", "extra")]):
                with self.subTest(short=short, records=records):
                    self.unchanged(short, prefix + records)

    def test_funding_before_at_and_after_exit(self):
        for short, amount, total, cash in (
            (True, 1, 1, 51), (True, -1, -1, 49),
            (False, 1, "-9749.50", "100.50"), (False, -1, "-9751.50", "98.50"),
        ):
            m = bad_mark(short)
            prefix = [*start(short), close_quote(short), m]
            for at, effective in ((300, 299), (300, 300), (310, 299), (310, 300), (310, 301)):
                with self.subTest(short=short, amount=amount, receipt=at, effective=effective):
                    f = payment(at, amount, effective=effective)
                    r = self.play([*prefix, f], at)
                    self.duplicate(r, f)
                    held = effective == 299
                    final = dict(cash=cash, funding=total, after=(posted(amount),)) if held else {}
                    confirmed = total if at == 300 and held else (0 if short else "-9750.50")
                    if at == 300 and amount < 0:
                        values = (-1, -1, 100, -101) if short else ("-9751.50", "-51.50", "48.50", -100)
                        last = check(short, 300, "BREACH", m, *values, confirmed=confirmed)
                    else:
                        last = mark_breach(short, m, confirmed=confirmed)
                    excluded, issues = [], []
                    if effective == 300:
                        excluded.append(uncertain(f, 300, end=301))
                        issues.append((at, "UNRESOLVED", dict(reason="FUNDING", interval=(300, 301),
                                                               uncertain_from=300, source_id="f")))
                    elif effective == 301:
                        excluded.append((310, "EXCLUDED", dict(
                            reason="AFTER_EXIT", exposure="FLAT", source_id="f",
                            effective_at=301, amount=amount)))
                    self.assertEqual(rows(r, "EXCLUDED"), excluded)
                    self.standard(r, short, last=last, issues=issues, **final)

    def test_loss_including_fee_must_fit_even_at_lowest_funding(self):
        for short, limit, over, tiny, gross, funding in (
            (True, 200000, "200000.01", "200000.000000001", -10000, 0),
            (False, 97505, "97504.99", "97504.999999999", "-249.50", "-9750.50"),
        ):
            m = bad_mark(short)
            for price in (over, tiny):
                with self.subTest(short=short, price=price):
                    self.unchanged(short, [*start(short), close_quote(short, price=price), m])
            records = [*start(short), close_quote(short, price=limit), m]
            checks, events = prior(short)
            checks.append(mark_breach(short, m))
            r = self.play(records)
            self.filled(r, short, checks, limit, gross, 0, funding, before=events)
            r.process(payment(310, -1, "late", 299))
            r.advance(310)
            self.filled(r, short, checks, limit, gross, -1, -1 if short else "-9751.50",
                        before=events, after=(posted(-1, "late"),), fill_cash=0)
            self.unchanged(short, [*records, payment(300, -1), payment(300, 1, "credit", 299)])

        for short, price, over, gross, fee, fees, cash in (
            (True, "199900.04", "199900.05", "-4995.002", "4.997501", "7.497501", "4997.500499"),
            (False, "97558.78", "97558.77", "-122.061", "2.4389695", "4.9389695", "4997.5000305"),
        ):
            with self.subTest(short=short):
                terms = dict(quantity=".05", taker_fee_rate=".0005")
                m = mark(300, 200000 if short else 98000)
                amount = 0 if short else "-4875.50"
                before = () if short else (posted(amount),)
                prefix = opening(short) + ([] if short else [payment(230, amount)])
                checks = [] if short else [
                    check(False, 230, "SAFE", MARK, amount, "124.50", 25, "99.50", qty=".05")]
                values = (0, 50, -50) if short else ("24.50", "24.50", 0)
                checks.append(check(short, 300, "BREACH", m, amount, *values, qty=".05"))
                r = self.play([*prefix, close_quote(short, price=price), m], **terms)
                self.filled(r, short, checks, price, gross, cash, amount, before=before,
                            qty=".05", rate=".0005", fee=fee, fees=fees)
                self.unchanged(short, [*prefix, close_quote(short, price=over), m], **terms)
                # A profitable quote leaves zero gross loss, but the fee still needs collateral.
                profit = close_quote(short, price=99000 if short else 101000)
                debit = payment(300, -4999 if short else "-123.50", "debit", 299)
                self.unchanged(short, [*prefix, profit, m, debit], **terms)

    def test_entry_dispute_existing_freeze_and_pending_exit(self):
        for short, stop, *_ in SIDES:
            q, m = close_quote(short), bad_mark(short)
            for at in (250, 300):
                with self.subTest(short=short, at=at):
                    tie = payment(at, -1, effective=220)
                    dispute = [tie, q] if at == 250 else [q, tie]
                    self.unchanged(short, [*start(short), *dispute, m])
                    records = [trade(at, stop), q] if at == 250 else [q, trade(at, stop)]
                    r = self.unchanged(short, [*start(short), *records, m])
                    self.assertEqual(r.pending_exit.time, at)
            due = [*start(short), trade(250, stop), close_quote(short, 449), bad_mark(short, 450)]
            self.unchanged(short, due, 450)

    def test_gap_before_during_and_after_quiet_repair(self):
        for short, *_ in SIDES:
            lost = GapStart("lost", C, M)
            self.unchanged(short, [*start(short), close_quote(short, M-1), bad_mark(short, M), lost], M)
            prefix = [*start(short), lost, GapEnd("end", C, 2*M), close_quote(short, 120001)]
            repair = Backfill("batch", C, 120002, (bar(prices=QUIET),))
            m = bad_mark(short, 120002)
            self.unchanged(short, [*prefix, m], 120002, later=[replace(repair, discovered_at=120003)])
            self.unchanged(short, [*prefix, repair, m], 120002)
            m = bad_mark(short, 120003)
            self.standard(self.play([*prefix, repair, m], 120003), short, last=mark_breach(short, m))

    def test_order_within_the_breaching_millisecond(self):
        for short, stop, *_ in SIDES:
            prefix = [*start(short), close_quote(short)]
            m = bad_mark(short)
            updates = (m, payment(300, 1, "credit", 299), payment(300, -1), trade(300, stop),
                       close_quote(short, 300, source_id="replacement"))
            expected = snapshot(self.unchanged(short, [*prefix, *updates]))
            for order in permutations(updates):
                self.assertEqual(snapshot(self.unchanged(short, [*prefix, *order])), expected)
            records = (m, payment(300, 0, effective=220), payment(300, 1, "credit", 299), trade(300, 100000),
                       quote(300, 100000, "bid" if short else "ask", name="other"))
            total, cash = (1, 51) if short else ("-9749.50", "100.50")
            control = self.play([*prefix, *records])
            self.standard(control, short, last=mark_breach(short, m, confirmed=total), cash=cash,
                          funding=total, after=(posted(1, "credit"),))
            expected = snapshot(control)
            for order in permutations(records):
                self.assertEqual(snapshot(self.play([*prefix, *order])), expected)

    def test_failure_after_applying_the_fill_is_atomic(self):
        apply = Account.apply

        def fail(account, event):
            self.assertEqual(event.event_id, "r:liquidation")
            apply(account, event)
            raise RuntimeError("booking failed")

        r = self.play([*start(True), close_quote(True)], 299)
        r.process(bad_mark(True))
        before = snapshot(r)
        next_record = trade(301, 102000, event=299)
        with patch.object(Account, "apply", fail), self.assertRaisesRegex(RuntimeError, "booking failed"):
            r.process(next_record)
        self.assertEqual(snapshot(r), before)
        self.assertEqual(r.process(next_record), "accepted")
        self.standard(r, True)
