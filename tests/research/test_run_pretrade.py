"""Decision, eligibility and the quantity booked by the paper account."""

from dataclasses import FrozenInstanceError, replace
from decimal import Decimal as D
from itertools import product
from unittest.mock import call, patch

from btclab.ledger import Fill, Funding, OrderRejection
from btclab.pretrade import validate_entry
from btclab.research import (
    Config, ConflictError, GapEnd, GapStart, Levels, Mark, PreTrade, ResearchError,
    ResearchRun, Settlement, Signal,
)
from .fixtures import C, M, ReplayCase, bar, gap, quote, repair, rows, signal, snapshot, trade
from .pretrade_crash_child import CONFIG, MARK


SIDES = (
    (False, 96000, "ask", "bid"),
    (True, 104000, "bid", "ask"),
)
VALIDATOR = "btclab.research.run.validate_entry"
SIGNAL = dict(signal_id="signal", bar_id="signal-bar", interval=(-M, 0))
CREATED = (20, "CREATED", dict(signal_id="signal", order_id="r:entry", eligible_at=220, expires_at=510))
INVALID_STOP = dict(stage="screening", reasons=("invalid_stop",),
                    message="stop must be on a tick beyond both entry and mark in the adverse direction")


def decided(is_short, mark=MARK, close=100000, **changes):
    r = ResearchRun("r", replace(CONFIG, **changes), 10000)
    if mark:
        r.process(mark)
    r.process(signal(is_short, price=close))
    return r


def entered(is_short, price=100000, size=".0625", **changes):
    r = decided(is_short, **changes)
    r.process(quote(215, price, "bid" if is_short else "ask", size))
    r.advance(220)
    return r


def decision(short, stop, target=None):
    return (10, "DECISION", dict(SIGNAL, side="short" if short else "long", stop=stop, target=target))


def check(short, stop, *, second=False, at=220, **changes):
    data = dict(check="ELIGIBILITY" if second else "DECISION", result="APPROVED",
                signal_id="signal", order_id="r:entry", side="short" if short else "long",
                price=D(100000), basis=("bid" if short else "ask") if second else "close",
                price_id="q" if second else "signal-bar", mark=D(100000), mark_id="mark",
                mark_time=5, funds=D(10000), requested=D(".0625" if second else ".10"),
                quantity=D(".0625"), stop=stop, stop_source="strategy", target=None,
                risk_budget=D(250), loss=D(250), adjustments=() if second else ("risk",),
                stage=None, reasons=(), message=None)
    return (at if second else 10, "PRETRADE", dict(data, **changes))


def missed(reason, quote_id="q", at=220):
    return (at, "MISSED", dict(signal_id="signal", order_id="r:entry", reason=reason,
                               quote_id=quote_id, interval=(10, 510)))


def rejected(reason):
    return (10, "REJECTED", dict(SIGNAL, event_id="r:entry", reason=reason))


def quote_fill(short, price, qty=".0625", *, exit_reason=None, cash=10000, fee=0, rate=0, entry_at=220):
    if exit_reason:
        at, key, quote_id = 500, "r:exit", "exit"
        trigger = dict(trade_id="trade", reason=exit_reason, triggered_at=300)
    else:
        at, key, quote_id, trigger = entry_at, "r:entry", "q", {}
    sell = not short if exit_reason else short
    return (at, "FILL", dict(signal_id="signal", order_id=key, event_id=key, evidence="QUOTE_BASED",
                             model="quote", side="sell" if sell else "buy", quantity=D(qty),
                             reference=D(price), adjustment=0, price=D(price), rounding=0,
                             fee_rate=D(rate), fee=D(fee), cash=D(cash), posted_at=at,
                             basis="bid" if sell else "ask", quote_id=quote_id, **trigger))


def entry(short, price=100000, qty=".0625", rate=0):
    return Fill("r:entry", "sell" if short else "buy", qty, price, rate, "taker", "open")


def reduction(short, price, qty=".0625", rate=0):
    return Fill("r:exit", "buy" if short else "sell", qty, price, rate, "taker", "reduce")


class PreTradeCase(ReplayCase):
    def flat(self, r, *events, cash=10000):
        self.assertEqual((r.status, r.cash, r.position, r.protection, r.pending_exit, r.account.events),
                         ("HEALTHY", D(cash), 0, None, None, events))

    def holding(self, r, short, levels, price=100000, qty=".0625", cash=10000, rate=0, status="HEALTHY"):
        self.assertEqual((r.status, r.cash, r.position, r.protection, r.pending_exit, r.account.events),
                         (status, D(cash), D("-" + qty if short else qty), levels, None,
                          (entry(short, price, qty, rate),)))


