from dataclasses import replace
from decimal import Decimal as D
from unittest import TestCase

from btclab.ledger import Fill
from btclab.research import (
    Backfill, Config, GapEnd, GapStart, Levels, MinuteBar, Quote, ResearchRun, Signal, Trade,
)

C = "BTC"
M = 60_000
STOP = (100, 101, 98, 99)
BASE = Config(C, ".10", ".01", ".01", ".01", ".0005", ".10",
              long=Levels(98, 104), short=Levels(102, 96))


def bar(start=M, prices=(100, 103, 99, 101), name="bar", **changes):
    return replace(MinuteBar(name, C, "last", start, *prices, None, True), **changes)


def signal(short=False, at=10, start=-M, name="signal", price=100):
    move = 1 if short else -1
    candle = bar(start, (price + move, price + 1, price - 1, price), name + "-bar")
    return Signal(name, C, candle, at)


def quote(at=220, price=100, side="ask", size=1, event=None, name="q"):
    return Quote(name, C, side, at if event is None else event, at, price, size)


def trade(at, price, event=None, name="trade"):
    return Trade(name, C, "last", at if event is None else event, at, price)


def fresh(**options):
    return ResearchRun("r", replace(BASE, **options), 10000)


def opened(is_short=False, price=100, **options):
    r = fresh(**options)
    r.process(signal(is_short, price=price))
    r.process(quote(price=price, side="bid" if is_short else "ask", size=10))
    r.advance(220)
    return r


def gap(r, start=M, end=2*M):
    r.process(GapStart("lost", C, start))
    r.process(GapEnd("back", C, end))


def repair(r, *bars, at=2*M, name="batch"):
    result = r.process(Backfill(name, C, at, bars))
    if result == "accepted":
        r.advance(at)
    return result


def rows(r, kind):
    return [t for t in r.trace if t.kind == kind]


def snapshot(r):
    a = r.account
    return (a.events, r.cash, r.position, a.fees, a.funding, a.gross_realized_pnl,
            r.clock, r.status, r.trace, r.protection, r.pending_exit)


class ReplayCase(TestCase):
    def refuse(self, r, attempt, corrected, error=ValueError):
        before = snapshot(r)
        with self.assertRaises(error):
            attempt()
        self.assertEqual(snapshot(r), before)
        corrected()

    def duplicate(self, r, record):
        before = snapshot(r)
        self.assertEqual(r.process(record), "duplicate")
        self.assertEqual(snapshot(r), before)

    def check_open(self, r, status="HEALTHY", short=False, cash="9999.995"):
        self.assertEqual((r.position, r.protection, r.cash, r.status, r.account.fees),
                         (D("-.1" if short else ".1"), BASE.short if short else BASE.long,
                          D(cash), status, D(".005")))
        self.assertEqual(len(rows(r, "FILL")), 1)
        self.assertFalse(any(isinstance(e, Fill) and e.intent == "reduce" for e in r.account.events))

    def check_exit(self, r, short, reason, price, fees, cash, *, qty=".10", rate=".0005",
                   entry_fee=".005", minute=M, at=2*M, fill_cash=None):
        side = "buy" if short else "sell"
        fills = [e for e in r.account.events if isinstance(e, Fill)]
        self.assertEqual(len(fills), 2)
        self.assertEqual(fills[1], Fill("r:exit", side, qty, price, rate, "taker", "reduce"))
        self.assertEqual((r.status, r.position, r.protection, r.pending_exit, r.account.fees, r.cash),
                         ("HEALTHY", 0, None, None, D(fees), D(cash)))
        first, last = rows(r, "FILL")
        self.assertEqual((first.data["fee"], first.data["evidence"]), (D(entry_fee), "QUOTE_BASED"))
        trigger, = rows(r, "TRIGGER")
        self.assertEqual(trigger.data["reason"], reason)
        data = last.data
        self.assertEqual(last.time, at)
        self.assertEqual((data["event_id"], data["side"], data["quantity"], data["price"],
                          data["fee_rate"], data["fee"], data["cash"], data["basis"]),
                         ("r:exit", side, D(qty), D(price), D(rate), D(fees)-D(entry_fee),
                          D(fill_cash or cash), "last" if minute is not None else ("ask" if short else "bid")))
        self.assertEqual(first.data["model"], "quote")
        self.assertEqual(data["model"], "quote" if minute is None else "candle")
        if minute is None:
            self.assertEqual((data["evidence"], data["reference"], data["adjustment"],
                              data["rounding"]), ("QUOTE_BASED", D(price), 0, 0))
        else:
            self.assertEqual(trigger.data["interval"], (minute, minute + M))
            self.assertEqual((data["evidence"], data["minute"], data["discovered_at"],
                              data["posted_at"]), ("RECONSTRUCTED_ESTIMATE", minute, at, at))
