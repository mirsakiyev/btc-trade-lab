"""One market exit across several quotes, with funding on the remaining position."""

from dataclasses import replace
from decimal import Decimal as D, localcontext
from itertools import permutations, product

from btclab.ledger import Fill
from btclab.research import Backfill, CloseRequest, GapEnd, GapStart, Levels, ResearchError, ResearchRun
from . import test_liquidation as liquidation
from . import test_reversal as reversal
from .fixtures import C, M, ReplayCase, bar, quote, rows, signal, trade
from .test_consecutive import SIDES as TURNS, fields, next_entry
from .test_open_margin import DUE, HIT, OPTIONS, QUIET, check, frozen, mark, opening, payment, posted, uncertain
from .test_run_pretrade import entry, quote_fill
from .test_strategy_exit import REQUEST, trigger


SIDES = ((False, "bid", 98000, 97900), (True, "ask", 102000, 102100))


def part(short, at=500, size=".04", price=None, event=None):
    _, side, stop, _ = SIDES[short]
    return quote(at, price or stop, side, size, event=event, name=f"q{at}")


def stop_exit(short, *before):
    return [trade(300, SIDES[short][2]), *before, part(short)]


def exit_fill(short, qty=".04", number=1):
    return Fill(f"r:exit:{number}", "buy" if short else "sell", qty, SIDES[short][2], 0, "taker", "reduce")


