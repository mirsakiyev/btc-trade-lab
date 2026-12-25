"""Whole-position requests in receipt order, including frozen exits."""

from dataclasses import FrozenInstanceError, replace
from decimal import Decimal as D
from itertools import product

from btclab.research import (
    Backfill, CloseRequest, ConflictError, GapEnd, GapStart, Levels, ResearchError, ResearchRun,
)
from . import test_liquidation as liquidation
from .fixtures import C, M, ReplayCase, bar, quote, rows, snapshot, trade
from .test_open_margin import (
    DUE, HIT, OPTIONS, QUIET, check, frozen, mark, mark_breach, opening, payment, posted, uncertain,
)
from .test_run_pretrade import entry, reduction


BASE = replace(OPTIONS, pretrade=None, quantity=".05")
FEES = replace(BASE, taker_fee_rate=".0005")
SIDES = ((False, "bid", 101000, 98000), (True, "ask", 99000, 102000))
REQUEST = CloseRequest("request", C, 300, 300)


def trigger(at=300, decided=300, due=500, name="request"):
    return (at, "TRIGGER", dict(reason="STRATEGY", request_id=name, order_id="r:exit",
                                event_time=decided, eligible_at=due))


def without_skips(r):
    *account, trace, protection, pending = snapshot(r)
    return (*account, tuple(t for t in trace if t.kind != "SKIPPED"), protection, pending)


class StrategyExitCase(ReplayCase):
    def check_fill(self, r, short, price, *, at=500, pending=trigger(), qty=".05", rate=0,
                   fee="0E-8", fees=0, gross=50, funding=0, cash="10050.00000000", fill_cash=None,
                   before=(), after=(), status="HEALTHY"):
        a = r.account
        self.assertEqual(a.events, (entry(short, qty=qty, rate=rate), *before,
                                    reduction(short, price, qty, rate), *after))
        self.assertEqual((r.cash, a.fees, a.gross_realized_pnl, a.funding, r.position,
                          r.protection, r.pending_exit, r.status),
                         (D(cash), D(fees), D(gross), D(funding), 0, None, None, status))
        source = pending[2]
        identity = (dict(request_id=source["request_id"]) if "request_id" in source
                    else dict(trade_id="trade"))
        fill = (at, "FILL", dict(
            signal_id="signal", order_id="r:exit", event_id="r:exit", evidence="QUOTE_BASED",
            model="quote", side="buy" if short else "sell", quantity=D(qty), reference=D(price),
            adjustment=D(0), price=D(price), rounding=D(0), fee_rate=D(rate), fee=D(fee),
            cash=D(cash if fill_cash is None else fill_cash), posted_at=at,
            basis="ask" if short else "bid", quote_id="exit", **identity,
            reason=source["reason"], triggered_at=pending[0]))
        self.assertEqual(rows(r, "TRIGGER"), [pending])
        self.assertEqual(rows(r, "FILL")[1:], [fill])
        self.assertEqual(repr(dict(rows(r, "TRIGGER")[0].data)), repr(source))
        self.assertEqual(repr(dict(rows(r, "FILL")[1].data)), repr(fill[2]))