class Approval(PreTradeCase):
    def test_decision_fill_and_stop_exit(self):
        for short, stop, _, side in SIDES:
            for preset in ("day", "swing"):
                with self.subTest(short=short, preset=preset):
                    r = entered(short, pretrade=PreTrade(preset, "2.5", ".005"))
                    self.holding(r, short, Levels(stop))
                    self.assertEqual(r.trace, (
                        decision(short, stop), check(short, stop), CREATED,
                        check(short, stop, second=True), quote_fill(short, 100000)))
                    r.process(trade(300, stop))
                    trigger = (300, "TRIGGER", dict(reason="STOP", trade_id="trade", order_id="r:exit",
                                                    event_time=300, eligible_at=500))
                    self.assertEqual(r.pending_exit, trigger)
                    r.process(quote(500, stop, side, ".0625", name="exit"))
                    r.advance(500)
                    self.flat(r, entry(short), reduction(short, stop), cash=9750)
                    self.assertEqual(r.trace[5:], (trigger, quote_fill(short, stop, exit_reason="STOP",
                                                                       cash=9750)))

    def test_better_price_and_smaller_offer(self):
        for short, stop, side, _ in SIDES:
            with self.subTest(short=short):
                better, worse = (100500, 99500) if short else (99500, 100500)
                prefix = decision(short, stop), check(short, stop), CREATED
                r = entered(short, better)
                self.holding(r, short, Levels(stop), better)
                self.assertEqual(r.trace, prefix + (
                    check(short, stop, second=True, price=better, loss=D("218.75")),
                    quote_fill(short, better)))
                r = entered(short, worse)
                with patch(VALIDATOR, wraps=validate_entry) as validate:
                    r.process(Mark("fresh", C, 221, 221, 100000))
                    r.process(signal(short, at=221, name="next", price=100000))
                    r.process(quote(221, better, side, name="later"))
                    r.advance(1000)
                    validate.assert_not_called()
                self.flat(r)
                self.assertEqual(r.trace, prefix + (
                    check(short, stop, second=True, price=worse, result="CHANGED",
                          quantity=D(".0555"), loss=D("249.75"), adjustments=("risk",)),
                    missed("CHANGED"),
                    (221, "IGNORED", dict(signal_id="next", bar_id="next-bar", interval=(-M, 0),
                                          reason="ATTEMPTED"))))

    def test_derived_stop_frozen_and_no_target_added(self):
        for short, stop, better, worse in ((False, 95000, 99500, "100000.01"),
                                           (True, 105000, 100500, "99999.99")):
            with self.subTest(short=short):
                options = dict(quantity=".05", long=Levels(None), short=Levels(None))
                common = dict(requested=D(".05"), stop_source="derived")
                prefix = (decision(short, None), check(short, stop, quantity=D(".05"),
                                                       adjustments=(), **common), CREATED)
                r = entered(short, better, **options)
                self.holding(r, short, Levels(stop), better, ".05")
                self.assertEqual(r.trace, prefix + (
                    check(short, stop, second=True, price=better, quantity=D(".05"), loss=225, **common),
                    quote_fill(short, better, ".05")))
                r.process(trade(300, 90000 if short else 110000))
                self.assertIsNone(r.pending_exit)
                r = entered(short, worse, **options)
                self.flat(r)
                self.assertEqual(r.trace, prefix + (
                    check(short, stop, second=True, price=D(worse), result="CHANGED",
                          quantity=D(".0499"), loss=D("249.500499"), adjustments=("risk",), **common),
                    missed("CHANGED")))
                r = entered(short, stop, **options)
                self.flat(r)
                self.assertEqual(r.trace, prefix + (missed("LEVELS"),))

    def test_derived_stop_rechecks_approved_quantity(self):
        for short, stop, price in ((False, 97500, 99500), (True, 102500, 100500)):
            with self.subTest(short=short), patch(VALIDATOR, wraps=validate_entry) as spy:
                r = entered(short, price, ".1000", quantity=".20", long=Levels(None), short=Levels(None))
                inputs = [(args.kwargs["quantity"], args.kwargs["stop"]) for args in spy.call_args_list]
                self.assertEqual(inputs, [(D(".20"), None), (D(".1000"), stop)])
                limits = ("leverage", "funds")
                first = check(short, stop, requested=D(".20"), quantity=D(".1000"),
                              stop_source="derived", adjustments=limits)
                common = dict(second=True, price=price, requested=D(".1000"), stop_source="derived")
                if short:
                    self.flat(r)
                    second = check(True, stop, result="CHANGED", quantity=D(".0995"), loss=199,
                                   adjustments=limits, **common)
                    last = missed("CHANGED")
                else:
                    self.holding(r, False, Levels(stop), price, ".1000")
                    second = check(False, stop, quantity=D(".1000"), loss=200, **common)
                    last = quote_fill(False, price, ".1000")
                self.assertEqual(r.trace, (decision(short, None), first, CREATED, second, last))

    def test_no_valid_stop_or_liquidation_uses_attempt(self):
        for short in (False, True):
            with self.subTest(short=short):
                r = decided(short, quantity=".002", long=Levels(None), short=Levels(None))
                if short:
                    reason = "SCREENING"
                    record = check(True, 225000, result=reason, requested=D(".002"), quantity=D(".002"),
                                   stop_source="derived", adjustments=(), stage="screening",
                                   reasons=("liquidation_at_stop",))
                else:
                    reason = "SIZING"
                    record = check(False, None, result=reason, requested=D(".002"), quantity=None,
                                   stop_source=None, risk_budget=None, loss=None, adjustments=(),
                                   stage="sizing", reasons=("no_valid_stop",),
                                   message="derived stop would be zero or negative")
                self.assertEqual(r.trace, (decision(short, None), record, rejected(reason)))
                r.process(signal(short, name="next", price=100000))
                r.advance(700)
                self.assertEqual(r.trace[-1].data["reason"], "ATTEMPTED")
                self.assertFalse(rows(r, "CREATED"))
                self.flat(r, OrderRejection("r:entry", reason))

    def test_both_liquidation_reasons_in_order(self):
        r = decided(True, replace(MARK, price=200000), quantity=".002", short=Levels(None))
        record = check(True, 225000, result="SCREENING", mark=200000, requested=D(".002"),
                       quantity=D(".002"), stop_source="derived", adjustments=(), stage="screening",
                       reasons=("liquidation_at_mark", "liquidation_at_stop"))
        self.assertEqual(r.trace, (decision(True, None), record, rejected("SCREENING")))
        self.flat(r, OrderRejection("r:entry", "SCREENING"))

    def test_fee_and_stop_exit(self):
        for short, stop, side, qty, loss, fee, cash, exit_fee, final in (
            (False, 96000, "bid", ".0610", "249.978", "3.05", "9996.95", "2.928", "9750.022"),
            (True, 104000, "ask", ".0609", "249.8118", "3.045", "9996.955", "3.1668", "9750.1882"),
        ):
            with self.subTest(short=short):
                r = entered(short, taker_fee_rate=".0005")
                self.holding(r, short, Levels(stop), 100000, qty, cash, ".0005")
                self.assertEqual(r.trace, (
                    decision(short, stop), check(short, stop, quantity=D(qty), loss=D(loss)), CREATED,
                    check(short, stop, second=True, requested=D(qty), quantity=D(qty), loss=D(loss)),
                    quote_fill(short, 100000, qty, cash=cash, fee=fee, rate=".0005")))
                r.process(trade(300, stop))
                r.process(quote(500, stop, side, qty, name="exit"))
                r.advance(500)
                self.flat(r, entry(short, qty=qty, rate=".0005"), reduction(short, stop, qty, ".0005"),
                          cash=final)
                self.assertEqual(r.trace[-1], quote_fill(short, stop, qty, exit_reason="STOP",
                                                        cash=final, fee=exit_fee, rate=".0005"))

    def test_fee_on_better_quote(self):
        for short, stop, price, qty, planned, loss, fee, cash in (
            (False, 96000, 99500, ".0610", "249.978", "219.46275", "3.03475", "9996.96525"),
            (True, 104000, 100500, ".0609", "249.8118", "219.377025", "3.060225", "9996.939775"),
        ):
            with self.subTest(short=short):
                r = entered(short, price, taker_fee_rate=".0005")
                self.holding(r, short, Levels(stop), price, qty, cash, ".0005")
                self.assertEqual(r.trace, (
                    decision(short, stop), check(short, stop, quantity=D(qty), loss=D(planned)), CREATED,
                    check(short, stop, second=True, price=price, requested=D(qty), quantity=D(qty),
                          loss=D(loss)),
                    quote_fill(short, price, qty, cash=cash, fee=fee, rate=".0005")))

    def test_funds_reduction_at_recheck(self):
        for short, stop, planned, offered in ((False, 99000, "109.84005", "119.71509"),
                                               (True, 101000, "109.93995", "99.85489")):
            with self.subTest(short=short):
                r = entered(short, 100100, ".0999", taker_fee_rate=".0005",
                            long=Levels(99000), short=Levels(101000))
                self.flat(r)
                self.assertEqual(r.trace, (
                    decision(short, stop),
                    check(short, stop, quantity=D(".0999"), adjustments=("funds",), loss=D(planned)),
                    CREATED,
                    check(short, stop, second=True, price=100100, requested=D(".0999"), result="CHANGED",
                          quantity=D(".0998"), adjustments=("funds",), loss=D(offered)),
                    missed("CHANGED")))

    def test_gap_estimate_books_allowance_once(self):
        for short, stop, _, _ in SIDES:
            with self.subTest(short=short):
                r = entered(short, gap_allowance=10)
                self.holding(r, short, Levels(stop), qty=".0623")
                size = dict(quantity=D(".0623"), loss=D("249.823"))
                self.assertEqual(r.trace, (
                    decision(short, stop), check(short, stop, **size), CREATED,
                    check(short, stop, second=True, requested=D(".0623"), **size),
                    quote_fill(short, 100000, ".0623")))
                gap(r)
                repair(r, bar(prices=(100000, 104000, 96000, 100000)))
                price = 104010 if short else 95990
                self.flat(r, entry(short, qty=".0623"), reduction(short, price, ".0623"),
                          cash="9750.177")
                self.assertEqual(r.trace[-1], (2*M, "FILL", dict(
                    signal_id="signal", order_id="r:exit", event_id="r:exit",
                    evidence="RECONSTRUCTED_ESTIMATE", model="candle", side="buy" if short else "sell",
                    quantity=D(".0623"), reference=stop, adjustment=10 if short else -10, price=price,
                    rounding=0, fee_rate=0, fee=0, cash=D("9750.177"), posted_at=2*M, basis="last",
                    bar_id="bar", reason="STOP", minute=M, discovered_at=2*M, interval=(M, 2*M))))

    def test_target_exit_on_intermediate_size_and_funding(self):
        for short, stop, _, side in SIDES:
            with self.subTest(short=short):
                target = 94000 if short else 106000
                r = entered(short, long=Levels(96000, 106000), short=Levels(104000, 94000))
                self.holding(r, short, Levels(stop, target))
                self.assertEqual(rows(r, "PRETRADE"), [check(short, stop, target=target),
                                                       check(short, stop, second=True, target=target)])
                r.process(Settlement("f", C, 230, 230, "-.25"))
                r.process(trade(300, target))
                self.assertEqual(r.cash, D("9999.75"))
                r.process(quote(500, target, side, ".08", name="exit"))
                r.advance(500)
                self.flat(r, entry(short), Funding("r:funding:f", "-.25"), reduction(short, target),
                          cash="10374.75")
                self.assertEqual(r.trace[-1], quote_fill(short, target, exit_reason="TARGET",
                                                        cash="10374.75"))
                self.assertEqual(len(rows(r, "PRETRADE")), 2)

    def test_exit_too_small(self):
        for short, stop, _, side in SIDES:
            with self.subTest(short=short):
                r = entered(short)
                r.process(trade(300, stop))
                pending = r.pending_exit
                r.process(quote(500, stop, side, ".0624", name="exit"))
                r.advance(500)
                self.assertEqual((r.status, r.pending_exit, r.cash, r.position, r.protection),
                                 ("UNRESOLVED", pending, 10000, D("-.0625" if short else ".0625"),
                                  Levels(stop)))
                self.assertEqual(r.account.events, (entry(short),))
                self.assertEqual(r.trace[-1], (500, "UNRESOLVED", dict(
                    reason="SIZE", interval=(500, 501), uncertain_from=500, quote_id="exit")))

    def test_off_tick_exit_quote_closes_position(self):
        for short, stop, _, side in SIDES:
            with self.subTest(short=short):
                price = "104000.001" if short else "95999.999"
                r = entered(short)
                r.process(trade(300, stop))
                r.process(quote(500, price, side, ".0625", name="exit"))
                r.advance(500)
                self.flat(r, entry(short), reduction(short, price), cash="9749.9999375")
                self.assertEqual(rows(r, "PRETRADE"),
                                 [check(short, stop), check(short, stop, second=True)])
                self.assertEqual(r.trace[-1], quote_fill(short, price, exit_reason="STOP",
                                                        cash="9749.9999375"))


