"""Explicit sides on ordinary entries and on both legs of a reversal."""

from dataclasses import replace
from decimal import Decimal as D
from itertools import product

from btclab.ledger import OrderRejection
from btclab.research import CloseRequest, ConflictError, ResearchError, Signal
from . import test_consecutive as consecutive
from . import test_reversal as reversal
from .fixtures import C, M, ReplayCase, bar, quote, rows, signal, snapshot
from .pretrade_crash_child import MARK
from .test_consecutive import SIDES, fields
from .test_open_margin import OPTIONS, mark, opening
from .test_partial_exit import part
from .test_reversal import config, fills, signal_row, trigger
from .test_run_pretrade import decision, entry, rejected


ENTRY = replace(OPTIONS, quantity=".05")
QUOTES = [quote(215, 100010, "ask", name="ask"), quote(215, 99990, "bid", name="bid")]
TERMS = {"long": ("buy", "ask", 100010, ".05", 98000),
         "short": ("sell", "bid", 99990, "-.05", 102000)}


def turn(short, flat=False):
    prices = (99000, 99000, 98800, 98800) if short else (101000, 101200, 101000, 101200)
    candle = bar(0, prices, "turn-bar")
    if flat:
        candle = replace(candle, open=candle.close)
    return Signal("turn", C, candle, 60010, True, "long" if short else "short")


def turn_events(short):
    first, close, second = fills(short)
    return (first, replace(close, event_id="r:1:exit:1", quantity=".02"),
            replace(close, event_id="r:1:exit:2", quantity=".03"), second)


