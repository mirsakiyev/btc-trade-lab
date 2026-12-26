"""Settled equity, direction and interrupted fills across two consecutive trades."""

import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from decimal import Decimal as D
from itertools import product
from pathlib import Path
from tempfile import TemporaryDirectory

from btclab.ledger import Fill
from btclab.research import Levels, ResearchRun, RunJournal, Signal
from btclab.research.journal import _dump
from . import fixtures as fx
from . import test_consecutive as consecutive
from . import test_direction as direction
from . import test_open_margin as margin
from . import test_reversal_journal as reversal_journal
from . import test_run_journal as journal
from . import test_strategy_exit as strategy
from .pretrade_crash_child import BOUNDARIES, CONFIG
from .run_crash_child import send


COMPOUND = replace(CONFIG, consecutive=True, reversals=False)
FEES = replace(COMPOUND, quantity=".05", taker_fee_rate=".0005", long=Levels(98000), short=Levels(102000))
# Entry side and basis, exit side and basis, 4% stop.
SIDES = {"long": ("buy", "ask", "sell", "bid", 96000),
         "short": ("sell", "bid", "buy", "ask", 104000)}
# First exit prices, settled cash, next budget and quantity.
OUTCOMES = {"STRATEGY": ({"long": 132000, "short": 68000}, 12000, 300, D(".0750")),
            "STOP": ({"long": 68000, "short": 132000}, 8000, 200, D(".0500"))}


def compound_case(first, reason, second):
    entry, _, exit_side, basis, stop = SIDES[first]
    prices, _, _, quantity = OUTCOMES[reason]
    trigger = strategy.REQUEST if reason == "STRATEGY" else fx.trade(300, stop)
    calls = [*margin.opening(first == "short"), trigger,
             fx.quote(500, prices[first], basis, name="exit"), ("advance", 500)]
    events = (Fill("r:1:entry", entry, ".0625", 100000, 0, "taker", "open"),
              Fill("r:1:exit", exit_side, ".0625", prices[first], 0, "taker", "reduce"),
              Fill("r:2:entry", SIDES[second][0], quantity, 100000, 0, "taker", "open"))
    return calls, events


def second_signal(start, direction):
    candle = fx.bar(0, (start, 100200, 99800, 100000), "second-bar")
    return Signal("second", fx.C, candle, 60010, direction=direction)


def live_state(run):
    if isinstance(run, RunJournal):
        run = run._run
    return _dump(vars(run._state))


def live_prefixes(config, calls):
    """Freeze the uninterrupted run in memory at each committed sequence number."""
    plain = ResearchRun("r", config, 10000)
    live = [live_state(plain)]
    for call in calls:
        if isinstance(call, tuple):
            getattr(plain, call[0])(call[1])
        else:
            plain.process(call)
        live.append(live_state(plain))
    return live