class EntryTiming(PreTradeCase):
    def test_zero_delay_recheck(self):
        cfg = replace(CONFIG, processing_ms=0, order_delay_ms=0)
        created = (10, "CREATED", dict(signal_id="signal", order_id="r:entry",
                                       eligible_at=10, expires_at=510))
        for short, stop, side, _ in SIDES:
            better, worse = (100500, 99500) if short else (99500, 100500)
            for price, result, details in (
                (better, "APPROVED", dict(loss=D("218.75"))),
                (worse, "CHANGED", dict(quantity=D(".0555"), loss=D("249.75"), adjustments=("risk",))),
                (100000, "SCREENING", dict(mark=stop, mark_time=10, mark_id="late", **INVALID_STOP)),
            ):
                with self.subTest(short=short, price=price), patch(VALIDATOR, wraps=validate_entry) as spy:
                    r = ResearchRun("r", cfg, 10000)
                    r.process(MARK)
                    r.process(quote(9, price, side))
                    r.process(signal(short, price=100000))
                    if result == "SCREENING":
                        r.process(Mark("late", C, 10, 10, stop))
                    prefix = decision(short, stop), check(short, stop)
                    self.assertEqual(r.trace, prefix)
                    self.assertEqual(spy.call_count, 1)
                    r.advance(10)
                    self.assertEqual(spy.call_count, 2)
                    second = check(short, stop, second=True, at=10, price=price,
                                   result=result, **details)
                    if result == "APPROVED":
                        self.holding(r, short, Levels(stop), price)
                        last = quote_fill(short, price, entry_at=10)
                    else:
                        self.flat(r)
                        last = missed(result, at=10)
                    self.assertEqual(r.trace, prefix + (created, second, last))

    def test_last_quote_at_equal_event_time(self):
        for short, stop, side, _ in SIDES:
            worse = 99500 if short else 100500
            for first, last in ((worse, 100000), (100000, worse)):
                with self.subTest(short=short, last=last):
                    r = decided(short)
                    r.process(quote(215, first, side, name="first"))
                    r.process(quote(220, last, side, event=215))
                    r.advance(220)
                    if last == 100000:
                        self.holding(r, short, Levels(stop))
                        second = check(short, stop, second=True)
                        outcome = quote_fill(short, 100000)
                    else:
                        self.flat(r)
                        second = check(short, stop, second=True, price=worse, result="CHANGED",
                                       quantity=D(".0555"), loss=D("249.75"), adjustments=("risk",))
                        outcome = missed("CHANGED")
                    self.assertEqual(r.trace, (decision(short, stop), check(short, stop), CREATED,
                                               second, outcome))

    def test_eligible_at_expiry(self):
        created = (20, "CREATED", dict(signal_id="signal", order_id="r:entry",
                                       eligible_at=220, expires_at=220))
        for short, stop, _, _ in SIDES:
            with self.subTest(short=short):
                r = entered(short, entry_lifetime_ms=210)
                self.holding(r, short, Levels(stop))
                self.assertEqual(r.trace, (decision(short, stop), check(short, stop), created,
                                           check(short, stop, second=True), quote_fill(short, 100000)))

    def test_trade_at_sized_entry(self):
        for short, stop, side, _ in SIDES:
            target = 94000 if short else 106000
            for level in (stop, target):
                with self.subTest(short=short, level=level):
                    r = decided(short, long=Levels(96000, 106000), short=Levels(104000, 94000))
                    r.process(quote(215, 100000, side, ".0625"))
                    r.process(trade(220, level))
                    r.advance(220)
                    self.holding(r, short, Levels(stop, target), status="UNRESOLVED")
                    self.assertEqual(r.trace, (
                        decision(short, stop, target), check(short, stop, target=target), CREATED,
                        check(short, stop, second=True, target=target), quote_fill(short, 100000),
                        (220, "UNRESOLVED", dict(reason="ENTRY_TIE", interval=(220, 221),
                                                 uncertain_from=220, trade_id="trade"))))


