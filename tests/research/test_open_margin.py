"""Open-position checks, simultaneous evidence and funding after a freeze."""

from dataclasses import replace
from decimal import Decimal as D
from itertools import permutations, product
from unittest.mock import call, patch

from btclab.ledger import Funding
from btclab.margin import margin_state
from btclab.research import Backfill, GapEnd, GapStart, Levels, Mark, PreTrade, ResearchRun, Settlement
from .fixtures import C, M, ReplayCase, bar, gap, quote, repair, rows, signal, snapshot, trade
from .pretrade_crash_child import CONFIG, MARK
from .test_run_pretrade import entry, reduction


OPTIONS = replace(CONFIG, long=Levels(98000), short=Levels(102000))
SIDES = (
    (True, 102000, "ask", 199000, "-.50", "9999.50"),
    (False, 98000, "bid", 98000, "-9751", "249"),
)
QUIET = (100000, 101000, 99000, 100000)
HIT = (100000, 102000, 98000, 100000)
MONITOR = "btclab.research.run.margin_state"
PENDING = (250, "TRIGGER", dict(reason="STOP", trade_id="trade", order_id="r:exit",
                                event_time=250, eligible_at=450))


def mark(at, price, name="m"):
    return Mark(name, C, at, at, price)


def payment(at, amount, name="f", effective=None):
    return Settlement(name, C, at if effective is None else effective, at, amount)


def posted(amount, name="f"):
    return Funding("r:funding:" + name, amount)


def opening(short, price=100000):
    return [MARK, signal(short, price=100000), quote(215, price, "bid" if short else "ask")]


def opened(is_short, price=100000, config=OPTIONS, **changes):
    r = ResearchRun("r", replace(config, **changes), 10000)
    for record in opening(is_short, price):
        r.process(record)
    r.advance(220)
    return r


def check(short, at, result, m, funding, equity=None, maintenance=None, buffer=None,
          *, qty=".10", price=100000):
    return (at, "MARGIN", dict(
        result=result, side="short" if short else "long", quantity=D(qty), entry=D(price),
        mark=m and m.price, mark_id=m and m.source_id, mark_time=m and m.event_time,
        funding=D(funding), equity=None if equity is None else D(equity),
        maintenance=None if maintenance is None else D(maintenance),
        buffer=None if buffer is None else D(buffer)))


def safe(short, m):
    if short:
        return check(True, m.available_at, "SAFE", m, 0, 100, "99.50", ".50")
    return check(False, m.available_at, "SAFE", m, 0, 9800, 49, 9751)


def breach(short, at, m):
    if short:
        return check(True, at, "BREACH", m, "-.50", "99.50", "99.50", 0)
    return check(False, at, "BREACH", m, -9751, 49, 49, 0)


def frozen(at, name="m", earliest=None):
    return (at, "UNRESOLVED", dict(reason="MARGIN", interval=(at, at+1),
                                   uncertain_from=at if earliest is None else earliest, mark_id=name))


def funded_long(r, short):
    if short:
        return [], ()
    r.process(payment(230, -9751, "initial"))
    return [check(False, 230, "SAFE", MARK, -9751, 249, 50, 199)], (posted(-9751, "initial"),)


def adverse(short, at):
    m = mark(at, 200000 if short else 98000)
    result = check(True, at, "BREACH", m, 0, 0, 100, -100) if short else breach(False, at, m)
    return m, result


