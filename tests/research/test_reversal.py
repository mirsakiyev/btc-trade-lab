"""Close first, then size the opposite entry from settled cash."""

from dataclasses import replace
from decimal import Decimal as D
from itertools import product

from btclab.ledger import Fill, OrderRejection
from btclab.research import CloseRequest, ConflictError, GapEnd, GapStart, Levels, ResearchError, ResearchRun
from .fixtures import C, M, ReplayCase, quote, rows, signal, snapshot, trade
from .test_consecutive import BASE, SIDES, fields, next_entry, win
from .test_open_margin import mark, opening, payment, posted


def config(is_short, **changes):
    levels = dict(long=Levels(93800)) if is_short else dict(short=Levels(106200))
    return replace(BASE, reversals=True, **(levels | changes))


def reversal(short, at=60010):
    return replace(signal(not short, at, 0, "turn", SIDES[short][2]), reverse=True)


def trigger(at=60010, due=60210):
    return (at, "TRIGGER", dict(reason="REVERSAL", reversal_id="turn", order_id="r:1:exit",
                                event_time=M, eligible_at=due))


def fills(short, one=".0500", two=".0503", rate=0):
    buy, sell = ("sell", "buy") if short else ("buy", "sell")
    price = SIDES[short][2]
    return (Fill("r:1:entry", buy, one, 100000, rate, "taker", "open"),
            Fill("r:1:exit", sell, one, price, rate, "taker", "reduce"),
            Fill("r:2:entry", sell, two, price, rate, "taker", "open"))


def reentered(short):
    m, initial, q = opening(short)
    buy, sell = ("sell", "buy") if short else ("buy", "sell")
    records = [m, initial, replace(q, size=".0500"), reversal(short), mark(120005, 100000),
               quote(120005, 100000, "ask" if short else "bid", ".0500", name="B"),
               signal(short, 120010, M, "again", 100000), quote(120220, 100000, q.side, ".0500", name="C")]
    events = (Fill("r:1:entry", buy, ".0500", 100000, 0, "taker", "open"),
              Fill("r:1:exit", sell, ".0500", 100000, 0, "taker", "reduce"),
              Fill("r:2:entry", buy, ".0500", 100000, 0, "taker", "open"))
    return records, events


def signal_row(s, at, kind, reason, **extra):
    return (at, kind, dict(reason=reason, signal_id=s.source_id, bar_id=s.bar.source_id,
                           interval=(s.bar.start, s.bar.end), **extra))