class PartialExit(ReplayCase):
    def play(self, is_short, records, *, cfg=OPTIONS, partial_exits=True, **changes):
        cfg = replace(cfg, partial_exits=partial_exits, **changes)
        r = ResearchRun("r", cfg, 10000)
        records = opening(is_short)[0 if cfg.pretrade else 1:] + records
        for record in records:
            self.assertEqual(r.process(record), "accepted")
            self.duplicate(r, record)
        r.advance(r.clock)
        for record in records:
            self.duplicate(r, record)
        return r

    def holding(self, r, short, cash, qty=".06", status="UNRESOLVED"):
        self.assertEqual((r.cash, r.position, r.status, r.protection, r.pending_exit),
                         (D(cash), D("-" + qty if short else qty), status,
                          OPTIONS.short if short else OPTIONS.long, DUE))
        self.assertEqual(rows(r, "TRIGGER"), [DUE])

    def test_order_ledger_and_trace(self):
        levels = (Levels(98000, 102000), Levels(102000, 98000))
        target = (300, "TRIGGER", dict(DUE[2], reason="TARGET"))
        for (short, side, stop, last), option, pending in product(
                SIDES, (None, OPTIONS.pretrade), (DUE, target, trigger())):
            reason = pending[2]["reason"]
            hit = levels[short].target if reason == "TARGET" else stop
            start = REQUEST if reason == "STRATEGY" else trade(300, hit)
            source = dict(request_id="request") if start is REQUEST else dict(trade_id="trade")
            rivals = [trade(510, stop, name="stop"), trade(511, levels[short].target, name="target"),
                      CloseRequest("again", C, 512, 512), signal(short, 513, name="extra", price=100000)]
            repeated = [part(short, 520, event=500), part(short, 521, "1", event=500)]
            first = [part(short), *rivals, *repeated]
            one = (500, ".04", stop, 9920)
            cases = (
                (first, [one], ".06", -80),
                ([*first, part(short, 700, ".08", last)], [one, (700, ".06", last, 9794)], "0", -206),
                ([part(short, size=".03"), *rivals, part(short, 520, ".03", event=501),
                  part(short, 521, "1", event=520), part(short, 522, "1")],
                 [(500, ".03", stop, 9940), (520, ".03", stop, 9880), (522, ".04", stop, 9800)], "0", -200),
                ([part(short, size="1")], [(500, ".10", stop, 9800)], "0", -200),
            )
            for records, parts, left, gross in cases:
                with self.subTest(short=short, pretrade=option, reason=reason, parts=parts):
                    r = self.play(short, [start, *records], pretrade=option, long=levels[0], short=levels[1])
                    events = [entry(short, qty=".10")]
                    fills = [quote_fill(short, 100000, ".10")]
                    for k, (at, qty, price, cash) in enumerate(parts, 1):
                        key, action = f"r:exit:{k}", "buy" if short else "sell"
                        events.append(Fill(key, action, qty, price, 0, "taker", "reduce"))
                        fills.append((at, "FILL", dict(
                            signal_id="signal", order_id="r:exit", event_id=key, evidence="QUOTE_BASED",
                            model="quote", side=action, quantity=D(qty), reference=price, adjustment=0,
                            price=price, rounding=0, fee_rate=0, fee=0, cash=cash, posted_at=at,
                            basis=side, quote_id=f"q{at}", **source, reason=reason, triggered_at=300)))
                    self.assertEqual(r.account.events, tuple(events))
                    self.assertEqual((r.account.gross_realized_pnl, r.cash, r.position, r.status),
                                     (gross, parts[-1][-1], D("-"+left if short else left), "HEALTHY"))
                    self.assertEqual((r.pending_exit, r.protection),
                                     (pending, levels[short]) if D(left) else (None, None))
                    self.assertEqual(rows(r, "TRIGGER"), [pending])
                    self.assertEqual(rows(r, "FILL"), fills)
                    self.assertEqual(fields(r, "SKIPPED", "request_id", "reason"),
                                     [("again", "EXIT_PENDING")] if rivals[0] in records else [])

    def test_default_and_boolean(self):
        self.assertIs(OPTIONS.partial_exits, False)
        for value in (0, 1, None, "true"):
            with self.assertRaises(ResearchError):
                replace(OPTIONS, partial_exits=value)
        for short, *_ in SIDES:
            r = self.play(short, stop_exit(short), partial_exits=False)
            self.holding(r, short, 10000, ".10")
            self.assertEqual(fields(r, "UNRESOLVED", "reason"), [("SIZE",)])
            self.assertEqual(r.account.events, (entry(short, qty=".10"),))

    def test_quantity_limit_uses_normalized_step_at_any_caller_precision(self):
        fine = "0.001800000000000000000000000000000001"
        below = "0.009999999999999999999999999999999999"
        for precision in (28, 5):
            with self.subTest(precision=precision), localcontext(prec=precision):
                cfg = replace(OPTIONS, quantity="0.018", minimum_quantity="0.007", quantity_step=fine)
                self.assertEqual(str(cfg.quantity_step), fine)
                ordinary = replace(cfg, partial_exits=True, quantity_step="0.0018")
                self.assertEqual(ordinary.quantity_step, D("0.0018"))
                edge = replace(cfg, partial_exits=True, quantity=below, quantity_step=fine + "0")
                self.assertEqual((str(edge.quantity), str(edge.quantity_step)), (below, fine + "0"))
                for quantity in ("0.018", "0.01"):
                    with self.subTest(quantity=quantity), self.assertRaises(ResearchError):
                        replace(cfg, partial_exits=True, quantity=quantity)

    def test_small_entry_quote_still_misses_the_whole_order(self):
        for short, *_ in SIDES:
            small = quote(220, 100000, "bid" if short else "ask", ".04", name="small")
            r = self.play(short, [small])
            self.assertEqual(fields(r, "PRETRADE", "result", "quantity"), [("APPROVED", D(".10"))])
            self.assertEqual(fields(r, "MISSED", "order_id", "reason", "quote_id"),
                             [("r:entry", "SIZE", "small")])
            self.assertEqual((r.account.events, r.position, r.protection, r.cash), ((), 0, None, 10000))

    def test_largest_valid_part_and_minimum_remainder(self):
        cases = ((".10", ".02", ".09", ".08", ".02"), (".10", ".02", ".0599", ".05", ".05"),
                 (".10", ".02", ".0199", None, ".10"), (".03", ".02", ".02", None, ".03"),
                 (".02", ".02", ".0199", None, ".02"), (".10", ".015", ".09", ".08", ".02"),
                 (".10", ".02", ".02", ".02", ".08"))
        for (short, _, stop, _), (qty, minimum, size, fill, left) in product(SIDES, cases):
            with self.subTest(short=short, qty=qty, minimum=minimum, size=size):
                cfg = replace(OPTIONS, quantity=qty, quantity_step=".01", minimum_quantity=minimum)
                first = [trade(300, stop), part(short, size=size)]
                r = self.play(short, first, cfg=cfg)
                expected = [("r:exit:1", D(fill))] if fill else []
                self.assertEqual(fields(r, "FILL", "event_id", "quantity")[1:], expected)
                self.assertEqual((r.position, r.pending_exit, r.status),
                                 (D("-"+left if short else left), DUE, "HEALTHY"))
                r = self.play(short, [*first, part(short, 501, left)], cfg=cfg)
                self.assertEqual(fields(r, "FILL", "event_id", "quantity")[1:],
                                 [*expected, ("r:exit:2" if fill else "r:exit:1", D(left))])
                self.assertEqual((r.position, r.pending_exit, r.status), (0, None, "HEALTHY"))

    def test_small_quote_leaves_its_timestamp_available(self):
        for short, _, stop, _ in SIDES:
            r = self.play(short, [trade(300, stop), part(short, size=".0199"), part(short, 510, ".05", event=500)],
                          quantity_step=".01", minimum_quantity=".02")
            self.holding(r, short, 9900, ".05", "HEALTHY")
            self.assertEqual(fields(r, "FILL", "posted_at", "quote_id", "quantity")[1:],
                             [(510, "q510", D(".05"))])

    def test_fee_per_fill(self):
        for short, _, stop, last in SIDES:
            r = self.play(short, [trade(300, stop), part(short, size=".02"), part(short, 700, ".03", last)],
                          quantity=".05", taker_fee_rate=".0005")
            fees = ("2.5", "1.02", "1.5315") if short else ("2.5", ".98", "1.4685")
            self.assertEqual(fields(r, "FILL", "fee"), [(D(f),) for f in fees])
            self.assertEqual((r.cash, r.position, r.account.gross_realized_pnl),
                             (D("9891.9485" if short else "9892.0515"), 0, -103))

    def test_funding_by_effective_time_and_one_check_before_fill(self):
        m, at_fill = mark(600, 100000), mark(500, 100000, "fill")
        for short, *_ in SIDES:
            r = self.play(short, [*stop_exit(short, payment(400, -10)), at_fill, m,
                                  payment(610, -10, "new"), payment(620, -10, "late", 450)])
            self.assertEqual(fields(r, "FUNDING", "source_id", "cash"),
                             [("f", 9990), ("new", 9900), ("late", 9890)])
            self.assertEqual((r.cash, r.account.funding, rows(r, "FILL")[-1].data["cash"]), (9890, -30, 9910))
            self.assertEqual(rows(r, "MARGIN")[1:], [
                check(short, 500, "SAFE", at_fill, -10, 9990, 50, 9940),
                check(short, 600, "SAFE", m, -6, 5994, 30, 5964, qty=".06"),
                check(short, 610, "SAFE", m, -16, 5984, 30, 5954, qty=".06"),
                check(short, 620, "SAFE", m, -22, 5978, 30, 5948, qty=".06")])
            self.assertEqual([t.kind for t in r.trace if t.time == 500], ["MARGIN", "FILL"])

    def test_late_debit_and_credit_across_two_reductions(self):
        for short, _, stop, _ in SIDES:
            r = self.play(short, [trade(300, stop), part(short, size=".03"), part(short, 510, ".01"),
                                  payment(520, -10, "debit", 450), payment(520, 5, "credit", 505),
                                  mark(600, 100000)])
            self.holding(r, short, 9915, status="HEALTHY")
            self.assertEqual(r.account.events[-2:], (posted(-10, "debit"), posted(5, "credit")))
            self.assertEqual([t.time for t in rows(r, "MARGIN")], [520, 600])
            self.assertEqual(fields(r, "MARGIN", "quantity", "assumed_funding", "confirmed_funding"),
                             [(D(".06"), D("-1.71428571"), D("-1.71428571"))] * 2)

    def test_payment_at_reduction_now_or_later(self):
        for (short, *_), receipt, amount in product(SIDES, (500, 620), (0, -10)):
            with self.subTest(short=short, receipt=receipt, amount=amount):
                f = payment(receipt, amount, effective=500)
                r = self.play(short, [*stop_exit(short), mark(500, 100000), f])
                self.holding(r, short, 9920, status="UNRESOLVED" if amount else "HEALTHY")
                self.assertEqual(rows(r, "EXCLUDED"), [uncertain(f, 500, end=501)])
                self.assertEqual(fields(r, "UNRESOLVED", "reason"), [("FUNDING",)] if amount else [])
                self.assertEqual(rows(r, "FUNDING"), [])
                self.assertEqual(rows(r, "MARGIN"), [check(short, 500, "SAFE", mark(500, 100000),
                                                         0, 10000, 50, 9950)])

    def dispute(self, r, short, qty, cash, events, checks, excluded):
        self.assertEqual(rows(r, "MARGIN"), checks)
        self.assertEqual(rows(r, "EXCLUDED"), excluded)
        self.assertEqual(r.account.events, (entry(short, qty=".10"), *events))
        if qty:
            self.holding(r, short, cash, qty)
        else:
            self.assertEqual((r.cash, r.position, r.protection, r.pending_exit, r.status),
                             (cash, 0, None, None, "UNRESOLVED"))

    def test_debit_can_breach_only_the_remainder(self):
        m, f, later = mark(500, 100000), payment(500, -5970), payment(501, 1, "later")
        for short, _, stop, _ in SIDES:
            with self.subTest(short=short, size=".04"):
                r = self.play(short, [*stop_exit(short), m, f, later])
                self.dispute(r, short, ".10", 10000, [],
                             [check(short, 500, "BREACH", m, -5970, 30, 30, 0, qty=".06", confirmed=0)],
                             [uncertain(f, 500), uncertain(later, 500)])
                self.assertEqual(rows(r, "UNRESOLVED"), [frozen(500)])
            with self.subTest(short=short, size="1"):
                r = self.play(short, [trade(300, stop), part(short, size="1"), m, f, later])
                flat = (501, "EXCLUDED", dict(reason="AFTER_EXIT", exposure="FLAT",
                                              source_id="later", effective_at=501, amount=1))
                self.dispute(r, short, None, 9800, [exit_fill(short, ".10")],
                             [check(short, 500, "SAFE", m, 0, 10000, 50, 9950)],
                             [uncertain(f, 500, end=501), flat])

    def test_short_remainder_in_every_receipt_order(self):
        m, later = mark(500, 199000), payment(501, 1, "later")
        for amount, enabled in product(("-.30", "-.29"), (False, True)):
            f = payment(500, amount)
            for order in permutations((m, f, part(True))):
                with self.subTest(amount=amount, liquidation=enabled, order=[v.source_id for v in order]):
                    r = self.play(True, [trade(300, 102000), *order, later], liquidation=enabled)
                    if amount == "-.30":
                        self.dispute(r, True, ".10", 10000, [],
                                     [check(True, 500, "BREACH", m, "-.30", "59.70", "59.70", 0,
                                            qty=".06", confirmed=0)],
                                     [uncertain(f, 500), uncertain(later, 500)])
                        self.assertEqual(rows(r, "UNRESOLVED"), [frozen(500)])
                    else:
                        self.dispute(r, True, ".06", 9921, [exit_fill(True), posted(1, "later")],
                                     [check(True, 500, "SAFE", m, 0, 100, "99.50", ".50"),
                                      check(True, 501, "SAFE", m, 1, 61, "59.70", "1.30", qty=".06")],
                                     [uncertain(f, 500, end=501)])

    def test_late_disputed_debit_counts_from_receipt(self):
        m, later = mark(600, 100000), payment(621, 1, "later")
        for (short, *_), amount in product(SIDES, (-5970, "-5969.99")):
            with self.subTest(short=short, amount=amount):
                f = payment(620, amount, effective=500)
                r = self.play(short, [*stop_exit(short), m, f, later])
                first = check(short, 600, "SAFE", m, 0, 6000, 30, 5970, qty=".06")
                tie = uncertain(f, 500, end=501)
                if amount == -5970:
                    self.dispute(r, short, ".06", 9920, [exit_fill(short)],
                                 [first, check(short, 620, "BREACH", m, -5970, 30, 30, 0,
                                               qty=".06", confirmed=0)], [tie, uncertain(later, 620)])
                else:
                    self.dispute(r, short, ".06", 9921, [exit_fill(short), posted(1, "later")],
                                 [first, check(short, 621, "SAFE", m, 1, 6001, 30, 5971, qty=".06")], [tie])

    def test_later_mark_assumes_disputed_debit_but_no_credit(self):
        cases = ((False, "-5969.99", 99999, "-5969.99", "29.95", "29.9997", "-.0497"),
                 (True, "-5969.99", 100001, "-5969.99", "29.95", "30.0003", "-.0503"),
                 (True, 100, 199010, 0, "59.40", "59.703", "-.303"))
        for short, amount, price, assumed, equity, maintenance, buffer in cases:
            with self.subTest(short=short, amount=amount):
                f, m, later = payment(500, amount), mark(600, price), payment(601, 1, "later")
                r = self.play(short, [*stop_exit(short), f, m, later])
                self.dispute(r, short, ".06", 9920, [exit_fill(short)],
                             [check(short, 600, "BREACH", m, assumed, equity, maintenance, buffer,
                                    qty=".06", confirmed=0)],
                             [uncertain(f, 500, end=501), uncertain(later, 600)])

    def test_disputed_debit_scales_after_another_reduction(self):
        f, m = payment(520, -1000, "tie", 500), mark(600, 100000)
        cases = ((-2485, 7375, "BREACH", -2985, 15, 0),
                 ("-2484.99", "7375.01", "SAFE", "-2484.99", "515.01", "500.01"))
        for (short, *_), (amount, cash, result, assumed, equity, buffer) in product(SIDES, cases):
            with self.subTest(short=short, amount=amount):
                r = self.play(short, [*stop_exit(short), part(short, 510, ".03"), f, m, payment(600, amount)])
                self.dispute(r, short, ".03", cash, [exit_fill(short), exit_fill(short, ".03", 2), posted(amount)],
                             [check(short, 600, result, m, assumed, equity, 15, buffer, qty=".03", confirmed=amount)],
                             [uncertain(f, 500, end=501)])

    def test_cut_off_funding_inside_margin_range(self):
        cases = (
            (".00000001", "-.00000001", "-9999999999999999999.99999999", "BREACH",
             "-9999999999999995999.99999999", "-9999999999999996019.99999999", "-9999999999999990119.99999999"),
            ("-.00000001", ".00000001", "9999999999999999999.99999999", "SAFE",
             "10000000000000003999.99999999", "10000000000000003979.99999999", "10000000000000009799.99999999"),
        )
        m = mark(600, 100000)
        for (short, _, stop, _), (a, b, large, result, equity, buffer, cash) in product(SIDES, cases):
            with self.subTest(short=short, result=result):
                r = self.play(short, [trade(300, stop), payment(400, a), part(short, size=".06"),
                                      payment(550, b, "b"), payment(599, large, "large"), m, part(short, 600)])
                events = (entry(short, qty=".10"), posted(a), exit_fill(short, ".06"),
                          posted(b, "b"), posted(large, "large"))
                self.assertEqual(rows(r, "MARGIN")[-1], check(
                    short, 600, result, m, large, equity, 20, buffer, qty=".04"))
                if result == "BREACH":
                    self.holding(r, short, cash, ".04")
                    self.assertEqual(rows(r, "UNRESOLVED"), [frozen(600)])
                else:
                    events += (exit_fill(short, ".04", 2),)
                    self.assertEqual((r.cash, r.position, r.protection, r.pending_exit, r.status),
                                     (D(cash), 0, None, None, "HEALTHY"))
                self.assertEqual(r.account.events, events)

    def test_exact_share_decides_breach_and_needed_payment(self):
        def parts(short, debit=-10):
            return [trade(300, SIDES[short][2]), part(short, size=".03"), payment(550, debit),
                    part(short, 580, ".01")]

        for short, *_ in SIDES:
            m = mark(600, 100000)
            # Rounding the two -30/7 shares separately would give -8.57142858.
            for records in (parts(short), [*parts(short, -5), payment(600, -5, "late", 550)]):
                r = self.play(short, [*records, m])
                self.assertEqual(rows(r, "MARGIN")[-1], check(
                    short, 600, "SAFE", m, "-8.57142857", "5991.42857143", 30, "5961.42857143", qty=".06"))
        # The exact -60/7 already causes a breach, even without the simultaneous debit.
        m = mark(600, "198862.82871358")
        for extra, assumed, equity, buffer in (
            ([], "-8.57142857", "59.6588486152", ".000000001126"),
            ([payment(600, -1, "now")], "-9.57142857", "58.6588486152", "-.999999998874"),
        ):
            r = self.play(True, [*parts(True), m, *extra])
            self.holding(r, True, 9910)
            self.assertEqual(rows(r, "MARGIN")[-1], check(True, 600, "BREACH", m, assumed, equity,
                             "59.658848614074", buffer, qty=".06", confirmed="-8.57142857"))
            self.assertEqual(rows(r, "UNRESOLVED"), [frozen(600)])
            self.assertEqual(rows(r, "EXCLUDED"), [uncertain(f, 600) for f in extra])

    def test_late_payments_after_last_fill_and_on_earlier_trade(self):
        for (short, _, _, last), consecutive in product(SIDES, (False, True)):
            with self.subTest(short=short, consecutive=consecutive):
                after = next_entry(short) if consecutive else []
                r = self.play(short, [*stop_exit(short), part(short, 700, ".08", last), *after,
                                      payment(60300, -10, "before", 450), payment(60301, -10, "during", 600),
                                      payment(60302, -10, "tie", 500)], consecutive=consecutive)
                self.assertEqual(r.account.events[-2:], (posted(-10, "before"), posted(-10, "during")))
                self.assertEqual((r.cash, r.account.funding, r.status), (9774, -20, "UNRESOLVED"))
                self.assertEqual(fields(r, "EXCLUDED", "reason", "source_id", "interval"),
                                 [("FILL_TIME", "tie", (500, 501))])
                self.assertEqual(fields(r, "UNRESOLVED", "reason"), [("FUNDING",)])
                if consecutive:
                    self.assertEqual(fields(r, "FUNDING", "attempt_id"), [("r:1",), ("r:1",)])
                    self.assertEqual(fields(r, "EXCLUDED", "attempt_id"), [("r:1",)])
                    self.assertTrue(r.position)
                else:
                    self.assertEqual(r.position, 0)

    def test_second_trade_restarts_exit_fill_numbers(self):
        for short, _, stop, last in SIDES:
            r = self.play(short, [REQUEST, part(short, 500, ".04", 100000), part(short, 700, ".08", 100000),
                                  *next_entry(short), trade(60300, stop), part(short, 60500),
                                  part(short, 60700, ".08", last)], consecutive=True)
            self.assertEqual(fields(r, "FILL", "order_id", "event_id", "quantity")[-2:], [
                ("r:2:exit", "r:2:exit:1", D(".04")), ("r:2:exit", "r:2:exit:2", D(".06"))])
            self.assertEqual([e.event_id for e in r.account.events[-2:]], ["r:2:exit:1", "r:2:exit:2"])
            self.assertEqual((r.position, r.pending_exit, r.cash, r.status), (0, None, 9794, "HEALTHY"))

    def test_breach_between_fills_freezes_remainder(self):
        for (short, *_), enabled in product(SIDES, (False, True)):
            with self.subTest(short=short, liquidation=enabled):
                m = mark(600, 200000 if short else 100000)
                debit = [] if short else [payment(600, -6030)]
                r = self.play(short, [*stop_exit(short), m, *debit, part(short, 700, "1")],
                              liquidation=enabled)
                self.holding(r, short, 9920 if short else 3890)
                amounts = (0, 0, 60, -60) if short else (-6030, -30, 30, -60)
                self.assertEqual(rows(r, "MARGIN"), [check(short, 600, "BREACH", m, *amounts, qty=".06")])
                self.assertEqual(rows(r, "UNRESOLVED"), [frozen(600)])
                self.assertEqual(len(rows(r, "FILL")), 2)

    def test_breach_prevents_possible_part_and_excludes_simultaneous_debit(self):
        for short, *_ in SIDES:
            m, f = mark(600, 100000), payment(600, -5970)
            r = self.play(short, [*stop_exit(short), m, f, part(short, 600, ".02"), part(short, 700, "1")])
            self.holding(r, short, 9920)
            self.assertEqual(rows(r, "MARGIN"), [check(short, 600, "BREACH", m, -5970, 30, 30, 0,
                                                      qty=".06", confirmed=0)])
            self.assertEqual(rows(r, "UNRESOLVED"), [frozen(600)])
            self.assertEqual(rows(r, "EXCLUDED"), [uncertain(f, 600)])

    def test_gap_between_fills(self):
        for (short, *_), enabled in product(SIDES, (False, True)):
            f = payment(702, -10, "after", 600)
            r = self.play(short, [*stop_exit(short), GapStart("lost", C, 600), GapEnd("back", C, 650),
                                  part(short, 700, "1"), payment(701, -10, effective=599), f,
                                  Backfill("batch", C, M, (bar(0, QUIET),))], liquidation=enabled)
            self.holding(r, short, 9910)
            self.assertEqual(fields(r, "UNRESOLVED", "reason"), [("PENDING_EXIT",)])
            self.assertEqual(rows(r, "EXCLUDED"), [uncertain(f, 600, at=M)])
            self.assertEqual(r.account.events[-1], posted(-10))

    def test_first_valid_part_after_freeze(self):
        for (short, *_), size in product(SIDES, (".05", ".02")):
            tie, later = payment(500, -10, "tie"), payment(711, -1, "later")
            r = self.play(short, [*stop_exit(short), tie, part(short, 700, ".01"), payment(701, -1),
                                  part(short, 710, size), later], quantity_step=".01", minimum_quantity=".02")
            self.holding(r, short, 9919)
            self.assertEqual(r.account.events[-1], posted(-1))
            self.assertEqual(rows(r, "EXIT_BLOCKED"), [(710, "EXIT_BLOCKED", dict(
                interval=(710, 711), order_id="r:exit", reason="STOP", trade_id="trade", quote_id="q710"))])
            self.assertEqual(rows(r, "EXCLUDED"), [uncertain(tie, 500, end=501), uncertain(later, 710)])

    def test_reversal_waits_for_last_part_and_keeps_original_deadline(self):
        for (short, side, price, stop), end in product(TURNS, (60300, 65000, 65001)):
            with self.subTest(short=short, end=end):
                cfg = reversal.config(short)
                first = [reversal.reversal(short), quote(60210, price, side, ".02", name="one")]
                r = self.play(short, first, cfg=cfg)
                self.assertEqual((r.cash, r.position, r.pending_exit, r.protection, len(rows(r, "DECISION"))),
                                 (10024, D("-.03" if short else ".03"), reversal.trigger(), Levels(stop), 1))
                last = [mark(end, price), quote(end, price, side, name="two")]
                r = self.play(short, [*first, *last, quote(end+210, price, side, name="new")], cfg=cfg)
                self.assertEqual(rows(r, "TRIGGER"), [reversal.trigger()])
                self.assertEqual(fields(r, "FILL", "event_id", "quantity", "cash")[1:3],
                                 [("r:1:exit:1", D(".02"), 10024), ("r:1:exit:2", D(".03"), 10060)])
                self.assertEqual((r.cash, r.status, r.pending_exit), (10060, "HEALTHY", None))
                if end == 65001:
                    self.assertEqual((r.position, len(rows(r, "DECISION"))), (0, 1))
                    self.assertEqual(fields(r, "MISSED", "signal_id", "reason"), [("turn", "LATE")])
                else:
                    self.assertEqual([t.time for t in rows(r, "DECISION")], [10, end])
                    self.assertEqual(fields(r, "PRETRADE", "funds", "quantity")[2], (10060, D(".0503")))
                    self.assertEqual((r.position, rows(r, "FILL")[-1].time),
                                     (D(".0503" if short else "-.0503"), end+210))
                    self.assertEqual(fields(r, "FILL", "event_id", "quote_id")[3:], [("r:2:entry", "new")])

    def test_whole_estimate_and_liquidation_keep_original_ids(self):
        for short, *_ in SIDES:
            repair = [GapStart("lost", C, M), GapEnd("back", C, 2*M),
                      Backfill("batch", C, 2*M, (bar(prices=HIT),))]
            breach = [*liquidation.start(short)[3:], liquidation.close_quote(short), liquidation.bad_mark(short)]
            for records, key in ((repair, "r:exit"), (breach, "r:liquidation")):
                r = self.play(short, records, liquidation=True)
                self.assertEqual(fields(r, "FILL", "event_id", "order_id", "quantity")[1:], [(key, key, D(".10"))])
                self.assertEqual((r.position, r.account.events[-1].event_id), (0, key))