class Allowance(PreTradeCase):
    def test_target_repair_with_derived_stop(self):
        for short, stop, target, high, low in (
            (False, 95000, 106000, 106000, 100000),
            (True, 105000, 94000, 100000, 94000),
        ):
            with self.subTest(short=short):
                r = entered(short, quantity=".05", long=Levels(None, 106000), short=Levels(None, 94000))
                self.holding(r, short, Levels(stop, target), qty=".05")
                gap(r)
                repair(r, bar(prices=(100000, high, low, 100000)))
                self.flat(r, entry(short, qty=".05"), reduction(short, target, ".05"), cash=10300)
                terms = dict(requested=D(".05"), quantity=D(".05"), stop_source="derived",
                             target=target, adjustments=())
                self.assertEqual(rows(r, "PRETRADE"), [check(short, stop, **terms),
                                                       check(short, stop, second=True, **terms)])
                self.assertEqual(r.trace[-1], (2*M, "FILL", dict(
                    signal_id="signal", order_id="r:exit", event_id="r:exit",
                    evidence="RECONSTRUCTED_ESTIMATE", model="candle", side="buy" if short else "sell",
                    quantity=D(".05"), reference=target, adjustment=0, price=target, rounding=0,
                    fee_rate=0, fee=0, cash=10300, posted_at=2*M, basis="last", bar_id="bar",
                    reason="TARGET", minute=M, discovered_at=2*M, interval=(M, 2*M))))

    def test_zero_estimate_keeps_derived_stop(self):
        r = entered(False, quantity=".0025", gap_allowance=1, long=Levels(None))
        terms = dict(requested=D(".0025"), quantity=D(".0025"), stop_source="derived", adjustments=())
        self.holding(r, False, Levels(1), qty=".0025")
        self.assertEqual(r.trace, (
            decision(False, None), check(False, 1, **terms), CREATED,
            check(False, 1, second=True, **terms), quote_fill(False, 100000, ".0025")))
        gap(r)
        repair(r, bar(prices=(100000, 100000, 1, 100000)))
        self.holding(r, False, Levels(1), qty=".0025", status="UNRESOLVED")
        self.assertEqual(r.trace[-1], (2*M, "UNRESOLVED", dict(
            reason="PRICE", interval=(M, 2*M), uncertain_from=M, bar_id="bar")))

    def repair_at_stop(self, short, tick, allowance, rate, derived):
        cfg = replace(CONFIG, tick=tick, gap_allowance=allowance, taker_fee_rate=rate)
        if derived:
            cfg = replace(cfg, quantity=".04", long=Levels(None), short=Levels(None))
        r = ResearchRun("r", cfg, 10000)
        r.process(MARK)
        prices = (100010 if short else 99990, 100010, 99990, 100000)
        r.process(Signal("signal", C, bar(-M, prices, "signal-bar"), 10))
        r.process(quote(215, 100000, "bid" if short else "ask", ".10"))
        r.advance(220)
        self.assertEqual([t.data["result"] for t in rows(r, "PRETRADE")], ["APPROVED", "APPROVED"])
        self.assertEqual(r.account.average_entry, 100000)
        stop = r.protection.stop
        gap(r)
        high, low = (stop, 100000) if short else (100000, stop)
        repair(r, bar(prices=(100000, high, low, 100000)))
        opening, closing = rows(r, "FILL")
        self.assertEqual((opening.data["price"], closing.data["evidence"], closing.data["reason"],
                          closing.data["reference"]), (100000, "RECONSTRUCTED_ESTIMATE", "STOP", stop))
        self.assertEqual((r.status, r.position, len(r.account.events)), ("HEALTHY", 0, 2))
        return r

    def test_whole_tick_and_fee_at_estimated_price(self):
        for short, tick, allowance, rate, derived, qty, stop, loss, price, cash in (
            (False, 10, 1, 0, False, ".0623", 96000, "249.823", 95990, "9750.177"),
            (True, 10, 1, 0, False, ".0623", 104000, "249.823", 104010, "9750.177"),
            (False, ".01", 10, ".0005", False, ".0608", 96000, "249.766096", 95990, "9750.233904"),
            (True, ".01", 10, ".0005", False, ".0607", 104000, "249.5987035", 104010, "9750.4012965"),
            (False, ".01", 10, ".0005", True, ".04", "93856.93", "249.9997386",
             "93846.93", "9750.0002614"),
            (True, ".01", 10, ".0005", True, ".04", "106136.92", "249.9997384",
             "106146.92", "9750.0002616"),
        ):
            with self.subTest(short=short, tick=tick, derived=derived):
                r = self.repair_at_stop(short, tick, allowance, rate, derived)
                terms = dict(quantity=D(qty), loss=D(loss),
                             stop_source="derived" if derived else "strategy")
                self.assertEqual(rows(r, "PRETRADE"), [
                    check(short, D(stop), requested=D(".04" if derived else ".10"),
                          adjustments=() if derived else ("risk",), **terms),
                    check(short, D(stop), second=True, requested=D(qty), **terms)])
                estimate = r.trace[-1].data
                self.assertEqual((estimate["reference"], estimate["price"]), (D(stop), D(price)))
                self.flat(r, entry(short, qty=qty, rate=rate), reduction(short, price, qty, rate),
                          cash=cash)

    def test_counted_and_booked_loss_agree(self):
        tolerance = D(".000000015")
        cases = product((False, True), (".01", ".25", 10), (0, ".001", 1, "3.3", "9.995", 10),
                        (0, ".0005", ".01"), (False, True))
        for short, tick, allowance, rate, derived in cases:
            with self.subTest(short=short, tick=tick, allowance=allowance, rate=rate, derived=derived):
                r = self.repair_at_stop(short, tick, allowance, rate, derived)
                first, second = rows(r, "PRETRADE")
                booked = D(10000) - r.cash
                self.assertEqual(first.data["loss"], second.data["loss"])
                self.assertEqual(second.data["risk_budget"], D(250))
                self.assertLessEqual(second.data["loss"], D(250))
                self.assertAlmostEqual(booked, second.data["loss"], delta=tolerance)
                self.assertLessEqual(booked, D(250) + tolerance)