class Reversals(ReplayCase):
    def single_position(self, r):
        position = 0
        for e in r.account.events:
            if isinstance(e, Fill):
                if position:
                    self.assertEqual((e.intent, e.quantity, e.side),
                                     ("reduce", abs(position), "sell" if position > 0 else "buy"))
                    position = 0
                else:
                    self.assertEqual(e.intent, "open")
                    position = e.quantity if e.side == "buy" else -e.quantity
        self.assertEqual(r.position, position)

    def play(self, short, records, at=60420, *, cfg=None, skip=None):
        cfg = cfg or config(short)
        r = ResearchRun("r", cfg, 10000)
        for record in records:
            self.assertEqual(r.process(record), "accepted")
            self.single_position(r)
            self.duplicate(r, record)
        r.advance(at)
        self.single_position(r)
        for record in records:
            self.duplicate(r, record)
        if skip:
            s, kind, reason = skip
            expected = signal_row(s, s.available_at, kind, reason)
            self.assertIn(expected, r.trace)
            control = ResearchRun("r", cfg, 10000)
            for record in records:
                if record is not s:
                    control.process(record)
            control.advance(at)
            *account, trace, protection, pending = snapshot(r)
            rest = list(trace)
            rest.remove(expected)
            self.assertEqual((*account, tuple(rest), protection, pending), snapshot(control))
        return r

    def state(self, r, events, cash, position=0, stop=None, pending=None, status="HEALTHY"):
        self.assertEqual(r.account.events, events)
        self.assertEqual((r.cash, r.position, r.protection, r.pending_exit, r.status),
                         (D(cash), D(position), Levels(stop) if stop else None, pending, status))

    def reversed_state(self, r, short, status="HEALTHY"):
        self.state(r, fills(short), 10060, ".0503" if short else "-.0503",
                   93800 if short else 106200, status=status)

    def no_retry(self, r, s):
        def outcome():
            return (r.account.events, r.cash, r.position, r.protection, r.pending_exit, r.status,
                    rows(r, "DECISION"), rows(r, "TRIGGER"), rows(r, "FILL"),
                    [t for t in rows(r, "MISSED") if t.data["signal_id"] == s.source_id])

        before = outcome()
        at, price = r.clock+1, s.bar.close
        self.duplicate(r, s)
        records = [mark(at, price, "fresh"), quote(at, price, "bid", name="bid"),
                   quote(at, price, "ask", name="ask"), replace(s, source_id="retry", available_at=at)]
        for record in records:
            self.assertEqual(r.process(record), "accepted")
            self.duplicate(r, record)
        r.advance(at+500)
        self.assertEqual(outcome(), before)
        for record in records:
            self.duplicate(r, record)

    def test_accounting_and_trace(self):
        cases = (
            (".0500", ".0503", "10000", "10060.00000000", "10060", "10060",
             "251.50", "0E-8", "0", "0", "60"),
            (".0490", ".0492", "9997.55", "10052.87060000", "10050.8706", "10048.38108",
             "251.321765", "2.47940000", "2.48952", "7.41892", "58.80"),
            (".0489", ".0493", "9997.555", "10052.81934000", "10050.81934", "10048.38392",
             "251.3204835", "2.41566000", "2.43542", "7.29608", "58.68"),
        )
        for (short, side, price, _), fees in product(SIDES, (False, True)):
            with self.subTest(short=short, fees=fees):
                one, two, initial, closed, available, final, budget, fee, last_fee, total, gross = (
                    cases[1+short] if fees else cases[0])
                rate = ".0005" if fees else 0
                before = [payment(400, -1)] if fees else []
                after = [payment(60300, -2, "late", M)] if fees else []
                s = reversal(short)
                r = self.play(short, [*opening(short), *before, s, mark(60210, price),
                                      quote(60210, price, side, name="exit"), *after,
                                      quote(60400, price, side, name="next")],
                              cfg=config(short, taker_fee_rate=rate))
                first, exit_fill, second = fills(short, one, two, rate)
                events = ((first, posted(-1), exit_fill, posted(-2, "late"), second) if fees else
                          (first, exit_fill, second))
                stop = 93800 if short else 106200
                self.state(r, events, final, two if short else "-"+two, stop)
                a = r.account
                self.assertEqual((a.fees, a.funding, a.gross_realized_pnl),
                                 (D(total), -3 if fees else 0, D(gross)))
                self.assertEqual(rows(r, "TRIGGER"), [trigger()])
                closing = (60210, "FILL", dict(
                    signal_id="signal", order_id="r:1:exit", event_id="r:1:exit", evidence="QUOTE_BASED",
                    model="quote", side="buy" if short else "sell", quantity=D(one), reference=D(price),
                    adjustment=D(0), price=D(price), rounding=D(0), fee_rate=D(rate), fee=D(fee),
                    cash=D(closed), posted_at=60210, basis=side, quote_id="exit", reversal_id="turn",
                    reason="REVERSAL", triggered_at=60010))
                first, reduced, second = rows(r, "FILL")
                self.assertEqual(reduced, closing)
                self.assertEqual(repr(dict(reduced.data)), repr(closing[2]))
                self.assertEqual(repr(dict(rows(r, "TRIGGER")[0].data)), repr(trigger()[2]))
                self.assertEqual((first.time, first.data["cash"], second.time, second.data["cash"],
                                  second.data["fee"], second.data["quote_id"], second.data["signal_id"]),
                                 (220, D(initial), 60420, D(final), D(last_fee), "next", "turn"))
                self.assertEqual(rows(r, "DECISION")[1:], [(60210, "DECISION", dict(
                    side="long" if short else "short", stop=stop, target=None, signal_id="turn",
                    bar_id="turn-bar", interval=(0, M), attempt_id="r:2"))])
                self.assertEqual(rows(r, "CREATED")[1:], [(60220, "CREATED", dict(
                    signal_id="turn", order_id="r:2:entry", eligible_at=60420, expires_at=60710))])
                self.assertEqual(fields(r, "PRETRADE", "check", "price", "funds", "requested",
                                        "quantity", "risk_budget", "result"), [
                    ("DECISION", 100000, 10000, D(".10"), D(one), 250, "APPROVED"),
                    ("ELIGIBILITY", 100000, 10000, D(one), D(one), 250, "APPROVED"),
                    ("DECISION", price, D(closed), D(".10"), D(two), D(budget), "APPROVED"),
                    ("ELIGIBILITY", price, D(available), D(two), D(two), D(budget), "APPROVED")])
                self.assertEqual(fields(r, "FUNDING", "attempt_id"), [("r:1",)]*2 if fees else [])

    def test_original_deadline(self):
        for (short, side, price, stop), (received, closed) in product(SIDES, (
            (60010, 65000), (60010, 65001), (65000, 65200), (65001, None),
        )):
            with self.subTest(short=short, received=received, closed=closed):
                s = reversal(short, received)
                at = closed or 65201
                records = [*opening(short), s, mark(at, price), quote(at, price, side, name="exit"),
                           quote(at+190, price, side, name="next")]
                r = self.play(short, records, at+210, skip=None if closed else (s, "MISSED", "LATE"))
                self.assertEqual(rows(r, "TRIGGER"), [trigger(received, received+200)] if closed else [])
                if closed == 65000:
                    self.reversed_state(r, short)
                    self.assertEqual([t.time for t in rows(r, "DECISION")], [10, 65000])
                    self.assertEqual([t.time for t in rows(r, "FILL")], [220, 65000, 65210])
                    continue
                if closed:
                    self.state(r, fills(short)[:2], 10060)
                    self.assertEqual(rows(r, "FILL")[-1].time, closed)
                else:
                    self.state(r, fills(short)[:1], 10000, "-.0500" if short else ".0500", stop)
                self.assertEqual(rows(r, "MISSED"), [signal_row(s, closed or received, "MISSED", "LATE")])
                self.assertEqual(fields(r, "DECISION", "attempt_id"), [("r:1",)])
                self.no_retry(r, s)

    def test_receipt_checks(self):
        for short, side, price, stop in SIDES:
            m, initial, q = start = opening(short)
            turn = reversal(short)
            repeat = replace(initial, source_id="repeat", reverse=True)
            ordinary = replace(turn, reverse=False)
            same = replace(signal(short, 60010, 0, "same", price), reverse=True)
            flat = replace(turn, bar=replace(turn.bar, open=price))
            forming = replace(turn, bar=replace(turn.bar, final=False))
            for prefix, s, kind, reason in (
                ([], turn, "IGNORED", "FLAT"),
                ([m, initial], replace(repeat, available_at=100), "IGNORED", "FLAT"),
                (start, replace(repeat, available_at=300), "IGNORED", "BEFORE_ENTRY"),
                (start, ordinary, "IGNORED", "POSITION_OPEN"),
                ([*start, ordinary], replace(turn, source_id="old"), "IGNORED", "OLD_CANDLE"),
                (start, forming, "IGNORED", "FORMING"),
                (start, flat, "NO_TRADE", "FLAT_BAR"),
                (start, same, "IGNORED", "SAME_SIDE"),
            ):
                with self.subTest(short=short, reason=reason, prefix=len(prefix)):
                    records = [*prefix, s, *([q] if len(prefix) == 2 else []), mark(60210, price),
                               quote(60210, price, side, name="exit"), quote(60400, price, side, name="next")]
                    r = self.play(short, records, skip=(s, kind, reason))
                    if prefix:
                        self.state(r, fills(short)[:1], 10000, "-.0500" if short else ".0500", stop)
                    else:
                        self.state(r, (), 10000)
                    self.assertFalse(rows(r, "TRIGGER"))
                    self.no_retry(r, s)

    def test_first_exit_wins(self):
        request = CloseRequest("request", C, M, 60010)
        for short, side, price, stop in SIDES:
            s = reversal(short)
            hit = trade(60010, stop)
            second = replace(s, source_id="second", available_at=60100)
            closing = replace(s, available_at=60210)
            for order, skip, reason in (
                ([hit, s], s, "STOP"), ([request, s], s, "STRATEGY"),
                ([request, closing], closing, "STRATEGY"),
                ([s, hit], None, "REVERSAL"), ([s, request], None, "REVERSAL"),
                ([s, trade(60100, stop)], None, "REVERSAL"),
                ([s, replace(request, available_at=60100)], None, "REVERSAL"),
                ([s, second], second, "REVERSAL"),
            ):
                with self.subTest(short=short, order=order):
                    r = self.play(short, [*opening(short), *order, mark(60210, price),
                                          quote(60210, price, side, name="exit"),
                                          quote(60400, price, side, name="next")],
                                  skip=(skip, "IGNORED", "EXIT_PENDING") if skip else None)
                    self.assertEqual(fields(r, "TRIGGER", "reason", "eligible_at"), [(reason, 60210)])
                    exit_fill = rows(r, "FILL")[1]
                    self.assertEqual((exit_fill.time, exit_fill.data["reason"]), (60210, reason))
                    if reason == "REVERSAL":
                        self.assertEqual(rows(r, "TRIGGER"), [trigger()])
                        self.reversed_state(r, short)
                        if isinstance(order[1], CloseRequest):
                            self.assertEqual(fields(r, "SKIPPED", "request_id", "reason"),
                                             [("request", "EXIT_PENDING")])
                    else:
                        self.state(r, fills(short)[:2], 10060)
                    if skip:
                        self.no_retry(r, skip)

    def test_rejections_after_close(self):
        for short, side, price, _ in SIDES:
            s = reversal(short)
            opposite = "long" if short else "short"
            for reason, levels in (("NO_LEVELS", None), ("LEVELS", Levels(100000)),
                                   ("STALE_MARK", Levels(93800 if short else 106200))):
                with self.subTest(short=short, reason=reason):
                    cfg = config(short, **{opposite: levels})
                    fresh = [] if reason == "STALE_MARK" else [mark(60210, price)]
                    r = self.play(short, [*opening(short), s, *fresh, quote(60210, price, side, name="exit")],
                                  cfg=cfg)
                    self.state(r, (*fills(short)[:2], OrderRejection("r:2:entry", reason)), 10060)
                    self.assertEqual(rows(r, "REJECTED"), [
                        signal_row(s, 60210, "REJECTED", reason, event_id="r:2:entry")])
                    self.no_retry(r, s)

    def test_debit_for_earlier_trade_leaves_no_equity(self):
        for short, side, price, _ in SIDES:
            with self.subTest(short=short):
                s = replace(signal(not short, 120010, M, "turn", price), reverse=True)
                r = self.play(short, [*win(short, side, 100000), *next_entry(short), s,
                                      mark(120210, price), quote(120210, price, side, name="exit"),
                                      payment(120210, -10060, effective=400)], 120420)
                buy, sell = ("sell", "buy") if short else ("buy", "sell")
                self.state(r, (fills(short)[0], Fill("r:1:exit", sell, ".0500", 100000, 0, "taker", "reduce"),
                               Fill("r:2:entry", buy, ".0500", 100000, 0, "taker", "open"), posted(-10060),
                               Fill("r:2:exit", sell, ".0500", price, 0, "taker", "reduce"),
                               OrderRejection("r:3:entry", "SIZING")), 0)
                self.assertEqual(rows(r, "REJECTED"), [
                    signal_row(s, 120210, "REJECTED", "SIZING", event_id="r:3:entry")])
                self.assertEqual(fields(r, "PRETRADE", "funds", "result")[-1], (0, "SIZING"))
                self.no_retry(r, s)

    def test_quote_date(self):
        for short, side, price, _ in SIDES:
            s = reversal(short)
            start = [*opening(short), s, mark(60210, price)]
            close = quote(60210, price, side, name="exit")
            next_quote = quote(60400, price, side, event=60210, name="next")
            for quotes, reason in (
                ([close], "OLD_QUOTE"),
                ([replace(close, size=".0500")], "OLD_QUOTE"),
                ([replace(close, event_time=60169)], "STALE"),
                ([close, replace(next_quote, price=None, size=None)], "WITHDRAWN"),
                ([close, next_quote], "OLD_QUOTE"),
                ([close, replace(next_quote, event_time=60211)], None),
            ):
                with self.subTest(short=short, quotes=quotes):
                    r = self.play(short, [*start, *quotes])
                    if reason is None:
                        self.reversed_state(r, short)
                        self.assertEqual(rows(r, "FILL")[-1].data["quote_id"], "next")
                    else:
                        self.state(r, fills(short)[:2], 10060)
                        self.assertEqual(rows(r, "MISSED"), [(60420, "MISSED", dict(
                            signal_id="turn", order_id="r:2:entry", reason=reason,
                            quote_id=quotes[-1].source_id, interval=(60210, 60710)))])
                        self.no_retry(r, s)

    def test_ordinary_entry_after_missed_reversal(self):
        cases = ((60210, "OLD_QUOTE", "r:3:entry"), (120005, "LATE", "r:2:entry"))
        for (short, side, price, _), (closed, reason, order), fresh in product(SIDES, cases, (False, True)):
            with self.subTest(short=short, closed=closed, fresh=fresh):
                cfg = config(short, quote_age_ms=61000) if closed == 60210 else config(short)
                close = quote(closed, price, side, ".0600", name="exit")
                ordinary = signal(not short, 120010, M, "later", price)
                more = [quote(120100, price, side, name="next")] if fresh else []
                r = self.play(short, [*opening(short), reversal(short), mark(closed, price), close,
                                      mark(120010, price, "new"), ordinary, *more], 120220, cfg=cfg)
                self.assertEqual(rows(r, "FILL")[1].time, closed)
                self.assertEqual(fields(r, "MISSED", "signal_id", "reason"),
                                 [("turn", reason)] + ([] if fresh else [("later", "OLD_QUOTE")]))
                if fresh:
                    new = Fill(order, "buy" if short else "sell", ".0503", price, 0, "taker", "open")
                    self.state(r, (*fills(short)[:2], new), 10060, ".0503" if short else "-.0503",
                               93800 if short else 106200)
                    self.assertEqual(rows(r, "FILL")[-1].time, 120220)
                    self.assertEqual(fields(r, "FILL", "signal_id", "quote_id")[-1], ("later", "next"))
                else:
                    self.state(r, fills(short)[:2], 10060)
                    self.assertEqual(rows(r, "MISSED")[-1], (120220, "MISSED", dict(
                        signal_id="later", order_id=order, reason="OLD_QUOTE",
                        quote_id="exit", interval=(120010, 120510))))
                    self.no_retry(r, ordinary)

    def test_immediate_creation_and_attempt(self):
        for (short, side, price, _), delay in product(SIDES, (0, 200)):
            with self.subTest(short=short, delay=delay):
                m, initial, q = opening(short)
                s = reversal(short)
                r = self.play(short, [m, initial, replace(q, available_at=10, event_time=10), s,
                                      mark(60210, price), quote(60210, price, side, name="exit"),
                                      quote(60400, price, side, name="next")],
                              cfg=config(short, processing_ms=0, order_delay_ms=delay))
                self.assertEqual(rows(r, "CREATED")[1:], [(60210, "CREATED", dict(
                    signal_id="turn", order_id="r:2:entry", eligible_at=60210+delay, expires_at=60710))])
                if delay:
                    self.reversed_state(r, short)
                    self.assertEqual(rows(r, "FILL")[-1].time, 60410)
                else:
                    self.state(r, fills(short)[:2], 10060)
                    self.assertEqual(rows(r, "MISSED"), [(60210, "MISSED", dict(
                        signal_id="turn", order_id="r:2:entry", reason="OLD_QUOTE",
                        quote_id="exit", interval=(60210, 60710)))])
                    self.no_retry(r, s)

    def test_unresolved_before_close(self):
        for short, side, price, stop in SIDES:
            s = reversal(short)
            small = quote(60210, price, side, ".0499", name="small")
            gap = [GapStart("lost", C, 60100), GapEnd("back", C, 60200)]
            for reason, at, evidence in (("SIZE", 60210, [small]), ("PENDING_EXIT", 60100, gap)):
                with self.subTest(short=short, reason=reason):
                    r = self.play(short, [*opening(short), s, *evidence,
                                          quote(60400, price, side, name="next")])
                    self.state(r, fills(short)[:1], 10000, "-.0500" if short else ".0500", stop,
                               trigger(), "UNRESOLVED")
                    self.assertEqual(fields(r, "UNRESOLVED", "reason"), [(reason,)])
                    self.assertEqual(rows(r, "MISSED"), [signal_row(s, at, "MISSED", "UNRESOLVED")])
                    self.no_retry(r, s)
            for at, enabled in product((60100, 60210), (False, True)):
                with self.subTest(short=short, breach=at, liquidation=enabled):
                    r = self.play(short, [*opening(short), payment(400, -50), s,
                                          quote(60090, price, side, name="exit"),
                                          mark(at, 200000 if short else 1000)],
                                  cfg=config(short, liquidation=enabled))
                    self.state(r, (fills(short)[0], posted(-50)), 9950, "-.0500" if short else ".0500",
                               stop, trigger(), "UNRESOLVED")
                    self.assertEqual(fields(r, "MARGIN", "result")[-1], ("BREACH",))
                    self.assertEqual(fields(r, "UNRESOLVED", "reason"), [("MARGIN",)])
                    self.assertEqual(rows(r, "MISSED"), [signal_row(s, at, "MISSED", "UNRESOLVED")])
                    self.no_retry(r, s)

    def test_payments_received_at_close(self):
        for (short, side, price, _), first, effective in product(SIDES, (False, True), (M, 60210)):
            with self.subTest(short=short, payment_first=first, effective=effective):
                s = reversal(short)
                f = payment(60210, -60, effective=effective)
                exit_price = (99000 if short else 101000) if effective == M else price
                q = quote(60210, exit_price, side, name="exit")
                order = [f, q] if first else [q, f]
                r = self.play(short, [*opening(short), s, mark(60210, price), *order,
                                      quote(60400, price, side, name="next")])
                if effective == M:
                    one, close, two = fills(short, two=".0499")
                    self.state(r, (one, replace(close, price=exit_price), posted(-60), two),
                               9990, ".0499" if short else "-.0499",
                               93800 if short else 106200)
                    self.assertEqual(fields(r, "PRETRADE", "price_id", "price", "funds", "risk_budget")[-2:],
                                     [("turn-bar", price, 9990, D("249.75")),
                                      ("next", price, 9990, D("249.75"))])
                    self.assertEqual([t.kind for t in r.trace if t.time == 60210],
                                     ["MARGIN", "FILL", "FUNDING", "DECISION", "PRETRADE"])
                else:
                    self.state(r, fills(short)[:2], 10060, status="UNRESOLVED")
                    self.assertEqual(fields(r, "UNRESOLVED", "reason"), [("FUNDING",)])
                    self.assertEqual(rows(r, "MISSED"), [signal_row(s, 60210, "MISSED", "UNRESOLVED")])
                    self.assertEqual(fields(r, "DECISION", "attempt_id"), [("r:1",)])
                    self.no_retry(r, s)

    def test_late_payment_effective_at_close(self):
        for (short, side, price, _), at in product(SIDES, (60300, 60500)):
            with self.subTest(short=short, received=at):
                s = reversal(short)
                f = payment(at, -60, effective=60210)
                q = quote(60400, price, side, name="next")
                order = [f, q] if at == 60300 else [q, f]
                r = self.play(short, [*opening(short), s, mark(60210, price),
                                      quote(60210, price, side, name="exit"), *order], 60500)
                self.assertEqual(fields(r, "UNRESOLVED", "reason"), [("FUNDING",)])
                self.assertEqual(fields(r, "EXCLUDED", "attempt_id", "reason", "interval"),
                                 [("r:1", "FILL_TIME", (60210, 60211))])
                if at == 60300:
                    self.state(r, fills(short)[:2], 10060, status="UNRESOLVED")
                    self.assertEqual(rows(r, "MISSED"), [(60300, "MISSED", dict(
                        signal_id="turn", order_id="r:2:entry", reason="UNRESOLVED",
                        quote_id=None, interval=(60210, 60710)))])
                else:
                    self.reversed_state(r, short, "UNRESOLVED")
                    self.assertFalse(rows(r, "MISSED"))
                self.no_retry(r, s)

    def test_two_reversals(self):
        for short, side, price, stop in SIDES:
            with self.subTest(short=short):
                other = "bid" if short else "ask"
                side_back = "sell" if short else "buy"
                back = replace(signal(short, 120010, M, "back", 100000), reverse=True)
                r = self.play(short, [*opening(short), reversal(short), mark(60210, price),
                                      quote(60210, price, side, name="exit"),
                                      quote(60400, price, side, name="next"), back,
                                      mark(120210, 100000, "fresh"), quote(120210, 100000, other, name="out"),
                                      quote(120400, 100000, other, name="in")], 120420)
                self.state(r, (*fills(short),
                               Fill("r:2:exit", side_back, ".0503", 100000, 0, "taker", "reduce"),
                               Fill("r:3:entry", side_back, ".0506", 100000, 0, "taker", "open")),
                           "10120.36", "-.0506" if short else ".0506", stop)
                self.assertEqual(fields(r, "TRIGGER", "reversal_id", "order_id"),
                                 [("turn", "r:1:exit"), ("back", "r:2:exit")])
                self.assertEqual(fields(r, "PRETRADE", "funds", "risk_budget")[::2],
                                 [(10000, 250), (10060, D("251.50")), (D("10120.36"), D("253.009"))])

    def test_second_reversal_waits_after_expired_reversal(self):
        cfg = replace(BASE, reversals=True, quote_age_ms=61000)
        for short, side, _, _ in SIDES:
            with self.subTest(short=short):
                records, events = reentered(short)
                price, action = (101000, "buy") if short else (99000, "sell")
                turn = replace(signal(not short, 180010, 2*M, "second", 100000), reverse=True)
                r = self.play(short, [*records, turn, quote(180300, price, side, ".0500", name="D"),
                                      quote(180420, 100000, side, ".0500", name="E"),
                                      quote(180510, 100000, side, ".0500", name="F")], 180510, cfg=cfg)
                self.state(r, (*events, Fill("r:2:exit", action, ".0500", price, 0, "taker", "reduce"),
                               Fill("r:3:entry", action, ".0497", 100000, 0, "taker", "open")),
                           9950, ".0497" if short else "-.0497", 95000 if short else 105000)
                self.assertEqual(fields(r, "MISSED", "signal_id", "reason"), [("turn", "LATE")])
                self.assertEqual(fields(r, "FILL", "posted_at", "quote_id", "cash"), [
                    (220, "q", 10000), (120005, "B", 10000), (120220, "C", 10000),
                    (180300, "D", 9950), (180510, "F", 9950)])
                self.assertEqual(fields(r, "PRETRADE", "funds", "risk_budget")[-2:], [(9950, D("248.75"))]*2)

    def test_fill_time_by_side_across_two_reversals(self):
        cfg = replace(BASE, reversals=True, quote_age_ms=121000)
        for short, side, _, _ in SIDES:
            with self.subTest(short=short):
                other = "bid" if short else "ask"
                turn = replace(signal(not short, 60010, 0, "turn", 100000), reverse=True)
                back = replace(signal(short, 120010, M, "back", 100000), reverse=True)
                records = [*opening(short), turn, quote(60210, 100000, side, name="close"),
                           quote(60400, 100000, side, name="next"), back, mark(120010, 100000)]
                r = self.play(short, records, 120210, cfg=cfg)
                self.assertEqual(r.pending_exit, (120010, "TRIGGER", dict(
                    reason="REVERSAL", reversal_id="back", order_id="r:2:exit", event_time=120000,
                    eligible_at=120210)))
                # The first quote was dated 215 and filled at 220. The second reversal enters at 120510.
                r = self.play(short, [*records, quote(120250, 100000, other, event=219, name="old"),
                                      quote(120300, 100000, other, event=221, name="out"),
                                      quote(120500, 100000, other, name="in"),
                                      CloseRequest("third", C, 120600, 120600),
                                      quote(120900, 100000, side, name="shared"),
                                      signal(short, 180010, 2*M, "miss", 100000),
                                      signal(not short, 240010, 3*M, "later", 100000),
                                      quote(240215, 100000, side, name="fresh"),
                                      CloseRequest("last", C, 240300, 240300),
                                      quote(240600, 100000, other, event=120509, name="before"),
                                      quote(240700, 100000, other, event=120511, name="after")],
                              240700, cfg=cfg)
                self.assertEqual(fields(r, "FILL", "posted_at", "quote_id"), [
                    (220, "q"), (60210, "close"), (60420, "next"), (120300, "out"),
                    (120510, "in"), (120900, "shared"), (240220, "fresh"), (240700, "after")])
                self.assertEqual(fields(r, "MISSED", "signal_id", "reason", "quote_id"),
                                 [("miss", "OLD_QUOTE", "in")])
                self.assertEqual((r.cash, r.position, r.pending_exit, r.status), (10000, 0, None, "HEALTHY"))

    def test_liquidation_cannot_reuse_reversal_close(self):
        for short, _, _, stop in SIDES:
            with self.subTest(short=short):
                records, events = reentered(short)
                r = self.play(short, [*records, payment(120221, -50),
                                      mark(120222, 200000 if short else 1000, "breach")], 120222,
                              cfg=replace(BASE, reversals=True, liquidation=True))
                self.state(r, (*events, posted(-50)), 9950, "-.0500" if short else ".0500",
                           stop, status="UNRESOLVED")
                self.assertEqual(fields(r, "MARGIN", "result")[-1], ("BREACH",))
                self.assertEqual(fields(r, "UNRESOLVED", "reason"), [("MARGIN",)])

    def test_ordinary_exits_wait_after_reversal_close(self):
        cfg = replace(BASE, reversals=True, quote_age_ms=61000)
        for short, side, _, stop in SIDES:
            records, events = reentered(short)
            for request, reason in ((CloseRequest("close", C, 120221, 120221), "STRATEGY"),
                                    (trade(120221, stop), "STOP")):
                with self.subTest(short=short, reason=reason):
                    identity = dict(trade_id="trade") if reason == "STOP" else dict(request_id="close")
                    pending = (120221, "TRIGGER", dict(reason=reason, **identity, order_id="r:2:exit",
                                                       event_time=120221, eligible_at=120421))
                    r = self.play(short, [*records, request], 120421, cfg=cfg)
                    self.state(r, events, 10000, "-.0500" if short else ".0500", stop, pending)
                    fresh = quote(120500, stop, side, name="fresh")
                    r = self.play(short, [*records, request, fresh], 120500, cfg=cfg)
                    close = Fill("r:2:exit", "buy" if short else "sell", ".0500", stop, 0, "taker", "reduce")
                    self.state(r, (*events, close), 9750)
                    self.assertEqual(fields(r, "FILL", "posted_at", "quote_id")[-1], (120500, "fresh"))

    def test_ordinary_fills_still_share_a_quote(self):
        for short, side, price, _ in SIDES:
            with self.subTest(short=short):
                records = [*opening(short), CloseRequest("close", C, 59805, 59805), mark(60005, price),
                           quote(60005, price, side, ".0503", name="shared"),
                           signal(not short, 60010, 0, "ordinary", price)]
                r = self.play(short, records, 60220)
                # Task 1.15 also consumes the quote for ordinary fills.
                self.state(r, fills(short)[:2], 10060)
                self.assertEqual(fields(r, "FILL", "quote_id"), [("q",), ("shared",)])
                self.assertEqual(fields(r, "MISSED", "signal_id", "reason", "quote_id"),
                                 [("ordinary", "OLD_QUOTE", "shared")])
                control = self.play(short, records, 60220, cfg=replace(config(short), reversals=False))
                self.assertEqual(repr(snapshot(r)), repr(snapshot(control)))

    def test_permission_and_identity(self):
        s = reversal(False)
        ordinary = replace(s, reverse=False)
        for bad in (0, 1, None):
            with self.assertRaises(ResearchError):
                replace(BASE, reversals=bad)
            with self.assertRaises(ResearchError):
                replace(s, reverse=bad)
        with self.assertRaises(ResearchError):
            replace(BASE, consecutive=False, reversals=True)
        r = self.play(False, opening(False), 220, cfg=BASE)
        self.refuse(r, lambda: r.process(s), lambda: self.assertEqual(r.process(ordinary), "accepted"),
                    ResearchError)
        self.refuse(r, lambda: r.process(s), lambda: self.duplicate(r, ordinary), ConflictError)
        enabled = self.play(False, [*opening(False), ordinary], 60010)
        r.advance(60010)
        self.assertEqual(repr(snapshot(r)), repr(snapshot(enabled)))
        self.refuse(enabled, lambda: enabled.process(s), lambda: self.duplicate(enabled, ordinary),
                    ConflictError)
