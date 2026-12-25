"""A quote must postdate the last fill on its own side, even across ordinary trades."""

from dataclasses import replace
from decimal import Decimal as D
from itertools import product

from btclab.ledger import Fill
from btclab.research import Backfill, CloseRequest, GapEnd, GapStart, Levels
from . import test_consecutive as consecutive
from .fixtures import C, M, ReplayCase, bar, quote, rows, signal, trade
from .test_consecutive import BASE, SIDES, fields, next_entry, win
from .test_open_margin import frozen, mark, opening, payment, posted


# Size at the first close, replacement timestamp, decisive quote ID.
CASES = ((".0500", None, "used"), (".0600", None, "used"), (1, None, "used"),
         (".0600", 120005, "same"), (".0600", 120006, "new"))
FIRST = [(220, "q"), (120005, "used")]


def closed(short, side, size=".0600", *, fast=False):
    m, s, q = opening(short)
    # With two 1 ms delays, receive the signal at 218 to keep the fill at 220.
    start = [m, q, replace(s, available_at=218)] if fast else [m, s, q]
    return [*start, CloseRequest("close", C, 119000, 119000), mark(120005, 100000),
            quote(120005, 100000, side, size, name="used")]


def replacement(side, event, name):
    if event is None:
        return []
    return [quote(120100, 100000, side, 1 if name == "same" else ".0600", event, name)]


def first_trade(short):
    buy, sell = ("sell", "buy") if short else ("buy", "sell")
    return (Fill("r:1:entry", buy, ".0500", 100000, 0, "taker", "open"),
            Fill("r:1:exit", sell, ".0500", 100000, 0, "taker", "reduce"))