class Marks(PreTradeCase):
    def test_inputs_and_default_path(self):
        with self.assertRaises(TypeError):
            Config(C, 1, 1, 1, 1, 0)
        with self.assertRaises(TypeError):
            Levels()
        with self.assertRaises(TypeError):
            PreTrade("day", 1)
        self.assertEqual(PreTrade("swing", 100, 0).risk_percent, D(100))
        for value in (True, 1.0, "NaN", "Infinity", None, -1):
            for obj, key in ((MARK, "price"), (CONFIG.pretrade, "risk_percent"),
                             (CONFIG.pretrade, "maintenance_rate")):
                with self.subTest(key=key, value=value), self.assertRaises(ResearchError):
                    replace(obj, **{key: value})
        for make in (
            lambda: PreTrade("Day", 1, 0), lambda: PreTrade("day", 0, 0),
            lambda: PreTrade("day", "100.01", 0), lambda: PreTrade("day", 1, 1),
            lambda: replace(CONFIG, pretrade=True), lambda: replace(MARK, price=0),
            lambda: replace(MARK, source_id=""), lambda: replace(MARK, contract=" "),
            lambda: replace(MARK, event_time=6), lambda: replace(MARK, event_time=True),
            lambda: replace(MARK, available_at=5.0),
        ):
            with self.assertRaises(ResearchError):
                make()
        for obj, field in ((MARK, "price"), (CONFIG.pretrade, "preset")):
            with self.assertRaises(FrozenInstanceError):
                setattr(obj, field, 0)
        with patch(VALIDATOR) as validate:
            r = ResearchRun("r", replace(CONFIG, pretrade=None, quantity=".05000"), 10000)
            self.refuse(r, lambda: r.process(MARK), lambda: r.process(signal(price=100000)),
                        ResearchError)
            r.process(quote(215, "100000.001"))
            r.advance(220)
            self.holding(r, False, Levels(96000), "100000.001", ".05000")
            self.assertEqual(r.trace, (decision(False, 96000), CREATED,
                                       quote_fill(False, "100000.001", ".05000")))
            self.assertEqual(str(r.trace[-1].data["quantity"]), "0.05000")
            self.assertEqual(str(r.account.events[0].quantity), "0.05000")
            validate.assert_not_called()

    def test_missing_stop_without_pretrade(self):
        for levels in (dict(long=Levels(None)), dict(short=Levels(None, 93000))):
            for other, message in (
                ({}, None),
                (dict(contract=""), "expected nonempty text"),
                (dict(quantity="NaN"), "invalid quantity"),
                (dict(tick=0), "invalid tick"),
                (dict(order_delay_ms=-1), "negative duration"),
            ):
                with self.subTest(levels=levels, other=other):
                    with self.assertRaises(ResearchError) as error:
                        replace(CONFIG, pretrade=None, **levels, **other)
                    self.assertEqual(str(error.exception), "invalid stop")
                    if message:
                        with self.assertRaises(ResearchError) as error:
                            replace(CONFIG, **levels, **other)
                        self.assertEqual(str(error.exception), message)
        with self.assertRaisesRegex(ResearchError, "^invalid target$"):
            Levels(None, 0)

    def test_identity_isolation_and_contract(self):
        r = ResearchRun("r", CONFIG, 10000)
        mark = replace(MARK)
        self.refuse(r, lambda: r.process(replace(mark, contract="other")),
                    lambda: r.process(mark), ResearchError)
        object.__setattr__(mark, "price", D(96000))
        self.duplicate(r, replace(MARK, available_at=900))
        for other in (mark, replace(MARK, event_time=4), trade(5, 100000, name="mark")):
            self.refuse(r, lambda: r.process(other), lambda: self.duplicate(r, MARK), ConflictError)
        r.process(signal(price=100000))
        self.assertEqual(r.trace[-1], check(False, 96000))

    def test_missing_late_and_stale_at_decision(self):
        for short, stop, side, _ in SIDES:
            for stale in (False, True):
                with self.subTest(short=short, stale=stale), patch(VALIDATOR) as validate:
                    r = ResearchRun("r", CONFIG, 10000)
                    if stale:
                        r.process(replace(MARK, event_time=-241))
                    r.process(quote(9, 100000, side))
                    r.process(trade(10, 100000))
                    r.process(signal(short, price=100000))
                    r.process(Mark("late", C, 10, 10, 100000))
                    r.process(signal(short, name="next", price=100000))
                    r.advance(600)
                    reason = "STALE_MARK" if stale else "NO_MARK"
                    record = check(short, stop, result=reason, quantity=None, stop_source=None,
                                   risk_budget=None, loss=None, adjustments=(),
                                   mark=100000 if stale else None, mark_id="mark" if stale else None,
                                   mark_time=-241 if stale else None)
                    self.assertEqual(r.trace[:3], (decision(short, stop), record, rejected(reason)))
                    self.assertEqual(r.trace[3:], ((10, "IGNORED", dict(
                        signal_id="next", bar_id="next-bar", interval=(-M, 0), reason="ATTEMPTED")),))
                    self.flat(r, OrderRejection("r:entry", reason))
                    validate.assert_not_called()

    def test_age_inclusive_at_both_checks(self):
        for (short, stop, side, _), limit in product(SIDES, (250, 100)):
            with self.subTest(short=short, limit=limit):
                r = decided(short, replace(MARK, event_time=10-limit), quote_age_ms=limit)
                r.process(Mark("new", C, 220-limit, 215, 100010))
                r.process(quote(215, 100000, side))
                r.advance(220)
                self.holding(r, short, Levels(stop))
                self.assertEqual(rows(r, "PRETRADE"), [
                    check(short, stop, mark_time=10-limit),
                    check(short, stop, second=True, mark_time=220-limit, mark_id="new", mark=100010)])

    def test_mark_aged_101_with_limit_100(self):
        for short, stop, side, _ in SIDES:
            with self.subTest(short=short, check="decision"):
                r = decided(short, replace(MARK, event_time=-91), quote_age_ms=100)
                self.flat(r, OrderRejection("r:entry", "STALE_MARK"))
                self.assertEqual(r.trace[1:], (
                    check(short, stop, result="STALE_MARK", mark_time=-91, quantity=None, loss=None,
                          stop_source=None, adjustments=(), risk_budget=None), rejected("STALE_MARK")))
            with self.subTest(short=short, check="eligibility"):
                r = decided(short, quote_age_ms=100)
                r.process(Mark("new", C, 119, 215, 100010))
                r.process(quote(215, 100000, side))
                r.advance(220)
                self.flat(r)
                self.assertEqual(r.trace[-2:], (
                    check(short, stop, second=True, result="STALE_MARK", mark_time=119,
                          mark_id="new", mark=100010, quantity=None, loss=None), missed("STALE_MARK")))

    def test_missing_or_stale_at_eligibility(self):
        for short, stop, side, _ in SIDES:
            for stale in (False, True):
                with self.subTest(short=short, stale=stale):
                    r = decided(short, replace(MARK, event_time=-31))
                    if not stale:
                        # A real gap also cancels the order before this check can run.
                        r._state.quotes.clear()
                    r.process(quote(215, 100000, side))
                    with patch(VALIDATOR) as validate:
                        r.advance(220)
                        validate.assert_not_called()
                    self.flat(r)
                    reason = "STALE_MARK" if stale else "NO_MARK"
                    self.assertEqual(r.trace[-2:], (
                        check(short, stop, second=True, result=reason, quantity=None, loss=None,
                              mark=100000 if stale else None, mark_id="mark" if stale else None,
                              mark_time=-31 if stale else None), missed(reason)))

    def test_stream_order_and_event_time(self):
        for short, stop, side, _ in SIDES:
            for first in (False, True):
                with self.subTest(short=short, first=first):
                    r = decided(short, Mark("mark", C, 10, 10, 100000))
                    q = quote(220, 100000, side)
                    m = Mark("new", C, 220, 220, 100010)
                    for record in ((m, q) if first else (q, m)):
                        r.process(record)
                    r.process(Mark("older", C, 219, 220, stop))
                    self.flat(r)
                    r.advance(220)
                    self.holding(r, short, Levels(stop))
                    self.assertEqual(rows(r, "PRETRADE"), [
                        check(short, stop, mark_time=10),
                        check(short, stop, second=True, mark_id="new", mark_time=220, mark=100010)])

    def test_mark_order_before_decision(self):
        for short, stop, side, _ in SIDES:
            for event, replaces in ((6, True), (5, True), (4, False)):
                with self.subTest(short=short, event=event):
                    r = ResearchRun("r", CONFIG, 10000)
                    r.process(MARK)
                    r.process(Mark("update", C, event, 9, stop))
                    r.process(signal(short, price=100000))
                    r.process(quote(215, 100000, side))
                    r.advance(220)
                    if replaces:
                        self.flat(r, OrderRejection("r:entry", "SCREENING"))
                        first = check(short, stop, mark=stop, mark_id="update", mark_time=event,
                                      result="SCREENING", **INVALID_STOP)
                        self.assertEqual(r.trace, (decision(short, stop), first, rejected("SCREENING")))
                    else:
                        self.holding(r, short, Levels(stop))
                        self.assertEqual(r.trace, (
                            decision(short, stop), check(short, stop), CREATED,
                            check(short, stop, second=True), quote_fill(short, 100000)))

    def test_replacement_at_stop(self):
        for short, stop, side, _ in SIDES:
            with self.subTest(short=short):
                r = decided(short)
                r.process(quote(215, 100000, side))
                r.process(Mark("good", C, 220, 220, 100001))
                r.process(Mark("bad", C, 220, 220, stop))
                r.process(Mark("too-late", C, 221, 221, 100000))
                self.flat(r)
                self.assertEqual(r.trace[-2:], (
                    check(short, stop, second=True, mark_id="bad", mark_time=220, mark=stop,
                          result="SCREENING", **INVALID_STOP),
                    missed("SCREENING")))

    def test_gap_clears_mark_and_only_end_instant_survives(self):
        end = GapEnd("end", C, 2*M)
        live = Mark("live", C, 2*M, 2*M, 100000)
        for short, stop, side, _ in SIDES:
            for records in ((end,), (live, end), (end, live)):
                with self.subTest(short=short, records=records):
                    cfg = replace(CONFIG, quote_age_ms=3*M, signal_deadline_ms=M+1)
                    r = ResearchRun("r", cfg, 10000)
                    r.process(MARK)
                    r.process(GapStart("gap", C, M))
                    r.process(Mark("during", C, 2*M-1, 2*M-1, 100001))
                    for record in records:
                        r.process(record)
                    r.process(Mark("delayed", C, 2*M-1, 2*M, 100002))
                    repair(r, bar())
                    r.process(signal(short, at=2*M+1, start=0, price=100000))
                    r.process(quote(2*M+210, 100000, side))
                    r.advance(2*M+211)
                    if live in records:
                        self.holding(r, short, Levels(stop))
                        self.assertEqual([t.data["mark_id"] for t in rows(r, "PRETRADE")],
                                         ["live", "live"])
                    else:
                        self.flat(r, OrderRejection("r:entry", "NO_MARK"))