class Direction(ReplayCase):
    play = consecutive.Consecutive.play  # Redeliver every record immediately and at the end.
    state = reversal.Reversals.state

    def test_entry_table(self):
        cases = ((100200, ("short", "long", "short")),
                 (99800, ("long", "long", "short")),
                 (100000, (None, "long", "short")))
        for (start, expected), option in product(cases, (None, OPTIONS.pretrade)):
            cfg = replace(ENTRY, pretrade=option)
            for direction, side in zip((None, "long", "short"), expected):
                with self.subTest(start=start, direction=direction, pretrade=option):
                    candle = bar(-M, (start, 100200, 99800, 100000), "signal-bar")
                    s = Signal("signal", C, candle, 10, direction=direction)
                    r = self.play(([MARK] if option else []) + [s, *QUOTES], 220, cfg)
                    self.assertEqual(r._state.bars[-M], candle)
                    if side is None:
                        self.state(r, (), 10000)
                        self.assertEqual(r.trace, (signal_row(s, 10, "NO_TRADE", "FLAT_BAR"),))
                        continue
                    action, basis, price, position, stop = TERMS[side]
                    self.state(r, (entry(side == "short", price, ".05"),), 10000, position, stop)
                    self.assertEqual(rows(r, "DECISION"), [decision(side == "short", stop)])
                    fill, = rows(r, "FILL")
                    self.assertEqual(fill.time, 220)
                    self.assertEqual(fields(r, "FILL", "side", "basis", "quote_id", "price"),
                                     [(action, basis, basis, price)])
                    self.assertEqual(fields(r, "PRETRADE", "check", "side", "basis", "price_id",
                                            "price", "stop", "quantity", "result"), [
                        ("DECISION", side, "close", "signal-bar", 100000, stop, D(".05"), "APPROVED"),
                        ("ELIGIBILITY", side, basis, basis, price, stop, D(".05"), "APPROVED")
                    ] if option else [])

    def test_final_candle_deadline_and_levels(self):
        cfg = replace(ENTRY, pretrade=None)
        for side, (_, basis, price, position, stop) in TERMS.items():
            with self.subTest(side=side):
                s = replace(signal(side == "long", price=100000), direction=side)
                forming = replace(s, bar=replace(s.bar, final=False))
                r = self.play([forming, *QUOTES], 220, cfg)
                self.state(r, (), 10000)
                self.assertEqual(r.trace, (signal_row(forming, 10, "IGNORED", "FORMING"),))
                r = self.play([s, *QUOTES], 220, replace(cfg, **{side: None}))
                self.state(r, (OrderRejection("r:entry", "NO_LEVELS"),), 10000)
                self.assertEqual(r.trace, (decision(side == "short", None), rejected("NO_LEVELS")))
                q = quote(5205, price, basis)
                r = self.play([replace(s, available_at=5000), q], 5210, cfg)
                self.state(r, (entry(side == "short", price, ".05"),), 10000, position, stop)
                self.assertEqual([t.time for t in rows(r, "DECISION")], [5000])
                r = self.play([replace(s, available_at=5001), q], 5211, cfg)
                self.state(r, (), 10000)
                self.assertEqual(r.trace, (signal_row(s, 5001, "MISSED", "LATE"),))

    def test_partial_close_then_opposite_decision(self):
        cases = ((60300, 60510, False, None), (60300, 60510, True, None),
                 (60300, 60510, False, "OLD_QUOTE"), (65000, 65210, False, None),
                 (65001, 65211, False, "LATE"))
        for (short, side, price, stop), (end, due, flat, failure) in product(SIDES, cases):
            with self.subTest(short=short, end=end, flat=flat, failure=failure):
                cfg = config(short, partial_exits=True)
                direction, new_stop = ("long", 93800) if short else ("short", 106200)
                s, events = turn(short, flat), turn_events(short)
                records = [*opening(short), s, part(short, 60210, ".02", price)]
                r = self.play(records, 60210, cfg)
                self.state(r, events[:2], 10024, "-.03" if short else ".03", stop, trigger())
                self.assertEqual(rows(r, "TRIGGER"), [trigger()])
                self.assertEqual(fields(r, "DECISION", "attempt_id"), [("r:1",)])
                self.assertEqual(r.account.gross_realized_pnl, 24)

                records.extend([mark(end, price), part(short, end, 1, price)])
                r = self.play(records, end, cfg)
                self.state(r, events[:3], 10060)
                self.assertEqual(r.account.gross_realized_pnl, 60)
                self.assertEqual(fields(r, "FILL", "posted_at", "event_id", "quote_id", "cash")[1:], [
                    (60210, "r:1:exit:1", "q60210", 10024), (end, "r:1:exit:2", f"q{end}", 10060)])
                self.assertEqual([(t.data["reason"], t.data["reversal_id"]) for t in rows(r, "FILL")[1:]],
                                 [("REVERSAL", "turn")] * 2)
                decisions = [] if failure == "LATE" else [(end, "DECISION", dict(
                    side=direction, stop=new_stop, target=None, signal_id="turn",
                    bar_id="turn-bar", interval=(0, M), attempt_id="r:2"))]
                self.assertEqual(rows(r, "DECISION")[1:], decisions)
                if decisions:
                    self.assertLess(r.trace.index(rows(r, "FILL")[-1]), r.trace.index(decisions[0]))
                    self.assertEqual(fields(r, "PRETRADE", "side", "price", "funds", "risk_budget",
                                            "quantity")[2:], [(direction, price, 10060, D("251.50"), D(".0503"))])

                if failure != "OLD_QUOTE":
                    records.append(quote(due, price, side, name="new"))
                if failure:
                    records.extend([mark(due+1, price, "fresh"), quote(due+1, price, side, name="retry")])
                r = self.play(records, due+500 if failure else due, cfg)
                self.assertEqual(rows(r, "DECISION")[1:], decisions)
                self.assertEqual(rows(r, "TRIGGER"), [trigger()])
                if failure:
                    self.state(r, events[:3], 10060)
                    if failure == "LATE":
                        missed = signal_row(s, 65001, "MISSED", "LATE")
                    else:
                        missed = (60510, "MISSED", dict(signal_id="turn", order_id="r:2:entry",
                                                        reason="OLD_QUOTE", quote_id="q60300",
                                                        interval=(60300, 60800)))
                    self.assertEqual(rows(r, "MISSED"), [missed])
                else:
                    self.state(r, events, 10060, ".0503" if short else "-.0503", new_stop)
                    self.assertFalse(rows(r, "MISSED"))
                    self.assertEqual([t.time for t in rows(r, "FILL")], [220, 60210, end, due])
                    self.assertEqual(fields(r, "FILL", "posted_at", "event_id", "basis", "quote_id")[3:],
                                     [(due, "r:2:entry", side, "new")])

    def test_skips_use_up_the_candle(self):
        for short, side, price, stop in SIDES:
            s = turn(short)
            same = "short" if short else "long"
            for skip, kind, reason in (
                (replace(s, direction=None), "IGNORED", "SAME_SIDE"),
                (replace(s, direction=same), "IGNORED", "SAME_SIDE"),
                (replace(reversal.reversal(short), direction=same), "IGNORED", "SAME_SIDE"),
                (replace(turn(short, True), direction=None), "NO_TRADE", "FLAT_BAR"),
                (replace(s, reverse=False), "IGNORED", "POSITION_OPEN"),
            ):
                with self.subTest(short=short, skip=skip):
                    retry = replace(skip, source_id="retry", available_at=60011, reverse=True,
                                    direction=s.direction)
                    records = [*opening(short), skip, retry, mark(60210, price),
                               quote(60210, price, side, name="exit"), quote(60420, price, side, name="new")]
                    r = self.play(records, 60510, config(short, partial_exits=True))
                    self.state(r, fills(short)[:1], 10000, "-.05" if short else ".05", stop)
                    self.assertEqual([t for t in r.trace if t.kind in ("IGNORED", "NO_TRADE")],
                                     [signal_row(skip, 60010, kind, reason),
                                      signal_row(retry, 60011, "IGNORED", "OLD_CANDLE")])
                    self.assertFalse(rows(r, "TRIGGER"))
                    self.assertEqual(fields(r, "DECISION", "attempt_id"), [("r:1",)])

    def test_close_request_only_closes(self):
        request = CloseRequest("request", C, M, 60010)
        for short, side, price, _ in SIDES:
            ordinary = replace(turn(short), reverse=False)
            for requests in ([request], [ordinary, request], [request, ordinary]):
                with self.subTest(short=short, requests=requests):
                    records = [*opening(short), *requests, mark(60210, price),
                               quote(60210, price, side, name="exit"), quote(60420, price, side, name="new")]
                    r = self.play(records, 60510, config(short, partial_exits=True))
                    first, close, _ = fills(short)
                    self.state(r, (first, replace(close, event_id="r:1:exit:1")), 10060)
                    self.assertEqual(fields(r, "TRIGGER", "reason", "request_id"), [("STRATEGY", "request")])
                    self.assertEqual(fields(r, "DECISION", "attempt_id"), [("r:1",)])
                    self.assertEqual(fields(r, "IGNORED", "reason"),
                                     [("POSITION_OPEN",)] if len(requests) > 1 else [])

    def test_validation_and_permission(self):
        class Text(str):
            pass

        self.assertIsNone(signal().direction)
        for value in ("LONG", "", "flat", True, 1, ["long"], Text("long")):
            with self.subTest(value=value), self.assertRaises(ResearchError):
                replace(signal(), direction=value)
        for short, _, _, stop in SIDES:
            cfg = replace(config(short, partial_exits=True), reversals=False)
            r = self.play(opening(short), 220, cfg)
            s = turn(short)
            ordinary = replace(s, reverse=False)
            malformed = replace(ordinary)
            object.__setattr__(malformed, "direction", "flat")
            before = snapshot(r)
            for refused in (malformed, s):
                with self.assertRaises(ResearchError):
                    r.process(refused)
                self.assertEqual(snapshot(r), before)
            self.assertEqual(r.process(ordinary), "accepted")
            self.duplicate(r, ordinary)
            r.advance(60510)
            for record in [*opening(short), ordinary]:
                self.duplicate(r, record)
            self.state(r, fills(short)[:1], 10000, "-.05" if short else ".05", stop)
            self.assertEqual(rows(r, "IGNORED"), [signal_row(ordinary, 60010, "IGNORED", "POSITION_OPEN")])

    def test_identity_before_and_after_fills(self):
        for short, side, price, _ in SIDES:
            cfg = config(short, partial_exits=True)
            m, initial, q = opening(short)
            same, opposite = ("short", "long") if short else ("long", "short")
            for old, new in ((None, same), (same, None), (same, opposite)):
                s = replace(initial, direction=old)
                for at in (215, 220):
                    with self.subTest(short=short, old=old, new=new, at=at):
                        r = self.play([m, s, q], at, cfg)
                        self.refuse(r, lambda: r.process(replace(s, direction=new)),
                                    lambda: self.duplicate(r, s), ConflictError)
            s = turn(short)
            records = [*opening(short), s, part(short, 60210, ".02", price), mark(60300, price),
                       part(short, 60300, 1, price), quote(60510, price, side, name="new")]
            for count, at in ((4, 60010), (5, 60210), (8, 60510)):
                with self.subTest(short=short, at=at):
                    r = self.play(records[:count], at, cfg)
                    self.refuse(r, lambda: r.process(replace(s, direction=same)),
                                lambda: self.duplicate(r, s), ConflictError)
