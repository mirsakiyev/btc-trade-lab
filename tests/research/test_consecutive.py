"""Consecutive attempts, settled equity and late evidence on one account."""

from dataclasses import replace
from decimal import Decimal as D
from itertools import product

from btclab.ledger import Fill, OrderRejection
from btclab.research import Backfill, CloseRequest, GapEnd, GapStart, Levels, ResearchError, ResearchRun
from .fixtures import C, M, ReplayCase, bar, quote, rows, signal, snapshot, trade
from .pretrade_crash_child import CONFIG
from .test_open_margin import QUIET, check, mark, opening, payment, posted
from .test_strategy_exit import REQUEST


BASE = replace(CONFIG, long=Levels(95000), short=Levels(105000), consecutive=True)
FEES = replace(BASE, taker_fee_rate=".0005")
SIDES = ((False, "bid", 101200, 95000), (True, "ask", 98800, 105000))
NO_FEE = ((".0500", ".0503", ".0490"), (10060, "9808.50", "9808.50"),
          (250, "251.50", "245.2125"), 0, "-191.50")
WITH_FEE = (
    ((".0490", ".0493", ".0480"), ("10052.8706", "9799.56385", "9797.16385"),
     (250, "251.321765", "244.98909625"), "12.13615", "-187.70"),
    ((".0489", ".0492", ".0480"), ("10052.81934", "9799.77634", "9797.37634"),
     (250, "251.3204835", "244.9944085"), "12.30366", "-187.32"),
)


def next_entry(short, end=M):
    return [mark(end+5, 100000, f"m{end}"),
            signal(short, end+10, end-M, f"s{end}", 100000),
            quote(end+215, 100000, "bid" if short else "ask", name=f"q{end}")]


def win(short, side, price, *payments):
    return [*opening(short), REQUEST, *payments, quote(500, price, side, name="win")]


def fields(r, kind, *keys):
    return [tuple(t.data[k] for k in keys) for t in rows(r, kind)]