class ConsumedLiquidity(ReplayCase):
    play = consecutive.Consecutive.play  # Duplicates each record immediately and at the end.

    def check(self, r, events, fills, position=0, protection=None, pending=None, *,
              cash=10000, status="HEALTHY"):
        self.assertEqual(r.account.events, events)
        self.assertEqual((r.cash, r.position, r.protection, r.pending_exit, r.status),
                         (cash, D(position), protection, pending, status))
        self.assertEqual([(t.time, t.data.get("quote_id")) for t in rows(r, "FILL")], fills)

    def test_ordinary_opposite_entry(self):
        for (short, side, _, _), (size, event, name), enabled in product(SIDES, CASES, (False, True)):
            with self.subTest(short=short, size=size, quote=name, reversals=enabled):
                records = [*closed(short, side, size), signal(not short, 120010, M, "next", 100000),
                           *replacement(side, event, name)]
                r = self.play(records, 120220, replace(BASE, reversals=enabled))
                entry, exit_fill = first_trade(short)
                if name == "new":
                    second = replace(entry, event_id="r:2:entry", side=exit_fill.side)
                    self.check(r, (entry, exit_fill, second), [*FIRST, (120220, "new")],
                               ".0500" if short else "-.0500", Levels(95000 if short else 105000))
                    self.assertEqual(rows(r, "MISSED"), [])
                else:
                    self.assertEqual(rows(r, "MISSED"), [(120220, "MISSED", dict(
                        signal_id="next", order_id="r:2:entry", reason="OLD_QUOTE",
                        quote_id=name, interval=(120010, 120510)))])
                    self.check(r, (entry, exit_fill), FIRST)

    def waiting(self, cfg, records, events, fills, short, protection, pending, same, fresh):
        for extra, at in (([], pending[2]["eligible_at"]), ([same], same.available_at)):
            r = self.play([*records, *extra], at, cfg)
            self.check(r, events, fills, "-.0500" if short else ".0500", protection, pending)
            self.assertEqual(rows(r, "TRIGGER")[1:], [pending])
        r = self.play([*records, same, fresh], fresh.available_at, cfg)
        close = Fill("r:2:exit", "buy" if short else "sell", ".0500", 100000, 0, "taker", "reduce")
        self.check(r, (*events, close), [*fills, (fresh.available_at, "new")])
        self.assertEqual(rows(r, "TRIGGER")[1:], [pending])
        last = rows(r, "FILL")[-1].data
        self.assertEqual((last["reason"], last["triggered_at"]), (pending[2]["reason"], pending[0]))

    def test_stop_target_and_close_request_wait(self):
        cases = (("STOP", ".0500", False), ("TARGET", 1, False),
                 ("STRATEGY", ".0600", False), ("STRATEGY", ".0600", True))
        for (short, side, _, stop), (reason, size, enabled) in product(SIDES, cases):
            with self.subTest(short=short, reason=reason, reversals=enabled):
                target = (95000 if short else 105000) if reason == "TARGET" else None
                levels = Levels(stop, target)
                cfg = replace(BASE, processing_ms=1, order_delay_ms=1, reversals=enabled,
                              **{"short" if short else "long": levels})
                if reason == "STRATEGY":
                    request = CloseRequest("out", C, 120050, 120050)
                    source = dict(request_id="out")
                else:
                    request = trade(120050, target or stop)
                    source = dict(trade_id="trade")
                pending = (120050, "TRIGGER", dict(reason=reason, **source, order_id="r:2:exit",
                                                   event_time=120050, eligible_at=120051))
                records = [*closed(short, side, size, fast=True), signal(short, 120010, M, "next", 100000),
                           quote(120011, 100000, "bid" if short else "ask", name="other"), request]
                entry, exit_fill = first_trade(short)
                events = (entry, exit_fill, replace(entry, event_id="r:2:entry"))
                self.waiting(cfg, records, events, [*FIRST, (120012, "other")], short, levels, pending,
                             quote(120060, 100000, side, 1, 120005, "same"),
                             quote(120070, 100000, side, size, 120006, "new"))

    def test_liquidation(self):
        for (short, side, _, stop), (size, event, name) in product(SIDES, CASES):
            with self.subTest(short=short, size=size, quote=name):
                # The other side dated exactly 120005 can still open the second position.
                other = "bid" if short else "ask"
                records = [*closed(short, side, size), signal(short, 120010, M, "next", 100000),
                           *replacement(side, event, name),
                           quote(120215, 100000, other, event=120005, name="other"),
                           payment(120221, -60), mark(120222, 199000 if short else 1000, "breach")]
                r = self.play(records, 120222, replace(BASE, liquidation=True))
                entry, exit_fill = first_trade(short)
                events = (entry, exit_fill, replace(entry, event_id="r:2:entry"), posted(-60))
                fills = [*FIRST, (120220, "other")]
                self.assertEqual(fields(r, "MARGIN", "result", "mark_id", "confirmed_funding")[-1],
                                 ("BREACH", "breach", -60))
                if name == "new":
                    liquidation = replace(exit_fill, event_id="r:2:liquidation")
                    self.check(r, (*events, liquidation), [*fills, (120222, "new")], cash=9940)
                    self.assertEqual(rows(r, "FILL")[-1].data["reason"], "LIQUIDATION")
                    self.assertEqual(rows(r, "UNRESOLVED"), [])
                else:
                    self.assertEqual(rows(r, "UNRESOLVED"), [frozen(120222, "breach")])
                    self.check(r, events, fills, "-.0500" if short else ".0500", Levels(stop),
                               cash=9940, status="UNRESOLVED")

    def test_entry_quote_used_until_after_the_fill_millisecond(self):
        cfg = replace(BASE, quote_age_ms=200000)
        pending = (60300, "TRIGGER", dict(reason="STRATEGY", request_id="out", order_id="r:2:exit",
                                          event_time=60300, eligible_at=60500))
        for (short, side, _, _), size in product(SIDES, (".0500", ".0600", 1)):
            with self.subTest(short=short, size=size):
                other = "bid" if short else "ask"
                first = win(short, side, 100000)
                first[2] = replace(first[2], size=size)
                records = [*first, *next_entry(not short),
                           CloseRequest("out", C, 60300, 60300)]
                entry, exit_fill = first_trade(short)
                events = (entry, exit_fill, replace(entry, event_id="r:2:entry", side=exit_fill.side))
                self.waiting(cfg, records, events, [(220, "q"), (500, "win"), (60220, "q60000")],
                             not short, Levels(95000 if short else 105000), pending,
                             quote(60600, 100000, other, event=220, name="same"),
                             quote(60700, 100000, other, size, 221, "new"))

    def test_repair_does_not_consume_a_quote(self):
        hit = bar(prices=(100000, 105000, 95000, 100000))
        for short, side, _, stop in SIDES:
            with self.subTest(short=short):
                records = [*opening(short), GapStart("lost", C, M), GapEnd("back", C, 2*M),
                           quote(120001, 100000, side, name="before"), Backfill("repair", C, 120002, (hit,)),
                           *next_entry(not short, 3*M)[:2]]
                r = self.play(records, 180220, replace(BASE, quote_age_ms=61000))
                entry, exit_fill = first_trade(short)
                second = replace(entry, event_id="r:2:entry", side=exit_fill.side, quantity=".0487")
                self.check(r, (entry, replace(exit_fill, price=stop), second),
                           [(220, "q"), (120002, None), (180220, "before")],
                           ".0487" if short else "-.0487", Levels(95000 if short else 105000), cash=9750)
                self.assertEqual(fields(r, "TRIGGER", "reason", "interval"), [("STOP", (M, 2*M))])
                self.assertEqual(rows(r, "FILL")[1].data["evidence"], "RECONSTRUCTED_ESTIMATE")