class Compounding(journal.JournalCase):
    def check_balance(self, state, events, cash, position, protection, pending=None):
        ledger, funds, size, fees, _, _, _, status, trace, active, exit_order = state
        self.assertEqual(ledger, events)
        self.assertEqual((funds, size, fees, status, active, exit_order),
                         (cash, position, 0, "HEALTHY", protection, pending))
        self.assertEqual([(t.time, t.data["event_id"], t.data["quantity"], t.data["price"], t.data["cash"])
                          for t in trace if t.kind == "FILL"],
                         [(at, e.event_id, e.quantity, e.price, balance)
                          for e, at, balance in zip(events, (220, 500, 60220), (10000, cash, cash))])

    def check_compounding(self, r, events, first, reason, second):
        prices, cash, budget, qty = OUTCOMES[reason]
        self.check_balance(fx.snapshot(r), events, cash, -qty if second == "short" else qty,
                           Levels(SIDES[second][4]))
        self.assertEqual(consecutive.fields(r, "PRETRADE", "order_id", "check", "side", "funds",
                                            "risk_budget", "requested", "quantity", "result"), [
            ("r:1:entry", "DECISION", first, 10000, 250, D(".10"), D(".0625"), "APPROVED"),
            ("r:1:entry", "ELIGIBILITY", first, 10000, 250, D(".0625"), D(".0625"), "APPROVED"),
            ("r:2:entry", "DECISION", second, cash, budget, D(".10"), qty, "APPROVED"),
            ("r:2:entry", "ELIGIBILITY", second, cash, budget, qty, qty, "APPROVED")])
        self.assertEqual(consecutive.fields(r, "TRIGGER", "order_id", "reason", "eligible_at"),
                         [("r:1:exit", reason, 500)])
        close = fx.rows(r, "FILL")[1].data
        self.assertEqual((close["triggered_at"], close["posted_at"], close["price"], close["reason"]),
                         (300, 500, prices[first], reason))

    def test_size_from_settled_cash_after_reopen(self):
        for first, reason, second in product(SIDES, OUTCOMES, SIDES):
            with self.subTest(first=first, reason=reason, second=second), TemporaryDirectory() as folder:
                path = Path(folder) / "run"
                calls, events = compound_case(first, reason, second)
                with RunJournal.create(path, "r", COMPOUND, 10000) as j:
                    for n, call in enumerate(calls, 1):
                        self.assertEqual(send(j, n, call), "accepted")
                with RunJournal.open(path) as j:
                    self.assertTrue(j.paused)
                    self.assertEqual(live_state(j), live_prefixes(COMPOUND, calls)[-1])
                    self.check_balance(fx.snapshot(j), events[:2], OUTCOMES[reason][1], 0, None)
                    j.resume(len(calls))
                    rest = [*consecutive.next_entry(second == "short"), ("advance", 60220)]
                    for n, call in enumerate(rest, len(calls)+1):
                        self.assertEqual(send(j, n, call), "accepted")
                    self.check_compounding(j, events, first, reason, second)

    def check_boundaries(self, states, live, close, entry, events, reason, second):
        # Each prefix contains (visible, stored). The last visible field is the run snapshot.
        before_close, flat, pending, filled = (states[n][0][-1] for n in (close-1, close, entry-1, entry))
        source = dict(request_id="request") if reason == "STRATEGY" else dict(trade_id="trade")
        trigger = (300, "TRIGGER", dict(reason=reason, **source, order_id="r:1:exit",
                                        event_time=300, eligible_at=500))
        _, cash, budget, qty = OUTCOMES[reason]
        self.check_balance(before_close, events[:1], 10000, D(".0625"), Levels(96000), trigger)
        self.check_balance(flat, events[:2], cash, 0, None)
        self.check_balance(pending, events[:2], cash, 0, None)
        self.check_balance(filled, events, cash, -qty if second == "short" else qty, Levels(SIDES[second][4]))
        self.assertEqual([json.loads(live[n])["attempt"] for n in (close, entry-1, entry)],
                         [None, 60220, None])
        self.assertIs(json.loads(live[entry])["long"], second == "long")
        decisions = [("r:1", "long"), ("r:2", second)]
        orders = [(20, "r:1:entry", 220), (60020, "r:2:entry", 60220)]
        for state, attempts in ((before_close, 1), (flat, 1), (pending, 2), (filled, 2)):
            trace = state[-3]
            self.assertEqual([(t.data["attempt_id"], t.data["side"]) for t in trace
                              if t.kind == "DECISION"], decisions[:attempts])
            self.assertEqual([(t.time, t.data["order_id"], t.data["eligible_at"]) for t in trace
                              if t.kind == "CREATED"], orders[:attempts])
            self.assertFalse(any(t.kind in ("MISSED", "REJECTED") for t in trace))
        self.assertEqual([(t.data["check"], t.data["funds"], t.data["risk_budget"], t.data["quantity"],
                           t.data["result"])
                          for t in pending[-3] if t.kind == "PRETRADE" and t.data["order_id"] == "r:2:entry"],
                         [("DECISION", cash, budget, qty, "APPROVED")])

    def crash(self, root, calls, states, live, seq, image, boundary):
        def check(j, n):
            self.assertEqual((journal.visible(j), journal.stored(j._db)), states[n])
            self.assertEqual(live_state(j), live[n])

        path = root / f"{seq}-{boundary}"
        path.write_bytes(image)
        child = subprocess.run(
            [sys.executable, "-B", "-m", "tests.research.consecutive_crash_child",
             str(path), str(seq), boundary], capture_output=True, text=True, timeout=30)
        self.assertEqual(child.returncode, BOUNDARIES[boundary], child.stderr)
        self.assertEqual(child.stdout.strip(), f"{seq} {boundary}")
        prefix = seq if boundary == "after_commit" else seq-1
        with RunJournal.open(path) as j:
            self.assertTrue(j.paused)
            check(j, prefix)
            j.resume(prefix)
            for n in range(seq, len(calls)+1):
                self.assertEqual(send(j, n, calls[n-1]), "duplicate" if n == prefix else "accepted")
                check(j, n)
        with RunJournal.open(path) as j:
            check(j, len(calls))
            self.unchanged(j, lambda: send(j, len(calls), calls[-1]))
            check(j, len(calls))

    def test_crash_at_first_close_and_second_entry(self):
        cases = (("STRATEGY", 100200, "long"), ("STOP", 99800, "short"))
        with ThreadPoolExecutor(max_workers=4) as pool:
            for reason, start, second in cases:
                root = Path(self.enterContext(TemporaryDirectory()))
                calls, events = compound_case("long", reason, second)
                signal = second_signal(start, second)
                calls.extend([margin.mark(60005, 100000), signal,
                              fx.quote(60215, 100000, SIDES[second][1], name="next"), ("advance", 60215),
                              margin.mark(60220, 100000, "update"), ("advance", 60220)])
                plain, states, images = reversal_journal.ReversalJournal.prefixes(self, root, COMPOUND, calls)
                live = live_prefixes(COMPOUND, calls)
                close, _, entry = sorted(images)
                self.check_compounding(plain, events, "long", reason, second)
                self.check_boundaries(states, live, close, entry, events, reason, second)
                _, operations, _, _ = states[entry-1][1]
                stored = json.loads(operations[calls.index(signal)][2])
                self.assertEqual((stored["source_id"], stored["direction"]), ("second", second))
                jobs = {(n, b): pool.submit(self.crash, root, calls, states, live, n, images[n], b)
                        for n in (close, entry) for b in ("before_write", "after_commit")}
                for (n, boundary), job in jobs.items():
                    with self.subTest(reason=reason, seq=n, boundary=boundary):
                        job.result()