class Consecutive(ReplayCase):
    def play(self, records, at, config=BASE, skips=()):
        r = ResearchRun("r", config, 10000)
        for record in records:
            self.assertEqual(r.process(record), "accepted")
            self.duplicate(r, record)
        r.advance(at)
        for record in records:
            self.duplicate(r, record)
        if skips:
            self.assertEqual(fields(r, "IGNORED", "signal_id", "reason"), list(skips))
            control = ResearchRun("r", config, 10000)
            ignored = dict(skips)
            for record in records:
                if record.source_id not in ignored:
                    control.process(record)
            control.advance(at)
            *account, trace, protection, pending = snapshot(r)
            self.assertEqual((*account, tuple(t for t in trace if t.kind != "IGNORED"),
                              protection, pending), snapshot(control))
        return r

    def state(self, r, cash, short=False, qty=None, status="HEALTHY", stop=None, pending=None):
        position = D("-"+qty if short else qty) if qty else 0
        protection = Levels(stop or (105000 if short else 95000)) if qty else None
        self.assertEqual((r.cash, r.position, r.protection, r.pending_exit, r.status),
                         (D(cash), position, protection, pending, status))

    def test_compounding_and_complete_ledger(self):
        cases = ((False, False), (False, True), (True, False))
        for (short, side, price, _), (fees, switch) in product(SIDES, cases):
            with self.subTest(short=short, fees=fees, switch=switch):
                second = not short if switch else short
                _, closing, _, stop = SIDES[second]
                quantities, cash, budgets, total, gross = WITH_FEE[short] if fees else NO_FEE
                first = [payment(400, -1)] if fees else []
                late = [payment(60300, -2, "late", 450)] if fees else []
                rate, funding = (".0005", -3) if fees else (0, 0)
                r = self.play([*win(short, side, price, *first), *next_entry(second),
                               trade(60300, stop), *late, quote(60500, stop, closing, name="loss"),
                               *next_entry(short, 2*M)], 120220, FEES if fees else BASE)
                one, two, three = quantities
                self.state(r, cash[2], short, three)
                buy, sell = ("sell", "buy") if short else ("buy", "sell")
                events = (
                    Fill("r:1:entry", buy, one, 100000, rate, "taker", "open"),
                    *((posted(-1),) if fees else ()),
                    Fill("r:1:exit", sell, one, price, rate, "taker", "reduce"),
                    Fill("r:2:entry", sell if switch else buy, two, 100000, rate, "taker", "open"),
                    *((posted(-2, "late"),) if fees else ()),
                    Fill("r:2:exit", buy if switch else sell, two, stop, rate, "taker", "reduce"),
                    Fill("r:3:entry", buy, three, 100000, rate, "taker", "open"))
                a = r.account
                self.assertEqual(a.events, events)
                self.assertEqual((a.fees, a.funding, a.gross_realized_pnl), (D(total), funding, D(gross)))
                self.assertEqual([t.data["cash"] for t in rows(r, "FILL")[1::2]], list(map(D, cash[:2])))
                self.assertEqual(fields(r, "TRIGGER", "reason", "order_id"),
                                 [("STRATEGY", "r:1:exit"), ("STOP", "r:2:exit")])
                self.assertEqual(fields(r, "FUNDING", "attempt_id"), [("r:1",)] * (2 if fees else 0))
                self.assertEqual(fields(r, "DECISION", "attempt_id"), [("r:1",), ("r:2",), ("r:3",)])
                self.assertEqual(fields(r, "CREATED", "order_id"),
                                 [("r:1:entry",), ("r:2:entry",), ("r:3:entry",)])
                self.assertEqual(fields(r, "PRETRADE", "order_id", "check", "funds", "requested",
                                        "quantity", "risk_budget", "result"), [
                    (f"r:{n}:entry", phase, D(funds), D(request), D(qty), D(budget), "APPROVED")
                    for n, (funds, qty, budget) in enumerate(zip((10000, *cash[:2]), quantities, budgets), 1)
                    for phase, request in (("DECISION", ".10"), ("ELIGIBILITY", qty))])

    def test_busy_and_old_candles(self):
        busy = ((20, "ORDER_PENDING"), (220, "ORDER_PENDING"), (300, "POSITION_OPEN"), (500, "POSITION_OPEN"))
        for (short, side, price, _), (at, reason) in product(SIDES, busy):
            with self.subTest(short=short, at=at):
                m, s, q = opening(short)
                earlier = signal(short, start=-2*M, price=100000)
                skip = replace(s, source_id="skip", available_at=at, bar=replace(s.bar, source_id="new"))
                retry = replace(skip, source_id="retry", available_at=501)
                old = replace(earlier, source_id="old", available_at=502)
                unseen = signal(short, 503, -3*M, "unseen", 100000)
                records = sorted([m, earlier, q, REQUEST, quote(500, price, side, name="win"), skip],
                                 key=lambda record: record.available_at)
                r = self.play([*records, retry, old, unseen, *next_entry(short)], 60220,
                              replace(BASE, signal_deadline_ms=3*M),
                              [("skip", reason), ("retry", "OLD_CANDLE"), ("old", "OLD_CANDLE"),
                               ("unseen", "OLD_CANDLE")])
                self.state(r, 10060, short, ".0503")
                self.assertEqual(fields(r, "DECISION", "attempt_id"), [("r:1",), ("r:2",)])

    def test_refusal_and_misses_do_not_consume_the_next_attempt(self):
        for (short, _, _, _), reason in product(SIDES, ("NO_MARK", "NO_QUOTE", "CHANGED")):
            with self.subTest(short=short, reason=reason):
                m, s, q = opening(short, 99500 if short else 100500)
                refused = reason == "NO_MARK"
                first = [s] if refused else [m, s] if reason == "NO_QUOTE" else [m, s, q]
                r = self.play([*first, *next_entry(short)], 60220)
                self.state(r, 10000, short, ".0500")
                self.assertEqual(fields(r, "REJECTED" if refused else "MISSED", "reason",
                                        "event_id" if refused else "order_id"), [(reason, "r:1:entry")])
                rejection = (OrderRejection("r:1:entry", reason),) if refused else ()
                self.assertEqual(r.account.events, (*rejection, Fill("r:2:entry", "sell" if short else "buy",
                                                                    ".0500", 100000, 0, "taker", "open")))
                self.assertEqual(fields(r, "PRETRADE", "check", "requested", "result")[-2:],
                                 [("DECISION", D(".10"), "APPROVED"), ("ELIGIBILITY", D(".05"), "APPROVED")])

    def test_two_closed_trades_after_a_refusal(self):
        for short, side, price, stop in SIDES:
            with self.subTest(short=short):
                r = self.play([signal(short, 10-M, -2*M, "refused", 100000), *win(short, side, price),
                               *next_entry(short), trade(60300, stop), quote(60500, stop, side, name="loss"),
                               *next_entry(short, 2*M), payment(120300, -4, "current"), mark(120300, 100000),
                               payment(120300, -2, "first", 400), payment(120300, 3, "second", 60400)], 120300)
                self.state(r, "9805.50", short, ".0490")
                self.assertNotIn("attempt_id", rows(r, "REJECTED")[0].data)
                self.assertEqual(fields(r, "FUNDING", "attempt_id", "source_id", "cash"), [
                    ("r:2", "first", D("9806.50")), ("r:3", "second", D("9809.50")),
                    ("r:4", "current", D("9805.50"))])
                self.assertEqual(fields(r, "MARGIN", "result", "assumed_funding", "confirmed_funding"),
                                 [("SAFE", -4, -4)])

    def test_expiry_and_derived_stops(self):
        for short, side, price, stop in SIDES:
            with self.subTest(short=short):
                r = self.play([*opening(short), *next_entry(short)], 60220, replace(BASE, entry_lifetime_ms=100))
                self.state(r, 10000)
                self.assertEqual(r.account.events, ())
                self.assertEqual(fields(r, "MISSED", "reason", "order_id"),
                                 [("EXPIRED", "r:1:entry"), ("EXPIRED", "r:2:entry")])
                derived = replace(BASE, quantity=".05", long=Levels(None), short=Levels(None))
                r = self.play([*win(short, side, price), *next_entry(short)], 60220, derived)
                new = 105030 if short else 94970
                self.state(r, 10060, short, ".05", stop=new)
                self.assertEqual(fields(r, "PRETRADE", "stop_source", "stop"),
                                 [("derived", stop)]*2 + [("derived", new)]*2)

    def test_late_payment_and_recheck(self):
        for (short, side, price, _), at, debit in product(SIDES, (60010, 60100, 60220), (False, True)):
            with self.subTest(short=short, at=at, debit=debit):
                m, s, q = next_entry(short)
                f = payment(at, "-.01" if debit else 1, effective=450)
                records = [m, f, s, q] if at == 60010 else [m, s, f, q] if at < 60220 else [m, s, q, f]
                r = self.play([*win(short, side, price), *records, payment(60220, 0, "tie")], 60220)
                cash = D("10059.99") if debit else 10061
                self.state(r, cash, short, None if debit else ".0503")
                self.assertEqual(fields(r, "FUNDING", "attempt_id", "cash"), [("r:1", cash)])
                self.assertEqual(fields(r, "EXCLUDED", "attempt_id", "reason"),
                                 [("r:1", "AFTER_EXIT")] if debit else [("r:2", "FILL_TIME")])
                self.assertEqual(fields(r, "PRETRADE", "funds", "quantity", "result")[-2:], [
                    (10060, D(".0503"), "APPROVED"),
                    (cash, D(".0502") if debit else D(".0503"), "CHANGED" if debit else "APPROVED")])
                self.assertEqual(fields(r, "MISSED", "order_id", "reason"),
                                 [("r:2:entry", "CHANGED")] if debit else [])

    def test_earlier_fill_time_freezes_pending_or_open_trade(self):
        for (short, side, price, _), at, effective in product(SIDES, (60100, 60220, 60300), (220, 500)):
            with self.subTest(short=short, at=at, effective=effective):
                m, s, q = next_entry(short)
                f = payment(at, 1, effective=effective)
                r = self.play([*win(short, side, price), m, s, *([f, q] if at < 60220 else [q, f]),
                               *next_entry(short, 2*M)], 120220)
                pending = at <= 60220
                self.state(r, 10060, short, None if pending else ".0503", "UNRESOLVED")
                self.assertEqual(fields(r, "EXCLUDED", "attempt_id", "reason", "interval"),
                                 [("r:1", "FILL_TIME", (effective, effective+1))])
                self.assertEqual(fields(r, "UNRESOLVED", "reason"), [("FUNDING",)])
                self.assertEqual([(t.data.get("order_id"), t.data["reason"]) for t in rows(r, "MISSED")],
                                 ([("r:2:entry", "UNRESOLVED")] if pending else []) + [(None, "UNRESOLVED")])

    def test_margin_counts_only_current_funding(self):
        for short, side, price, _ in SIDES:
            with self.subTest(short=short):
                m = mark(60301, 100000)
                r = self.play([*win(short, side, price), *next_entry(short),
                               payment(60300, -4000, effective=450), m], 60301)
                self.state(r, 6060, short, ".0503")
                self.assertEqual(rows(r, "MARGIN"), [check(short, 60301, "SAFE", m, 0, 5030, "25.15",
                                                           "5004.85", qty=".0503")])
                self.assertEqual(fields(r, "FUNDING", "attempt_id", "amount"), [("r:1", -4000)])
                debit = [] if short else [payment(60250, -76, "debit")]
                r = self.play([*win(short, side, price, payment(400, 5000)), *next_entry(short),
                               *debit, mark(60300, 200000 if short else 1000)], 60300)
                self.state(r, 15060 if short else 14984, short, ".0753", "UNRESOLVED")
                funding = 0 if short else -76
                self.assertEqual(fields(r, "MARGIN", "result", "assumed_funding", "confirmed_funding")[-1],
                                 ("BREACH", funding, funding))
                self.assertEqual(fields(r, "UNRESOLVED", "reason"), [("MARGIN",)])

    def test_two_liquidations(self):
        for short, side, _, _ in SIDES:
            with self.subTest(short=short):
                records = []
                for end, entry in ((0, opening(short)), (M, next_entry(short))):
                    records.extend([*entry, payment(end+240, -50, f"debit{end}"),
                                    quote(end+280, 100000, side, name=f"exit{end}"),
                                    mark(end+300, 200000 if short else 1000, f"bad{end}")])
                r = self.play(records, 60300, replace(BASE, liquidation=True))
                self.state(r, 9900)
                self.assertEqual(fields(r, "MARGIN", "result", "confirmed_funding"),
                                 [("SAFE", -50), ("BREACH", -50)]*2)
                self.assertEqual([(e.event_id, e.quantity) for e in r.account.events if isinstance(e, Fill)],
                                 [("r:1:entry", D(".05")), ("r:1:liquidation", D(".05")),
                                  ("r:2:entry", D(".0497")), ("r:2:liquidation", D(".0497"))])
                self.assertEqual(fields(r, "FUNDING", "attempt_id"), [("r:1",), ("r:2",)])

    def test_flat_payments_and_old_trade_and_request(self):
        for short, side, price, stop in SIDES:
            with self.subTest(short=short):
                r = self.play([*win(short, side, price), *next_entry(short), trade(60300, stop, 400),
                               CloseRequest("old", C, 450, 60300), payment(60300, 1, "early", 219),
                               payment(60300, 1, "between", 501)], 60300)
                self.state(r, 10060, short, ".0503")
                self.assertEqual(fields(r, "TRIGGER", "order_id"), [("r:1:exit",)])
                self.assertEqual(fields(r, "SKIPPED", "request_id", "reason"), [("old", "BEFORE_ENTRY")])
                self.assertEqual(fields(r, "EXCLUDED", "attempt_id", "reason"),
                                 [(None, "NOT_HELD"), ("r:1", "AFTER_EXIT")])

    def test_repaired_first_trade_and_late_funding(self):
        for (short, side, price, _), outcome in product(SIDES, ("quiet", "stop", "contradiction")):
            with self.subTest(short=short, outcome=outcome):
                hit = outcome == "stop"
                prices = (100000, 105000, 95000, 100000) if hit else QUIET
                records = [*opening(short), GapStart("gap", C, M), GapEnd("end", C, 2*M),
                           Backfill("repair", C, 2*M, (bar(prices=prices),))]
                if hit:
                    window, qty, cash = (M, 2*M), ".0487", 9749
                else:
                    window, qty, cash = (120500, 120501), ".0503", 10059
                    records.extend([CloseRequest("close", C, 120300, 120300),
                                    quote(120500, price, side, name="win")])
                records.extend(next_entry(short, 3*M))
                if outcome == "contradiction":
                    r = self.play([*records, trade(180300, 102000, M+1),
                                   payment(180301, -10, "old", M+2), payment(180301, -1, "new")], 180301)
                    self.state(r, cash, short, qty, "UNRESOLVED")
                    self.assertEqual(fields(r, "UNRESOLVED", "reason", "uncertain_from"),
                                     [("TRADE_OUTSIDE_BAR", M)])
                    self.assertEqual(fields(r, "EXCLUDED", "attempt_id", "reason", "interval"),
                                     [("r:1", "UNRESOLVED", (M, 120500))])
                    self.assertEqual(fields(r, "FUNDING", "attempt_id", "source_id"), [("r:2", "new")])
                else:
                    r = self.play([*records, payment(180300, -1, "held", window[0]-1),
                                   payment(180300, 1, "inside", window[1]-1),
                                   payment(180300, 1, "after", window[1])], 180300)
                    self.state(r, cash, short, qty, "UNRESOLVED")
                    self.assertEqual(fields(r, "TRIGGER", "order_id", "reason"),
                                     [("r:1:exit", "STOP" if hit else "STRATEGY")])
                    self.assertEqual(fields(r, "FUNDING", "attempt_id", "source_id"), [("r:1", "held")])
                    self.assertEqual(fields(r, "EXCLUDED", "attempt_id", "reason"),
                                     [("r:1", "FILL_TIME"), ("r:1", "AFTER_EXIT")])
                    self.assertEqual(rows(r, "EXCLUDED")[0].data["interval"], window)
                    self.assertEqual(fields(r, "UNRESOLVED", "reason"), [("FUNDING",)])

    def test_old_entry_tie_uses_its_own_side_even_during_a_gap(self):
        for (short, side, price, stop), gap in product(SIDES, (False, True)):
            with self.subTest(short=short, gap=gap):
                lost = [GapStart("gap", C, 60300)] if gap else []
                r = self.play([*win(short, side, price), *next_entry(not short),
                               trade(60290, 100000, 220, "safe"), *lost, trade(60301, stop, 220),
                               payment(60302, -2, "old", 400), payment(60302, 1, "new", 60280)], 60302)
                self.state(r, 10059, not short, ".0503", "UNRESOLVED")
                self.assertEqual(fields(r, "UNRESOLVED", "reason", "interval"), [("ENTRY_TIE", (220, 221))])
                self.assertEqual(fields(r, "FUNDING", "attempt_id", "source_id"),
                                 [("r:1", "old"), ("r:2", "new")])

    def test_trade_before_the_next_signal_in_its_fill_instant(self):
        for short, side, price, stop in SIDES:
            with self.subTest(short=short):
                m, s, q = next_entry(short)
                first = win(short, side, price)
                first[2] = quote(10, 100000, q.side)
                r = self.play([*first, m, trade(60010, stop), s,
                               quote(60010, 100000, q.side, name="second")], 60010,
                              replace(BASE, processing_ms=0, order_delay_ms=0))
                self.state(r, 10060, short, ".0503", "UNRESOLVED")
                self.assertEqual(fields(r, "UNRESOLVED", "reason", "interval"),
                                 [("ENTRY_TIE", (60010, 60011))])

    def test_old_uncertainty_precedes_exit_repair_and_liquidation(self):
        for (short, side, price, stop), kind in product(SIDES, ("quote", "repair", "liquidation")):
            with self.subTest(short=short, kind=kind):
                records = [*win(short, side, price), *next_entry(short)]
                pending, cash, at = None, 10060, 60500
                if kind == "quote":
                    records.extend([trade(60300, stop), quote(at, stop, side, name="stop")])
                    pending = (60300, "TRIGGER", dict(reason="STOP", trade_id="trade", order_id="r:2:exit",
                                                      event_time=60300, eligible_at=60500))
                elif kind == "repair":
                    at = 3*M
                    hit = bar(2*M, (100000, 105000, 95000, 100000))
                    records.extend([GapStart("gap", C, 2*M), GapEnd("end", C, at),
                                    Backfill("repair", C, at, (hit,))])
                else:
                    cash = 10009
                    records.extend([payment(60250, -51, "debit"), quote(60400, 100000, side, name="exit"),
                                    mark(at, 200000 if short else 1000)])
                r = self.play([*records, payment(at, 1, effective=500)], at, replace(BASE, liquidation=True))
                self.state(r, cash, short, ".0503", "UNRESOLVED", pending=pending)
                self.assertEqual(fields(r, "EXCLUDED", "attempt_id", "reason"), [("r:1", "FILL_TIME")])
                self.assertEqual(rows(r, "UNRESOLVED")[0].data["reason"], "FUNDING")
                self.assertEqual(fields(r, "EXIT_BLOCKED", "order_id"),
                                 [] if kind == "liquidation" else [("r:2:exit",)])

    def test_validation_and_option_off(self):
        for changes in (dict(consecutive=1), dict(consecutive=None), dict(pretrade=None)):
            with self.assertRaises(ResearchError):
                replace(BASE, **changes)
        for short, side, price, _ in SIDES:
            r = self.play([*win(short, side, price), *next_entry(short)], 60220,
                          replace(BASE, consecutive=False), [("s60000", "ATTEMPTED")])
            self.state(r, 10060)
            self.assertEqual([e.event_id for e in r.account.events], ["r:entry", "r:exit"])
            self.assertFalse(any("attempt_id" in t.data for t in r.trace))