class StrategyExits(StrategyExitCase):
    def play(self, records, at=500, *, config=BASE, skips=()):
        r = ResearchRun("r", config, 10000)
        for record in records:
            self.assertEqual(r.process(record), "accepted")
            self.duplicate(r, record)
        r.advance(at)
        for record in records:
            self.duplicate(r, record)
        self.assertEqual(rows(r, "SKIPPED"), [
            (req.available_at, "SKIPPED", dict(request_id=req.source_id, reason=reason,
                                               decided_at=req.decided_at))
            for req, reason in skips])
        if skips:
            control = ResearchRun("r", config, 10000)
            for record in records:
                if all(record != req for req, _ in skips):
                    control.process(record)
            control.advance(at)
            self.assertEqual(without_skips(r), snapshot(control))
        return r

    def later_quote(self, r, side):
        before = snapshot(r)
        at = r.clock + 300
        q = quote(at, 100000, side, name="later")
        r.process(q)
        r.advance(at)
        self.duplicate(r, q)
        self.assertEqual(snapshot(r), (*before[:6], at, *before[7:]))

    def holding(self, r, short, pending, *, status="HEALTHY", qty=".05", cash=10000,
                funding=0, events=()):
        a = r.account
        self.assertEqual(a.events, (entry(short, qty=qty), *events))
        self.assertEqual((r.cash, a.fees, a.gross_realized_pnl, a.funding, r.position,
                          r.protection, r.pending_exit, r.status),
                         (D(cash), 0, 0, D(funding), D("-"+qty if short else qty),
                          Levels(102000 if short else 98000), pending, status))
        self.assertEqual(rows(r, "TRIGGER"), [pending] if pending else [])
        self.assertEqual(len(rows(r, "FILL")), 1)
        if status == "UNRESOLVED":
            self.later_quote(r, "ask" if short else "bid")

    def test_price_fee_and_funding_before_the_exit(self):
        for short, side, price, _ in SIDES:
            with self.subTest(short=short):
                prefix = [*opening(short)[1:], REQUEST]
                q = quote(500, price, side, name="exit")
                self.check_fill(self.play([*prefix, q]), short, price)
                r = self.play([*prefix, payment(400, -1), q], config=FEES)
                fee, fees, cash = (("2.47500000", "4.975", "10044.02500000") if short else
                                   ("2.52500000", "5.025", "10043.97500000"))
                self.check_fill(r, short, price, rate=".0005", fee=fee, fees=fees, cash=cash,
                                funding=-1, before=(posted(-1),))

    def test_late_funding_at_the_exit_boundary(self):
        for (short, side, price, _), effective in product(SIDES, (499, 500, 501)):
            with self.subTest(short=short, effective=effective):
                f = payment(600, -1, effective=effective)
                r = self.play([*opening(short)[1:], REQUEST, quote(500, price, side, name="exit"), f], 600)
                if effective == 499:
                    self.check_fill(r, short, price, funding=-1, after=(posted(-1),),
                                    cash=10049, fill_cash="10050.00000000")
                    self.assertEqual(rows(r, "EXCLUDED"), [])
                elif effective == 500:
                    self.check_fill(r, short, price, status="UNRESOLVED")
                    self.assertEqual(rows(r, "EXCLUDED"), [uncertain(f, 500, end=501)])
                    self.later_quote(r, side)
                else:
                    self.check_fill(r, short, price)
                    self.assertEqual(rows(r, "EXCLUDED"), [(600, "EXCLUDED", dict(
                        reason="AFTER_EXIT", exposure="FLAT", source_id="f", effective_at=501, amount=-1))])

    def test_first_qualifying_quote(self):
        for short, side, price, _ in SIDES:
            prefix = opening(short)[1:]
            q = quote(400, price, side, name="exit")
            for records in ([REQUEST, q], [quote(250, price, side, name="exit"), REQUEST]):
                with self.subTest(short=short, first=records[0]):
                    r = self.play([*prefix, *records], 499)
                    self.holding(r, short, trigger())
                    r.advance(500)
                    self.check_fill(r, short, price)
            for records in (
                [quote(249, price, side, name="old"), REQUEST], [REQUEST],
                [REQUEST, quote(500, price, "bid" if short else "ask", name="other")],
                [REQUEST, replace(q, source_id="old"), quote(500, None, side, None, name="gone")],
            ):
                with self.subTest(short=short, records=records):
                    r = self.play([*prefix, *records])
                    self.holding(r, short, trigger())
                    next_price = 99500 if short else 100500
                    fresh = quote(700, next_price, side, name="exit")
                    r.process(fresh)
                    self.duplicate(r, fresh)
                    r.advance(700)
                    self.duplicate(r, fresh)
                    self.check_fill(r, short, next_price, at=700, gross=25, cash="10025.00000000")

    def test_small_quote_freezes_the_pending_exit(self):
        for short, side, price, _ in SIDES:
            with self.subTest(short=short):
                again = CloseRequest("again", C, 501, 501)
                r = self.play([*opening(short)[1:], REQUEST, quote(500, price, side, ".0499", name="exit"),
                               again], 501, skips=[(again, "UNRESOLVED")])
                self.assertEqual(rows(r, "UNRESOLVED"), [(500, "UNRESOLVED", dict(
                    reason="SIZE", interval=(500, 501), uncertain_from=500, quote_id="exit"))])
                self.holding(r, short, trigger(), status="UNRESOLVED")

    def test_first_exit_wins_and_flat_stays_flat(self):
        first = (290, "TRIGGER", dict(reason="STOP", trade_id="trade", order_id="r:exit",
                                      event_time=290, eligible_at=490))
        again = CloseRequest("again", C, 350, 350)
        flat = CloseRequest("flat", C, 600, 600)
        for short, side, price, stop in SIDES:
            q = quote(500, price, side, name="exit")
            for records, pending, skips in (
                ([REQUEST, trade(350, stop), q], trigger(), []),
                ([REQUEST, again, q], trigger(), [(again, "EXIT_PENDING")]),
                ([trade(290, stop), REQUEST, q], first, [(REQUEST, "EXIT_PENDING")]),
                ([REQUEST, trade(300, stop), q], trigger(), []),
                ([trade(300, stop), REQUEST, q], DUE, [(REQUEST, "EXIT_PENDING")]),
                ([REQUEST, q, trade(550, stop), quote(570, stop, side, name="more"), flat],
                 trigger(), [(flat, "FLAT")]),
            ):
                with self.subTest(short=short, records=records):
                    r = self.play([*opening(short)[1:], *records], 800, skips=skips)
                    self.check_fill(r, short, price, pending=pending)

    def test_decision_entry_and_deadline(self):
        for short, side, price, _ in SIDES:
            signal, entry_quote = opening(short)[1:]
            early = CloseRequest("early", C, 100, 100)
            for request, reason in ((early, "FLAT"), (replace(REQUEST, decided_at=219), "BEFORE_ENTRY"),
                                    (replace(REQUEST, decided_at=220), "BEFORE_ENTRY"),
                                    (replace(REQUEST, available_at=5301), "LATE")):
                with self.subTest(short=short, request=request):
                    records = [early, entry_quote] if request == early else [entry_quote, request]
                    r = self.play([signal, *records, quote(5501, price, side, name="exit")], 5501,
                                  skips=[(request, reason)])
                    self.holding(r, short, None)
            for request, expected, at in (
                (replace(REQUEST, decided_at=221), trigger(decided=221), 500),
                (replace(REQUEST, available_at=5300), trigger(5300, 300, 5500), 5500),
            ):
                with self.subTest(short=short, request=request):
                    q = quote(request.available_at, price, side, name="exit")
                    r = self.play([signal, entry_quote, request, q], at)
                    self.check_fill(r, short, price, at=at, pending=expected)

    def test_skip_priority_while_pending(self):
        old = CloseRequest("old", C, 220, 5301)
        late = CloseRequest("late", C, 300, 5301)
        for short, side, price, _ in SIDES:
            with self.subTest(short=short):
                q = quote(5501, price, side, name="exit")
                r = self.play([*opening(short)[1:], REQUEST, old, late, q], 5501,
                              skips=[(old, "BEFORE_ENTRY"), (late, "LATE")])
                self.check_fill(r, short, price, at=5501)

    def test_pending_at_gap_and_first_possible_fill(self):
        lost = GapStart("lost", C, M)
        for (short, side, price, stop), (at, due, end, prices) in product(SIDES, (
            (59900, 60100, 120000, HIT), (60000, 60200, 60100, QUIET),
        )):
            with self.subTest(short=short, at=at):
                records = [*opening(short)[1:], CloseRequest("request", C, at, at), lost]
                blocked, observed = [], []
                if end == 60100:
                    records += [GapEnd("back", C, end), quote(60200, price, side, name="exit")]
                    blocked.append((60200, "EXIT_BLOCKED", dict(
                        interval=(60200, 60201), order_id="r:exit", reason="STRATEGY",
                        request_id="request", quote_id="exit")))
                else:
                    records.append(GapEnd("back", C, end))
                    observed.append((120000, "CROSSING_OBSERVED", dict(
                        reason="STOP", level=stop, bar_id="bar", interval=(60000, 120000),
                        request_id="request", order_id="r:exit")))
                tie = payment(120000, -1, "tie", due)
                r = self.play([*records, payment(120000, -1, effective=due-1), tie,
                               Backfill("batch", C, 120000, (bar(prices=prices),))], 120000)
                self.assertEqual(rows(r, "UNRESOLVED"), [(60000, "UNRESOLVED", dict(
                    reason="PENDING_EXIT", source_id="lost", interval=(M, 60001), uncertain_from=M))])
                self.assertEqual(rows(r, "EXIT_BLOCKED"), blocked)
                self.assertEqual(rows(r, "CROSSING_OBSERVED"), observed)
                self.assertEqual(rows(r, "EXCLUDED"), [uncertain(tie, due)])
                self.holding(r, short, trigger(at, at, due), status="UNRESOLVED",
                             funding=-1, cash=9999, events=(posted(-1),))

    def test_gap_first_and_request_after_quiet_repair(self):
        same = CloseRequest("same", C, M, M)
        during = CloseRequest("during", C, 90000, 90000)
        repair = CloseRequest("repair", C, 119999, 120000)
        new = CloseRequest("new", C, 119999, 120001)
        batch = Backfill("batch", C, 120000, (bar(prices=QUIET),))
        for short, side, price, _ in SIDES:
            with self.subTest(short=short):
                r = self.play([*opening(short)[1:], GapStart("lost", C, M), same, during,
                               GapEnd("back", C, 120000), batch, repair, new,
                               quote(120001, price, side, name="exit")], 120201,
                              skips=[(req, "RECOVERING") for req in (same, during, repair)])
                self.check_fill(r, short, price, at=120201, pending=trigger(120001, 119999, 120201, "new"))

    def test_safe_mark_and_breach_before_or_at_fill(self):
        for (short, side, price, _), enabled in product(SIDES, (False, True)):
            config = replace(OPTIONS, liquidation=enabled)
            q = quote(500, price, side, name="exit")
            with self.subTest(short=short, liquidation=enabled, result="SAFE"):
                m = mark(400, 100000)
                r = self.play([*opening(short), REQUEST, m, q], config=config)
                self.assertEqual(rows(r, "MARGIN"), [check(short, 400, "SAFE", m, 0, 10000, 50, 9950)])
                self.check_fill(r, short, price, qty=".1000", cash="10100.00000000", gross=100)
            for at in (400, 500):
                with self.subTest(short=short, liquidation=enabled, at=at):
                    m = liquidation.bad_mark(short, at)
                    r = self.play([*liquidation.start(short), REQUEST, m, q], config=config)
                    self.check_breach(r, short, m)

    def check_breach(self, r, short, m):
        checks, events = liquidation.prior(short)
        self.assertEqual(rows(r, "MARGIN"), [*checks, mark_breach(short, m)])
        self.assertEqual(rows(r, "UNRESOLVED"), [frozen(m.available_at)])
        self.holding(r, short, trigger(), status="UNRESOLVED", qty=".10", events=events,
                     cash=10000 if short else "249.50", funding=0 if short else "-9750.50")

    def test_request_in_breach_millisecond_or_one_later(self):
        config = replace(OPTIONS, liquidation=True)
        for short, *_ in SIDES:
            prefix = [*liquidation.start(short), liquidation.close_quote(short)]
            m = liquidation.bad_mark(short)
            for order in ([m, REQUEST], [REQUEST, m]):
                with self.subTest(short=short, first=order[0]):
                    r = self.play([*prefix, *order], config=config)
                    self.check_breach(r, short, m)
            with self.subTest(short=short, at=301):
                late = CloseRequest("late", C, 301, 301)
                r = self.play([*prefix, m, late], config=config, skips=[(late, "FLAT")])
                liquidation.Liquidation().standard(r, short)

    def test_validation(self):
        with self.assertRaises(FrozenInstanceError):
            REQUEST.decided_at = 250
        for changes in (dict(decided_at=301), dict(decided_at=True), dict(decided_at=0, available_at=True),
                        dict(decided_at=299.5), dict(available_at=300.5), dict(source_id="")):
            with self.subTest(changes=changes):
                r = ResearchRun("r", BASE, 10000)
                self.refuse(r, lambda: r.process(replace(REQUEST, **changes)),
                            lambda: self.assertEqual(r.process(REQUEST), "accepted"), ResearchError)

    def test_wrong_contract_conflict_and_redelivery(self):
        r = self.play(opening(False)[1:], 220)
        self.refuse(r, lambda: r.process(replace(REQUEST, contract="other")),
                    lambda: self.assertEqual(r.process(REQUEST), "accepted"), ResearchError)
        self.assertEqual(r.pending_exit, trigger())
        self.refuse(r, lambda: r.process(replace(REQUEST, decided_at=299, available_at=700)),
                    lambda: self.duplicate(r, replace(REQUEST, available_at=700)), ConflictError)
        r.process(quote(500, 101000, "bid", name="exit"))
        r.advance(500)
        self.duplicate(r, replace(REQUEST, available_at=900))
        self.check_fill(r, False, 101000)