# Candle open, explicit direction, expected second decision.
DIRECTIONS = ((100200, "long", "long"), (99800, "short", "short"),
              (100200, None, "short"), (99800, None, "long"))
# Exit price, exit fee, settled cash, then (total fees, final cash) by second side.
SETTLED = {
    "long": (101200, "2.53", "10054.97", {"long": ("7.53025", "10052.46975"),
                                         "short": ("7.52975", "10052.47025")}),
    "short": (98800, "2.47", "10055.03", {"long": ("7.47025", "10052.52975"),
                                         "short": ("7.46975", "10052.53025")}),
}


class DirectionAfterClose(fx.ReplayCase, journal.JournalCase):
    play = consecutive.Consecutive.play

    def check_reopened(self, records, signal, expected):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "run"
            calls = [*records, ("advance", 60220)]
            live = live_prefixes(FEES, calls)
            with RunJournal.create(path, "r", FEES, 10000) as j:
                prior = fx.snapshot(j)
            for n in range(len(calls)+1):
                with RunJournal.open(path) as j:
                    self.assertTrue(j.paused)
                    self.assertEqual(fx.snapshot(j), prior)
                    self.assertEqual(live_state(j), live[n])
                    if n:
                        self.unchanged(j, lambda: send(j, n, calls[n-1]))
                        self.assertEqual(live_state(j), live[n])
                    j.resume(n)
                    if n < len(calls):
                        self.assertEqual(send(j, n+1, calls[n]), "accepted")
                        prior = fx.snapshot(j)
                    else:
                        self.assertEqual(prior, expected)
                        self.assertEqual(j.process(n+1, signal), "duplicate")
                        self.assertEqual(j.sequence, n+1)
                        self.assertEqual(fx.snapshot(j), expected)
                        self.assertEqual(live_state(j), live[n])
            with RunJournal.open(path) as j:
                self.assertEqual(j.last_operation.result, "duplicate")
                self.assertEqual(j.last_operation.value.direction, signal.direction)
                self.assertEqual(fx.snapshot(j), expected)
                self.assertEqual(live_state(j), live[-1])

    def test_direction_with_redelivery_and_reopening(self):
        for first, (start, explicit, second) in product(SIDES, DIRECTIONS):
            with self.subTest(first=first, start=start, direction=explicit):
                entry, basis, exit_side, exit_basis, _ = SIDES[first]
                price, fee, settled, totals = SETTLED[first]
                signal = second_signal(start, explicit)
                records = [*consecutive.win(first == "short", exit_basis, price),
                           margin.mark(60005, 100000), signal,
                           fx.quote(60215, 100010, "ask", name="ask2"),
                           fx.quote(60215, 99990, "bid", name="bid2")]
                r = self.play(records, 60220, FEES)
                side, book, fill_price, position, stop = direction.TERMS[second]
                quote_id, fill_fee = ("ask2", "2.50025") if second == "long" else ("bid2", "2.49975")
                fees, cash = totals[second]
                self.assertEqual(consecutive.fields(r, "DECISION", "attempt_id", "side"),
                                 [("r:1", first), ("r:2", second)])
                self.assertEqual(r.account.events, (
                    Fill("r:1:entry", entry, ".05", 100000, ".0005", "taker", "open"),
                    Fill("r:1:exit", exit_side, ".05", price, ".0005", "taker", "reduce"),
                    Fill("r:2:entry", side, ".05", fill_price, ".0005", "taker", "open")))
                self.assertEqual(consecutive.fields(r, "FILL", "posted_at", "side", "basis", "quote_id",
                                                    "price", "fee", "cash"), [
                    (220, entry, basis, "q", 100000, D("2.50"), D("9997.50")),
                    (500, exit_side, exit_basis, "win", price, D(fee), D(settled)),
                    (60220, side, book, quote_id, fill_price, D(fill_fee), D(cash))])
                self.assertEqual((r.account.fees, r.cash, r.position, r.protection, r.pending_exit, r.status),
                                 (D(fees), D(cash), D(position), Levels(stop), None, "HEALTHY"))
                self.check_reopened(records, signal, fx.snapshot(r))