class Refusals(PreTradeCase):
    def test_slippage_exceeds_number_range(self):
        for short, stop, _, _ in SIDES:
            with self.subTest(short=short):
                r = decided(short, tick=".25", gap_allowance="3.3",
                            taker_fee_rate="0.0005000000000000000000000000000001")
                self.flat(r, OrderRejection("r:entry", "SIZING"))
                record = check(short, stop, result="SIZING", quantity=None, stop_source=None,
                               risk_budget=None, loss=None, adjustments=(), stage="sizing",
                               reasons=("invalid_input",),
                               message="invalid slippage: expected at most 34 normalized "
                                       "coefficient digits")
                self.assertEqual(r.trace, (decision(short, stop), record, rejected("SIZING")))

    def test_fee_at_or_above_one_with_allowance(self):
        for (short, _, _, _), rate in product(SIDES, (1, 2)):
            with self.subTest(short=short, rate=rate):
                r = decided(short, gap_allowance=10, taker_fee_rate=rate)
                self.flat(r, OrderRejection("r:entry", "SIZING"))
                record, = rows(r, "PRETRADE")
                self.assertEqual((record.data["result"], record.data["stage"], record.data["reasons"]),
                                 ("SIZING", "sizing", ("invalid_input",)))
                self.assertEqual(r.trace[-1], rejected("SIZING"))

    @patch(VALIDATOR)
    def test_precedence_even_when_quantity_and_mark_are_invalid(self, validate):
        for short, stop, _, _ in SIDES:
            for given in (stop, None):
                for reason, levels, changes in (
                    ("NO_LEVELS", None, {}),
                    ("UNSUPPORTED", Levels(given), dict(entry_order="limit")),
                    ("UNSUPPORTED", Levels(given), dict(trigger_basis="mark")),
                    ("UNSUPPORTED", Levels(given, 100000, "limit"), {}),
                    ("TICK", Levels(given, "100000.001"), {}),
                    ("TICK", Levels("99999.999"), {}),
                    ("LEVELS", Levels(100000), {}),
                    ("LEVELS", Levels(given, 100001 if short else 99999), {}),
                ):
                    with self.subTest(short=short, levels=levels, changes=changes):
                        r = decided(short, None, quantity=0, long=levels, short=levels, **changes)
                        self.flat(r, OrderRejection("r:entry", reason))
                        first = decision(short, levels and levels.stop, levels and levels.target)
                        self.assertEqual(r.trace, (first, rejected(reason)))
                        validate.assert_not_called()

    def test_lot_and_close_decided_by_sizing(self):
        for short, stop, _, _ in SIDES:
            with self.subTest(short=short):
                r = entered(short, quantity=".05001")
                self.holding(r, short, Levels(stop), qty=".0500")
                self.assertEqual(r.trace[1], check(short, stop, requested=D(".05001"),
                                                   quantity=D(".0500"), loss=200, adjustments=("step",)))
                for qty, price, reason, message in (
                    (".10", "100000.001", "invalid_input", "entry must lie on a tick"),
                    (".00009", "100000", "minimum_quantity",
                     "quantity below minimum_quantity after reduction by step"),
                    ("0", "100000", "invalid_input", "quantity must be positive"),
                    ("-1", "100000", "invalid_input", "quantity must be positive"),
                ):
                    r = decided(short, quantity=qty, close=D(price))
                    self.flat(r, OrderRejection("r:entry", "SIZING"))
                    self.assertEqual(r.trace[1:], (
                        check(short, stop, result="SIZING", requested=D(qty), price=D(price),
                              quantity=None, stop_source=None, risk_budget=None, loss=None,
                              adjustments=(), stage="sizing", reasons=(reason,), message=message),
                        rejected("SIZING")))

    def test_quote_and_expiry_come_first(self):
        for short, stop, side, other in SIDES:
            target = 94000 if short else 106000
            for reason, q, quote_id in (
                ("NO_QUOTE", quote(215, 100000, other), None),
                ("WITHDRAWN", quote(220, None, side, None, name="gone"), "gone"),
                ("STALE", quote(215, 100000, side, event=-31), "q"),
                ("SIZE", quote(215, 100000, side, ".0624"), "q"),
                ("SIZE", quote(215, stop, side, ".0624"), "q"),
                ("LEVELS", quote(215, stop, side), "q"),
                ("LEVELS", quote(215, target, side), "q"),
                ("EXPIRED", quote(215, 100000, side), None),
                ("GAP", GapStart("gap", C, 220), None),
            ):
                with self.subTest(short=short, reason=reason, q=q):
                    expires = reason == "EXPIRED"
                    mark = MARK if reason in ("WITHDRAWN", "SIZE") else replace(MARK, event_time=-31)
                    r = decided(short, mark, long=Levels(96000, 106000), short=Levels(104000, 94000),
                                order_delay_ms=491 if expires else 200)
                    if reason in ("WITHDRAWN", "GAP"):
                        r.process(quote(215, 100000, side))
                    with patch(VALIDATOR) as v:
                        r.process(q)
                        r.process(quote(221, 100000, side, name="later"))
                        r.advance(600)
                        v.assert_not_called()
                    self.assertEqual((r.account.events, r.cash, r.position, r.protection),
                                     ((), 10000, 0, None))
                    self.assertEqual(len(rows(r, "PRETRADE")), 1)
                    self.assertEqual(rows(r, "MISSED"),
                                     [missed(reason, quote_id, 510 if expires else 220)])

    def test_off_tick_quote_cannot_fill(self):
        for short, stop, _, _ in SIDES:
            with self.subTest(short=short):
                r = entered(short, "100000.001")
                self.flat(r)
                self.assertEqual(r.trace[-2:], (
                    check(short, stop, second=True, result="SIZING", price=D("100000.001"),
                          quantity=None, loss=None, stage="sizing", reasons=("invalid_input",),
                          message="entry must lie on a tick"), missed("SIZING")))

    def test_cash_after_rounding_posted_fee(self):
        cash = "10.005000006"
        cfg = replace(CONFIG, taker_fee_rate=".0005000006", quantity_step=".01", long=Levels(98))
        r = ResearchRun("r", cfg, cash)
        r.process(Mark("mark", C, 5, 5, 100))
        r.process(signal())
        r.process(quote(215))
        r.advance(220)
        self.flat(r, cash=cash)
        self.assertEqual([t.data["result"] for t in rows(r, "PRETRADE")], ["APPROVED", "APPROVED"])
        self.assertEqual(r.trace[-1], missed("CASH"))