class OpenMargin(ReplayCase):
    def holding(self, r, short, checks, cash, *events, issues=(), pending=None, qty=".10",
                price=100000, stop=None, status="HEALTHY"):
        self.assertEqual(rows(r, "MARGIN"), checks)
        self.assertEqual(rows(r, "UNRESOLVED"), list(issues))
        self.assertEqual(rows(r, "TRIGGER"), [pending] if pending else [])
        self.assertEqual(len(rows(r, "FILL")), 1)
        self.assertEqual(r.account.events, (entry(short, price, qty), *events))
        self.assertEqual((r.cash, r.position, r.protection, r.pending_exit, r.status),
                         (D(cash), D("-"+qty if short else qty), Levels(stop or (102000 if short else 98000)),
                          pending, "UNRESOLVED" if issues else status))
        if any(t[2]["reason"] == "MARGIN" for t in issues):
            before = r.trace, r.account.events, r.pending_exit, r.protection, r.position, r.cash, r.status
            side, at = "ask" if short else "bid", r.clock+1
            r.process(quote(at, r.protection.stop, side, name="more"))
            r.process(trade(at, r.protection.stop, name="again"))
            r.process(mark(at, 210000 if short else 1, "later"))
            r.process(quote(at+200, r.protection.stop, side, name="last"))
            r.process(mark(at+200, 100000, "final"))
            r.advance(at+200)
            self.assertEqual((r.trace, r.account.events, r.pending_exit, r.protection,
                              r.position, r.cash, r.status), before)

    def test_exact_maintenance_and_one_cent_above(self):
        for short, price, amount, cash, equity, maintenance, buffer in (
            (True, 199000, "-.50", "9999.50", "99.50", "99.50", 0),
            (True, 199000, "-.49", "9999.51", "99.51", "99.50", ".01"),
            (False, 100000, -9950, 50, 50, 50, 0),
            (False, 100000, "-9949.99", "50.01", "50.01", 50, ".01"),
            (False, 98000, -9751, 249, 49, 49, 0),
            (False, 98000, "-9750.99", "249.01", "49.01", 49, ".01"),
        ):
            with self.subTest(short=short, amount=amount):
                r = opened(short)
                m = mark(300, price)
                r.process(m)
                r.advance(300)
                first = check(False, 300, "SAFE", m, 0, 10000, 50, 9950) if price == 100000 else safe(short, m)
                self.holding(r, short, [first], 10000)
                f = payment(310, amount)
                r.process(f)
                self.duplicate(r, f)
                r.advance(310)
                self.duplicate(r, replace(f, available_at=320))
                result = "SAFE" if buffer else "BREACH"
                last = check(short, 310, result, m, amount, equity, maintenance, buffer)
                self.assertEqual([t.kind for t in r.trace if t.time == 310],
                                 ["MARGIN", "FUNDING"] + ([] if buffer else ["UNRESOLVED"]))
                self.holding(r, short, [first, last], cash, posted(amount),
                             issues=() if buffer else (frozen(310),))

    def test_mark_alone_and_worst_of_several_marks(self):
        for short, *_ in SIDES:
            for several in (False, True):
                with self.subTest(short=short, several=several):
                    r = opened(short)
                    checks, events = funded_long(r, short)
                    m, result = adverse(short, 300)
                    r.process(m)
                    if several:
                        r.process(mark(300, 201000 if short else 97000, "worst"))
                        r.process(mark(300, 100000, "latest"))
                        worst = mark(300, 201000 if short else 97000, "worst")
                        result = (check(True, 300, "BREACH", worst, 0, -100, "100.5", "-200.5")
                                  if short else check(False, 300, "BREACH", worst, -9751, -51, "48.5", "-99.5"))
                    r.advance(300)
                    self.holding(r, short, checks + [result], 10000 if short else 249, *events,
                                 issues=(frozen(300, "worst" if several else "m"),))

    def test_credit_before_or_together_with_an_adverse_mark(self):
        for short, _, _, price, *_ in SIDES:
            for when in ("prior", "none", "together", "reversed"):
                with self.subTest(short=short, when=when):
                    r = opened(short)
                    checks, events = [], []
                    if not short:
                        r.process(payment(230, "-9750.50", "initial"))
                        checks.append(check(False, 230, "SAFE", MARK, "-9750.50", "249.50", 50, "199.50"))
                        events.append(posted("-9750.50", "initial"))
                    at = 320 if when in ("prior", "none") else 300
                    last = mark(at, 199010 if short else 97990, "last-mark")
                    if at == 320:
                        m = mark(300, price)
                        r.process(m)
                        checks.append(safe(True, m) if short else
                                      check(False, 300, "SAFE", m, "-9750.5", "49.5", 49, ".5"))
                    if when == "prior":
                        r.process(payment(310, 1))
                        checks.append(check(True, 310, "SAFE", m, 1, 101, "99.5", "1.5") if short else
                                      check(False, 310, "SAFE", m, "-9749.5", "50.5", 49, "1.5"))
                        r.process(last)
                        checks.append(check(True, 320, "SAFE", last, 1, 100, "99.505", ".495") if short else
                                      check(False, 320, "SAFE", last, "-9749.5", "49.5", "48.995", ".505"))
                    else:
                        if when == "together":
                            r.process(payment(300, 1))
                        r.process(last)
                        if when == "reversed":
                            r.process(payment(300, 1))
                        checks.append(check(True, at, "BREACH", last, 0, 99, "99.505", "-.505") if short else
                                      check(False, at, "BREACH", last, "-9750.5", "48.5", "48.995", "-.495"))
                    r.advance(at)
                    cash = (10000 if short else "249.50") if when == "none" else (10001 if short else "250.50")
                    if when != "none":
                        events.append(posted(1))
                    self.holding(r, short, checks, cash, *events,
                                 issues=() if when == "prior" else (frozen(at, "last-mark"),))

    def test_actual_fill_and_sub_cent_buffer(self):
        for short, fill, price, amount, cash, equity, maintenance, buffer in (
            (True, 100500, 200000, None, 10000, 50, 50, 0),
            (True, 100500, "199999.99", None, 10000, "50.0005", "49.9999975", ".0005025"),
            (False, 99500, 98000, "-4875.5", "5124.5", "24.5", "24.5", 0),
            (False, 99500, "98000.01", "-4875.5", "5124.5", "24.5005", "24.5000025", ".0004975"),
        ):
            with self.subTest(short=short, price=price):
                r = opened(short, fill, quantity=".05")
                m = mark(300, price)
                r.process(m)
                events = ()
                if amount is not None:
                    r.process(payment(300, amount))
                    events = (posted(amount),)
                r.advance(300)
                result = check(short, 300, "SAFE" if buffer else "BREACH", m, amount or 0,
                               equity, maintenance, buffer, qty=".05", price=fill)
                self.holding(r, short, [result], cash, *events, qty=".05", price=fill,
                             issues=() if buffer else (frozen(300),))

    def test_mark_age_and_next_fresh_mark(self):
        for short, _, _, price, amount, cash in SIDES:
            for limit in (250, 100):
                for stale in (False, True):
                    with self.subTest(short=short, limit=limit, stale=stale):
                        r = ResearchRun("r", replace(OPTIONS, quote_age_ms=limit), 10000)
                        for record in opening(short):
                            r.process(record)
                        if limit == 100:
                            r.process(mark(216, 100000, "refresh"))
                        m = mark(300, price)
                        r.process(m)
                        at = 300 + limit + stale
                        r.process(payment(at, amount))
                        r.advance(at)
                        checks = [safe(short, m)]
                        if stale:
                            checks.append(check(short, at, "STALE_MARK", m, amount))
                            self.holding(r, short, checks, cash, posted(amount))
                            at += 1
                            m = mark(at, price, "fresh")
                            r.process(m)
                            r.advance(at)
                        self.holding(r, short, checks + [breach(short, at, m)], cash, posted(amount),
                                     issues=(frozen(at, m.source_id),))

    def test_late_older_duplicate_and_stale_on_arrival(self):
        for short, _, _, price, amount, cash in SIDES:
            with self.subTest(short=short):
                r = opened(short)
                m = mark(300, price)
                r.process(m)
                self.duplicate(r, replace(m, available_at=900))
                r.process(Mark("older", C, 299, 301, 200000 if short else 1))
                r.advance(301)
                self.duplicate(r, m)
                self.holding(r, short, [safe(short, m)], 10000)
                stale = Mark("late", C, 310, 561, price)
                r.process(stale)
                r.advance(561)
                checks = [safe(short, m), check(short, 561, "STALE_MARK", stale, 0)]
                self.holding(r, short, checks, 10000)
                r.process(payment(562, amount))
                fresh = mark(563, price, "fresh")
                r.process(fresh)
                r.advance(563)
                checks += [check(short, 562, "STALE_MARK", stale, amount), breach(short, 563, fresh)]
                self.holding(r, short, checks, cash, posted(amount), issues=(frozen(563, "fresh"),))

    def test_fresh_delayed_mark_counts_at_receipt(self):
        for short, _, _, _, amount, cash in SIDES:
            with self.subTest(short=short):
                r = opened(short)
                m = Mark("m", C, 290, 300, 200000 if short else 98000)
                r.process(m)
                if not short:
                    r.process(payment(300, amount))
                r.advance(300)
                if short:
                    self.holding(r, True, [check(True, 300, "BREACH", m, 0, 0, 100, -100)],
                                 10000, issues=(frozen(300),))
                else:
                    self.holding(r, False, [breach(False, 300, m)], cash, posted(amount), issues=(frozen(300),))

    def test_entry_millisecond_uses_only_latest_mark(self):
        for short, *_ in SIDES:
            with self.subTest(short=short):
                r = ResearchRun("r", OPTIONS, 10000)
                for record in opening(short):
                    r.process(record)
                m = mark(220, 200000 if short else 1)
                latest = mark(220, 100000, "latest")
                r.process(m)
                r.process(latest)
                r.advance(220)
                self.assertEqual(rows(r, "PRETRADE")[-1].data["mark_id"], "latest")
                self.assertEqual(r.trace[4].kind, "FILL")
                self.holding(r, short, [check(short, 220, "SAFE", latest, 0, 10000, 50, 9950)], 10000)

    def test_replacement_before_entry_or_before_zero_delay_signal(self):
        for short, stop, side, *_ in SIDES:
            for at in (220, 10):
                with self.subTest(short=short, at=at):
                    old = 200000 if short else 1
                    if at == 220:
                        r = ResearchRun("r", OPTIONS, 10000)
                        for record in opening(short):
                            r.process(record)
                        r.process(mark(218, old))
                        latest = Mark("latest", C, 219, 220, 100000)
                        r.process(latest)
                    else:
                        r = ResearchRun("r", replace(OPTIONS, processing_ms=0, order_delay_ms=0), 10000)
                        r.process(quote(9, 100000, "bid" if short else "ask"))
                        r.process(mark(10, old))
                        latest = mark(10, 100000, "latest")
                        r.process(latest)
                        r.process(signal(short, price=100000))
                    with patch(MONITOR, wraps=margin_state) as spy:
                        r.advance(at)
                        self.assertEqual([c.kwargs["mark"] for c in spy.call_args_list], [100000])
                    self.holding(r, short, [check(short, at, "SAFE", latest, 0, 10000, 50, 9950)], 10000)
                    r.process(trade(250, stop))
                    r.process(quote(450, stop, side, name="exit"))
                    r.advance(450)
                    self.check_exit(r, short, "STOP", stop, 0, 9800, rate=0, entry_fee=0, minute=None, at=450)

    def test_mark_breach_before_or_at_pending_exit(self):
        for short, stop, side, *_ in SIDES:
            for at, reverse in ((300, False), (450, False), (450, True)):
                with self.subTest(short=short, at=at, reverse=reverse):
                    r = opened(short)
                    checks, events = funded_long(r, short)
                    r.process(trade(250, stop))
                    m, result = adverse(short, at)
                    q = quote(450, stop, side, name="exit")
                    for record in ((q, m) if reverse else (m, q)):
                        r.process(record)
                    r.advance(450)
                    self.assertEqual(rows(r, "EXIT_BLOCKED"), [])
                    self.holding(r, short, checks + [result], 10000 if short else 249, *events,
                                 pending=PENDING, issues=(frozen(at),))

    def test_debit_prevents_quote_fill(self):
        for short, stop, side, price, amount, cash in SIDES:
            for effective in (445, 450):
                for order in permutations((quote(450, stop, side, name="exit"),
                                           payment(450, amount, effective=effective))):
                    with self.subTest(short=short, effective=effective, first=order[0].source_id):
                        r = opened(short)
                        r.process(trade(250, stop))
                        m = mark(440, price)
                        r.process(m)
                        for record in order:
                            r.process(record)
                        r.advance(450)
                        self.assertEqual([t.kind for t in r.trace if t.time == 450],
                                         ["MARGIN", "FUNDING", "UNRESOLVED"])
                        self.holding(r, short, [safe(short, m), breach(short, 450, m)], cash,
                                     posted(amount), pending=PENDING, issues=(frozen(450),))

    def test_first_usable_quote_after_eligibility_can_still_be_vetoed(self):
        for short, stop, side, price, amount, cash in SIDES:
            for debit in (False, True):
                with self.subTest(short=short, debit=debit):
                    r = opened(short)
                    if debit:
                        m = mark(440, price)
                        checks, events = [safe(short, m)], (posted(amount),)
                        record, result = payment(460, amount), breach(short, 460, m)
                    else:
                        checks, events = funded_long(r, short)
                        record, result = adverse(short, 460)
                    r.process(trade(250, stop))
                    if debit:
                        r.process(m)
                    r.advance(450)
                    r.process(quote(460, stop, side, name="exit"))
                    r.process(record)
                    r.advance(460)
                    self.holding(r, short, checks + [result], cash if debit or not short else 10000,
                                 *events, pending=PENDING, issues=(frozen(460),))

    def test_exit_time_payment_is_excluded_from_passed_checks(self):
        for short, stop, side, price, *_ in SIDES:
            for prior, tie, cash in (
                (None, "-.49" if short else "-9750.99", 9800),
                ("-.25" if short else "-9750.75", "-.24", "9799.75" if short else "49.25"),
                ("9E+18", "9E+18", 9000000000000009800),
            ):
                with self.subTest(short=short, prior=prior):
                    r = opened(short)
                    r.process(trade(250, stop))
                    m = mark(440, price)
                    r.process(m)
                    checks, events = [safe(short, m)], [entry(short, qty=".10")]
                    if prior:
                        r.process(payment(445, prior))
                        events.append(posted(prior))
                        if prior == "9E+18":
                            values = ((9000000000000000100, "99.5", "9000000000000000000.5") if short else
                                      (9000000000000009800, 49, 9000000000000009751))
                        else:
                            values = ("99.75", "99.5", ".25") if short else ("49.25", 49, ".25")
                        checks.append(check(short, 445, "SAFE", m, prior, *values))
                    if tie == "-.24":
                        new = mark(450, price, "new")
                        r.process(new)
                        checks.append(check(short, 450, "SAFE", new, prior, *values))
                    r.process(quote(450, stop, side, name="exit"))
                    r.process(payment(450, tie, "tie"))
                    r.advance(450)
                    self.assertEqual(rows(r, "MARGIN"), checks)
                    self.assertEqual(rows(r, "EXCLUDED"), [(450, "EXCLUDED", dict(
                        reason="FILL_TIME", exposure="UNCERTAIN", interval=(450, 451),
                        source_id="tie", effective_at=450, amount=D(tie)))])
                    self.assertEqual(rows(r, "UNRESOLVED"), [(450, "UNRESOLVED", dict(
                        reason="FUNDING", interval=(450, 451), uncertain_from=450, source_id="tie"))])
                    self.assertEqual(r.account.events, (*events, reduction(short, stop, ".10")))
                    self.assertEqual((r.position, r.cash, r.pending_exit, r.protection, r.status),
                                     (0, D(cash), None, None, "UNRESOLVED"))

    def test_unfillable_exit_decides_funding_before_margin(self):
        cases = product(SIDES, ("size", "blocked", "lost"), (False, True), (False, True))
        for (short, stop, side, price, amount, cash), cause, early, to_limit in cases:
            with self.subTest(short=short, cause=cause, early=early, to_limit=to_limit):
                r = opened(short)
                pending, at = PENDING, 450
                blocked, outcome = [], []
                if cause == "lost":
                    r.process(trade(119980, stop))
                    gap(r, 119990, 120000)
                    repair(r, bar(prices=QUIET), at=120002)
                    pending = (119980, "TRIGGER", dict(reason="STOP", trade_id="trade", order_id="r:exit",
                                                       event_time=119980, eligible_at=120180))
                    at, earliest = 120180, 119990
                    issues = [(119990, "UNRESOLVED", dict(reason="PENDING_EXIT", source_id="lost",
                                                          interval=(119990, 119991), uncertain_from=119990))]
                elif cause == "blocked":
                    r.process(payment(230, 1, "tie", 220))
                    earliest = 220
                    issues = [(230, "UNRESOLVED", dict(reason="FUNDING", source_id="tie",
                                                      interval=(220, 221), uncertain_from=220))]
                    blocked = [(450, "EXIT_BLOCKED", dict(reason="STOP", interval=(450, 451),
                                                          order_id="r:exit", trade_id="trade",
                                                          quote_id="exit"))]
                    outcome = blocked
                else:
                    earliest = 450
                    issues = [(450, "UNRESOLVED", dict(reason="SIZE", interval=(450, 451),
                                                      uncertain_from=450, quote_id="exit"))]
                    outcome = issues.copy()
                if cause != "lost":
                    r.process(trade(250, stop))
                m = mark(at-10, price)
                r.process(m)
                if cause != "lost":
                    r.process(quote(450, stop, side, ".09" if cause == "size" else ".10", name="exit"))
                if not to_limit:
                    amount, cash = ("-.49", "9999.51") if short else ("-9750.99", "249.01")
                f = payment(at, amount, effective=at-1 if early else at)
                r.process(f)
                with patch(MONITOR, wraps=margin_state) as spy:
                    r.advance(at)
                    self.assertEqual(spy.call_count, 1 if early else 0)
                self.duplicate(r, f)
                self.assertEqual(rows(r, "EXIT_BLOCKED"), blocked)
                checks = [safe(short, m)]
                if not early:
                    excluded = (at, "EXCLUDED", dict(reason="UNRESOLVED", exposure="UNCERTAIN",
                                                     interval=(at, None), source_id="f",
                                                     effective_at=at, amount=D(amount)))
                    self.assertEqual([t for t in r.trace if t.time == at], outcome + [excluded])
                    self.holding(r, short, checks, 10000, pending=pending, issues=issues)
                    continue
                if to_limit:
                    checks.append(breach(short, at, m))
                    issues.append(frozen(at, earliest=earliest))
                else:
                    checks.append(check(True, at, "SAFE", m, "-.49", "99.51", "99.5", ".01") if short else
                                  check(False, at, "SAFE", m, "-9750.99", "49.01", 49, ".01"))
                funding = (at, "FUNDING", dict(event_id="r:funding:f", source_id="f", effective_at=at-1,
                                               amount=D(amount), cash=D(cash)))
                expected = outcome + [checks[-1], funding] + ([issues[-1]] if to_limit else [])
                self.assertEqual([t for t in r.trace if t.time == at], expected)
                self.holding(r, short, checks, cash, posted(amount), pending=pending, issues=issues)

    def test_exit_and_late_funding_while_flat(self):
        for short, stop, side, _, amount, _ in SIDES:
            for receipt in (450, 460):
                with self.subTest(short=short, receipt=receipt):
                    r = opened(short)
                    r.process(trade(250, stop))
                    r.process(quote(450, stop, side, name="exit"))
                    if receipt == 450:
                        r.process(payment(450, "-.49", effective=440))
                    r.advance(450)
                    with patch(MONITOR, wraps=margin_state) as spy:
                        r.process(mark(451, 200000 if short else 1))
                        r.process(Mark("late", C, 445, 452, 210000))
                        if receipt == 460:
                            r.process(payment(460, amount, effective=440))
                        r.conclude(460)
                        spy.assert_not_called()
                    if receipt == 450:
                        checks = [check(short, 450, "STALE_MARK", MARK, "-.49")]
                        cash, debit = "9799.51", "-.49"
                    else:
                        checks = []
                        cash, debit = ("9799.50" if short else 49), amount
                    self.assertEqual(rows(r, "MARGIN"), checks)
                    self.assertEqual(rows(r, "UNRESOLVED"), [])
                    self.assertEqual(rows(r, "TRIGGER"), [PENDING])
                    self.assertEqual(r.account.events, (entry(short, qty=".10"), reduction(short, stop, ".10"),
                                                        posted(debit)))
                    self.assertEqual((r.position, r.cash, r.protection, r.pending_exit, r.status),
                                     (0, D(cash), None, None, "HEALTHY"))

    def test_safe_check_precedes_exit_and_preserves_posting_order(self):
        for short, stop, side, price, *_ in SIDES:
            with self.subTest(short=short):
                r = opened(short)
                r.process(trade(250, stop))
                m = mark(450, price)
                r.process(m)
                r.process(quote(450, stop, side, name="exit"))
                r.process(payment(450, "-.49", effective=445))
                r.advance(450)
                expected = (check(True, 450, "SAFE", m, "-.49", "99.51", "99.50", ".01") if short else
                            check(False, 450, "SAFE", m, "-.49", "9799.51", 49, "9750.51"))
                self.assertEqual(rows(r, "MARGIN"), [expected])
                self.assertEqual([t.kind for t in r.trace[-3:]], ["MARGIN", "FILL", "FUNDING"])
                self.assertEqual(rows(r, "FILL")[-1].data["cash"], 9800)
                self.assertEqual(r.account.events, (entry(short, qty=".10"), reduction(short, stop, ".10"),
                                                    posted("-.49")))
                self.assertEqual((r.position, r.cash, r.pending_exit, r.protection, r.status),
                                 (0, D("9799.51"), None, None, "HEALTHY"))

    def test_opening_mark_with_debit_and_replacement(self):
        for short, _, _, price, amount, cash in SIDES:
            new = mark(310, 150000 if short else 100000, "better")
            for order in permutations((new, payment(310, amount))):
                with self.subTest(short=short, first=order[0].source_id):
                    r = opened(short)
                    m = mark(300, price)
                    r.process(m)
                    for record in order:
                        r.process(record)
                    r.advance(310)
                    self.holding(r, short, [safe(short, m), breach(short, 310, m)], cash,
                                 posted(amount), issues=(frozen(310),))

    def test_simultaneous_receipts_count_debits_before_all_credits(self):
        for short, _, _, price, amount, _ in SIDES:
            for effective in (305, 310):
                credit = payment(310, 1, "credit", effective)
                for order in permutations((credit, payment(310, amount))):
                    with self.subTest(short=short, effective=effective, first=order[0].source_id):
                        r = opened(short)
                        m = mark(300, price)
                        r.process(m)
                        for record in order:
                            r.process(record)
                        r.advance(310)
                        events = (posted(1, "credit"), posted(amount))
                        if order[0] is not credit:
                            events = events[::-1]
                        self.holding(r, short, [safe(short, m), breach(short, 310, m)],
                                     "10000.50" if short else 250, *events, issues=(frozen(310),))

    def test_late_payments_around_breach_with_or_without_trigger(self):
        for short, stop, _, price, amount, _ in SIDES:
            for pending in (None, PENDING):
                with self.subTest(short=short, pending=pending):
                    r = opened(short)
                    if pending:
                        r.process(trade(250, stop))
                    m = mark(300, price)
                    r.process(m)
                    r.process(payment(310, amount))
                    early = payment(320, -1, "early", 309)
                    r.process(early)
                    r.process(payment(320, -1, "at", 310))
                    r.advance(320)
                    self.duplicate(r, early)
                    self.assertEqual(rows(r, "EXCLUDED"), [(320, "EXCLUDED", dict(
                        reason="UNRESOLVED", exposure="UNCERTAIN", interval=(310, None),
                        source_id="at", effective_at=310, amount=-1))])
                    self.holding(r, short, [safe(short, m), breach(short, 310, m)],
                                 "9998.50" if short else 248, posted(amount), posted(-1, "early"),
                                 pending=pending, issues=(frozen(310),))

    def test_payment_effective_one_millisecond_after_breach_is_uncertain(self):
        for short, _, _, price, amount, cash in SIDES:
            with self.subTest(short=short):
                r = opened(short)
                m = mark(300, price)
                r.process(m)
                r.process(payment(310, amount))
                r.process(payment(320, -1, "after", 311))
                r.advance(320)
                self.assertEqual(rows(r, "EXCLUDED"), [(320, "EXCLUDED", dict(
                    reason="UNRESOLVED", exposure="UNCERTAIN", interval=(310, None),
                    source_id="after", effective_at=311, amount=-1))])
                self.holding(r, short, [safe(short, m), breach(short, 310, m)], cash,
                             posted(amount), issues=(frozen(310),))

    def test_payment_from_before_entry_does_not_cause_a_check(self):
        for short, _, _, price, amount, _ in SIDES:
            with self.subTest(short=short):
                r = opened(short)
                m = mark(300, price)
                r.process(m)
                r.process(payment(310, amount, effective=219))
                with patch(MONITOR, wraps=margin_state) as spy:
                    r.advance(310)
                    spy.assert_not_called()
                self.assertEqual(rows(r, "EXCLUDED"), [(310, "EXCLUDED", dict(
                    reason="NOT_HELD", exposure="FLAT", source_id="f", effective_at=219, amount=D(amount)))])
                self.holding(r, short, [safe(short, m)], 10000)

    def test_posting_rounds_each_payment_and_includes_zero(self):
        for short, _, _, price, _, _ in SIDES:
            with self.subTest(short=short):
                r = opened(short)
                m = mark(300, price)
                r.process(m)
                r.process(payment(301, 0, "zero"))
                amount = "-.499999985" if short else "-9750.999999985"
                r.process(payment(310, amount))
                r.process(payment(310, "-.000000005", "half"))
                r.advance(310)
                checks = [safe(short, m),
                          check(True, 301, "SAFE", m, 0, 100, "99.50", ".50") if short else
                          check(False, 301, "SAFE", m, 0, 9800, 49, 9751),
                          check(True, 310, "SAFE", m, "-.49999998", "99.50000002", "99.50", ".00000002")
                          if short else check(False, 310, "SAFE", m, "-9750.99999998",
                                              "49.00000002", 49, ".00000002")]
                events = (posted(0, "zero"), posted(amount), posted("-.000000005", "half"))
                self.holding(r, short, checks, "9999.50000002" if short else "249.00000002", *events)
                r.process(payment(311, "-.000000015", "round"))
                r.advance(311)
                self.holding(r, short, checks + [breach(short, 311, m)], "9999.5" if short else 249,
                             *events, posted("-.000000015", "round"), issues=(frozen(311),))

    def test_quiet_repair_with_and_without_a_new_mark(self):
        for short, _, _, price, amount, cash in SIDES:
            for fresh in (False, True):
                with self.subTest(short=short, fresh=fresh):
                    r = opened(short, quote_age_ms=3*M)
                    r.process(GapStart("gap", C, M))
                    r.process(payment(90000, amount))
                    r.process(mark(119999, price, "gap-mark"))
                    r.process(GapEnd("end", C, 2*M))
                    r.process(Mark("delayed", C, 119999, 120001, price))
                    m = mark(120001, price)
                    if fresh:
                        r.process(m)
                    r.advance(120001)
                    checks = [safe(short, m)] if fresh else []
                    self.holding(r, short, checks, 10000, status="RECOVERING")
                    repair(r, bar(prices=QUIET), at=120002)
                    checks.append(breach(short, 120002, m) if fresh else
                                  check(short, 120002, "NO_MARK", None, amount))
                    self.assertLess(r.trace.index(checks[-1]), r.trace.index(rows(r, "FUNDING")[0]))
                    self.holding(r, short, checks, cash, posted(amount),
                                 issues=(frozen(120002),) if fresh else ())

    def test_mark_at_gap_end_in_either_order(self):
        for short, *_ in SIDES:
            m, result = adverse(short, 2*M)
            for order in permutations((GapEnd("end", C, 2*M), m)):
                with self.subTest(short=short, first=order[0].source_id):
                    r = opened(short)
                    checks, events = funded_long(r, short)
                    r.process(GapStart("gap", C, M))
                    for record in order:
                        r.process(record)
                    r.advance(2*M)
                    self.holding(r, short, checks + [result], 10000 if short else 249, *events,
                                 issues=(frozen(2*M),))

    def test_mark_current_just_before_gap_start_is_not_carried_into_gap(self):
        for short, _, _, price, *_ in SIDES:
            with self.subTest(short=short):
                r = opened(short)
                m = mark(300, price)
                r.process(m)
                r.process(GapStart("gap", C, 300))
                r.process(payment(300, 1, effective=299))
                r.process(payment(301, 1, "late", 299))
                r.advance(301)
                first = (check(True, 300, "SAFE", m, 1, 101, "99.5", "1.5") if short else
                         check(False, 300, "SAFE", m, 1, 9801, 49, 9752))
                self.holding(r, short, [first, check(short, 301, "NO_MARK", None, 2)],
                             10002, posted(1), posted(1, "late"), status="RECOVERING")

    def test_opening_mark_survives_gap_start_for_that_millisecond(self):
        for short, _, _, price, amount, cash in SIDES:
            for order in permutations((GapStart("gap", C, 310), payment(310, amount, effective=309))):
                with self.subTest(short=short, first=order[0].source_id):
                    r = opened(short)
                    m = mark(300, price)
                    r.process(m)
                    for record in order:
                        r.process(record)
                    r.advance(310)
                    self.assertEqual([t.kind for t in r.trace if t.time == 310],
                                     ["GAP_START", "MARGIN", "FUNDING", "UNRESOLVED"])
                    self.holding(r, short, [safe(short, m), breach(short, 310, m)], cash,
                                 posted(amount), issues=(frozen(310),))

    def test_quiet_repair_cannot_trigger_a_kept_trade_after_breach(self):
        for short, stop, *_ in SIDES:
            for breached in (False, True):
                with self.subTest(short=short, breached=breached):
                    r = opened(short)
                    checks, events = funded_long(r, short)
                    gap(r)
                    r.process(trade(120000, stop, event=59999))
                    if breached:
                        m, result = adverse(short, 120001)
                        r.process(m)
                        checks.append(result)
                    r.advance(120001)
                    before = r.trace
                    repair(r, bar(prices=QUIET), at=120002)
                    if breached:
                        self.assertEqual(r.trace, before)
                        self.holding(r, short, checks, 10000 if short else 249, *events,
                                     issues=(frozen(120001),))
                    else:
                        pending = (120002, "TRIGGER", dict(reason="STOP", trade_id="trade", order_id="r:exit",
                                                          event_time=59999, eligible_at=120202))
                        self.assertEqual([t.kind for t in r.trace[len(before):]],
                                         ["REPAIRED", "NO_HIT", "TRIGGER"])
                        self.holding(r, short, checks, 10000 if short else 249, *events, pending=pending)

    def test_breach_before_repair_moves_cutoff_only_for_crossing(self):
        for short, _, _, _, amount, _ in SIDES:
            for hit in (False, True):
                with self.subTest(short=short, hit=hit):
                    r = opened(short)
                    checks, events = funded_long(r, short)
                    r.process(GapStart("gap", C, M))
                    r.process(payment(90000, amount))
                    r.process(GapEnd("end", C, 2*M))
                    m, result = adverse(short, 120001)
                    r.process(m)
                    r.advance(120001)
                    self.assertEqual((r.status, rows(r, "MARGIN")), ("UNRESOLVED", checks + [result]))
                    repair(r, bar(prices=HIT if hit else QUIET), at=120002)
                    if hit:
                        self.assertEqual(rows(r, "EXIT_BLOCKED"), [(120002, "EXIT_BLOCKED", dict(
                            interval=(M, 2*M), order_id="r:exit", reason="STOP", bar_id="bar", minute=M))])
                        self.assertEqual(rows(r, "EXCLUDED"), [(120002, "EXCLUDED", dict(
                            reason="UNRESOLVED", exposure="UNCERTAIN", interval=(M, None),
                            source_id="f", effective_at=90000, amount=D(amount)))])
                        cash = 10000 if short else 249
                    else:
                        self.assertEqual(rows(r, "EXIT_BLOCKED"), [])
                        self.assertEqual(rows(r, "EXCLUDED"), [])
                        events += (posted(amount),)
                        cash = "9999.50" if short else -9502
                    self.holding(r, short, checks + [result], cash, *events, issues=(frozen(120001),))

    def test_no_mark_for_funding_before_estimated_exit(self):
        for short, stop, _, _, amount, _ in SIDES:
            for live in (False, True):
                with self.subTest(short=short, live=live):
                    r = opened(short)
                    r.process(GapStart("gap", C, M))
                    r.process(payment(90000, amount))
                    r.process(GapEnd("end", C, 3*M))
                    if live:
                        r.process(mark(3*M, 200000 if short else 1))
                    repair(r, bar(prices=QUIET), bar(2*M, HIT, "hit"), at=3*M)
                    self.assertEqual(rows(r, "MARGIN"), [check(short, 3*M, "NO_MARK", None, amount)])
                    self.assertEqual([t.kind for t in r.trace[-3:]], ["MARGIN", "FUNDING", "FILL"])
                    self.assertEqual(rows(r, "UNRESOLVED"), [])
                    self.assertEqual(r.account.events, (entry(short, qty=".10"), posted(amount),
                                                        reduction(short, stop, ".10")))
                    self.assertEqual((r.cash, r.position, r.status, r.protection, r.pending_exit),
                                     (D("9799.5" if short else 49), 0, "HEALTHY", None, None))

    def test_released_and_waiting_payments_share_one_check(self):
        for short, _, _, price, amount, _ in SIDES:
            for early in (False, True):
                with self.subTest(short=short, early=early):
                    r = opened(short)
                    gap(r)
                    m = mark(120001, price)
                    r.process(m)
                    r.process(payment(120002, amount, effective=90000))
                    r.process(payment(120002, 1, "credit", 59999 if early else 120002))
                    repair(r, bar(prices=QUIET), at=120002)
                    self.holding(r, short, [safe(short, m), breach(short, 120002, m)],
                                 "10000.50" if short else 250, posted(amount), posted(1, "credit"),
                                 issues=(frozen(120002),))

    def test_repair_orders_released_payments_and_waiting_debits_by_effective_time(self):
        for short, _, _, price, amount, _ in SIDES:
            for credit, debit, received, repair_first, passed in (
                (80000, 90000, 90000, False, True),
                (90000, 80000, 90000, False, False),
                (90000, 90000, 90000, False, False),
                (80000, 120002, 120002, False, True),
                (80000, 120002, 120002, True, True),
                (80000, 59999, 120002, False, False),
            ):
                with self.subTest(short=short, credit=credit, debit=debit, repair_first=repair_first):
                    r = opened(short)
                    r.process(GapStart("gap", C, M))
                    r.process(payment(90000, 1, "credit", credit))
                    f = payment(received, amount, effective=debit)
                    if received == 90000:
                        r.process(f)
                    r.process(GapEnd("end", C, 2*M))
                    m = mark(120001, price)
                    r.process(m)
                    batch = Backfill("batch", C, 120002, (bar(prices=QUIET),))
                    if received == 90000:
                        r.process(batch)
                    else:
                        for record in ((batch, f) if repair_first else (f, batch)):
                            r.process(record)
                    r.advance(120002)
                    events = (posted(1, "credit"), posted(amount))
                    if received == 90000 and debit < credit:
                        events = events[::-1]
                    last = breach(short, 120002, m)
                    if passed:
                        last = (check(True, 120002, "SAFE", m, ".5", "100.5", "99.5", 1) if short else
                                check(False, 120002, "SAFE", m, -9750, 50, 49, 1))
                    self.assertEqual([t.kind for t in r.trace if t.kind in ("MARGIN", "FUNDING")],
                                     ["MARGIN", "MARGIN", "FUNDING", "FUNDING"])
                    self.holding(r, short, [safe(short, m), last], "10000.50" if short else 250,
                                 *events, issues=() if passed else (frozen(120002),))

    def test_conclusion_releases_held_payment_before_pending_eligibility(self):
        for short, stop, _, price, amount, cash in SIDES:
            for effective, replaced, advance in ((119995, False, False), (120100, False, False),
                                                 (119995, True, False), (119995, True, True),
                                                 (120100, True, False), (120100, True, True)):
                with self.subTest(short=short, effective=effective, replaced=replaced, advance=advance):
                    r = opened(short)
                    r.process(trade(119980, stop))
                    gap(r, 119990, 120000)
                    m = mark(120001, price)
                    r.process(m)
                    checks = [safe(short, m)]
                    if replaced:
                        better = mark(120100, 100000, "better")
                        r.process(better)
                        checks.append(check(short, 120100, "SAFE", better, 0, 10000, 50, 9950))
                    r.process(payment(120100, amount, effective=effective))
                    if advance:
                        r.advance(120100)
                        self.assertEqual(rows(r, "MARGIN"), checks)
                        self.assertEqual(r.account.funding, 0)
                    r.conclude(120100)
                    issues = (
                        (119990, "UNRESOLVED", dict(reason="PENDING_EXIT", source_id="lost",
                                                    interval=(119990, 119991), uncertain_from=119990)),
                        (120100, "UNRESOLVED", dict(reason="UNREPAIRED", interval=(119990, 120000),
                                                    uncertain_from=119990)),
                        frozen(120100, earliest=119990),
                    )
                    pending = (119980, "TRIGGER", dict(reason="STOP", trade_id="trade", order_id="r:exit",
                                                       event_time=119980, eligible_at=120180))
                    self.assertEqual([t.kind for t in r.trace[-3:]], ["MARGIN", "FUNDING", "UNRESOLVED"])
                    self.holding(r, short, checks + [breach(short, 120100, m)],
                                 cash, posted(amount), pending=pending, issues=issues)

    def test_conclusion_releases_payment_without_post_gap_mark(self):
        for short, stop, _, _, amount, cash in SIDES:
            with self.subTest(short=short):
                r = opened(short)
                r.process(trade(119980, stop))
                gap(r, 119990, 120000)
                r.process(payment(120100, amount, effective=119995))
                r.conclude(120100)
                self.assertEqual(rows(r, "MARGIN"), [check(short, 120100, "NO_MARK", None, amount)])
                self.assertEqual([t.kind for t in r.trace[-2:]], ["MARGIN", "FUNDING"])
                self.assertEqual(r.account.events, (entry(short, qty=".10"), posted(amount)))
                self.assertEqual((r.cash, r.status), (D(cash), "UNRESOLVED"))

    def test_second_advance_without_pretrade_is_unchanged(self):
        for short, *_ in SIDES:
            with self.subTest(short=short):
                r = ResearchRun("r", replace(OPTIONS, pretrade=None), 10000)
                for record in opening(short)[1:]:
                    r.process(record)
                r.advance(220)
                before = snapshot(r)
                r.advance(220)
                self.assertEqual(snapshot(r), before)

    def test_second_advance_does_not_repeat_mark_check(self):
        for short, _, _, price, *_ in SIDES:
            with self.subTest(short=short):
                r = opened(short)
                m = mark(300, price)
                r.process(m)
                r.advance(300)
                self.holding(r, short, [safe(short, m)], 10000)
                before = snapshot(r)
                with patch(MONITOR, wraps=margin_state) as spy:
                    r.advance(300)
                    spy.assert_not_called()
                self.assertEqual(snapshot(r), before)

    def test_already_unresolved_and_uncertain_payments(self):
        for short, stop, side, price, amount, cash in SIDES:
            for small in (False, True):
                with self.subTest(short=short, small=small):
                    if small:
                        r = opened(short)
                        r.process(trade(250, stop))
                        r.process(quote(450, stop, side, ".09", name="small"))
                        issue = (450, "UNRESOLVED", dict(reason="SIZE", interval=(450, 451),
                                                         uncertain_from=450, quote_id="small"))
                        r.process(payment(451, amount, "uncertain", 450))
                    else:
                        r = ResearchRun("r", OPTIONS, 10000)
                        for record in opening(short):
                            r.process(record)
                        r.process(payment(220, amount, "uncertain"))
                        issue = (220, "UNRESOLVED", dict(reason="FUNDING", interval=(220, 221),
                                                         uncertain_from=220, source_id="uncertain"))
                    m = mark(460, price)
                    r.process(m)
                    r.advance(460)
                    self.assertEqual(rows(r, "EXCLUDED")[0].data["exposure"], "UNCERTAIN")
                    self.holding(r, short, [safe(short, m)], 10000, issues=(issue,),
                                 pending=PENDING if small else None)
                    r.process(payment(470, amount, effective=449))
                    r.advance(470)
                    self.holding(r, short, [safe(short, m), breach(short, 470, m)], cash, posted(amount),
                                 issues=(issue, frozen(470, earliest=450 if small else 220)),
                                 pending=PENDING if small else None)

    def test_only_last_trade_triggers_configured_target(self):
        for short, target, side, price, maintenance, buffer in (
            (True, 96000, "ask", 95000, "47.5", "10452.5"),
            (False, 104000, "bid", 105000, "52.5", "10447.5"),
        ):
            with self.subTest(short=short):
                r = opened(short, short=Levels(102000, 96000), long=Levels(98000, 104000))
                m = mark(300, price)
                r.process(m)
                r.process(quote(300, target, side, name="early"))
                r.advance(500)
                self.assertEqual(rows(r, "MARGIN"), [check(short, 300, "SAFE", m, 0, 10500,
                                                           maintenance, buffer)])
                self.assertEqual((rows(r, "TRIGGER"), r.pending_exit, r.account.events),
                                 ([], None, (entry(short, qty=".10"),)))
                r.process(trade(600, target))
                self.assertEqual(r.pending_exit, (600, "TRIGGER", dict(
                    reason="TARGET", trade_id="trade", order_id="r:exit", event_time=600, eligible_at=800)))
                r.process(quote(800, target, side, name="exit"))
                r.advance(800)
                self.check_exit(r, short, "TARGET", target, 0, 10400, rate=0, entry_fee=0, minute=None, at=800)

    def test_only_last_trade_triggers_stop_before_and_after_quiet_repair(self):
        for short, stop, side, near, far in (
            (False, 96000, "bid", (95000, "5937.5", "29.6875", "5907.8125"),
             (1000, "62.5", ".3125", "62.1875")),
            (True, 104000, "ask", (105000, "5937.5", "32.8125", "5904.6875"),
             (199000, "62.5", "62.1875", ".3125")),
        ):
            with self.subTest(short=short):
                r = opened(short, config=CONFIG)
                checks = []
                for at in (300, 120010):
                    if at > M:
                        gap(r)
                        repair(r, bar(prices=QUIET))
                    for t, (price, equity, maintenance, buffer) in ((at, near), (at+1, far)):
                        m = mark(t, price, f"m{t}")
                        r.process(quote(t, stop, side, ".0625", name=f"q{t}"))
                        r.process(m)
                        r.advance(t)
                        checks.append(check(short, t, "SAFE", m, 0, equity, maintenance, buffer, qty=".0625"))
                        self.holding(r, short, checks, 10000, stop=stop, qty=".0625")
                r.process(trade(120300, stop))
                pending = (120300, "TRIGGER", dict(reason="STOP", trade_id="trade", order_id="r:exit",
                                                   event_time=120300, eligible_at=120500))
                self.holding(r, short, checks, 10000, stop=stop, qty=".0625", pending=pending)
                r.process(quote(120500, stop, side, ".0625", name="exit"))
                r.advance(120500)
                self.assertEqual(rows(r, "TRIGGER"), [pending])
                self.assertEqual([t.time for t in rows(r, "FILL")], [220, 120500])
                self.assertEqual(rows(r, "MARGIN"), checks)
                self.assertEqual(rows(r, "UNRESOLVED"), [])
                self.assertEqual(r.account.events, (entry(short), reduction(short, stop)))
                self.assertEqual((r.position, r.cash, r.protection, r.pending_exit, r.status),
                                 (0, 9750, None, None, "HEALTHY"))

    def test_arguments_use_filled_size_and_price_and_rounded_funding(self):
        for short, price, qty in ((True, 100500, ".0607"), (False, 99500, ".0608")):
            with self.subTest(short=short), patch(MONITOR, wraps=margin_state) as spy:
                r = opened(short, price, CONFIG, gap_allowance=10, taker_fee_rate=".0005",
                           pretrade=PreTrade("swing", "2.5", ".006"))
                spy.assert_not_called()
                r.process(mark(300, 101000))
                r.process(payment(310, "-.500000006"))
                r.advance(310)
                terms = dict(side="short" if short else "long", entry=D(price), quantity=D(qty),
                             leverage=1, mark=D(101000), maintenance_rate=D(".006"))
                self.assertEqual(spy.call_args_list, [call(**terms, settled_funding=D(0)),
                                                      call(**terms, settled_funding=D("-.50000001"))])
                self.assertEqual(r.account.funding, D("-.50000001"))

    @patch(MONITOR)
    def test_no_monitor_without_option(self, spy):
        for short, stop, side, *_ in SIDES:
            r = ResearchRun("r", replace(OPTIONS, pretrade=None, quantity=".10000"), 10000)
            r.process(signal(short, price=100000))
            r.process(quote(215, "100000.000", "bid" if short else "ask"))
            r.process(payment(230, -9950))
            r.process(trade(250, stop))
            r.process(quote(450, stop, side, name="exit"))
            r.conclude(450)
            self.assertEqual([t.kind for t in r.trace],
                             ["DECISION", "CREATED", "FILL", "FUNDING", "TRIGGER", "FILL"])
            self.assertEqual((str(r.account.events[0].quantity), str(r.account.events[0].price),
                              str(r.cash), r.status), ("0.10000", "100000.000", "-150.00000000", "HEALTHY"))
        spy.assert_not_called()

    def test_unexpected_error_does_not_consume_open_instant_or_next_id(self):
        for short, _, _, price, amount, cash in SIDES:
            with self.subTest(short=short):
                r = opened(short)
                m = mark(300, price)
                r.process(m)
                r.process(mark(310, 100000, "replacement"))
                r.process(payment(310, amount))
                before = snapshot(r)
                next_record = mark(311, 100000, "next")
                problem = RuntimeError("margin failed")
                with patch(MONITOR, side_effect=problem), self.assertRaises(RuntimeError) as caught:
                    r.process(next_record)
                self.assertIs(caught.exception, problem)
                self.assertEqual(snapshot(r), before)
                self.assertEqual(r.process(next_record), "accepted")
                r.advance(311)
                self.holding(r, short, [safe(short, m), breach(short, 310, m)], cash, posted(amount),
                             issues=(frozen(310),))

    def test_verdict_takes_precedence_over_reported_buffer(self):
        def rounded(**kwargs):
            return replace(margin_state(**kwargs), buffer=D(0))

        r = opened(True)
        m = mark(300, 199000)
        r.process(m)
        with patch(MONITOR, side_effect=rounded):
            r.advance(300)
        self.holding(r, True, [check(True, 300, "SAFE", m, 0, 100, "99.5", 0)], 10000)

    def test_ordinary_credit_cannot_hide_a_debit_released_by_conclude(self):
        for short, stop, _, price, amount, _ in SIDES:
            m = mark(120001, price)
            cases = (
                ((1,), amount, "10000.50" if short else 250,
                 (1, 101, "99.5", "1.5") if short else (1, 9801, 49, 9752)),
                ((1, "-.25"), "-.25" if short else "-9750.75", "10000.50" if short else 250,
                 (".75", "100.75", "99.5", "1.25") if short else (".75", "9800.75", 49, "9751.75")),
                ((".000000015",), amount, "9999.50000002" if short else "249.00000002",
                 (".00000002", "100.00000002", "99.5", ".50000002") if short else
                 (".00000002", "9800.00000002", 49, "9751.00000002")),
            )
            for (ordinary, held, cash, passed), advance in product(cases, (False, True)):
                with self.subTest(short=short, ordinary=ordinary, advance=advance):
                    r = opened(short)
                    r.process(trade(119980, stop))
                    r.process(GapStart("lost", C, 119990))
                    r.process(payment(119995, held))
                    r.process(GapEnd("back", C, 120000))
                    r.process(m)
                    for i, value in enumerate(ordinary):
                        r.process(payment(120100, value, f"ordinary{i}", 119989))
                    if advance:
                        r.advance(120100)
                    r.conclude(120100)
                    r.process(payment(120101, 2, "late", 120100))
                    r.advance(120101)
                    self.assertEqual(r.cash, D(cash))
                    self.assertEqual(rows(r, "MARGIN"), [safe(short, m), check(short, 120100, "SAFE", m, *passed),
                                                         breach(short, 120100, m)])
                    self.assertEqual([t for t in rows(r, "UNRESOLVED") if t.data["reason"] == "MARGIN"],
                                     [frozen(120100, earliest=119990)])
                    self.assertEqual(r.position, D("-.10" if short else ".10"))
                    self.assertEqual(r.pending_exit, (119980, "TRIGGER", dict(
                        reason="STOP", trade_id="trade", order_id="r:exit", event_time=119980, eligible_at=120180)))
                    self.assertEqual(rows(r, "EXCLUDED"), [(120101, "EXCLUDED", dict(
                        reason="UNRESOLVED", exposure="UNCERTAIN", interval=(120100, None),
                        source_id="late", effective_at=120100, amount=2))])

    def test_every_kind_of_check_uses_the_same_rules(self):
        terms = replace(OPTIONS, quantity=".06", quote_age_ms=100, pretrade=PreTrade("day", 1, ".01"))
        kinds = (("holding", 400), ("unresolved", 400), ("pending", 400), ("exit due", 450),
                 ("exit later", 470), ("waiting", 120200), ("repair", 120200), ("conclude", 120150))
        causes = (
            ("debit", "BREACH", ("-.50", "99.50", "99.50", 0), (-4851, 49, 49, 0)),
            ("passed", "SAFE", ("-.19", "99.81", "99.50", ".31"), ("-4850.69", "49.31", 49, ".31")),
            ("stale", "STALE_MARK", ("-.20",), ("-4850.70",)),
            ("marks", "BREACH", ("-.25", "64.75", "99.85", "-35.10"),
             ("-4850.75", "34.25", "48.85", "-14.60")),
            ("both", "BREACH", ("-.50", "99.30", "99.502", "-.202"), (-4851, "48.80", "48.998", "-.198")),
        )
        for short, stop, side, price, *_ in SIDES:
            fill, initial = (100500, "-.25") if short else (99500, "-4850.75")
            updates = {
                "marks": (199500, 199700, 199600, 100000) if short else (97900, 97700, 97800, 100000),
                "both": (199002, 199004, 199001, 100000) if short else (97998, 97996, 97999, 100000),
            }
            for (kind, at), (cause, result, sell, buy) in product(kinds, causes):
                if kind == "conclude" and cause == "marks":
                    continue
                with self.subTest(short=short, kind=kind, cause=cause):
                    r = ResearchRun("r", terms, 10000)
                    for record in opening(short, fill):
                        r.process(record)
                    r.process(mark(216, 100000, "entry"))
                    r.process(payment(230, initial, "initial"))
                    exit_quote = kind in ("exit due", "exit later")
                    credit_at, debit_at = at-2, at-1
                    if kind == "unresolved":
                        r.process(payment(230, 1, "tie", 220))
                    elif kind == "pending" or exit_quote:
                        r.process(trade(250, stop))
                    elif kind in ("waiting", "repair"):
                        gap(r)
                        credit_at, debit_at = 59998, 90000 if kind == "repair" else 59999
                    elif kind == "conclude":
                        r.process(trade(119980, stop))
                        gap(r, 119990, 120000)
                        credit_at, debit_at = 119988, 119995

                    if cause in updates:
                        marks = [Mark(f"m{i}", C, at-100 if i < 2 else at, at, p)
                                 for i, p in enumerate(updates[cause])]
                        for update in marks:
                            r.process(update)
                        m = marks[1]
                    else:
                        m = mark(at-101 if cause == "stale" else at-100, price)
                        r.process(m)
                    if cause != "marks":
                        r.process(payment(at, ".30", "credit", credit_at))
                        debit = "-.239999995" if cause == "passed" else "-.249999995"
                        r.process(payment(at, debit, effective=debit_at))
                    if exit_quote:
                        r.process(quote(at, stop, side, name="exit"))
                    if kind == "repair":
                        r.process(Backfill("batch", C, at, (bar(prices=QUIET),)))
                    if kind == "conclude":
                        r.conclude(at)
                    else:
                        r.advance(at)

                    expected = check(short, at, result, m, *(sell if short else buy), qty=".05", price=fill)
                    self.assertEqual(rows(r, "MARGIN")[-1], expected)
                    flat = exit_quote and result != "BREACH"
                    self.assertEqual(r.position, 0 if flat else D("-.05" if short else ".05"))
                    self.assertEqual(len(rows(r, "FILL")), 2 if flat else 1)
                    self.assertEqual([t.time for t in rows(r, "UNRESOLVED") if t.data["reason"] == "MARGIN"],
                                     [at] if result == "BREACH" else [])

    def test_quote_withdrawal_keeps_the_mark(self):
        for (short, _, _, price, amount, cash), side in product(SIDES, ("ask", "bid")):
            with self.subTest(short=short, side=side):
                r = opened(short)
                m = mark(300, price)
                r.process(m)
                r.process(quote(305, None, side, None, name="withdrawn"))
                r.process(payment(310, amount))
                r.advance(310)
                self.holding(r, short, [safe(short, m), breach(short, 310, m)], cash,
                             posted(amount), issues=(frozen(310),))

    def test_conclude_counts_every_released_payment(self):
        for short, stop, _, price, amount, _ in SIDES:
            for amounts in ((amount, 1, 2), (1, amount, 2)):
                with self.subTest(short=short, amounts=amounts):
                    r = opened(short)
                    r.process(trade(119980, stop))
                    gap(r, 119990, 120000)
                    m = mark(120001, price)
                    r.process(m)
                    for i, value in enumerate(amounts):
                        r.process(payment(120050, value, f"f{i}", 119991+i))
                    r.conclude(120100)
                    self.assertEqual(r.cash, D("10002.50" if short else 252))
                    self.assertEqual(r.account.events, (entry(short, qty=".10"), posted(amounts[0], "f0"),
                                                        posted(amounts[1], "f1"), posted(2, "f2")))
                    if amounts[0] == amount:
                        self.assertEqual(rows(r, "MARGIN"), [safe(short, m), breach(short, 120100, m)])
                        self.assertEqual(rows(r, "UNRESOLVED")[-1], frozen(120100, earliest=119990))
                    else:
                        values = ("2.50", "102.50", "99.50", 3) if short else (-9748, 52, 49, 3)
                        checks = [safe(short, m), check(short, 120100, "SAFE", m, *values)]
                        self.assertEqual(rows(r, "MARGIN"), checks)
                        new = mark(120101, price, "new")
                        r.process(new)
                        r.conclude(120101)
                        self.assertEqual(rows(r, "MARGIN"), checks + [check(short, 120101, "SAFE", new, *values)])

    def test_breach_before_the_gap_is_not_judged_by_its_repair(self):
        for short, *_ in SIDES:
            with self.subTest(short=short):
                r = opened(short)
                checks, _ = funded_long(r, short)
                m, result = adverse(short, 300)
                r.process(m)
                gap(r)
                self.assertEqual(rows(r, "MARGIN"), checks + [result])
                self.assertEqual(rows(r, "UNRESOLVED"), [frozen(300)])
                before = r.trace
                self.assertEqual(repair(r, bar(prices=HIT), at=120002), "accepted")
                self.assertEqual(r.trace, before)

    def test_payment_after_an_estimated_exit_is_not_checked(self):
        for short, stop, *_ in SIDES:
            with self.subTest(short=short):
                r = opened(short)
                gap(r)
                r.process(payment(120002, -1, effective=59999))
                repair(r, bar(prices=HIT), at=120002)
                self.assertEqual(rows(r, "MARGIN"), [])
                self.assertEqual(r.account.events, (entry(short, qty=".10"), reduction(short, stop, ".10"),
                                                    posted(-1)))
                self.check_exit(r, short, "STOP", stop, 0, 9799, rate=0, entry_fee=0, at=120002, fill_cash=9800)

    def test_released_debit_prevents_an_exit_due_at_the_repair(self):
        terms = replace(OPTIONS, processing_ms=0, order_delay_ms=0)
        for short, stop, side, price, amount, cash in SIDES:
            for debit in (amount, "-.49" if short else "-9750.99"):
                with self.subTest(short=short, debit=debit):
                    r = ResearchRun("r", terms, 10000)
                    r.process(quote(9, 100000, "bid" if short else "ask"))
                    r.process(mark(10, 100000, "entry"))
                    r.process(signal(short, price=100000))
                    r.process(GapStart("lost", C, M))
                    r.process(payment(90000, debit))
                    r.process(GapEnd("back", C, 2*M))
                    m = mark(120001, price)
                    r.process(m)
                    r.process(trade(120001, stop))
                    r.process(quote(120002, stop, side, name="exit"))
                    repair(r, bar(prices=QUIET), at=120002)
                    last = "UNRESOLVED" if debit == amount else "FILL"
                    self.assertEqual([t.kind for t in r.trace if t.time == 120002],
                                     ["REPAIRED", "NO_HIT", "TRIGGER", "MARGIN", "FUNDING", last])
                    checks = [check(short, 10, "SAFE", mark(10, 100000, "entry"), 0, 10000, 50, 9950),
                              safe(short, m)]
                    if debit == amount:
                        pending = (120002, "TRIGGER", dict(reason="STOP", trade_id="trade", order_id="r:exit",
                                                          event_time=120001, eligible_at=120002))
                        self.holding(r, short, checks + [breach(short, 120002, m)], cash,
                                     posted(amount), pending=pending, issues=(frozen(120002),))
                    else:
                        values = ("99.51", "99.50", ".01") if short else ("49.01", 49, ".01")
                        checks.append(check(short, 120002, "SAFE", m, debit, *values))
                        self.assertEqual(rows(r, "MARGIN"), checks)
                        self.check_exit(r, short, "STOP", stop, 0, "9799.51" if short else "49.01",
                                        rate=0, entry_fee=0, minute=None, at=120002)