class ValidationCalls(PreTradeCase):
    def test_all_arguments_once_per_check(self):
        for (short, _, side, _), preset in product(SIDES, ("day", "swing")):
            with self.subTest(short=short, preset=preset), patch(VALIDATOR, wraps=validate_entry) as spy:
                cfg = replace(CONFIG, quantity=".1337", tick=".25", quantity_step=".002",
                              minimum_quantity=".004", taker_fee_rate=".0007", gap_allowance="3.3",
                              long=Levels("96000.25"), short=Levels("104000.25"),
                              pretrade=PreTrade(preset, "3.25", ".006"))
                r = ResearchRun("r", cfg, 12000)
                r.process(Mark("one", C, 4, 5, 100020))
                r.process(signal(short, price=D("100000.25")))
                better = D("100000.75" if short else "99999.75")
                r.process(quote(215, better, side))
                r.process(Mark("two", C, 219, 220, 100040))
                self.assertEqual(spy.call_count, 1)
                r.advance(220)
                common = dict(side="short" if short else "long", equity=D(12000), available=D(12000),
                              stop=D("104000.25" if short else "96000.25"), leverage=1,
                              entry_fee_rate=D(".0007"), exit_fee_rate=D(".0007"),
                              slippage=D("3.50245" if short else "3.49755"),
                              tick=D(".25"), quantity_step=D(".002"), minimum_quantity=D(".004"),
                              preset=preset, risk_percent=D("3.25"), maintenance_rate=D(".006"))
                self.assertEqual(spy.call_args_list, [
                    call(entry=D("100000.25"), quantity=D(".1337"), mark=D(100020), **common),
                    call(entry=better, quantity=D(".094"), mark=D(100040), **common)])
                self.assertEqual(r.position, D("-.094" if short else ".094"))

    def test_stop_is_derived_only_at_decision(self):
        with patch(VALIDATOR, wraps=validate_entry) as validate:
            r = entered(False, 99500, long=Levels(None, 106000), quantity=".05")
            self.holding(r, False, Levels(95000, 106000), 99500, ".05")
            self.assertEqual([args.kwargs["stop"] for args in validate.call_args_list], [None, 95000])

    def test_approval_must_match_frozen_terms(self):
        def change(**kwargs):
            answer = validate_entry(**kwargs)
            if not changes:
                return replace(answer, approved=False, stage="screening", reasons=("refused",),
                               message="second check failed")
            return replace(answer, sizing=replace(answer.sizing, **changes))

        for short, stop, _, _ in SIDES:
            for changes, expected in (
                (dict(quantity=D(".0624")), dict(quantity=D(".0624"))),
                (dict(quantity=D(".0626")), dict(quantity=D(".0626"))),
                (dict(stop=D(103999 if short else 96001)), {}),
                (dict(stop=D(104001 if short else 95999)), {}),
                (dict(loss_after_costs=D("250.01")), dict(loss=D("250.01"))),
                (dict(loss_after_costs=D("250.01"), risk_budget=D(500)), dict(loss=D("250.01"))),
                ({}, dict(stage="screening", reasons=("refused",), message="second check failed")),
            ):
                with self.subTest(short=short, changes=changes):
                    r = decided(short)
                    r.process(quote(215, 100000, "bid" if short else "ask"))
                    with patch(VALIDATOR, side_effect=change) as v:
                        r.advance(220)
                        v.assert_called_once()
                    self.flat(r)
                    reason = "CHANGED" if changes else "SCREENING"
                    record = check(short, stop, second=True, result=reason, **expected)
                    self.assertEqual(r.trace[-2:], (record, missed(reason)))

    def test_errors_propagate_without_consuming_signal_or_fill(self):
        for short, stop, side, _ in SIDES:
            with self.subTest(short=short):
                r = ResearchRun("r", CONFIG, 10000)
                r.process(MARK)
                for value in (signal(short, price=100000), trade(221, 100000)):
                    before = snapshot(r)
                    problem = RuntimeError("validator failed")
                    with patch(VALIDATOR, side_effect=problem) as v:
                        with self.assertRaises(RuntimeError) as error:
                            r.process(value)
                    self.assertIs(error.exception, problem)
                    v.assert_called_once()
                    self.assertEqual(snapshot(r), before)
                    self.assertEqual(r.process(value), "accepted")
                    if r.clock == 10:
                        r.process(quote(215, 100000, side))
                self.holding(r, short, Levels(stop))
                self.assertEqual(r.trace, (decision(short, stop), check(short, stop), CREATED,
                                           check(short, stop, second=True), quote_fill(short, 100000)))
